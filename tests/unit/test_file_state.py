"""租户工作区文件状态（unit，P7 新增）。

覆盖：facts / todos / reminders 三种文件格式的读写、id 递增、
去重、due/notified 流转、迁移幂等且 SQLite 旧行保留、
手写重复行被读时纠正。
"""
import unittest
from pathlib import Path

from tests.helpers import fresh_tenant_data
from agent.tenant import tenant_db, tenant_dirs
from store import create_store, file_state


def _memory_dir(tenant="demo"):
    workspace, _, _ = tenant_dirs(tenant)
    return workspace / "memory"


class _FileStateCase(unittest.TestCase):
    def setUp(self):
        self._ctx = fresh_tenant_data()
        self._ctx.__enter__()

    def tearDown(self):
        self._ctx.__exit__(None, None, None)


class TestFactsFile(_FileStateCase):
    def test_remember_fact_once_dedups_by_value(self):
        self.assertTrue(
            file_state.remember_fact_once("demo", "城市", "上海"))
        self.assertFalse(
            file_state.remember_fact_once("demo", "城市", "上海"))
        self.assertEqual(file_state.get_facts("demo"), [("城市", "上海")])

    def test_remember_fact_overwrites_by_key(self):
        file_state.remember_fact("demo", "城市", "上海")
        file_state.remember_fact("demo", "城市", "北京")
        self.assertEqual(file_state.get_facts("demo"), [("城市", "北京")])

    def test_facts_file_format(self):
        file_state.remember_fact_once("demo", "城市", "上海")
        text = (_memory_dir() / "facts.md").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# Kapi 记忆"))
        self.assertIn("- 城市: 上海", text)

    def test_search_facts(self):
        file_state.remember_fact_once("demo", "城市", "上海")
        file_state.remember_fact_once("demo", "喜好", "跑步")
        self.assertEqual(file_state.search_facts("demo", "上海"),
                         [("城市", "上海")])
        self.assertEqual(file_state.search_facts("demo", "不存在"), [])


class TestTodosFile(_FileStateCase):
    def test_add_list_complete(self):
        self.assertTrue(file_state.add_todo("demo", "买牛奶"))
        self.assertTrue(file_state.add_todo("demo", "跑步"))
        self.assertEqual(file_state.list_pending_todos("demo"),
                         [(1, "买牛奶"), (2, "跑步")])
        self.assertEqual(file_state.complete_todo("demo", 1), "买牛奶")
        self.assertEqual(file_state.list_pending_todos("demo"),
                         [(2, "跑步")])
        self.assertEqual(file_state.list_all_todos("demo"),
                         [(2, "跑步", "pending"), (1, "买牛奶", "done")])

    def test_add_todo_dedups_pending(self):
        self.assertTrue(file_state.add_todo("demo", "买牛奶"))
        self.assertFalse(file_state.add_todo("demo", "买牛奶"))
        self.assertEqual(len(file_state.list_all_todos("demo")), 1)

    def test_complete_missing_returns_none(self):
        self.assertIsNone(file_state.complete_todo("demo", 9999))

    def test_todos_file_format(self):
        file_state.add_todo("demo", "买牛奶")
        file_state.complete_todo("demo", 1)
        text = (_memory_dir() / "todos.md").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# Kapi 待办"))
        self.assertIn("- [x] #1 买牛奶", text)


