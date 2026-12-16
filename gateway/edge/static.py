"""Edge 层：前端静态资源（无需登录）。

GET /static/* → 仓库根 web/ 下的文件（Vue/marked/DOMPurify vendored
库、app.js/app.css、头像）。登录页本身在未登录时就要加载这些资源，
所以不设登录门；里面没有敏感内容。安全边界与 edge/public.py 同款：
解析后路径必须仍在 web/ 内，只放行安全后缀，不列目录。
agent 容器里有一份同逻辑的实现（agent/server.py 的 serve_static）——
两边镜像拷的东西不同，没法共用一个模块，改这里记得同步那边。
"""
from pathlib import Path
from urllib.parse import unquote, urlparse

try:
    from errors.codes import not_found
except ImportError:  # 以脚本方式直接跑某个网关模块时，包相对导入不可用
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from errors.codes import not_found

STATIC_DIR = Path(__file__).resolve().parents[2] / "web"

_CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".json": "application/json",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
}


def resolve_static_file(rel: str, base: Path = STATIC_DIR) -> Path | None:
    """把 /static/ 后的相对路径解析为 web/ 内的文件；不合法返回 None。"""
    rel = unquote(rel).lstrip("/")
    if not rel or rel.endswith("/"):
        return None
    candidate = (base / rel).resolve()
    try:
        candidate.relative_to(base.resolve())
    except ValueError:
        return None
    if candidate.suffix.lower() not in _CONTENT_TYPES:
        return None
    if not candidate.is_file():
        return None
    return candidate


def serve_static(handler, path: str) -> bool:
    """处理 GET /static/*。handler 需提供 _send/_send_error。"""
    rel = urlparse(path).path[len("/static/"):]
    target = resolve_static_file(rel)
    if target is None:
        handler._send_error(not_found())
        return True
    handler._send(200, target.read_bytes(),
                  _CONTENT_TYPES[target.suffix.lower()],
                  {"Cache-Control": "public, max-age=3600"})
    return True


__all__ = ["STATIC_DIR", "resolve_static_file", "serve_static"]
