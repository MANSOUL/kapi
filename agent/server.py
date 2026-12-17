"""HTTP 服务（传输层）：只剩路由分发 + 请求校验入口。

路由：/（聊天页）、/api/health、/api/history（聊天历史）、/api/files
（工作区文件列表）、/api/chat、/api/chat/stream（SSE，见
_handle_chat_stream）、/api/me、/api/metrics、
/files/<路径>。聊天页是 agent/web/chat.html 静态文件，后端只读文件
返回，不再内嵌 HTML 字符串；/files/ 的实现在 agent/file_server.py；
错误响应统一走 errors/（{"error": {"code": ..., "message": ...}}）；
健康检查的实现在 observability/health.py，指标在
observability/metrics.py（/api/metrics 只读 Prometheus 文本）。

只负责 HTTP 层：鉴权（调 tenant.get_tenant）、把消息交给
app/chat_service.chat_with_events()、返回 JSON。业务逻辑（图、工具、
记忆、沙箱）都在别的模块。会话：请求里可带 session_id（不带时
用每租户默认会话 "default"），返回里带 session_id；归档会话
只读，再发消息时按模型失败同款 500 结构返回（ChatService 抛
RuntimeError，见 do_POST 的异常分支）。
提醒调度器（2026-11-26）：启动时起一个守护线程，每 30 秒扫一次本租户
（单租户容器）或 DATA_DIR 下所有租户（老的多租户进程模式）的 reminders，
到点的行在文件里翻成 due；下次用户来聊天时，recall_memory
会把 due 的提醒拼在系统提示最前面当面告诉用户。注意：这个 agent 只有
网页聊天框，没有向用户手机推送的通道，所以“到点提醒”实际是“到点后下次
聊天时提醒”，不要在任何地方假装能推送（见 README 能力边界）。
"""
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

try:
    from .config import DATA_DIR, MODEL, PORT, SINGLE_TENANT_MODE, TENANT_ID
    from .file_server import (
        list_workspace, serve_file, serve_public_file, set_file_public,
    )
    from .memory import check_due_reminders
    from .tenant import TENANT_RE, get_tenant
    from app.chat_service import (
        chat_stream_with_events, chat_with_events, get_history,
    )
    from app.network_service import NetworkService
    from errors.codes import (
        ApiError, bad_request, forbidden, model_failure, not_found,
        tenant_isolation_violation, unauthenticated,
    )
    from observability import health as health_mod
    from observability import logging as obs_logging
    from observability import metrics as obs_metrics
except ImportError:  # 以脚本方式运行 python3 agent/app.py 时
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from config import DATA_DIR, MODEL, PORT, SINGLE_TENANT_MODE, TENANT_ID
    from file_server import (
        list_workspace, serve_file, serve_public_file, set_file_public,
    )
    from memory import check_due_reminders
    from tenant import TENANT_RE, get_tenant
    from app.chat_service import (
        chat_stream_with_events, chat_with_events, get_history,
    )
    from app.network_service import NetworkService
    from errors.codes import (
        ApiError, bad_request, forbidden, model_failure, not_found,
        tenant_isolation_violation, unauthenticated,
    )
    from observability import health as health_mod
    from observability import logging as obs_logging
    from observability import metrics as obs_metrics


def format_sse_event(event: dict) -> bytes:
    """一个 SSE 事件 dict → wire 格式（data: {...}\\n\\n）。

    前端按空行切事件、按 "data: " 取 JSON；事件里不出现裸换行
    （json.dumps 会转义），所以一行一个事件足够。
    """
    return ("data: " + json.dumps(event, ensure_ascii=False) + "\n\n"
            ).encode("utf-8")


def _load_chat_page() -> str:
    """读聊天页静态文件（agent/web/chat.html）；后端只读文件返回。"""
    return (Path(__file__).resolve().parent / "web" / "chat.html").read_text(
        encoding="utf-8")


CHAT_HTML = _load_chat_page()

# 前端静态资源（web/：Vue/marked/DOMPurify vendored 库 + app.js/css
# + 头像），与网关 gateway/edge/static.py 同逻辑——两边镜像拷的
# 东西不同没法共用模块，改一边记得同步另一边。无需登录（聊天页
# 本身就要加载），路径穿越与后缀白名单照 public 的标准。
STATIC_DIR = Path(__file__).resolve().parent.parent / "web"
_STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".svg": "image/svg+xml", ".webp": "image/webp",
    ".ico": "image/x-icon", ".json": "application/json",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
}


