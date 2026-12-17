"""循环驱动（循环控制层）：调模型 → 执行工具 → 再调模型，
直到答完/到上限。

两条路，共用同一份停止策略（AgentLoopConfig）：
1. decide_next(state, config)：给 LangGraph 用的纯路由函数——
   原来 agent/graph.py 的 route()，原样搬过来（有工具调用且没到
   上限 → tools；有工具调用但已到上限 → final_llm；否则 →
   save_memory）。infra/graph.py 只做接线，判断全在这里。
2. AgentLoop：不依赖 LangGraph 的纯驱动（消息用 plain dict，
   不 import langchain——循环层只认 config 和钩子），给单测和
   以后换引擎用；生产路径仍走 LangGraph 图（见 run_graph）。
3. run_graph(graph, initial_state, config)：调一张编译好的
   LangGraph 图，recursion_limit 和超时都走 config；超时时用
   daemon 线程跑图，超时直接报 TimeoutError，不挂死调用方
   （跑飞的那条线程是 daemon 的，不会拖住进程退出）。

重试只在 AgentLoop 里做（只重试模型调用本身）；run_graph 不重试
整图——整图重跑会把已经执行过的工具再跑一遍。
"""
import queue
import threading
import time
from typing import Any

from .config import AgentLoopConfig
from .hooks import LoopHooks


def decide_next(state: dict, config: AgentLoopConfig) -> str:
    """llm 节点之后的分支（纯函数）：有工具调用且没到上限 → tools；
    有工具调用但已到上限 → final_llm；否则 → save_memory。
    state 只要有 messages（最后一条带 tool_calls）和 steps 两个字段。
    """
    messages = state.get("messages") or []
    if not messages:
        return "save_memory"
    last = messages[-1]
    tool_calls = last.get("tool_calls") if isinstance(last, dict) \
        else getattr(last, "tool_calls", None)
    if tool_calls:
        return ("tools" if state.get("steps", 0) < config.max_tool_rounds
                else "final_llm")
    return "save_memory"


# 合成工具结果的文案（dict 版和 langchain 版共用，见 infra/graph.py）：
# 轮数到上限（final_llm）和上一轮被中断（修历史）是两种不同的原因，
# 分开写，模型才知道该不该重新调。
CAP_TOOL_REASON = "工具调用未执行：已到工具轮数上限，请根据已有信息直接回答。"
INTERRUPTED_TOOL_REASON = (
    "该工具调用未完成：上一轮被中断或超时，结果未知；"
    "如需结果请重新调用。")


def synthetic_tool_results(messages, reason):
    """给缺失工具结果的调用补合成结果（dict 消息版，给 AgentLoop 用）。

    任何带 tool_calls 的消息之后，必须有对应 tool_call_id 的
    tool 结果——否则 OpenAI/DeepSeek 兼容接口直接 400
    （"An assistant message with 'tool_calls' must be followed by
    tool messages responding to each 'tool_call_id'"）。
    触发场景有两个，都是 2026-11-30 郴州 PPT 线上故障里实锤的：
    1) 轮数到上限强制收尾时，模型最后一次的工具调用还没执行，
       就直接拿这段历史再调模型；
    2) 上一轮被超时/中断打断，工具结果没落盘，下一轮历史里
       留下一条没结果的 tool_calls。
    缺失的按原顺序各补一条，插在各自调用的紧后面（保持
    assistant(tool_calls) → tool 的顺序，接口才认），内容说明
    原因，模型按需重调。已配对的不动，不重复补。
    返回 (补全后的消息列表, 新补的 tool 消息列表)。

    判定“已配对”要按位置算：一个 tool 结果只能回答它之前的调用。
    只看整条列表会误判——模型换轮复用同一个 id 时，后面的调用
    会被前面那轮的结果“冒认”成已回答（单测里复现过）。
    """
    msgs = list(messages or [])
    # 每个 tool_call_id 对应的 tool 消息下标（只算原列表，不算新补的，
    # 否则同一 id 的第二个调用会被第一个的合成结果冒认）。
    tool_after: dict = {}
    for idx, m in enumerate(msgs):
        if isinstance(m, dict) and m.get("role") == "tool":
            tool_after.setdefault(m.get("tool_call_id"), []).append(idx)
    fixed = []
    synthetic = []
    for idx, m in enumerate(msgs):
        fixed.append(m)
        if not isinstance(m, dict):
            continue
        for tc in m.get("tool_calls") or []:
            tid = tc.get("id", "")
            if not tid:
                continue
            if not any(j > idx for j in tool_after.get(tid, ())):
                s = {"role": "tool", "name": tc.get("name", ""),
                     "tool_call_id": tid, "content": reason}
                synthetic.append(s)
                fixed.append(s)
    return fixed, synthetic


