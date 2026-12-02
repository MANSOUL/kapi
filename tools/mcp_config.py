"""MCP 服务器配置（MCP 客户端层）：读每租户的 workspace/mcp_servers.json。

配置格式（一个文件列出该租户能连的所有 MCP 服务器，只有写进
这里的服务器才会被连接——聊天记录里出现的 URL 不算数）：
    {"servers": [
        {"name": "probe", "transport": "streamable-http",
         "url": "http://127.0.0.1:8765/mcp",
         "headers": {"Authorization": "Bearer ..."}},
        {"name": "local", "transport": "stdio",
         "command": "python3", "args": ["-m", "my_mcp_server"],
         "env": {"API_KEY": "..."}},
        {"name": "remote", "transport": "sse",
         "url": "https://example.com/sse"}
    ]}
transport 三种：stdio（command/args/env，在 agent 容器里起子进程）、
sse、streamable-http（url/headers）。name 是服务器标识，
工具名会拼成 mcp__<name>__<工具名>。

安全：env/headers 里可能有 token——校验和日志里只出现键名，
值永远不进日志、错误信息和审计记录；URL 只记 scheme+host+path，
query/fragment/userinfo 一律去掉。
上限：最多 5 个服务器（多的忽略并记一条失败原因）。
"""
import json
import re
from pathlib import Path
from urllib.parse import urlparse

try:
    from agent.tenant import tenant_dirs
except ImportError:  # 以脚本方式跑时项目根目录在 path 上
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from agent.tenant import tenant_dirs

MCP_CONFIG_NAME = "mcp_servers.json"

MAX_SERVERS = 5

TRANSPORTS = ("stdio", "sse", "streamable-http")

_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def config_path(tenant: str) -> Path:
    """该租户的 MCP 配置文件路径（工作区根目录，文件浏览器里可见）。"""
    workspace, _, _ = tenant_dirs(tenant)
    return workspace / MCP_CONFIG_NAME


def config_mtime(tenant: str):
    """配置文件 mtime（秒），没有文件或读不到返回 None。

    ChatService 每轮调一次（一次 stat），mtime 变了就丢掉缓存的图
    重建——配置改完下一轮就生效，不用重启。
    """
    try:
        return config_path(tenant).stat().st_mtime
    except OSError:
        return None


def redact_url(url: str) -> str:
    """URL 脱敏：只留 scheme://host/path，去掉 userinfo、query、fragment
    （token 常藏在 query 里）。解析失败时只留前半截。"""
    try:
        p = urlparse(url or "")
        netloc = p.hostname or ""
        if p.port:
            netloc += f":{p.port}"
        return f"{p.scheme}://{netloc}{p.path}" if p.scheme else p.path
    except Exception:  # noqa: BLE001 - 脱敏本身绝不抛错
        return (url or "")[:40]


def _is_str_dict(value) -> bool:
    return isinstance(value, dict) and all(
        isinstance(k, str) and isinstance(v, str)
        for k, v in value.items())


def _validate_server(raw, index: int):
    """校验一个服务器条目，返回 (规范化后的 dict, 错误原因或 None)。

    规范化：只保留已知字段，缺失的可选字段补默认值；未知字段忽略
    （向前兼容）。错误原因里只含字段名和服务器名，不含任何配置值。
    """
    if not isinstance(raw, dict):
        return None, f"第 {index + 1} 个服务器不是对象"
    name = raw.get("name")
    if not isinstance(name, str) or not _NAME_RE.fullmatch(name):
        return None, (f"第 {index + 1} 个服务器的 name 非法"
                      "（只允许字母数字 _ -，1-64 字符）")
    transport = raw.get("transport")
    if transport not in TRANSPORTS:
        return None, (f"服务器 {name} 的 transport 非法"
                      f"（只支持 {', '.join(TRANSPORTS)}）")
    server = {"name": name, "transport": transport,
              "command": "", "args": [], "env": {},
              "url": "", "headers": {}}
    if transport == "stdio":
        command = raw.get("command")
        if not isinstance(command, str) or not command.strip():
            return None, f"服务器 {name} 是 stdio，但没有写 command"
        server["command"] = command.strip()
        args = raw.get("args", [])
        if not isinstance(args, list) or not all(
                isinstance(a, str) for a in args):
            return None, f"服务器 {name} 的 args 必须是字符串列表"
        server["args"] = list(args)
        env = raw.get("env", {})
        if not _is_str_dict(env):
            return None, f"服务器 {name} 的 env 必须是字符串键值对"
        server["env"] = dict(env)
    else:
        url = raw.get("url")
        if not isinstance(url, str) or not url.strip():
            return None, f"服务器 {name} 没有写 url"
        if not url.strip().startswith(("http://", "https://")):
            return None, f"服务器 {name} 的 url 必须是 http(s) 地址"
        server["url"] = url.strip()
        headers = raw.get("headers", {})
        if not _is_str_dict(headers):
            return None, f"服务器 {name} 的 headers 必须是字符串键值对"
        server["headers"] = dict(headers)
    return server, None


def load_config(tenant: str):
    """读并校验该租户的 MCP 配置。

    返回 (servers, failures)：servers 是规范化后的服务器列表；
    failures 是 [(服务器名, 原因)]，配置级问题用服务器名 "<config>"。
    没有配置文件返回 ([], [])；任何失败都不抛异常——调用方照常
    用剩下的服务器建图，失败原因由调用方告诉用户。
    """
    path = config_path(tenant)
    try:
        raw_text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return [], []
    except OSError as e:
        return [], [("<config>", f"配置文件读不到：{e.strerror or e}")]
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as e:
        return [], [("<config>", f"配置文件不是合法 JSON（第 {e.lineno} 行）")]
    if not isinstance(data, dict) or not isinstance(
            data.get("servers"), list):
        return [], [("<config>", "配置文件顶层必须是 {\"servers\": [...]}")]
    servers = []
    failures = []
    seen = set()
    for i, raw in enumerate(data["servers"]):
        server, err = _validate_server(raw, i)
        if err is not None:
            failures.append(("<config>", err))
            continue
        if server["name"] in seen:
            failures.append((server["name"], "服务器名重复，已跳过"))
            continue
        seen.add(server["name"])
        servers.append(server)
        if len(servers) >= MAX_SERVERS:
            rest = len(data["servers"]) - i - 1
            if rest > 0:
                failures.append(("<config>",
                                 f"最多 {MAX_SERVERS} 个服务器，"
                                 f"其余 {rest} 个已忽略"))
            break
    return servers, failures


def describe_server(server: dict) -> str:
    """一条日志用的服务器描述（脱敏：env/headers 只出现键名，
    URL 去掉 query/fragment，值一律不出现）。"""
    name = server.get("name", "?")
    transport = server.get("transport", "?")
    extra = ""
    for key in ("env", "headers"):
        keys = sorted((server.get(key) or {}).keys())
        if keys:
            extra += f"，{key} 键：{','.join(keys)}"
    if transport == "stdio":
        return f"{name}（stdio：{server.get('command', '')}{extra}）"
    detail = redact_url(server.get("url", ""))
    return f"{name}（{transport}：{detail}{extra}）"