def serve_static(handler, path: str) -> bool:
    """处理 GET /static/* → web/ 内的文件；不合法一律 404。"""
    from urllib.parse import unquote
    rel = unquote(urlparse(path).path[len("/static/"):]).lstrip("/")
    target = None
    if rel and not rel.endswith("/"):
        candidate = (STATIC_DIR / rel).resolve()
        try:
            candidate.relative_to(STATIC_DIR.resolve())
        except ValueError:
            candidate = None
        if (candidate is not None
                and candidate.suffix.lower() in _STATIC_TYPES
                and candidate.is_file()):
            target = candidate
    if target is None:
        handler._send_error(not_found())
        return True
    handler._send(200, target.read_bytes(),
                  _STATIC_TYPES[target.suffix.lower()],
                  {"Cache-Control": "public, max-age=3600"})
    return True


def _reminder_tenants():
    """调度器要扫的租户：单租户容器只扫自己；否则扫 DATA_DIR 下所有租户目录。"""
    if TENANT_ID:
        return [TENANT_ID]
    try:
        return [p.name for p in DATA_DIR.iterdir()
                if p.is_dir() and (p / "workspace").is_dir()]
    except OSError:
        return []


def _reminder_loop(interval_seconds: int = 30):
    """调度器后台线程：每 interval 秒扫一次，异常自己吞掉，绝不把服务拖垮。"""
    while True:
        try:
            for tenant in _reminder_tenants():
                check_due_reminders(tenant)
        except Exception:
            pass
        time.sleep(interval_seconds)


