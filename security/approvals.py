"""人在回路审批通道（安全横切）：工具执行时向用户提问并等待决定。

用于沙箱 exec 需要访问未授权域名：工具线程调用
ApprovalContext.request_network(domains)，把 approval_request 事件
推给当前聊天流的 sink（SSE 立刻发给前端），然后阻塞等待；用户在前端
点“仅本次允许 / 永久允许 / 拒绝”，前端 POST /api/network/approvals/<id>，
另一个 HTTP 工作线程调 resolve_request() 唤醒等待的工具线程。超时
未决定按拒绝处理，不挂死整轮聊天。

单次 vs 永久：这里只传决定（once / permanent / deny）；永久写入
租户允许清单由 app/network_service.py 在拿到决定后做。请求内存态
（进程内 pending 表），进程重启后超时未决的请求自然消失。

非流式 /api/chat 没有可交互的事件通道：ApprovalContext(interactive=False)
的 request_network 直接返回 non_interactive，工具层会明确告诉模型
“需要用户在流式聊天界面确认授权”，不会假装已授权。
"""
import contextvars
import os
import secrets
import threading
import time
from dataclasses import dataclass, field

DECISIONS = ("once", "permanent", "deny")


def _default_timeout() -> float:
    try:
        value = float(os.environ.get("NETWORK_APPROVAL_TIMEOUT_SECONDS",
                                     "120") or 120)
        return max(1.0, value)
    except (TypeError, ValueError):
        return 120.0


@dataclass
class _Pending:
    id: str
    tenant: str
    domains: list
    timeout_seconds: float
    created_at: float = field(default_factory=time.time)
    event: threading.Event = field(default_factory=threading.Event)
    decision: str | None = None
    resolved: bool = False


_PENDING: dict = {}
_LOCK = threading.RLock()

_current_ctx: contextvars.ContextVar = contextvars.ContextVar(
    "kapi_approval_context", default=None)


def set_current_context(ctx):
    """在跑图的线程里设置当前请求的 ApprovalContext，返回 reset token。"""
    return _current_ctx.set(ctx)


def reset_current_context(token) -> None:
    try:
        _current_ctx.reset(token)
    except ValueError:
        pass


def current_context():
    """当前线程（含 call_tools 里 copy_context 出的工具线程）的上下文。"""
    return _current_ctx.get()


def _snapshot(p: _Pending) -> dict:
    return {"id": p.id, "tenant": p.tenant, "domains": list(p.domains),
            "timeout_seconds": p.timeout_seconds}


class ApprovalContext:
    """一次聊天请求的审批上下文：发事件 + 等用户决定。"""

    def __init__(self, tenant: str, interactive: bool = True,
                 timeout_seconds: float | None = None):
        self.tenant = tenant
        self.interactive = bool(interactive)
        self.timeout_seconds = (float(timeout_seconds)
                                if timeout_seconds is not None
                                else _default_timeout())
        self._sink = None
        self._sink_lock = threading.Lock()

    def set_event_sink(self, sink) -> None:
        """设置 approval_request 事件回调（SSE 流里把事件放进输出队列）。"""
        with self._sink_lock:
            self._sink = sink

    def _emit(self, event: dict) -> None:
        with self._sink_lock:
            sink = self._sink
        if sink is not None:
            try:
                sink(event)
            except Exception:  # noqa: BLE001 - 推事件失败不能炸掉工具线程
                pass

    def request_network(self, domains) -> str:
        """问用户是否允许访问这些域名，阻塞到决定/超时。

        返回 once / permanent / deny / timeout / non_interactive。
        """
        domains = [d for d in (domains or []) if d]
        if not domains:
            return "once"
        if not self.interactive:
            return "non_interactive"
        req = open_request(self.tenant, domains, self.timeout_seconds)
        self._emit({
            "type": "approval_request",
            "request_id": req["id"],
            "domains": req["domains"],
            "tool": "exec",
            "timeout_seconds": req["timeout_seconds"],
        })
        return wait_for_decision(req["id"], req["timeout_seconds"])


def open_request(tenant: str, domains, timeout_seconds: float | None = None
                 ) -> dict:
    """登记一个待审批请求（不阻塞），返回快照 dict（含 id/domains）。"""
    timeout = (float(timeout_seconds) if timeout_seconds is not None
               else _default_timeout())
    pending = _Pending(id=secrets.token_hex(8), tenant=tenant,
                       domains=list(domains), timeout_seconds=timeout)
    with _LOCK:
        _PENDING[pending.id] = pending
    return _snapshot(pending)


def wait_for_decision(request_id: str, timeout_seconds: float | None) -> str:
    """阻塞等待某个请求的决定；超时/未知返回 timeout，并清理 pending。"""
    if timeout_seconds is None:
        with _LOCK:
            p = _PENDING.get(request_id)
            timeout = p.timeout_seconds if p is not None else _default_timeout()
    else:
        timeout = max(0.0, float(timeout_seconds))
    with _LOCK:
        p = _PENDING.get(request_id)
    if p is None:
        return "timeout"
    p.event.wait(timeout)
    with _LOCK:
        decision = p.decision
        _PENDING.pop(request_id, None)
    if decision in DECISIONS:
        return decision
    return "timeout"


def resolve_request(request_id: str, decision: str,
                    tenant: str | None = None) -> dict | None:
    """处理用户决定；返回请求快照 dict，不存在/已处理/租户不匹配返回 None。"""
    if decision not in DECISIONS:
        raise ValueError(f"未知决定：{decision!r}")
    with _LOCK:
        p = _PENDING.get(request_id)
        if p is None or p.resolved:
            return None
        if tenant is not None and p.tenant != tenant:
            return None
        p.decision = decision
        p.resolved = True
        p.event.set()
        return _snapshot(p)


def pending_requests() -> list:
    """当前未处理的请求快照列表（测试/排障用）。"""
    with _LOCK:
        return [_snapshot(p) for p in _PENDING.values() if not p.resolved]


def clear_pending() -> None:
    """清空 pending 表（测试用）。"""
    with _LOCK:
        _PENDING.clear()