class TestRemindersFile(_FileStateCase):
    def test_add_and_list_with_ids(self):
        self.assertTrue(file_state.add_reminder(
            "demo", "喝水",
            {"due_at": "2026-11-26T19:20:00+08:00", "repeat": "once"}))
        self.assertTrue(file_state.add_reminder(
            "demo", "开会",
            {"due_at": "2026-11-26T20:00:00+08:00", "repeat": "daily"}))
        rows = file_state.list_all_reminders("demo")
        self.assertEqual(
            [(r[0], r[1], r[3], r[4]) for r in rows],
            [(1, "喝水", "once", "pending"),
             (2, "开会", "daily", "pending")])
        self.assertEqual(rows[0][2], "2026-11-26T19:20:00+08:00")

    def test_reminders_file_format(self):
        file_state.add_reminder(
            "demo", "喝水",
            {"due_at": "2026-11-26T19:20:00+08:00", "repeat": "once"})
        text = (_memory_dir() / "reminders.md").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# Kapi 提醒"))
        self.assertIn("- [ ] #1 [pending] 2026-11-26 19:20 once 喝水",
                      text)

    def test_add_reminder_dedups_within_5_minutes(self):
        parsed = {"due_at": "2026-11-26T19:20:00+08:00", "repeat": "once"}
        self.assertTrue(file_state.add_reminder("demo", "喝水", parsed))
        self.assertFalse(file_state.add_reminder(
            "demo", "喝水",
            {"due_at": "2026-11-26T19:23:00+08:00", "repeat": "once"}))
        self.assertEqual(len(file_state.list_all_reminders("demo")), 1)

    def test_find_pending_reminder_near_window(self):
        file_state.add_reminder(
            "demo", "喝水",
            {"due_at": "2026-11-26T19:20:00+08:00", "repeat": "once"})
        found = file_state.find_pending_reminder_near(
            "demo", "喝水", "2026-11-26T19:24:00+08:00")
        self.assertIsNotNone(found)
        self.assertEqual(found[0], 1)
        self.assertIsNone(file_state.find_pending_reminder_near(
            "demo", "喝水", "2026-11-26T19:30:00+08:00"))
        self.assertIsNone(file_state.find_pending_reminder_near(
            "demo", "开会", "2026-11-26T19:20:00+08:00"))

    def test_due_notified_flow(self):
        file_state.add_reminder(
            "demo", "喝水",
            {"due_at": "2026-11-26T19:00:00+08:00", "repeat": "once"})
        file_state.mark_reminder_due("demo", 1)
        self.assertEqual(file_state.list_due_reminders("demo"),
                         [(1, "喝水", "2026-11-26T19:00:00+08:00")])
        self.assertEqual(file_state.list_pending_reminders("demo"), [])
        file_state.mark_reminder_notified(
            "demo", "喝水", "2026-11-26T19:00:00+08:00")
        self.assertEqual(file_state.list_due_reminders("demo"), [])
        self.assertEqual(file_state.list_all_reminders("demo")[0][4],
                         "notified")

    def test_update_reminder_flips_back_to_pending(self):
        file_state.add_reminder(
            "demo", "喝水",
            {"due_at": "2026-11-26T19:00:00+08:00", "repeat": "once"})
        file_state.mark_reminder_due("demo", 1)
        file_state.update_reminder(
            "demo", 1, "2026-11-26T21:00:00+08:00", "once")
        rows = file_state.list_all_reminders("demo")
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0][2], rows[0][4]),
                         ("2026-11-26T21:00:00+08:00", "pending"))

    def test_handwritten_duplicate_lines_are_corrected_on_read(self):
        # 模型手写文件时可能写重：读时只保留 id 最小的一条并重写文件。
        d = _memory_dir()
        d.mkdir(parents=True, exist_ok=True)
        (d / ".migrated").write_text("migrated\n", encoding="utf-8")
        (d / "reminders.md").write_text(
            "# Kapi 提醒\n"
            "- [ ] #1 [pending] 2026-11-26 19:20 once 喝水\n"
            "- [ ] #2 [pending] 2026-11-26 19:22 once 喝水\n",
            encoding="utf-8")
        rows = file_state.list_all_reminders("demo")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], 1)


class TestMigration(_FileStateCase):
    def _seed_sqlite(self):
        # 注意：先写 SQLite、再碰 file_state——任何一次 file_state
        # 访问都会触发迁移并写标记，之后再补的 SQLite 行就迁不过来了。
        with tenant_db("demo") as conn:
            store = create_store(conn)
            store.remember_fact_once("城市", "上海")
            store.add_todo("买牛奶")
            store.add_reminder(
                "喝水",
                {"due_at": "2026-11-26T19:20:00+08:00", "repeat": "once"})

    def test_migrate_moves_rows_and_keeps_sqlite_backup(self):
        self._seed_sqlite()
        result = file_state.migrate_from_sqlite("demo")
        self.assertEqual(result,
                         {"migrated": True, "facts": 1, "todos": 1,
                          "reminders": 1})
        self.assertEqual(file_state.get_facts("demo"), [("城市", "上海")])
        self.assertEqual(file_state.list_all_todos("demo"),
                         [(1, "买牛奶", "pending")])
        self.assertEqual(len(file_state.list_all_reminders("demo")), 1)
        # SQLite 旧行保留作备份，不删除。
        with tenant_db("demo") as conn:
            store = create_store(conn)
            self.assertEqual(store.get_facts(), [("城市", "上海")])
            self.assertEqual(len(store.list_all_todos()), 1)
            self.assertEqual(len(store.list_all_reminders()), 1)

    def test_migrate_is_idempotent(self):
        self._seed_sqlite()
        self.assertTrue(file_state.migrate_from_sqlite("demo")["migrated"])
        self.assertEqual(file_state.migrate_from_sqlite("demo"),
                         {"migrated": False})
        # 第二次不重复写：文件里仍只有一行。
        self.assertEqual(len(file_state.list_all_reminders("demo")), 1)
        self.assertEqual(len(file_state.get_facts("demo")), 1)

    def test_migrate_skips_existing_files(self):
        self._seed_sqlite()
        d = _memory_dir()
        d.mkdir(parents=True, exist_ok=True)
        (d / "facts.md").write_text(
            "# Kapi 记忆\n- 城市: 北京\n", encoding="utf-8")
        result = file_state.migrate_from_sqlite("demo")
        self.assertEqual(result["facts"], 0)
        # 已存在的文件不覆盖、不合并。
        self.assertEqual(file_state.get_facts("demo"), [("城市", "北京")])
        # 其它文件照常迁。
        self.assertEqual(result["todos"], 1)
        self.assertEqual(result["reminders"], 1)


if __name__ == "__main__":
    unittest.main()