def start_reminder_scheduler(interval_seconds: int = 30) -> threading.Thread:
    """启动提醒调度器守护线程，返回线程对象（测试可调小 interval）。"""
    t = threading.Thread(target=_reminder_loop, args=(interval_seconds,),
                         daemon=True, name="reminder-scheduler")
    t.start()
    return t


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # 安静一点，别刷屏（日志走 observability）
        pass

    # -- 请求上下文：每请求一个 id，每条日志带租户 id -------------------
    def _begin_request(self):
        self._request_id = (self.headers.get("X-Request-Id", "") or
                            obs_logging.new_request_id())
        self._request_started = time.monotonic()
        self._tenant = ""
        obs_metrics.inc(obs_metrics.REQUESTS)

    def _send(self, code, body, ctype="text/html; charset=utf-8",
              extra=None):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)
        if code >= 400:
            obs_metrics.inc(obs_metrics.FAILURES)
        obs_logging.emit(
            "http_response", level="error" if code >= 500 else "info",
            request_id=getattr(self, "_request_id", ""),
            tenant=getattr(self, "_tenant", ""),
            method=self.command, path=urlparse(self.path).path,
            status=code,
            duration_ms=round(
                (time.monotonic() - getattr(
                    self, "_request_started", time.monotonic())) * 1000, 1))

    def _send_sse_start(self):
        """发 SSE 响应头（不带 Content-Length，靠关连接收尾）。

        头一发出去网关/浏览器就能读到第一个事件，所以这里立刻
        flush；之后每个事件也都 flush（见 _send_sse_event）。
        """
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.wfile.flush()

    def _send_sse_event(self, event: dict):
        """写一个 SSE 事件并立刻 flush（不等攒满缓冲）。"""
        self.wfile.write(format_sse_event(event))
        self.wfile.flush()

    def _send_error(self, err: ApiError):
        """按统一错误结构发 JSON 错误响应（状态码由 ApiError 自带）。"""
        self._send(err.status, json.dumps(err.body(), ensure_ascii=False),
                   "application/json")

    def _need_tenant(self):
        tenant = get_tenant(self)
        if not tenant:
            self._send_error(unauthenticated(
                "未登录：请通过网关登录后再访问"))
            return None
        self._tenant = tenant
        return tenant

    def do_GET(self):
        self._begin_request()
        # 查询串（?token= 之类）只用来透传，路由只看路径部分。
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            self._send(200, CHAT_HTML)
        elif path == "/api/health":
            self._send(200, json.dumps(health_mod.health_payload(
                model=MODEL, tenant=TENANT_ID or None,
                single_tenant=SINGLE_TENANT_MODE,
                sandbox_mode=os.environ.get("SANDBOX_MODE", "docker"))),
                "application/json")
        elif path == "/api/metrics":
            self._send(200, obs_metrics.render_prometheus(),
                       "text/plain; version=0.0.4; charset=utf-8")
        elif path == "/api/me":
            tenant = self._need_tenant()
            if tenant:
                self._send(200, json.dumps({"tenant": tenant},
                                           ensure_ascii=False),
                           "application/json")
        elif path == "/api/history":
            # 刷新后恢复历史：读该租户 chat_log 的尾部（见
            # app/chat_service.get_history）；未登录 401，读失败返回空列表，
            # 绝不阻塞页面加载。
            tenant = self._need_tenant()
            if tenant:
                qs = parse_qs(urlparse(self.path).query)
                try:
                    limit = int((qs.get("limit") or ["100"])[0])
                except ValueError:
                    limit = 100
                self._send(200, json.dumps(
                    {"messages": get_history(tenant, limit),
                     "session_id": "default"}, ensure_ascii=False),
                    "application/json")
        elif path == "/api/files":
            # 工作区文件浏览器：返回本租户 workspace 的目录树（见
            # file_server.list_workspace）；只列 /files/ 能打开的文件，
            # 点开不会 403。未登录 401，读失败返回空树。
            tenant = self._need_tenant()
            if tenant:
                self._send(200, json.dumps(
                    {"files": list_workspace(tenant)}, ensure_ascii=False),
                    "application/json")
        elif path == "/api/network/allowlist":
            # 查看本租户永久允许联网的域名（流式界面里用户选“永久允许”
            # 的域名会落在这里；授权本身走 POST /api/network/approvals/<id>）。
            tenant = self._need_tenant()
            if tenant:
                self._send(200, json.dumps(
                    {"domains": NetworkService().list_allowed(tenant)},
                    ensure_ascii=False), "application/json")
        elif path.startswith("/static/"):
            serve_static(self, path)
        elif path.startswith("/public-files/"):
            # 免登录公开文件（只发已设为公开的）：网关 /pub/<租户>/<路径>
            # 代理到本容器的这个入口。单租户容器认自己的 TENANT_ID；
            # 本地多租户模式才认网关转发的 X-Tenant-Id。
            tenant = self._public_tenant()
            if tenant:
                self._tenant = tenant
                serve_public_file(self, tenant,
                                  path[len("/public-files/"):])
            else:
                self._send_error(not_found())
        elif path.startswith("/files/"):
            tenant = self._need_tenant()
            if tenant:
                serve_file(self, tenant, path[len("/files/"):])
        else:
            self._send_error(not_found())

    def _public_tenant(self) -> str:
        """公开文件入口的租户：单租户容器只认 TENANT_ID；没设时认
        网关转发的 X-Tenant-Id（只用于本地多租户开发）。"""
        if TENANT_ID and TENANT_RE.fullmatch(TENANT_ID):
            return TENANT_ID
        forwarded = (self.headers.get("X-Tenant-Id") or "").strip()
        if forwarded and TENANT_RE.fullmatch(forwarded):
            return forwarded
        return ""

    def _handle_file_permission(self, tenant: str, payload: dict):
        """POST /api/files/permission：设置一个文件的公开/私有权限。"""
        rel = payload.get("path")
        public = payload.get("public")
        if (not isinstance(rel, str) or not rel.strip()
                or not isinstance(public, bool)):
            return self._send_error(bad_request(
                "需要 path（字符串）和 public（布尔值）"))
        try:
            result = set_file_public(tenant, rel.strip(), public)
        except FileNotFoundError:
            return self._send_error(not_found("文件不存在"))
        except ValueError:
            return self._send_error(
                forbidden("只能设置本租户工作区内可访问文件的权限"))
        self._send(200, json.dumps(result, ensure_ascii=False),
                   "application/json")

    def _handle_network_approval(self, tenant: str, approval_id: str,
                                 payload: dict):
        """POST /api/network/approvals/<id>：用户选 once/permanent/deny。"""
        decision = payload.get("decision")
        if decision not in ("once", "permanent", "deny"):
            return self._send_error(bad_request(
                "decision 只能是 once / permanent / deny"))
        try:
            snap = NetworkService().resolve_approval(
                approval_id, decision, tenant)
        except ValueError as e:
            return self._send_error(bad_request(str(e)))
        if snap is None:
            return self._send_error(
                not_found("授权请求不存在、已处理或不属于本租户"))
        self._send(200, json.dumps({
            "ok": True, "request_id": approval_id,
            "domains": snap["domains"], "decision": decision,
            "permanent": decision == "permanent",
        }, ensure_ascii=False), "application/json")

    def do_POST(self):
        self._begin_request()
        path = urlparse(self.path).path
        approval_id = ""
        if path.startswith("/api/network/approvals/"):
            approval_id = path[len("/api/network/approvals/"):].strip("/")
        if (path not in ("/api/chat", "/api/chat/stream",
                         "/api/files/permission")
                and not approval_id):
            return self._send_error(not_found())
        tenant = self._need_tenant()
        if not tenant:
            return
        try:
            payload = json.loads(self.rfile.read(
                int(self.headers.get("Content-Length", 0)) or 0))
        except ValueError:
            return self._send_error(bad_request("消息不是合法的 JSON"))
        if not isinstance(payload, dict):
            return self._send_error(bad_request("消息不是合法的 JSON"))
        if path == "/api/files/permission":
            return self._handle_file_permission(tenant, payload)
        if approval_id:
            return self._handle_network_approval(tenant, approval_id,
                                                 payload)
        text = (payload.get("message") or "").strip()
        if not text:
            return self._send_error(bad_request("消息是空的"))
        session_id = payload.get("session_id") or None
        if path == "/api/chat/stream":
            return self._handle_chat_stream(tenant, text, session_id)
        try:
            result = chat_with_events(tenant, text, session_id)
            payload = {"reply": result["reply"], "tenant": tenant,
                       "events": result.get("events", []),
                       "session_id": result.get("session_id", "default")}
            if result.get("usage") is not None:
                payload["usage"] = result["usage"]
                payload["tenant_usage"] = result.get("tenant_usage")
            self._send(200, json.dumps(payload, ensure_ascii=False),
                       "application/json")
        except Exception as e:  # noqa: BLE001 - 模型失败按 500 统一错误结构返回
            if "只服务租户" in str(e):
                return self._send_error(
                    tenant_isolation_violation(str(e)))
            return self._send_error(model_failure(f"模型调用失败：{e}"))

    def _handle_chat_stream(self, tenant, text, session_id):
        """POST /api/chat/stream：SSE 流式聊天（协议 v1.1）。

        鉴权和入参校验和 /api/chat 一模一样（失败时先按普通 JSON
        错误返回，不开流）；校验通过后立刻发 SSE 头，之后每个事件
        现产现发。生成器本身不抛异常，但迭代时万一冒出异常也补一个
        error 事件再收尾，不让连接半路断在没交代的状态。
        """
        self._send_sse_start()
        try:
            for event in chat_stream_with_events(tenant, text, session_id):
                self._send_sse_event(event)
        except Exception as e:  # noqa: BLE001 - 流中断也要给前端一个交代
            self._send_sse_event({
                "type": "error", "code": "model_error",
                "message": f"模型调用失败：{e}"})
        # 请求计数在 _begin_request 里已经记过一次，这里只补一条
        # 完成日志（_send() 的日志在流式路径里不会走）。
        obs_logging.emit(
            "http_response", level="info",
            request_id=getattr(self, "_request_id", ""),
            tenant=getattr(self, "_tenant", ""),
            method=self.command, path="/api/chat/stream",
            status=200,
            duration_ms=round(
                (time.monotonic() - getattr(
                    self, "_request_started", time.monotonic())) * 1000, 1))


def main():
    obs_logging.setup_logging()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    start_reminder_scheduler()
    print(f"多租户 Agent API 跑起来了：http://localhost:{PORT}  模型={MODEL} 引擎=langgraph")
    print("提醒调度器已启动（每 30 秒扫一次，到点提醒下次聊天时当面送达）")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
