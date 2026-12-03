"""Edge 层：公开静态资源（无需登录）。

GET /public/* → gateway/web/public/ 下的文件。登录页之外的公开内容
都放这里（例如圣诞树页 christmas-tree.html）。安全边界：
- 只认 web/public/ 目录内的文件：解析后路径必须仍在该目录内，
  否则 404（目录穿越、URL 编码穿越都挡；符号链接指到目录外也挡）。
- 只放行安全后缀（.html/.css/.js/.png/.jpg/.jpeg/.gif/.svg/.ico/
  .json/.txt），其它后缀一律 404，不泄露文件存在与否。
- 不列目录：请求目录本身也 404。
- 每次请求现读文件，不缓存，改了文件下一请求即生效。
"""
from pathlib import Path
from urllib.parse import unquote, urlparse

try:
    from errors.codes import not_found
except ImportError:  # 以脚本方式直接跑某个网关模块时，包相对导入不可用
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from errors.codes import not_found

PUBLIC_DIR = Path(__file__).resolve().parent.parent / "web" / "public"

ALLOWED_SUFFIXES = frozenset({
    ".html", ".css", ".js", ".png", ".jpg", ".jpeg", ".gif", ".svg",
    ".ico", ".json", ".txt",
})

_CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".json": "application/json",
    ".txt": "text/plain; charset=utf-8",
}


def resolve_public_file(rel: str) -> Path | None:
    """把 /public/ 后的相对路径解析为 public 目录内的文件；不合法返回 None。

    相对路径先 URL 解码再拼目录，解析后（resolve，符号链接也展开）
    必须仍在 PUBLIC_DIR 内；后缀不在白名单、不是普通文件时同样拒绝。
    """
    rel = unquote(rel).lstrip("/")
    if not rel or rel.endswith("/"):
        return None
    candidate = (PUBLIC_DIR / rel).resolve()
    try:
        candidate.relative_to(PUBLIC_DIR.resolve())
    except ValueError:
        return None
    if candidate.suffix.lower() not in ALLOWED_SUFFIXES:
        return None
    if not candidate.is_file():
        return None
    return candidate


def serve_public(handler, path: str) -> bool:
    """处理 GET /public/*。返回 True 表示已处理（无论成功与否）。

    handler 是 gateway/main.py 的 Handler（_send/_send_error 由它提供）。
    """
    rel = urlparse(path).path[len("/public/"):]
    target = resolve_public_file(rel)
    if target is None:
        handler._send_error(not_found())
        return True
    handler._send(200, target.read_bytes(),
                  _CONTENT_TYPES[target.suffix.lower()])
    return True


__all__ = [
    "ALLOWED_SUFFIXES",
    "PUBLIC_DIR",
    "resolve_public_file",
    "serve_public",
]
