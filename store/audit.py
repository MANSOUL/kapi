"""审计日志落盘（数据层）：audit_log 表只追加、不删不改。

- ensure_audit_table(conn)：建表（不存在时）。
- record_audit(conn, ...)：只 INSERT 一行。

方言自适应：sqlite3 连接用 ? 占位符，其它连接（Postgres）用 %s；
建表 SQL 也按方言分两份（SQLite 的 AUTOINCREMENT / Postgres 的
SERIAL 写法不同）。
"""
import json
import sqlite3
from datetime import datetime, timezone

# SQLite 版建表 SQL（id 自增、ts、tenant、tool、decision、reason、args_json）。
AUDIT_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    tenant TEXT NOT NULL,
    tool TEXT NOT NULL,
    decision TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    args_json TEXT NOT NULL DEFAULT '{}'
)
"""

# Postgres 版建表 SQL（和上面同结构，id 用 SERIAL 自增）。
_AUDIT_TABLE_SQL_PG = """
CREATE TABLE IF NOT EXISTS audit_log (
    id SERIAL PRIMARY KEY,
    ts TEXT NOT NULL,
    tenant TEXT NOT NULL,
    tool TEXT NOT NULL,
    decision TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    args_json TEXT NOT NULL DEFAULT '{}'
)
"""


def _is_sqlite(conn) -> bool:
    return isinstance(conn, sqlite3.Connection)


def ensure_audit_table(conn) -> None:
    """建 audit_log 表（不存在时）；已存在则什么都不做。"""
    sql = AUDIT_TABLE_SQL if _is_sqlite(conn) else _AUDIT_TABLE_SQL_PG
    conn.execute(sql)


def record_audit(conn, tenant: str, tool: str, decision: str,
                 reason: str = "", args: dict | None = None) -> None:
    """往 audit_log 只追加一行（INSERT，不 UPDATE、不 DELETE）。

    args 存成 JSON 字符串（非 JSON 类型用 str() 兜底）；提交由
    调用方负责（tenant_db 的 with 块退出时提交，或显式 conn.commit()）。
    """
    ph = "?" if _is_sqlite(conn) else "%s"
    conn.execute(
        f"INSERT INTO audit_log (ts, tenant, tool, decision, reason,"
        f" args_json) VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph})",
        (datetime.now(timezone.utc).isoformat(), tenant, tool, decision,
         reason or "",
         json.dumps(args or {}, ensure_ascii=False, default=str)))
