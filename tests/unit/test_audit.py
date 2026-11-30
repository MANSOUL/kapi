"""审计日志落盘（unit，P7 新增）。

覆盖：调一次工具后 SQLite 的 audit_log 表里有一行（工具名、
决定、租户都对得上）；拒绝的调用也落盘；进程内 AUDIT_LOG
与落盘行一致。审计落盘在 tools/permissions.log_audit 里，
每次工具调用（放行/拒绝/失败）都记一笔，空租户除外。
"""
import unittest

from tests.helpers import fresh_tenant_data
from agent.tenant import tenant_db
from agent.tools import make_tools
from tools import executor as executor_mod
from tools import permissions as perm_mod


def _audit_rows(tenant="demo"):
    # 表还没建出来（一次落盘都没发生过）时返回空，不抛错。
    import sqlite3
    with tenant_db(tenant) as conn:
        try:
            return conn.execute(
                "SELECT tenant, tool, decision, reason FROM audit_log"
                " ORDER BY id").fetchall()
        except sqlite3.OperationalError:
            return []


class _AuditCase(unittest.TestCase):
    def setUp(self):
        self._ctx = fresh_tenant_data()
        self._ctx.__enter__()
        perm_mod.clear_audit_log()

    def tearDown(self):
        self._ctx.__exit__(None, None, None)


class TestAuditLogPersistence(_AuditCase):
    def test_tool_call_writes_audit_row(self):
        tools = {t.name: t for t in make_tools("demo")}
        out = tools["read"].invoke({"path": "missing.txt"})
        self.assertEqual(out, "文件不存在")
        rows = _audit_rows("demo")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][:3], ("demo", "read", "allow"))

    def test_denied_tool_call_also_writes_audit_row(self):
        out = executor_mod.execute_tool(
            "demo", "no_such_tool_xyz", {}, lambda args: "不该跑到这里")
        self.assertIn("权限拒绝", out)
        rows = _audit_rows("demo")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][:3], ("demo", "no_such_tool_xyz", "deny"))
        self.assertIn("未知工具", rows[0][3])

    def test_ask_denied_call_writes_audit_row(self):
        out = executor_mod.execute_tool(
            "demo", "write", {"path": "../x.txt", "content": "hi"},
            lambda args: "不该写进去")
        self.assertIn("需要确认", out)
        rows = _audit_rows("demo")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][:3], ("demo", "write", "ask_denied"))

    def test_in_memory_log_matches_persisted_rows(self):
        tools = {t.name: t for t in make_tools("demo")}
        tools["read"].invoke({"path": "missing.txt"})
        tools["exec"].invoke({"command": "echo hi"})
        mem = perm_mod.audit_log()
        self.assertEqual(len(mem), 2)
        self.assertEqual([e["tool"] for e in mem], ["read", "exec"])
        rows = _audit_rows("demo")
        self.assertEqual(len(rows), 2)
        self.assertEqual([r[1] for r in rows], ["read", "exec"])
        self.assertTrue(all(r[2] == "allow" for r in rows))

    def test_empty_tenant_does_not_persist(self):
        # log_audit 空租户不落盘（只记进程内列表）。
        perm_mod.log_audit("", "read", "allow", "", {"path": "x.txt"})
        self.assertEqual(len(perm_mod.audit_log()), 1)
        rows = _audit_rows("demo")
        self.assertEqual(rows, [])


if __name__ == "__main__":
    unittest.main()