def _call_with_timeout(fn, timeout_seconds: float):
    """在 daemon 线程里跑 fn，超时报 TimeoutError。

    超时后那条线程还在跑（停不掉），但它是 daemon 的，不会拖住
    进程退出；调用方拿到 TimeoutError 就能继续，不挂死。
    """
    q: queue.Queue = queue.Queue(maxsize=1)

    def _target():
        try:
            q.put(("ok", fn()))
        except Exception as e:  # noqa: BLE001 - 原样带回调用方
            q.put(("error", e))

    t = threading.Thread(target=_target, daemon=True)
    t.start()
    try:
        kind, value = q.get(timeout=timeout_seconds)
    except queue.Empty:
        raise TimeoutError(f"调用超时（{timeout_seconds} 秒）")
    if kind == "error":
        raise value
    return value


def run_graph(graph, initial_state: dict, config: AgentLoopConfig,
              thread_id: str | None = None, approval_context=None):
    """调一张编译好的 LangGraph 图：recursion_limit 走 config，
    整轮超时走 config.timeout_seconds。

    thread_id：P4 checkpointer 的会话 id（不传就不带 configurable；
    注意：图如果挂了 checkpointer，不带 thread_id 时 invoke 直接
    报 ValueError——目前唯一的生产调用方 app/chat_service.py 每次
    都传会话 id；没挂 checkpointer 的图（FakeGraph / 关掉开关时）
    不传也能跑，和原来一样）。

    approval_context（网络授权人在回路）：在图执行的线程里设为当前
    上下文，call_tools 并行工具线程会 copy_context 继承，exec 需要
    联网授权时能通过它发事件/等用户决定。不传则工具拿不到上下文。
    """
    invoke_config: dict = {"recursion_limit": config.recursion_limit}
    if thread_id:
        invoke_config["configurable"] = {"thread_id": thread_id}

    def _invoke():
        token = None
        if approval_context is not None:
            from security import approvals as approvals_mod
            token = approvals_mod.set_current_context(approval_context)
        try:
            return graph.invoke(initial_state, config=invoke_config)
        finally:
            if approval_context is not None:
                approvals_mod.reset_current_context(token)

    return _call_with_timeout(_invoke, config.timeout_seconds)


