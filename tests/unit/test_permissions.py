"""权限管线回归测试（P7 重写，2026-11-30）。

P7 只剩 5 个原语 read / write / edit / exec / fetch：
- read / fetch / exec 直接 allow；
- write / edit 按路径：工作区内 allow，越出工作区 ask
  （本阶段无审批通道 = 记审计 + 拒绝）；
- 旧工具名（read_file / write_file / run_command / browse_page /
  list_todos / list_reminders / add_todo 等）已不存在，
  check_permission 一律按未知工具 deny。
旧版 P3 的修正结论不变：工作区内的写文件放行（执行时 safe_path
再拦一次），沙箱内执行命令放行，越出工作区的写操作仍走 ask。
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from tools.permissions import check_permission  # noqa: E402


class TestWorkspaceWritePolicy(unittest.TestCase):
    def test_write_inside_workspace_allowed(self):
        for path in ("page.html", "sub/page.html", "a/b/c.txt"):
            with self.subTest(path=path):
                decision, _ = check_permission(
                    "write", "demo", {"path": path, "content": "x"})
                self.assertEqual(decision, "allow")

    def test_edit_inside_workspace_allowed(self):
        for path in ("page.html", "sub/page.html"):
            with self.subTest(path=path):
                decision, _ = check_permission(
                    "edit", "demo", {"path": path, "old_text": "a",
                                     "new_text": "b"})
                self.assertEqual(decision, "allow")

    def test_write_dotdot_asks(self):
        for path in ("../memory.db", "a/../../etc/passwd", "..\\memory.db"):
            with self.subTest(path=path):
                decision, reason = check_permission(
                    "write", "demo", {"path": path, "content": "x"})
                self.assertEqual(decision, "ask")
                self.assertIn("工作区之外", reason)

    def test_edit_dotdot_asks(self):
        decision, reason = check_permission(
            "edit", "demo", {"path": "../x.txt", "old_text": "a",
                             "new_text": "b"})
        self.assertEqual(decision, "ask")
        self.assertIn("工作区之外", reason)

    def test_write_absolute_path_asks(self):
        decision, _ = check_permission(
            "write", "demo", {"path": "/etc/passwd", "content": "x"})
        self.assertEqual(decision, "ask")

    def test_write_missing_path_asks(self):
        decision, _ = check_permission(
            "write", "demo", {"content": "x"})
        self.assertEqual(decision, "ask")

    def test_edit_missing_path_asks(self):
        decision, _ = check_permission(
            "edit", "demo", {"old_text": "a", "new_text": "b"})
        self.assertEqual(decision, "ask")


class TestSandboxCommandPolicy(unittest.TestCase):
    def test_exec_allowed_in_sandbox(self):
        decision, _ = check_permission(
            "exec", "demo", {"command": "ls"})
        self.assertEqual(decision, "allow")


class TestDefaultDeny(unittest.TestCase):
    def test_unknown_tool_denied(self):
        decision, reason = check_permission("delete_everything", "demo", {})
        self.assertEqual(decision, "deny")
        self.assertIn("未知工具", reason)

    def test_old_tool_names_are_unknown_now(self):
        # P7：旧工具名已随 16 工具一起撤下，不再是合法工具名。
        for tool in ("read_file", "write_file", "run_command", "browse_page",
                     "list_todos", "list_reminders", "add_todo",
                     "add_reminder", "update_reminder", "remember_fact"):
            with self.subTest(tool=tool):
                decision, reason = check_permission(tool, "demo", {})
                self.assertEqual(decision, "deny")
                self.assertIn("未知工具", reason)

    def test_read_tools_still_allowed(self):
        for tool in ("read", "fetch", "firecrawl", "exec"):
            with self.subTest(tool=tool):
                decision, _ = check_permission(tool, "demo", {})
                self.assertEqual(decision, "allow")


if __name__ == "__main__":
    unittest.main()
