"""文件公开权限（数据层）：记录哪些工作区文件可以免登录访问。

每个租户一个 JSON 文件：DATA_DIR/<tenant>/public_files.json（和
memory.db 同级、不在 workspace 里，文件浏览器和 `/files/` 都看不到）。
格式：{"files": ["calculator.html", "sub/page.html"]}，值是相对
workspace 的规范路径（POSIX 斜杠）。

默认全部私有：只有显式调用 set_public(tenant, rel, True) 的文件才会
出现在这里；取消公开就从列表移除。写文件原子化（临时文件 +
os.replace），读写都用进程内锁串行化（ThreadingHTTPServer 多线程）。
任何读失败（文件不存在/损坏）都按“没有公开文件”处理（fail-closed）。
"""
import json
import os
import tempfile
import threading

try:
    from agent.tenant import tenant_dirs
except ImportError:  # 以脚本方式跑时项目根目录在 path 上
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from agent.tenant import tenant_dirs

_FILE_NAME = "public_files.json"
_LOCK = threading.RLock()


def _path(tenant: str):
    """租户的公开权限文件：DATA_DIR/<tenant>/public_files.json。"""
    _workspace, db_path, _profile = tenant_dirs(tenant)
    return db_path.parent / _FILE_NAME


def _read(tenant: str) -> set:
    """读公开文件集合；文件不存在或内容不合法时返回空集合。"""
    try:
        raw = _path(tenant).read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError):
        return set()
    files = data.get("files") if isinstance(data, dict) else None
    if not isinstance(files, list):
        return set()
    return {p for p in files if isinstance(p, str) and p}


def _write(tenant: str, files) -> None:
    """原子写回公开文件集合（临时文件 + os.replace）。"""
    path = _path(tenant)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"files": sorted(files)}, ensure_ascii=False,
                         indent=1)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def list_public(tenant: str) -> set:
    """该租户全部公开文件的规范相对路径集合（副本）。"""
    with _LOCK:
        return _read(tenant)


def is_public(tenant: str, rel: str) -> bool:
    """这个规范相对路径的文件当前是否公开。"""
    return rel in list_public(tenant)


def set_public(tenant: str, rel: str, public: bool) -> bool:
    """设置一个文件的公开状态，返回设置后的状态（True=公开）。"""
    with _LOCK:
        files = _read(tenant)
        if public:
            files.add(rel)
        else:
            files.discard(rel)
        _write(tenant, files)
        return bool(public)
