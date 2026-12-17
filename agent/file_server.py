"""文件服务（传输层：/files/<路径>，只发本租户 workspace 里的静态文件）。

P1 从 agent/server.py 拆出来：server.py 只留路由分发，这里只管
“路径 + 后缀 + 读文件发出去”。鉴权在调用方（先过 _need_tenant 拿租户）；
错误响应走 errors/ 的统一结构（403 forbidden / 404 not_found，
JSON 体，不再是 plain text 的 "forbidden"/"not found"）。
"""
import json
from urllib.parse import quote, unquote

try:
    from .tenant import safe_path, tenant_dirs
    from errors.codes import forbidden, not_found
    from store import public_files
except ImportError:  # 以脚本方式运行 python3 agent/app.py 时，项目根目录不在 path 上
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from tenant import safe_path, tenant_dirs
    from errors.codes import forbidden, not_found
    from store import public_files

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
    public_set = public_files.list_public(tenant)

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
                node["public"] = node["path"] in public_set
                if node["public"]:
                    node["public_url"] = public_url_for(tenant,
                                                        node["path"])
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


def public_url_for(tenant: str, rel: str) -> str:
    """公开文件的免登录地址：/pub/<租户>/<逐段 URL 编码的相对路径>。

    和网关的 `/pub/<租户>/<路径>` 路由对应；路径里含中文/空格/井号等
    字符时逐段编码，保留路径分隔的 `/`。
    """
    encoded = "/".join(quote(part, safe="") for part in rel.split("/"))
    return f"/pub/{tenant}/{encoded}"


def _servable_file(tenant: str, rel: str):
    """把（已 URL 解码的）相对路径解析成 workspace 内可下发的文件。

    返回 (Path, 规范相对路径, "")；不合法返回 (None, "", "forbidden")，
    不存在/是目录返回 (None, "", "not_found")。规则和 /files/ 一致：
    不接受绝对路径、越界穿越、隐藏路径（任一段以 . 开头）和白名单外
    后缀；解析后必须真的在 workspace 内。
    """
    if rel.startswith("/"):
        return None, "", "forbidden"
    if not rel or rel.endswith("/"):
        return None, "", "not_found"
    try:
        p = safe_path(tenant, rel)
    except ValueError:
        return None, "", "forbidden"
    workspace = tenant_dirs(tenant)[0].resolve()
    try:
        norm = p.relative_to(workspace).as_posix()
    except ValueError:
        return None, "", "forbidden"
    if any(part.startswith(".") for part in norm.split("/")):
        return None, "", "forbidden"
    if p.suffix.lower() not in ALLOWED:
        return None, "", "forbidden"
    if not p.is_file():
        return None, "", "not_found"
    return p, norm, ""


def serve_file(handler, tenant: str, rel: str) -> None:
    """GET /files/<相对路径>：只发本租户 workspace 里的网页/静态文件。

    safe_path 会把 `..`、绝对路径、符号链接逃逸都挡在 workspace 内，
    逃不出去的返回 403；点开头文件、.db/.sqlite/.env 和不在白名单的
    后缀一律 403；不存在或是个目录就 404（目录不列表）。
    二进制按字节读，Content-Type 按后缀显式映射，不猜错图片。
    """
    rel = unquote(rel)
    p, _norm, err = _servable_file(tenant, rel)
    if p is None:
        return _send_error(
            handler, forbidden() if err == "forbidden" else not_found())
    try:
        data = p.read_bytes()
    except OSError:
        return _send_error(handler, not_found())
    handler._send(200, data, ALLOWED[p.suffix.lower()])


def serve_public_file(handler, tenant: str, rel: str) -> None:
    """GET /public-files/<相对路径>（免登录）：只发已设为公开的文件。

    鉴权由“文件必须在公开清单里”代替登录：私有/不存在一律 404（不
    泄露私有文件是否存在）；路径越界/白名单外后缀 403；公开后改成
    私有，下一请求立即 404。响应带 Cache-Control: no-store，避免
    浏览器缓存公开内容在撤销后还能看到。
    """
    rel = unquote(rel)
    p, norm, err = _servable_file(tenant, rel)
    if p is None:
        return _send_error(
            handler, forbidden() if err == "forbidden" else not_found())
    if not public_files.is_public(tenant, norm):
        return _send_error(handler, not_found())
    try:
        data = p.read_bytes()
    except OSError:
        return _send_error(handler, not_found())
    handler._send(200, data, ALLOWED[p.suffix.lower()],
                  {"Cache-Control": "no-store"})


def set_file_public(tenant: str, rel: str, public: bool) -> dict:
    """设置一个文件的公开权限，返回 {"path","public","public_url"}。

    只允许工作区里 /files/ 本来就能下发的普通文件（白名单后缀、非
    隐藏、不越界）；非法路径/后缀抛 ValueError（403），文件不存在/
    是目录抛 FileNotFoundError（404）。私有状态 public_url 为空串。
    """
    rel = (rel or "").strip()
    p, norm, err = _servable_file(tenant, rel)
    if p is None:
        if err == "forbidden":
            raise ValueError("只能设置本租户工作区内可访问文件的权限")
        raise FileNotFoundError(rel)
    make_public = bool(public)
    public_files.set_public(tenant, norm, make_public)
    return {"path": norm, "public": make_public,
            "public_url": (public_url_for(tenant, norm)
                           if make_public else "")}
