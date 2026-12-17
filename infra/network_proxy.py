"""沙箱联网的域名白名单 HTTP(S) 代理（基础设施层）。

背景：沙箱容器默认 --network none。用户授权若干域名后，沙箱容器接入
可控 Docker 网络，并把 HTTP_PROXY/HTTPS_PROXY 指向本模块在租户 agent
容器里起的代理；代理按 URL 里的临时 token 找到这次执行被授权的域名
集合，只放行这些域名（HTTPS 走 CONNECT，按 CONNECT 的主机名判断；
明文 HTTP 按绝对 URI 的 host 判断），其它一律 403。

每次 exec 生成一个一次性 token（register_domains），执行结束
unregister；token 不在注册表/不在允许域名里都拒绝。代理只监听容器内网
网卡（0.0.0.0 的 NETWORK_PROXY_PORT，默认 18080，不对外发布）。

已知边界（原型）：代理靠 HTTP_PROXY/HTTPS_PROXY 生效，能约束尊重代理
环境的常规工具（curl/pip/git/npm 等）；若命令自己绕过代理直连，仍需
更底层的 Docker 网络策略才能完全阻断。sandbox 只读根文件系统、cap
全 drop、只挂租户工作区这些隔离不变。
"""
import base64
import http.client
import json
import os
import secrets
import select
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

try:
    from domain.network import normalize_domain
except ImportError:  # 以脚本方式跑时项目根目录在 path 上
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from domain.network import normalize_domain

DEFAULT_PORT = 18080
_HOP_HEADERS = frozenset({
    "proxy-authorization", "proxy-connection", "proxy-authenticate",
    "connection", "keep-alive", "te", "trailers",
    "transfer-encoding", "upgrade",
})

_TOKENS: dict = {}
_LOCK = threading.RLock()
_SERVER = None
_SERVER_PORT = None


def register_domains(domains) -> str:
    """登记一次执行的允许域名，返回一次性 token。"""
    normalized = set()
    for d in domains or []:
        nd = normalize_domain(d) if isinstance(d, str) else None
        if nd:
            normalized.add(nd)
    if not normalized:
        raise ValueError("允许域名清单为空")
    token = secrets.token_urlsafe(18)
    with _LOCK:
        _TOKENS[token] = normalized
    return token


def unregister_token(token) -> None:
    with _LOCK:
        _TOKENS.pop(token, None)


def token_domains(token):
    """token 对应的允许域名集合；token 不存在/已失效返回 None。"""
    if not token:
        return None
    with _LOCK:
        domains = _TOKENS.get(token)
        return set(domains) if domains is not None else None


def host_allowed(host, domains) -> bool:
    """主机名是否在允许域名集合里（规范化后精确匹配）。"""
    nh = normalize_domain(host) if isinstance(host, str) else None
    if not nh:
        return False
    normalized = set()
    for d in domains or []:
        nd = normalize_domain(d) if isinstance(d, str) else None
        if nd:
            normalized.add(nd)
    return nh in normalized


def _parse_host_port(authority: str, default_port: int):
    """解析 'host:port' / '[v6]:port'（v6 不支持，返回 None）。"""
    authority = (authority or "").strip()
    if not authority:
        return None, None
    if authority.startswith("["):
        return None, None
    host, sep, port_s = authority.partition(":")
    if sep:
        if not port_s.isdigit():
            return None, None
        port = int(port_s)
    else:
        port = default_port
    if not (1 <= port <= 65535):
        return None, None
    return host, port


def _proxy_token(headers) -> str | None:
    """从 Proxy-Authorization: Basic base64(kapi:<token>) 取 token。"""
    raw = headers.get("Proxy-Authorization", "") or ""
    if not raw.lower().startswith("basic "):
        return None
    try:
        decoded = base64.b64decode(raw.split(None, 1)[1].strip()).decode(
            "utf-8")
    except Exception:  # noqa: BLE001 - 解析失败按未认证处理
        return None
    user, sep, password = decoded.partition(":")
    if not sep or user != "kapi":
        return None
    return password