class AgentLoop:
    """纯循环驱动（零 I/O，不认识任何具体工具）。

    model_fn(messages) -> dict：调一次模型，返回 {"content": str,
      "tool_calls": [{"name": ..., "args": {...}, "id": ...}]}（没工具
    调用时 tool_calls 为空列表）。
    tool_fn(name, args) -> str：执行一个工具调用，返回字符串结果。
    每轮：beforeLLM → 调模型（失败按 config 重试）→ afterLLM →
    没工具调用就结束；有工具调用且没到上限就逐个执行
    （beforeToolCall 可拦截、afterToolCall 可改写结果）→ 再调模型；
    到上限就强制收尾（最后一次调模型时不再接受工具调用的结果，
    直接返回那次的文字）。
    """

    def __init__(self, config: AgentLoopConfig | None = None,
                 hooks: LoopHooks | None = None,
                 model_fn=None, tool_fn=None):
        self.config = config or AgentLoopConfig()
        self.hooks = hooks or LoopHooks()
        self.model_fn = model_fn
        self.tool_fn = tool_fn

    def _call_model(self, messages) -> dict:
        """调一次模型：超时用 config.timeout_seconds；失败按
        config.retry_attempts 重试（只重试模型调用本身）。"""
        attempts = 0
        while True:
            try:
                return _call_with_timeout(
                    lambda: self.model_fn(messages),
                    self.config.timeout_seconds)
            except TimeoutError:
                raise
            except Exception:
                attempts += 1
                if attempts > self.config.retry_attempts:
                    raise
                if self.config.retry_backoff_seconds > 0:
                    time.sleep(self.config.retry_backoff_seconds)

    def run(self, messages) -> dict:
        """跑完一轮对话。返回 {"messages": [...], "rounds": 调了几轮模型,
        "stopped": "done"/"max_rounds"/"timeout", "reply": 最后的文字}。"""
        config = self.config
        hooks = self.hooks
        history = [dict(m) for m in (messages or [])]
        # 入口先修一次：调用方传进来的历史里可能留着上一轮被中断的
        # tool_calls（结果没落盘），不修直接调模型就 400。
        history, _ = synthetic_tool_results(
            history, INTERRUPTED_TOOL_REASON)
        rounds = 0
        try:
            while True:
                hooks.fire_before_llm(history)
                reply = self._call_model(history)
                reply = hooks.fire_after_llm(reply)
                rounds += 1
                history.append(dict(reply))
                tool_calls = reply.get("tool_calls") or []
                if not tool_calls:
                    hooks.fire_on_stop("done", history)
                    return {"messages": history, "rounds": rounds,
                            "stopped": "done",
                            "reply": reply.get("content", "")}
                if rounds >= config.max_tool_rounds:
                    # 轮数到上限：强制收尾。最后一次模型回复里带的工具
                    # 调用还没执行——直接拿这段历史再调模型会 400
                    # （接口要求每个 tool_call 后面必须有 tool 结果）。
                    # 先给每个未执行的调用补一条合成结果（说明已到上限、
                    # 未执行），再调收尾模型；工具本身不再执行。
                    history, _ = synthetic_tool_results(
                        history, CAP_TOOL_REASON)
                    hooks.fire_before_llm(history)
                    final = self._call_model(history)
                    final = hooks.fire_after_llm(final)
                    rounds += 1
                    history.append(dict(final))
                    hooks.fire_on_stop("max_rounds", history)
                    return {"messages": history, "rounds": rounds,
                            "stopped": "max_rounds",
                            "reply": final.get("content", "")}
                for tc in tool_calls:
                    name = tc.get("name", "")
                    args = tc.get("args") or {}
                    intercepted = hooks.fire_before_tool_call(name, args)
                    if intercepted is not None:
                        result = intercepted
                    elif self.tool_fn is None:
                        result = f"没有可用的工具执行器：{name}"
                    else:
                        result = self.tool_fn(name, args)
                    result = hooks.fire_after_tool_call(name, args, result)
                    history.append({"role": "tool", "name": name,
                                    "tool_call_id": tc.get("id", ""),
                                    "content": result})
        except TimeoutError:
            hooks.fire_on_stop("timeout", history)
            raise


# -- 流式（P5，SSE 思考过程）：graph.stream + 队列泵 --------------------
def _chunk_text(chunk) -> str:
    """从一条 LangGraph messages 流增量里取文本。

    chunk 是 AIMessageChunk：content 可能是 str，也可能是
    [{"type": "text", "text": ...}, ...] 这样的 parts 列表。
    """
    content = getattr(chunk, "content", None)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            part.get("text", "") for part in content
            if isinstance(part, dict) and part.get("type") == "text")
    return ""


