"""文件服务（传输层：/files/<路径>，只发本租户 workspace 里的静态文件）。

P1 从 agent/server.py 拆出来：server.py 只留路由分发，这里只管
“路径 + 后缀 + 读文件发出去”。鉴权在调用方（先过 _need_tenant 拿租户）；
错误响应走 errors/ 的统一结构（403 forbidden / 404 not_found，
JSON 体，不再是 plain text 的 "forbidden"/"not found"）。
"""
import json
from urllib.parse import unquote

try:
    from .tenant import safe_path, tenant_dirs
    from errors.codes import forbidden, not_found
except ImportError:  # 以脚本方式运行 python3 agent/app.py 时，项目根目录不在 path 上
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from tenant import safe_path, tenant_dirs
    from errors.codes import forbidden, not_found

ALLOWED = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
    ".webp": "image/webp",
    # 2026-11-30 文件浏览器：工作区里的办公文档和脚本也要能打开/下载，
    # 否则列表里出现的文件点开会 403——郴州 PPT 就是这么被挡住的。
    # .db/.sqlite/.env 仍不放行（serve_file 的检查里挡）。
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".py": "text/plain; charset=utf-8",
    ".csv": "text/csv; charset=utf-8",
}

# 列表的预算：深度最多 3 层、最多 500 条，防病态目录拖垮接口。
MAX_LIST_DEPTH = 3
MAX_LIST_ENTRIES = 500


def _listable(p) -> bool:
    """这个节点能不能出现在列表里（和 serve_file 的放行规则同口径）。

    点开头文件、符号链接（可能指到 workspace 外面）、__pycache__ 不列；
    目录都列，文件只列 ALLOWED 里的后缀——列表里出现的文件点开
    一定不会 403。
    """
    if p.is_symlink() or p.name.startswith("."):
        return False
    if p.is_dir():
        return p.name != "__pycache__"
    return p.suffix.lower() in ALLOWED


def list_workspace(tenant: str) -> dict:
    """GET /api/files 的树：本租户 workspace 的目录结构。

    返回根节点 {"name": "", "path": "", "type": "dir", "children": [...]}；
    目录节点带 children（目录在前、文件在后，各按名字排），文件节点带
    size（字节）和 mtime（秒级时间戳）。读失败返回空树，不抛异常——
    列表接口绝不阻塞页面加载。
    """
    workspace, _, _ = tenant_dirs(tenant)
    budget = [MAX_LIST_ENTRIES]

    def walk(d, rel: str, depth: int) -> list:
        try:
            children = sorted(
                d.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        except OSError:
            return []
        out = []
        for p in children:
            if budget[0] <= 0:
                break
            if not _listable(p):
                continue
            budget[0] -= 1
            node = {"name": p.name, "path": f"{rel}{p.name}",
                    "type": "dir" if p.is_dir() else "file"}
            if p.is_dir():
                node["children"] = (
                    walk(p, f"{rel}{p.name}/", depth + 1)
                    if depth < MAX_LIST_DEPTH else [])
            else:
                try:
                    st = p.stat()
                except OSError:
                    continue
                node["size"] = st.st_size
                node["mtime"] = int(st.st_mtime)
            out.append(node)
        return out

    try:
        children = walk(workspace, "", 0)
    except OSError:
        children = []
    return {"name": "", "path": "", "type": "dir", "children": children}


def _send_error(handler, err) -> None:
    """按统一错误结构发一个 JSON 错误响应（code/message + 状态码）。"""
    handler._send(err.status, json.dumps(err.body(), ensure_ascii=False),
                  "application/json")


def serve_file(handler, tenant: str, rel: str) -> None:
    """GET /files/<相对路径>：只发本租户 workspace 里的网页/静态文件。

    safe_path 会把 `..`、绝对路径、符号链接逃逸都挡在 workspace 内，
    逃不出去的返回 403；点开头文件、.db/.sqlite/.env 和不在白名单的
    后缀一律 403；不存在或是个目录就 404（目录不列表）。
    二进制按字节读，Content-Type 按后缀显式映射，不猜错图片。
    """
    rel = unquote(rel)
    if rel.startswith("/"):
        # /files//etc/passwd、/files/%2Fetc%2Fpasswd 这种绝对路径一律挡掉
        return _send_error(handler, forbidden())
    if not rel or rel.endswith("/"):
        return _send_error(handler, not_found())
    try:
        p = safe_path(tenant, rel)
    except ValueError:
        return _send_error(handler, forbidden())
    # safe_path 之后再按解析后的真实路径检查：workspace 里的符号链接
    # 指到 memory.db 也会被后缀挡住；点开头文件（.env 等）一律不发。
    if p.name.startswith(".") or p.suffix.lower() not in ALLOWED:
        return _send_error(handler, forbidden())
    if not p.is_file():
        return _send_error(handler, not_found())
    try:
        data = p.read_bytes()
    except OSError:
        return _send_error(handler, not_found())
    handler._send(200, data, ALLOWED[p.suffix.lower()])