class _ProxyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # 安静，不写访问日志
        pass

    def _send_json(self, code: int, payload: dict, extra=None):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)
        self.close_connection = True

    def _deny(self, code: int, reason: str, extra=None):
        self._send_json(code, {"error": reason}, extra=extra)

    def _auth_token(self):
        token = _proxy_token(self.headers)
        domains = token_domains(token)
        if domains is None:
            self._deny(407, "proxy authentication required",
                       {"Proxy-Authenticate": 'Basic realm="kapi"'})
            return None, None
        return token, domains

    # HTTPS（以及任何经 CONNECT 的 TLS 流量）：按 CONNECT 的主机名判断。
    def do_CONNECT(self):
        _token, domains = self._auth_token()
        if domains is None:
            return
        host, port = _parse_host_port(self.path, 443)
        if host is None:
            return self._deny(400, "bad CONNECT target")
        if not host_allowed(host, domains):
            return self._deny(403, f"domain not allowed: {host}")
        try:
            upstream = socket.create_connection((host, port), timeout=15)
        except OSError as e:
            return self._deny(502, f"connect failed: {e}")
        try:
            self.wfile.write(
                b"HTTP/1.1 200 Connection Established\r\n\r\n")
            self.wfile.flush()
            self.connection.settimeout(30)
            upstream.settimeout(30)
            while True:
                readable, _, _ = select.select(
                    [self.connection, upstream], [], [], 30)
                if not readable:
                    break
                for sock in readable:
                    try:
                        data = sock.recv(65536)
                    except OSError:
                        data = b""
                    if not data:
                        return
                    target = upstream if sock is self.connection \
                        else self.connection
                    try:
                        target.sendall(data)
                    except OSError:
                        return
        except OSError:
            return
        finally:
            try:
                upstream.close()
            except OSError:
                pass
            self.close_connection = True

    # 明文 HTTP 代理请求：请求行是绝对 URI，按其中主机名判断。
    def _forward_http(self):
        _token, domains = self._auth_token()
        if domains is None:
            return
        parsed = urlsplit(self.path)
        if parsed.scheme.lower() != "http" or not parsed.hostname:
            return self._deny(400, "proxy 只支持明文 http:// 或 CONNECT")
        host = parsed.hostname
        port = parsed.port or 80
        if not host_allowed(host, domains):
            return self._deny(403, f"domain not allowed: {host}")
        length = int(self.headers.get("Content-Length", 0) or 0)
        body = self.rfile.read(length) if length > 0 else None
        headers = {
            k: v for k, v in self.headers.items()
            if k.lower() not in _HOP_HEADERS and k.lower() != "host"
        }
        headers["Host"] = parsed.netloc
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        conn = None
        try:
            conn = http.client.HTTPConnection(host, port, timeout=30)
            conn.request(self.command, path, body=body, headers=headers)
            resp = conn.getresponse()
            data = resp.read()
        except Exception as e:  # noqa: BLE001 - 上游失败按 502 返回
            return self._deny(502, f"upstream error: {e}")
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass
        self.send_response(resp.status, resp.reason)
        for k, v in resp.getheaders():
            if k.lower() in _HOP_HEADERS or k.lower() == "content-length":
                continue
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)
        self.close_connection = True

    do_GET = _forward_http
    do_POST = _forward_http
    do_PUT = _forward_http
    do_DELETE = _forward_http
    do_PATCH = _forward_http
    do_HEAD = _forward_http
    do_OPTIONS = _forward_http


def ensure_proxy_server(port: int | None = None) -> int:
    """懒启动代理服务（进程内单例），返回实际监听端口。"""
    global _SERVER, _SERVER_PORT
    with _LOCK:
        if _SERVER is not None:
            return _SERVER_PORT
        if port is None:
            try:
                port = int(os.environ.get("NETWORK_PROXY_PORT",
                                          str(DEFAULT_PORT)) or DEFAULT_PORT)
            except (TypeError, ValueError):
                port = DEFAULT_PORT
        server = ThreadingHTTPServer(("0.0.0.0", int(port)), _ProxyHandler)
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, daemon=True,
                                  name="network-allowlist-proxy")
        thread.start()
        _SERVER = server
        _SERVER_PORT = server.server_address[1]
        return _SERVER_PORT


def stop_proxy_server() -> None:
    """停掉单例代理（测试/关停用）。"""
    global _SERVER, _SERVER_PORT
    with _LOCK:
        server = _SERVER
        _SERVER = None
        _SERVER_PORT = None
    if server is not None:
        try:
            server.shutdown()
            server.server_close()
        except Exception:  # noqa: BLE001
            pass
