"""网络永久允许清单（数据层）：记录租户永久授权的域名。

每租户一个 JSON 文件：DATA_DIR/<tenant>/network_permissions.json
（和 memory.db 同级、不在 workspace 里，模型用 write/edit 改不到）。
格式：{"domains": ["pypi.org", ...]}，值已规范化为小写主机名。

默认空清单（沙箱无网络）：只有用户在界面上选“永久允许”的域名才会
写进来；单次授权不落盘。写文件原子化，读写用进程内锁串行化；读失败
按空清单处理（fail-closed）。
"""
import json
import os
import tempfile
import threading

try:
    from agent.tenant import tenant_dirs
    from domain.network import normalize_domain
except ImportError:  # 以脚本方式跑时项目根目录在 path 上
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from agent.tenant import tenant_dirs
    from domain.network import normalize_domain

_FILE_NAME = "network_permissions.json"
_LOCK = threading.RLock()


def _path(tenant: str):
    _workspace, db_path, _profile = tenant_dirs(tenant)
    return db_path.parent / _FILE_NAME


def _read(tenant: str) -> set:
    try:
        raw = _path(tenant).read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError):
        return set()
    domains = data.get("domains") if isinstance(data, dict) else None
    if not isinstance(domains, list):
        return set()
    out = set()
    for d in domains:
        nd = normalize_domain(d) if isinstance(d, str) else None
        if nd:
            out.add(nd)
    return out


def _write(tenant: str, domains) -> None:
    path = _path(tenant)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"domains": sorted(domains)}, ensure_ascii=False,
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


def list_allowed(tenant: str) -> set:
    """该租户永久允许访问网络的域名集合（副本）。"""
    with _LOCK:
        return _read(tenant)


def is_allowed(tenant: str, domain: str) -> bool:
    nd = normalize_domain(domain)
    return bool(nd) and nd in list_allowed(tenant)


def add_allowed(tenant: str, domains) -> list:
    """永久加入若干域名，返回本次新加入的域名列表（已存在的跳过）。"""
    to_add = []
    for d in domains or []:
        nd = normalize_domain(d) if isinstance(d, str) else None
        if nd and nd not in to_add:
            to_add.append(nd)
    if not to_add:
        return []
    with _LOCK:
        current = _read(tenant)
        added = [d for d in to_add if d not in current]
        if added:
            current.update(added)
            _write(tenant, current)
        return added


def remove_allowed(tenant: str, domain: str) -> bool:
    """从永久清单移除一个域名，返回是否真的移除了。"""
    nd = normalize_domain(domain) if isinstance(domain, str) else None
    if not nd:
        return False
    with _LOCK:
        current = _read(tenant)
        if nd not in current:
            return False
        current.discard(nd)
        _write(tenant, current)
        return True
