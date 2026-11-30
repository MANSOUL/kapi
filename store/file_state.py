"""租户工作区文件状态：facts / todos / reminders 的人类可读文件。

P7：把原来 SQLite 表里的三类状态搬到租户工作区下的 memory/ 目录，
模型和人都能直接读改同一份文件：

- memory/facts.md：首行注释，之后每行 ``- key: value``
- memory/todos.md：首行注释，之后每行 ``- [ ] #<id> <text>``（待办）
  或 ``- [x] #<id> <text>``（已完成）
- memory/reminders.md：首行注释，之后每行
  ``- [ ] #<id> [pending] <YYYY-MM-DD HH:MM> <once|daily> <text>``；
  到点后 [pending]→[due]；已当面提醒后整行变
  ``- [x] #<id> [notified] <YYYY-MM-DD HH:MM> <once|daily> <text>``。
  时间是提醒时区（domain.reminder.reminder_tz()，默认 Asia/Shanghai）
  的本地时间；读回时再转成带时区的 datetime.isoformat()，
  和原来 SQLite 里存的 due_at_iso 格式一致。

写文件一律原子化：写同目录临时文件再 os.replace。id 取现有最大 id+1。

迁移：第一次访问时（以 memory/.migrated 标记文件为准）把 SQLite 里
的 facts / todos / reminders 读出来，只写那些尚不存在的文件（已存
在的文件跳过、不覆盖、不合并），写完再写标记文件；SQLite 里的旧行
绝不删除，留作备份。pending_notifications 表不迁移——due 状态现在
直接长在提醒行上。

chat_log、summaries、sessions、metering、turns 仍留在 SQLite，不动。
"""
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path

try:
    from agent.tenant import tenant_db, tenant_dirs
    from domain.reminder import reminder_tz
    from store import create_store
except ImportError:  # 以脚本方式跑时项目根目录在 path 上
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from agent.tenant import tenant_db, tenant_dirs
    from domain.reminder import reminder_tz
    from store import create_store

FACTS_HEADER = "# Kapi 记忆（每行一条：- key: value）"
TODOS_HEADER = "# Kapi 待办（每行一条：- [ ] #id 文本）"
REMINDERS_HEADER = ("# Kapi 提醒（每行一条：- [ ] #id [pending] "
                    "YYYY-MM-DD HH:MM once|daily 文本）")
MIGRATED_MARKER = ".migrated"

_REMINDER_LINE_RE = re.compile(
    r"^-\s+\[( |x)\]\s+#(\d+)\s+"
    r"(?:\[(pending|due|notified)\]\s+)?"
    r"(?:(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})\s+)?"
    r"(once|daily)\s+(.*)$")
_TODO_LINE_RE = re.compile(r"^-\s+\[( |x)\]\s+#(\d+)\s+(.*)$")


# -- 路径 ----------------------------------------------------------------

def _state_dir(tenant: str) -> Path:
    """状态目录：租户工作区下的 memory/（不存在就建出来）。"""
    workspace = tenant_dirs(tenant)[0]
    return workspace / "memory"


def _facts_path(tenant: str) -> Path:
    return _state_dir(tenant) / "facts.md"


def _todos_path(tenant: str) -> Path:
    return _state_dir(tenant) / "todos.md"


def _reminders_path(tenant: str) -> Path:
    return _state_dir(tenant) / "reminders.md"


def _migrated_marker(tenant: str) -> Path:
    return _state_dir(tenant) / MIGRATED_MARKER


# -- 原子写 / 时间换算 ----------------------------------------------------

