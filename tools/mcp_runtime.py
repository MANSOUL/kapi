"""MCP 客户端运行时（MCP 客户端层）：按配置连外部 MCP 服务器，
把它们的工具变成 LangChain 工具，和 5 个原语一起绑给模型。

加载点：infra/graph.py 的 build_graph 里调 load_mcp_tools(tenant)，
和 make_tools(tenant) 的原语拼在一起；每个服务器单独加载——
一个服务器连不上只影响它自己的工具，绝不拖垮整轮会话。
缓存：按配置文件 mtime 缓存（租户，mtime）→（工具，失败原因）；
ChatService 每轮查一次 mtime，变了就丢图重建，配置改完下一轮生效。

执行：langchain-mcp-adapters 0.3.2 的工具只有异步 coroutine，
没有同步 func（同步 invoke 直接报 NotImplementedError，2026-12-02
实测）。call_tools 节点是同步的，所以 MCP 工具走这里的
run_mcp_tool_sync：没有运行中的事件循环就 asyncio.run 一把；
已经有循环在跑（流式/嵌套调用）就开一个新线程跑。
每次工具调用都新开一个 MCP 会话（adapter 的行为），不用自己
维护长连接——stdio 子进程每次调用都现起现停，慢一点但不会
出现跨循环的会话错乱。

工具名：mcp__<服务器名>__<工具名>，工具名里的非法字符换成 _，
总长截到 64 字符（DeepSeek/OpenAI 兼容接口的函数名限制）。
上限：每租户最多 50 个 MCP 工具，多的截掉并记一条失败原因。

安全：工具描述和返回结果都是外部不可信内容——只当数据看，
不解释成指令；系统提示的硬规则不受它们影响。连接配置里的
secret（env/headers 的值）只在建连接时用，绝不进日志和错误信息。
"""
import asyncio
import json
import logging
import re
import threading

try:
    from tools import mcp_config as config_mod
except ImportError:  # 以脚本方式跑时项目根目录在 path 上
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from tools import mcp_config as config_mod

logger = logging.getLogger(__name__)

MAX_TOOLS = 50
LOAD_TIMEOUT_SECONDS = 10
CALL_TIMEOUT_SECONDS = 120

_TOOL_NAME_RE = re.compile(r"[^A-Za-z0-9_-]")

# （租户，配置 mtime）→（工具列表，失败原因列表）。
# 失败原因也缓存：系统提示里要告诉用户哪个服务器连不上，
# 读缓存是一次 dict 查找，不重新加载。
_CACHE: dict = {}
_CACHE_LOCK = threading.Lock()


