"""Edge 层（网关数据面）：反向代理——把请求透传到租户容器，原样透传上游 Content-Type。

只做转发，不认识聊天、提醒、记忆、文件内容。调用方（gateway/main.py
的 Handler._proxy）先校验 token 再调这里；这里只负责 ensure 租户容器
在运行、把请求发过去、把响应（状态码 + body + Content-Type）原样带回来。
"""
import urllib.request
from pathlib import Path
from urllib.error import HTTPError

try:
    from .auth import token_from
    from ..infra.runtime import (
        agent_url,
        container_name,
        ensure_tenant_container,
        touch,
    )
    from errors.codes import upstream_unavailable
except ImportError:  # 以脚本方式直接跑某个网关模块时，包相对导入不可用
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from gateway.edge.auth import token_from
    from gateway.infra.runtime import (
        agent_url,
        container_name,
        ensure_tenant_container,
        touch,
    )
    from errors.codes import upstream_unavailable


def proxy_request(handler, tenant: str, ensure_fn=None) -> None:
    """校验通过后的代理：ensure 租户容器 → 透传到该租户的容器，带上租户身份。

    handler 是 BaseHTTPRequestHandler（或测试用的同形 fake），要提供
    .path / .command / .headers / .rfile / ._send() / ._send_error()。
    ensure_fn 可注入（默认 infra/runtime.ensure_tenant_container），
    方便测试时换成 fake，不用真起容器。
    上游的 Content-Type 原样透传：/files/ 的 html 按 text/html、图片按
    image/*，绝不能一律套上 json 头（以前是 get_content_type() +
    "; charset=utf-8"，图片也会被标成带 charset 的类型，浏览器可能不认）。
    """
    ensure = ensure_fn or ensure_tenant_container
    try:
        ensure(tenant)
    except RuntimeError as e:
        return handler._send_error(upstream_unavailable(
            f"租户容器不可用：{e}"))
    length = int(handler.headers.get("Content-Length", 0) or 0)
    body = handler.rfile.read(length) if length else None
    headers = {
        "Content-Type": handler.headers.get("Content-Type",
                                            "application/json"),
        "X-Tenant-Id": tenant,
        "X-Tenant-Token": token_from(handler),
    }
    req = urllib.request.Request(
        agent_url(tenant) + handler.path, data=body, headers=headers,
        method=handler.command)
    # 流式聊天（/api/chat/stream）的上游响应是 SSE：整轮模型调用
    # 可能要几十秒，读完再发等于没流式——必须逐块透传。其它响应
    # 还是老路子（一次读完再发）。流式超时放宽到 180 秒（模型整轮
    # 超时默认 120 秒，网关要比它宽，不然先断的是网关）。
    is_stream = handler.path == "/api/chat/stream"
    timeout = 180 if is_stream else 90
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            ctype = resp.headers.get("Content-Type") or \
                "application/octet-stream"
            if ctype.startswith("text/event-stream") and hasattr(
                    handler, "_send_stream_start"):
                handler._send_stream_start(resp.status, ctype)
                # 必须用 read1 读「当前已经到达的字节」：resp.read(n) 对
                # chunked 响应会一直等到攒够 n 字节或流结束才返回，把
                # approval_request / token 等 SSE 事件全憋到整轮结束，
                # 前端就会在超时后才看到授权弹窗（2026-12-17 实测）。
                # 没实现 read1 的假响应（测试）退回 read。
                reader = getattr(resp, "read1", None) or resp.read
                try:
                    while True:
                        chunk = reader(4096)
                        if not chunk:
                            break
                        handler._send_stream_chunk(chunk)
                finally:
                    handler._send_stream_end()
                touch(tenant)
                return None
            data = resp.read()
            touch(tenant)
            return handler._send(resp.status, data, ctype)
    except HTTPError as e:
        touch(tenant)
        ctype = e.headers.get("Content-Type") or \
            "application/octet-stream"
        return handler._send(e.code, e.read(), ctype)
    except Exception as e:  # noqa: BLE001 - 代理失败时把原因告诉前端
        return handler._send_error(upstream_unavailable(
            f"连不上租户容器 {container_name(tenant)}：{e}"))


def proxy_public_file(handler, tenant: str, rel: str, ensure_fn=None) -> None:
    """公开文件代理：/pub/<租户>/<路径> → 该租户容器的 /public-files/<路径>。

    免登录入口（调用方已确认 tenant 是已知租户；这里不校验 token），
    但只把请求转给租户容器的公开文件端点——容器里还会再校验该文件
    确实被设为公开（私有/不存在返 404），这里不自己判断权限。
    响应 Content-Type 原样透传，加 Cache-Control: no-store 防止撤销
    公开后浏览器还拿缓存显示旧内容。
    """
    ensure = ensure_fn or ensure_tenant_container
    try:
        ensure(tenant)
    except RuntimeError as e:
        return handler._send_error(upstream_unavailable(
            f"租户容器不可用：{e}"))
    req = urllib.request.Request(
        agent_url(tenant) + "/public-files/" + rel,
        headers={"X-Tenant-Id": tenant}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            ctype = resp.headers.get("Content-Type") or \
                "application/octet-stream"
            data = resp.read()
            touch(tenant)
            return handler._send(resp.status, data, ctype,
                                 {"Cache-Control": "no-store"})
    except HTTPError as e:
        touch(tenant)
        ctype = e.headers.get("Content-Type") or \
            "application/octet-stream"
        return handler._send(e.code, e.read(), ctype)
    except Exception as e:  # noqa: BLE001 - 代理失败时把原因告诉前端
        return handler._send_error(upstream_unavailable(
            f"连不上租户容器 {container_name(tenant)}：{e}"))


__all__ = ["proxy_public_file", "proxy_request"]