def _atomic_write(path: Path, text: str) -> None:
    """写同目录临时文件再 os.replace，写一半崩了也不留半截文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _iso_to_local_str(due_at_iso) -> str:
    """带时区的 ISO 串 → 提醒时区本地时间 "YYYY-MM-DD HH:MM"；空返回 ""。"""
    if not due_at_iso:
        return ""
    try:
        due = datetime.fromisoformat(due_at_iso)
    except (TypeError, ValueError):
        return ""
    tz = reminder_tz()
    if due.tzinfo is None:
        due = due.replace(tzinfo=tz)
    return due.astimezone(tz).strftime("%Y-%m-%d %H:%M")


def _local_str_to_iso(local_str) -> str | None:
    """提醒时区本地时间 "YYYY-MM-DD HH:MM" → 带时区的 isoformat()；空返回 None。"""
    if not (local_str or "").strip():
        return None
    try:
        dt = datetime.strptime(local_str.strip(), "%Y-%m-%d %H:%M")
    except ValueError:
        return None
    return dt.replace(tzinfo=reminder_tz()).isoformat()


def _parse_iso(value):
    """ISO 串 → datetime，解析失败返回 None（去重比较时跳过坏行）。"""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _next_id(rows) -> int:
    """现有最大 id+1；没有行时从 1 开始。"""
    return max((r["id"] for r in rows), default=0) + 1


# -- facts ---------------------------------------------------------------

def _read_facts(tenant: str) -> list:
    """读 facts.md：返回 [{"key": .., "value": ..}]（文件顺序）。"""
    path = _facts_path(tenant)
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or not line.startswith("- "):
            continue
        body = line[2:]
        if ": " not in body:
            continue
        key, value = body.split(": ", 1)
        rows.append({"key": key.strip(), "value": value.strip()})
    return rows


def _write_facts(tenant: str, rows) -> None:
    text = FACTS_HEADER + "\n"
    for r in rows:
        text += f"- {r['key']}: {r['value']}\n"
    _atomic_write(_facts_path(tenant), text)


def get_facts(tenant: str) -> list:
    """全部事实 [(key, value)]（文件顺序）。"""
    _ensure_migrated(tenant)
    return [(r["key"], r["value"]) for r in _read_facts(tenant)]


def remember_fact_once(tenant: str, key: str, value: str) -> bool:
    """去重写：同一 value 已存在就不重复写。返回是否真的写了。"""
    _ensure_migrated(tenant)
    value = (value or "").strip()
    if not value:
        return False
    rows = _read_facts(tenant)
    if any(r["value"] == value for r in rows):
        return False
    rows = [r for r in rows if r["key"] != key]
    rows.append({"key": key, "value": value})
    _write_facts(tenant, rows)
    return True


def remember_fact(tenant: str, key: str, value: str) -> None:
    """直写（按 key 覆盖）：给 remember_fact 工具用。"""
    _ensure_migrated(tenant)
    rows = _read_facts(tenant)
    rows = [r for r in rows if r["key"] != key]
    rows.append({"key": key, "value": value})
    _write_facts(tenant, rows)


def search_facts(tenant: str, keyword: str) -> list:
    """key/value 子串匹配，最多 20 条。"""
    _ensure_migrated(tenant)
    keyword = keyword or ""
    return [(r["key"], r["value"]) for r in _read_facts(tenant)
            if keyword in r["key"] or keyword in r["value"]][:20]


# -- todos ----------------------------------------------------------------

def _read_todos(tenant: str) -> list:
    """读 todos.md：返回 [{"id": int, "text": str, "done": bool}]（文件顺序）。"""
    path = _todos_path(tenant)
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = _TODO_LINE_RE.match(line)
        if not m:
            continue
        text = m.group(3).strip()
        if not text:
            continue
        rows.append({"id": int(m.group(2)), "text": text,
                     "done": m.group(1) == "x"})
    return rows


def _write_todos(tenant: str, rows) -> None:
    text = TODOS_HEADER + "\n"
    for r in rows:
        box = "x" if r["done"] else " "
        text += f"- [{box}] #{r['id']} {r['text']}\n"
    _atomic_write(_todos_path(tenant), text)


def list_pending_todos(tenant: str) -> list:
    """未完成待办 [(id, text)]。"""
    _ensure_migrated(tenant)
    return [(r["id"], r["text"]) for r in _read_todos(tenant)
            if not r["done"]]


def list_all_todos(tenant: str) -> list:
    """全部待办 [(id, text, status)]，未完成在前。"""
    _ensure_migrated(tenant)
    rows = _read_todos(tenant)
    ordered = [r for r in rows if not r["done"]] + \
        [r for r in rows if r["done"]]
    return [(r["id"], r["text"], "done" if r["done"] else "pending")
            for r in ordered]


def add_todo(tenant: str, text: str) -> bool:
    """加一条待办（去重：同一内容的 pending 待办不重复写）。空文本返回 False。"""
    _ensure_migrated(tenant)
    text = (text or "").strip(" ，,。；;、")
    if not text:
        return False
    rows = _read_todos(tenant)
    if any((not r["done"]) and r["text"] == text for r in rows):
        return False
    rows.append({"id": _next_id(rows), "text": text, "done": False})
    _write_todos(tenant, rows)
    return True


def complete_todo(tenant: str, todo_id: int):
    """把一条待办标为已完成；找不到返回 None，否则返回文本。"""
    _ensure_migrated(tenant)
    rows = _read_todos(tenant)
    for r in rows:
        if r["id"] == todo_id and not r["done"]:
            r["done"] = True
            _write_todos(tenant, rows)
            return r["text"]
    return None


# -- reminders ------------------------------------------------------------

def _read_reminders(tenant: str) -> list:
    """读 reminders.md：返回 [{"id", "text", "due_at", "repeat", "status"}]
    （文件顺序；due_at 是带时区的 isoformat()，没时间时为 None）。

    去重兜底：同内容、同时间 ±5 分钟内有两条以上 pending 行时，只保留
    id 最小的一条并把文件重写一遍（模型手写文件时可能写重，代码层纠正）。
    """
    path = _reminders_path(tenant)
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = _REMINDER_LINE_RE.match(line)
        if not m:
            continue
        text = m.group(6).strip()
        if not text:
            continue
        box, status = m.group(1), m.group(3)
        if status is None:
            status = "notified" if box == "x" else "pending"
        rows.append({"id": int(m.group(2)), "text": text,
                     "due_at": _local_str_to_iso(m.group(4)),
                     "repeat": m.group(5) or "once",
                     "status": status})
    kept = []
    dropped = False
    for r in rows:
        if r["status"] != "pending":
            kept.append(r)
            continue
        due = _parse_iso(r["due_at"])
        dup = False
        for k in kept:
            if k["status"] != "pending" or k["text"] != r["text"]:
                continue
            kd = _parse_iso(k["due_at"])
            if due is not None and kd is not None and \
                    abs((due - kd).total_seconds()) <= 5 * 60:
                dup = True
                break
        if dup:
            dropped = True
        else:
            kept.append(r)
    if dropped:
        _write_reminders(tenant, kept)
        return kept
    return rows


def _write_reminders(tenant: str, rows) -> None:
    text = REMINDERS_HEADER + "\n"
    for r in rows:
        box = "x" if r["status"] == "notified" else " "
        local = _iso_to_local_str(r["due_at"])
        text += (f"- [{box}] #{r['id']} [{r['status']}] {local} "
                 f"{r['repeat']} {r['text']}\n")
    _atomic_write(_reminders_path(tenant), text)


def list_pending_reminders(tenant: str) -> list:
    """pending 提醒 [(id, text, due_at_iso, repeat, status)]。"""
    _ensure_migrated(tenant)
    return [(r["id"], r["text"], r["due_at"], r["repeat"], r["status"])
            for r in _read_reminders(tenant) if r["status"] == "pending"]


def list_all_reminders(tenant: str) -> list:
    """全部提醒 [(id, text, due_at_iso, repeat, status)]。"""
    _ensure_migrated(tenant)
    return [(r["id"], r["text"], r["due_at"], r["repeat"], r["status"])
            for r in _read_reminders(tenant)]


def find_pending_reminder_near(tenant: str, text: str, due_at,
                               window_minutes: int = 5):
    """找同内容、同时间的 pending 提醒：due_at 在 ±window 分钟内的
    算同一条。返回 (id, text, due_at, repeat, status)，没有返回 None。
    due_at 为空时不匹配。"""
    _ensure_migrated(tenant)
    text = (text or "").strip(" ，,。；;、")
    if not text or not due_at:
        return None
    target = _parse_iso(due_at)
    if target is None:
        return None
    for r in _read_reminders(tenant):
        if r["status"] != "pending" or r["text"] != text:
            continue
        due = _parse_iso(r["due_at"])
        if due is None:
            continue
        if abs((due - target).total_seconds()) <= window_minutes * 60:
            return (r["id"], r["text"], r["due_at"], r["repeat"],
                    r["status"])
    return None


def add_reminder(tenant: str, text: str, parsed: dict) -> bool:
    """写一条提醒（去重：先调 find_pending_reminder_near，命中返回 False）。"""
    _ensure_migrated(tenant)
    text = (text or "").strip(" ，,。；;、")
    if not text:
        return False
    if find_pending_reminder_near(tenant, text, parsed.get("due_at")):
        return False
    rows = _read_reminders(tenant)
    if parsed.get("due_at") is None:
        if any(r["status"] == "pending" and r["text"] == text
               and r["due_at"] is None for r in rows):
            return False
    rows.append({"id": _next_id(rows), "text": text,
                 "due_at": parsed.get("due_at"),
                 "repeat": parsed.get("repeat", "once"),
                 "status": "pending"})
    _write_reminders(tenant, rows)
    return True


def update_reminder(tenant: str, rid: int, due_at_iso: str,
                    repeat: str) -> None:
    """改提醒时间，并把状态翻回 pending（旧 due 行就不会再冒出来）。"""
    _ensure_migrated(tenant)
    rows = _read_reminders(tenant)
    for r in rows:
        if r["id"] == rid:
            r["due_at"] = due_at_iso
            r["repeat"] = repeat
            r["status"] = "pending"
            _write_reminders(tenant, rows)
            return


def find_reminder_for_update(tenant: str, rid: int, text: str):
    """rid 优先按 id 找 pending/due 行，找不到再按 text 找最近一条
    pending/due 行。返回 (id, text)，都没有返回 None。"""
    _ensure_migrated(tenant)
    rows = _read_reminders(tenant)
    if rid:
        for r in rows:
            if r["id"] == rid and r["status"] in ("pending", "due"):
                return (r["id"], r["text"])
    text = (text or "").strip()
    if text:
        matches = [r for r in rows
                   if r["text"] == text and r["status"] in ("pending", "due")]
        if matches:
            r = matches[-1]  # 文件顺序即 id 升序，最后一条就是最近一条
            return (r["id"], r["text"])
    return None


def list_due_candidates(tenant: str) -> list:
    """pending 且有时间的行 [(id, text, due_at_iso, repeat)]，供调度器扫描。"""
    _ensure_migrated(tenant)
    return [(r["id"], r["text"], r["due_at"], r["repeat"])
            for r in _read_reminders(tenant)
            if r["status"] == "pending" and r["due_at"]]


def mark_reminder_due(tenant: str, rid: int) -> None:
    """把一行翻成 due（已到点，等送达）。"""
    _ensure_migrated(tenant)
    rows = _read_reminders(tenant)
    for r in rows:
        if r["id"] == rid:
            r["status"] = "due"
            _write_reminders(tenant, rows)
            return


def mark_reminder_notified(tenant: str, text: str, due_at_iso: str) -> None:
    """把 status='due' 且 text/due_at 匹配的行翻成 notified。"""
    _ensure_migrated(tenant)
    rows = _read_reminders(tenant)
    target = _parse_iso(due_at_iso)
    changed = False
    for r in rows:
        if r["status"] != "due" or r["text"] != text:
            continue
        due = _parse_iso(r["due_at"])
        match = (due is not None and target is not None and due == target) \
            or r["due_at"] == due_at_iso
        if match:
            r["status"] = "notified"
            changed = True
    if changed:
        _write_reminders(tenant, rows)


def list_due_reminders(tenant: str) -> list:
    """status='due' 的行 [(id, text, due_at_iso)]，即待当面提醒的。"""
    _ensure_migrated(tenant)
    return [(r["id"], r["text"], r["due_at"])
            for r in _read_reminders(tenant) if r["status"] == "due"]


# -- 迁移 -----------------------------------------------------------------

def migrate_from_sqlite(tenant: str) -> dict:
    """把 SQLite 里的 facts/todos/reminders 迁进工作区文件。

    幂等：memory/.migrated 标记文件存在时直接返回 {"migrated": False}。
    不存在时读库，只写那些尚不存在的文件（已存在的文件跳过、不覆盖、
    不合并），写完再写标记文件；SQLite 里的旧行绝不删除，留作备份。
    返回 {"migrated": True, "facts": n, "todos": n, "reminders": n}
    （n 是各文件本次迁入的行数；跳过的文件计 0）。
    """
    state_dir = _state_dir(tenant)
    marker = state_dir / MIGRATED_MARKER
    if marker.exists():
        return {"migrated": False}
    with tenant_db(tenant) as conn:
        store = create_store(conn)
        facts = store.get_facts()
        todos = store.list_all_todos()
        reminders = store.list_all_reminders()
    state_dir.mkdir(parents=True, exist_ok=True)
    counts = {"facts": 0, "todos": 0, "reminders": 0}
    if not _facts_path(tenant).exists():
        _write_facts(tenant, [{"key": k, "value": v} for k, v in facts])
        counts["facts"] = len(facts)
    if not _todos_path(tenant).exists():
        _write_todos(tenant, [
            {"id": tid, "text": t, "done": s != "pending"}
            for tid, t, s in todos])
        counts["todos"] = len(todos)
    if not _reminders_path(tenant).exists():
        _write_reminders(tenant, [
            {"id": rid, "text": t,
             "due_at": d, "repeat": r or "once",
             "status": s if s in ("pending", "due", "notified")
             else "pending"}
            for rid, t, d, r, s in reminders])
        counts["reminders"] = len(reminders)
    _atomic_write(marker, "migrated\n")
    return {"migrated": True, **counts}


def _ensure_migrated(tenant: str) -> None:
    """每个公开读写函数开头先调一次：标记文件不存在时跑一遍迁移。

    只查标记文件是否存在，开销忽略不计；迁移本身失败时静默跳过，
    不阻塞读写（文件不存在时读函数返回空，写函数会建文件）。
    """
    try:
        if not _migrated_marker(tenant).exists():
            migrate_from_sqlite(tenant)
    except Exception:
        pass