def _run_async(coro, timeout: float):
    """同步跑一个协程，返回结果（超时报 TimeoutError）。

    没有运行中的事件循环时直接 asyncio.run；已经有循环在跑时
    开一个新线程跑——协程对象在哪个线程里 await 都行，只要
    不在已跑的循环里再 asyncio.run。
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(asyncio.wait_for(coro, timeout))
    box: dict = {}

    def _target():
        try:
            box["v"] = asyncio.run(asyncio.wait_for(coro, timeout))
        except BaseException as e:  # noqa: BLE001 - 原样带回调用方
            box["e"] = e

    th = threading.Thread(target=_target, daemon=True)
    th.start()
    th.join(timeout + 5)
    if "e" in box:
        raise box["e"]
    if "v" in box:
        return box["v"]
    raise TimeoutError(f"调用超时（{timeout} 秒）")


def sanitize_tool_name(server_name: str, tool_name: str) -> str:
    """拼 MCP 工具名：mcp__<服务器>__<工具>，只留字母数字 _ -，
    总长不超过 64 字符（模型接口的函数名限制）。"""
    clean = _TOOL_NAME_RE.sub("_", tool_name or "")
    clean = clean.strip("_") or "tool"
    name = f"mcp__{server_name}__{clean}"
    return name[:64].rstrip("_") or "mcp_tool"


def _connection_for(server: dict) -> dict:
    """把一条规范化配置转成 langchain-mcp-adapters 的连接 dict。

    注意 streamable-http 在库里的 transport 字面量是
    "streamable_http"（下划线），不是配置里的 "streamable-http"。
    env/headers 只在这里用，不记日志。
    """
    transport = server["transport"]
    if transport == "stdio":
        conn = {"transport": "stdio", "command": server["command"],
                "args": list(server["args"])}
        if server["env"]:
            conn["env"] = dict(server["env"])
        return conn
    conn = {"transport": ("sse" if transport == "sse"
                          else "streamable_http"),
            "url": server["url"],
            "timeout": LOAD_TIMEOUT_SECONDS}
    if server["headers"]:
        conn["headers"] = dict(server["headers"])
    return conn


def _load_one_server(server: dict, client_factory=None):
    """连一个服务器、列出它的工具。返回 LangChain 工具列表。

    client_factory 是可注入的 MultiServerMCPClient 类（测试用假
    客户端；不传就用真的）。任何异常都抛给调用方，由它记失败原因。
    """
    if client_factory is None:
        from langchain_mcp_adapters.client import MultiServerMCPClient
        client_factory = MultiServerMCPClient
    conn = _connection_for(server)

    async def _get():
        client = client_factory({server["name"]: conn})
        return await client.get_tools(server_name=server["name"])

    return _run_async(_get(), LOAD_TIMEOUT_SECONDS + 5)


def load_mcp_tools(tenant: str, client_factory=None,
                   force_reload: bool = False):
    """加载该租户所有 MCP 服务器的工具。

    返回 (tools, failures)：tools 是 LangChain 工具列表（名字已
    按 mcp__<服务器>__<工具> 规范化）；failures 是 [(服务器名, 原因)]，
    包括配置校验失败和连接失败——调用方把原因告诉用户。
    任何情况下都不抛异常：没有配置、配置全错、服务器全挂，
    都返回 ([], failures)，会话照常跑。
    """
    try:
        mtime = config_mod.config_mtime(tenant)
    except Exception:  # noqa: BLE001 - 配置读不到就当没有 MCP
        mtime = None
    key = (tenant, mtime)
    with _CACHE_LOCK:
        if not force_reload and key in _CACHE:
            return _CACHE[key]
    try:
        servers, failures = config_mod.load_config(tenant)
    except Exception as e:  # noqa: BLE001 - 配置加载绝不炸掉建图
        servers, failures = [], [("<config>", f"配置文件读不到：{e}")]
    tools = []
    seen_names = set()
    for server in servers:
        try:
            got = _load_one_server(server, client_factory)
        except Exception as e:  # noqa: BLE001 - 单个服务器失败只记原因
            reason = _short_error(e)
            logger.warning("mcp load failed tenant=%s server=%s: %s",
                           tenant, server["name"], reason)
            failures.append((server["name"], reason))
            continue
        for tool in got or []:
            new_name = sanitize_tool_name(server["name"], tool.name)
            if new_name in seen_names:
                failures.append((server["name"],
                                 f"工具名冲突，已跳过：{new_name}"))
                continue
            seen_names.add(new_name)
            tool.name = new_name
            tools.append(tool)
            if len(tools) >= MAX_TOOLS:
                failures.append(("<config>",
                                 f"最多 {MAX_TOOLS} 个 MCP 工具，"
                                 "其余已忽略"))
                break
        if len(tools) >= MAX_TOOLS:
            break
    result = (tools, failures)
    with _CACHE_LOCK:
        _CACHE[key] = result
        # 旧 mtime 的缓存只留最新一条，别让租户改配置攒一堆缓存。
        for old in [k for k in _CACHE if k[0] == tenant and k != key]:
            del _CACHE[old]
    return result


def last_failures(tenant: str):
    """该租户最近一次加载的失败原因（缓存里取，没有返回 []）。

    系统提示每轮读一次，告诉模型哪些服务器不可用——不用重新加载。
    """
    with _CACHE_LOCK:
        for (t, _mtime), (_tools, failures) in _CACHE.items():
            if t == tenant:
                return list(failures)
    return []


def reset_cache(tenant: str | None = None) -> None:
    """清缓存（测试用；传租户只清该租户）。"""
    with _CACHE_LOCK:
        if tenant is None:
            _CACHE.clear()
        else:
            for k in [k for k in _CACHE if k[0] == tenant]:
                del _CACHE[k]


def _short_error(e: Exception) -> str:
    """把异常缩成一句给用户看的原因（不带配置值、不带长 traceback）。

    连接不上是最常见的情况，单独给一句人话；别的异常只取首行。
    adapter 会把连接错误包进 TaskGroup（anyio），先拆开找底层原因。
    """
    texts = []

    def _walk(exc, depth=0):
        if depth > 3 or exc is None:
            return
        if isinstance(exc, BaseExceptionGroup):
            for sub in exc.exceptions:
                _walk(sub, depth + 1)
            return
        texts.append(str(exc) or type(exc).__name__)
        _walk(getattr(exc, "__cause__", None), depth + 1)
        _walk(getattr(exc, "__context__", None), depth + 1)

    _walk(e)
    lowered = " ".join(texts).lower()
    if any(k in lowered for k in (
            "connect", "connection", "refused", "timeout", "timed out",
            "unreachable", "dns", "name or service not known")):
        return "连接不上服务器"
    if "not found" in lowered or "404" in lowered:
        return "服务器地址不对（404）"
    first = (texts[0] if texts else type(e).__name__).strip()
    return first.split("\n")[0][:160]


def _normalize_result(result) -> str:
    """把 MCP 工具的返回结果变成给模型看的一段文本。

    adapter 的 ainvoke 返回可能是 str、内容块列表（每块
    {"type": "text", "text": ...}）、(content, artifact) 二元组，
    或 structured_content 的 dict——都归一成文本，空结果给一句提示。
    """
    if isinstance(result, tuple) and len(result) == 2:
        result = result[0]
    if isinstance(result, str):
        return result if result else "（MCP 工具没有返回内容）"
    if isinstance(result, list):
        parts = []
        for item in result:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                if item.get("type") == "text":
                    parts.append(str(item.get("text", "")))
                elif "text" in item:
                    parts.append(str(item["text"]))
                else:
                    parts.append(json.dumps(item, ensure_ascii=False))
            else:
                parts.append(str(item))
        text = "\n".join(p for p in parts if p)
        return text if text else "（MCP 工具没有返回内容）"
    if isinstance(result, dict):
        if "text" in result:
            return str(result["text"])
        return json.dumps(result, ensure_ascii=False)
    if result is None:
        return "（MCP 工具没有返回内容）"
    return str(result)


def run_mcp_tool_sync(tool, args: dict,
                      timeout: float = CALL_TIMEOUT_SECONDS) -> str:
    """同步执行一个 MCP 工具（异步 coroutine 那个），返回归一化后的文本。

    异常不吞：调用方（infra/graph.py 的 call_tools）按统一口径
    记审计 + 返回“调用失败”文本。超时按 timeout 秒算。
    """
    result = _run_async(tool.ainvoke(dict(args or {})), timeout)
    return _normalize_result(result)