def _chunk_reasoning(chunk) -> str:
    """从一条消息增量里取模型的思考内容（推理模型才有）。

    deepseek-reasoner 的思考存在 additional_kwargs["reasoning_content"]
    里；deepseek-chat 没有，返回空串。流式端把 reasoning 单独发
    成 reasoning 事件，不混进回答正文。
    """
    reasoning = getattr(chunk, "reasoning_content", None)
    if isinstance(reasoning, str) and reasoning:
        return reasoning
    kwargs = getattr(chunk, "additional_kwargs", None) or {}
    reasoning = kwargs.get("reasoning_content")
    return reasoning if isinstance(reasoning, str) else ""


def _pump_stream(graph, initial_state, stream_config, q: queue.Queue,
                 approval_context=None):
    """把 graph.stream() 的每一项推进队列（daemon 线程里跑）。

    graph.stream(stream_mode=["messages", "updates"]) 每次产出
    (mode, payload)：messages 模式是 (chunk, metadata)，updates
    模式是 {节点名: 节点输出}。跑完放 ("end", None)，异常放
    ("error", 异常对象)。

    approval_context 不为空时在图执行线程里设为当前上下文（工具线程
    通过 call_tools 的 copy_context 继承），approval 事件由
    stream_graph 装的 sink 直接写进同一个队列（("approval", event)）。
    """
    token = None
    if approval_context is not None:
        from security import approvals as approvals_mod
        token = approvals_mod.set_current_context(approval_context)
    try:
        for item in graph.stream(
                initial_state, config=stream_config,
                stream_mode=["messages", "updates"]):
            q.put(("item", item))
        q.put(("end", None))
    except Exception as e:  # noqa: BLE001 - 异常原样带回调用方
        q.put(("error", e))
    finally:
        if approval_context is not None:
            approvals_mod.reset_current_context(token)


def stream_graph(graph, initial_state: dict, config: AgentLoopConfig,
                 thread_id: str | None = None, approval_context=None):
    """流式调一张编译好的 LangGraph 图：逐项 yield graph.stream 的产出。

    每一项是 (mode, payload)：mode 是 "messages"（LLM 逐 token 增量，
    payload 是 (chunk, metadata)，metadata 里有 langgraph_node）
    或 "updates"（某个节点跑完，payload 是 {节点名: 输出}）。
    整轮超时走 config.timeout_seconds：超时后不再等，直接报
    TimeoutError（泵线程是 daemon 的，不会拖住进程退出）。

    网络授权（approval_context 给了时）：工具线程发起的 approval_request
    会以 ("approval", event) 立刻 yield 出去（不等到工具节点跑完），
    调用方（ChatService.chat_stream）把它转成 SSE 事件。
    """
    stream_config: dict = {"recursion_limit": config.recursion_limit}
    if thread_id:
        stream_config["configurable"] = {"thread_id": thread_id}
    q: queue.Queue = queue.Queue()
    if approval_context is not None:
        approval_context.set_event_sink(lambda ev: q.put(("approval", ev)))
    t = threading.Thread(
        target=_pump_stream,
        args=(graph, initial_state, stream_config, q, approval_context),
        daemon=True)
    t.start()
    deadline = time.monotonic() + config.timeout_seconds
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"调用超时（{config.timeout_seconds} 秒）")
            try:
                kind, value = q.get(timeout=remaining)
            except queue.Empty:
                raise TimeoutError(
                    f"调用超时（{config.timeout_seconds} 秒）")
            if kind == "end":
                return
            if kind == "error":
                raise value
            if kind == "approval":
                if approval_context is not None:
                    # 等用户点按钮的时间不计入整轮模型超时：延长一个审批
                    # 超时窗口，避免用户还在看卡片整轮就被判超时。
                    try:
                        extra = float((value or {}).get("timeout_seconds")
                                      or 0)
                    except (TypeError, ValueError, AttributeError):
                        extra = 0
                    if extra > 0:
                        deadline += extra
                    yield ("approval", value)
                continue
            yield value
    finally:
        if approval_context is not None:
            approval_context.set_event_sink(None)
