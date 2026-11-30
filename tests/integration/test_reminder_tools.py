"""提醒/待办服务 + 调度 + Bug 4 只出现一次（integration，真服务 + 临时目录）。

P7 重写：16 个业务工具已撤下，改走 app/ReminderService、
app/TodoService 和 store/file_state（工作区 memory/ 文件）。
服务返回字符串与原来工具的一字不差，断言可保留；落盘断言改读
文件状态（tests/helpers.py 的 reminder_rows / todos_rows）。

pending_notifications 表不再写（P7：due 状态直接长在提醒行上）：
原来断言该表的 5 个测试改成等价覆盖，见各测试的注释——
due 提醒经 assemble_context 只出现一次、送达后翻 notified 不再出现、
改提醒后旧时间不再冒出来；不再有任何测试读该表。
"""
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from tests.helpers import fresh_tenant_data, reminder_rows, todos_rows
from agent.graph import _system_prompt
from agent.memory import (
    check_due_reminders,
    load_context,
    mark_notifications_delivered,
    parse_reminder_time,
)
from app.reminder_service import ReminderService
from app.todo_service import TodoService
from store import file_state

TZ8 = timezone(timedelta(hours=8))
DUE_1900 = "2026-11-26T19:00:00+08:00"
DUE_NOW = datetime(2026, 11, 26, 19, 5, tzinfo=TZ8)  # 19:00 刚过 5 分钟


def _insert_reminder(tenant, text, due_at, repeat="once"):
    """往文件状态里插一条提醒（等价于旧版往 SQLite 插行）。"""
    file_state.add_reminder(
        tenant, text, {"due_at": due_at, "repeat": repeat})


class _ToolsCase(unittest.TestCase):
    def setUp(self):
        self._ctx = fresh_tenant_data()
        self._ctx.__enter__()
        self.reminders = ReminderService()
        self.todos = TodoService()

    def tearDown(self):
        self._ctx.__exit__(None, None, None)


class TestAddUpdateReminder(_ToolsCase):
    """修复一节：服务 8 项 + 3 项修复改动里写明的附加行为。

    原来调 add_reminder / update_reminder / list_reminders 工具，
    现在调 ReminderService 的同名方法（返回字符串一字不差）。
    """

    def test_add_reminder_evening_720(self):
        out = self.reminders.set_reminder(
            "demo", "喝水", "晚上7点20分")
        self.assertIn("19:20", out)
        rows = reminder_rows("demo")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][1], "喝水")
        expect = parse_reminder_time("晚上7点20分")
        self.assertEqual(rows[0][2], expect["due_at"])

    def test_add_reminder_bare_8_asks_and_not_saved(self):
        out = self.reminders.set_reminder("demo", "开会", "8点")
        self.assertIn("早上还是晚上", out)
        self.assertEqual(reminder_rows("demo"), [])

    def test_list_reminders_has_no_ambiguous_row(self):
        self.reminders.set_reminder("demo", "开会", "8点")
        out = self.reminders.list_reminders("demo")
        self.assertEqual(out, "提醒还是空的")

    def test_update_reminder_by_text(self):
        self.reminders.set_reminder("demo", "喝水", "晚上7点")
        out = self.reminders.update_reminder(
            "demo", text="喝水", new_time_text="晚上7点20分")
        self.assertIn("19:20", out)
        rows = [r for r in reminder_rows("demo") if r[1] == "喝水"]
        self.assertEqual(len(rows), 1)  # 是改，不是新设一条
        expect = parse_reminder_time("晚上7点20分")
        self.assertEqual(rows[0][2], expect["due_at"])

    def test_update_reminder_by_id(self):
        self.reminders.set_reminder("demo", "喝水", "晚上7点")
        rid = reminder_rows("demo")[0][0]
        out = self.reminders.update_reminder(
            "demo", reminder_id=rid, new_time_text="晚上8点")
        self.assertIn("20:00", out)
        expect = parse_reminder_time("晚上8点")
        self.assertEqual(reminder_rows("demo")[0][2], expect["due_at"])

    def test_update_reminder_ambiguous_keeps_row(self):
        self.reminders.set_reminder("demo", "喝水", "晚上7点")
        before = reminder_rows("demo")[0][2]
        out = self.reminders.update_reminder(
            "demo", text="喝水", new_time_text="8点")
        self.assertIn("早上还是晚上", out)
        self.assertEqual(reminder_rows("demo")[0][2], before)

    def test_update_reminder_missing_is_not_error(self):
        out = self.reminders.update_reminder(
            "demo", text="不存在的提醒xyz", new_time_text="晚上8点")
        self.assertIn("没有找到", out)

    def test_tool_count_is_5_primitives(self):
        # P7：16 个业务工具撤下，只剩 5 个原语，名字恰好是这 5 个。
        # 原 test_tool_count_is_16 的等价断言：工具数仍被锁死，
        # 只是从 16 改成 5，且名字换成原语。
        from agent.tools import make_tools
        tools = make_tools("demo")
        self.assertEqual(len(tools), 5)
        self.assertEqual({t.name for t in tools},
                         {"read", "write", "edit", "exec", "fetch"})

    def test_update_invalidates_old_notification(self):
        # Bug 2 修复改动：改时间后，旧时间产生的未送达提醒作废。
        # P7 等价覆盖（pending_notifications 表不再写）：改时间把旧 due
        # 行翻回 pending，旧时间不再经 assemble_context 冒出来。
        _insert_reminder("demo", "喝水", DUE_1900)
        check_due_reminders("demo", now=DUE_NOW)
        self.assertEqual(len(load_context("demo")["due_notifications"]), 1)
        self.reminders.update_reminder(
            "demo", text="喝水", new_time_text="晚上9点")
        self.assertEqual(load_context("demo")["due_notifications"], [])
        rows = reminder_rows("demo")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][4], "pending")
        expect = parse_reminder_time("晚上9点")
        self.assertEqual(rows[0][2], expect["due_at"])

    def test_list_reminders_chinese_status(self):
        # 修复改动：list_reminders 状态显示中文（待提醒/已到点/已提醒）。
        self.reminders.set_reminder("demo", "喝水", "晚上8点")
        _insert_reminder("demo", "开会", DUE_1900)
        check_due_reminders("demo", now=DUE_NOW)
        nid = load_context("demo")["due_notifications"][0]["id"]
        mark_notifications_delivered("demo", [nid])
        out = self.reminders.list_reminders("demo")
        self.assertIn("待提醒", out)
        self.assertIn("已提醒", out)

    def test_add_reminder_reply_has_day_label(self):
        # 修复改动：set_reminder 返回含今天/明天（Bug 3 的回显依据）。
        from agent.memory import due_day_label
        out = self.reminders.set_reminder(
            "demo", "喝水", "晚上7点20分")
        expect = parse_reminder_time("晚上7点20分")
        self.assertIn(due_day_label(expect["due_at"]), out)


class TestTodoToolsLegacy(_ToolsCase):
    """旧套件：工具与隔离 7 项（现走 TodoService / ReminderService）。"""

    def test_add_todo_returns_content(self):
        out = self.todos.add_todo("demo", "买牛奶")
        self.assertIn("买牛奶", out)

    def test_list_todos(self):
        self.todos.add_todo("demo", "买牛奶")
        self.assertIn("买牛奶", self.todos.list_todos("demo"))

    def test_todos_isolated_between_tenants(self):
        self.todos.add_todo("tenant-a", "买牛奶")
        self.assertEqual(self.todos.list_todos("tenant-b"),
                         "待办清单还是空的")

    def test_complete_todo_success(self):
        self.todos.add_todo("demo", "买牛奶")
        tid = todos_rows("demo")[0][0]
        out = self.todos.complete_todo("demo", tid)
        self.assertIn("已完成", out)
        self.assertIn("已完成", self.todos.list_todos("demo"))

    def test_complete_todo_missing_no_error(self):
        out = self.todos.complete_todo("demo", 9999)
        self.assertIn("没有找到", out)

    def test_add_reminder_morning_8(self):
        out = self.reminders.set_reminder("demo", "喝水", "早上8点")
        self.assertIn("08:00", out)

    def test_list_reminders_lists_rows(self):
        self.reminders.set_reminder("demo", "喝水", "晚上8点")
        self.reminders.set_reminder("demo", "开会", "早上9点")
        out = self.reminders.list_reminders("demo")
        self.assertIn("喝水", out)
        self.assertIn("开会", out)


class TestSchedulingDelivery(_ToolsCase):
    """旧套件：调度与送达 6 项。"""

    def test_due_reminder_flips_to_due(self):
        _insert_reminder("demo", "喝水", DUE_1900)
        self.assertEqual(check_due_reminders("demo", now=DUE_NOW), ["喝水"])
        self.assertEqual(reminder_rows("demo")[0][4], "due")

    def test_due_appears_once_in_context(self):
        # 原 test_due_writes_pending_notification 的等价覆盖
        # （pending_notifications 表不再写）：到点提醒经
        # assemble_context 只出现一次——重复扫描也不多出一条。
        _insert_reminder("demo", "喝水", DUE_1900)
        check_due_reminders("demo", now=DUE_NOW)
        check_due_reminders("demo", now=DUE_NOW)
        notes = load_context("demo")["due_notifications"]
        self.assertEqual(len(notes), 1)
        self.assertEqual((notes[0]["text"], notes[0]["due_at"]),
                         ("喝水", DUE_1900))
        self.assertEqual(len(reminder_rows("demo")), 1)

    def test_due_appears_first_in_system_prompt(self):
        _insert_reminder("demo", "喝水", DUE_1900)
        check_due_reminders("demo", now=DUE_NOW)
        ctx = load_context("demo")
        self.assertEqual(len(ctx["due_notifications"]), 1)
        state = {"due_notifications": ctx["due_notifications"],
                 "summary": "摘要内容", "facts": "", "history_text": "",
                 "todos": "", "reminders": ""}
        prompt = _system_prompt(state)
        self.assertLess(prompt.index("【待提醒】"), prompt.index("摘要内容"))
        self.assertIn("喝水", prompt)

    def test_marked_delivered_gone_next_round(self):
        _insert_reminder("demo", "喝水", DUE_1900)
        check_due_reminders("demo", now=DUE_NOW)
        nid = load_context("demo")["due_notifications"][0]["id"]
        mark_notifications_delivered("demo", [nid])
        self.assertEqual(load_context("demo")["due_notifications"], [])

    def test_repeat_scheduling_no_duplicate_notification(self):
        # 原断言 pending_notifications 只有 1 行的等价覆盖
        # （该表不再写）：重复扫描不产生第二条待送达、不多出一行。
        _insert_reminder("demo", "喝水", DUE_1900)
        check_due_reminders("demo", now=DUE_NOW)
        check_due_reminders("demo", now=DUE_NOW)
        self.assertEqual(len(load_context("demo")["due_notifications"]), 1)
        self.assertEqual(len(reminder_rows("demo")), 1)
        self.assertEqual(reminder_rows("demo")[0][4], "due")

    def test_daily_spawns_next_day(self):
        _insert_reminder("demo", "喝水", DUE_1900, repeat="daily")
        check_due_reminders("demo", now=DUE_NOW)
        rows = reminder_rows("demo")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1][2], "2026-11-27T19:00:00+08:00")
        self.assertEqual((rows[1][3], rows[1][4]), ("daily", "pending"))


class TestBug4OnlyOnce(_ToolsCase):
    """Bug 4：到点提醒只出现一次（VERIFY.md 修复一节：Bug 4 8 项）。

    每条都是同一场景的不同检查点：插一条 19:00 到点的提醒，19:05 调度。
    """

    def _setup_due(self):
        _insert_reminder("demo", "喝水", DUE_1900)
        check_due_reminders("demo", now=DUE_NOW)

    def test_1_due_flips(self):
        self._setup_due()
        self.assertEqual(reminder_rows("demo")[0][4], "due")

    def test_2_first_round_shows_notification(self):
        self._setup_due()
        notes = load_context("demo")["due_notifications"]
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["text"], "喝水")

    def test_3_first_round_reminder_list_excludes_due(self):
        self._setup_due()
        # 已到点的行只走【待提醒】，不再列在提醒列表里。
        self.assertEqual(load_context("demo")["reminders"], "")

    def test_4_mark_delivered_flips_row(self):
        self._setup_due()
        nid = load_context("demo")["due_notifications"][0]["id"]
        mark_notifications_delivered("demo", [nid])
        self.assertEqual(reminder_rows("demo")[0][4], "notified")

    def test_5_second_round_no_notification(self):
        self._setup_due()
        nid = load_context("demo")["due_notifications"][0]["id"]
        mark_notifications_delivered("demo", [nid])
        self.assertEqual(load_context("demo")["due_notifications"], [])

    def test_6_second_round_reminder_list_empty(self):
        self._setup_due()
        nid = load_context("demo")["due_notifications"][0]["id"]
        mark_notifications_delivered("demo", [nid])
        self.assertEqual(load_context("demo")["reminders"], "")

    def test_7_list_reminders_still_shows_notified(self):
        self._setup_due()
        nid = load_context("demo")["due_notifications"][0]["id"]
        mark_notifications_delivered("demo", [nid])
        out = self.reminders.list_reminders("demo")
        self.assertIn("已提醒", out)
        self.assertIn("喝水", out)

    def test_8_repeat_check_no_new_notification_third_round_empty(self):
        # 原断言 pending_notifications 仍为 1 行的等价覆盖
        # （该表不再写）：送达后行已是 notified，再扫描不翻回 due、
        # 不新增任何行，下一轮上下文里也不再出现。
        self._setup_due()
        nid = load_context("demo")["due_notifications"][0]["id"]
        mark_notifications_delivered("demo", [nid])
        self.assertEqual(check_due_reminders("demo", now=DUE_NOW), [])
        self.assertEqual(len(reminder_rows("demo")), 1)
        self.assertEqual(reminder_rows("demo")[0][4], "notified")
        self.assertEqual(load_context("demo")["due_notifications"], [])


class TestSchedulerThread(unittest.TestCase):
    """旧套件：调度器线程 1 项。

    说明：start_reminder_scheduler 起的是停不掉的守护线程，所以本测试
    把它要扫的租户固定成一个别的测试都不会用的 "sched-tenant"
    （patch agent.server.TENANT_ID，测试结束也不还原——还原后线程会去扫
    demo，别的测试的临时目录里万一有到点提醒会被它翻掉），并且用包默认
    的临时 DATA_DIR，不用 fresh_tenant_data（线程在测试返回后还在跑，
    临时目录删掉后它再扫会把目录重建出来）。
    P7：到点不再写 pending_notifications 行，改断言文件行翻成 due。
    """

    def test_scheduler_thread_picks_up_due(self):
        import agent.server as server_mod
        from agent.server import start_reminder_scheduler
        mock.patch.object(server_mod, "TENANT_ID", "sched-tenant").start()
        due_at = (datetime.now(TZ8) - timedelta(minutes=5)).isoformat()
        _insert_reminder("sched-tenant", "喝水", due_at)
        start_reminder_scheduler(interval_seconds=1)
        deadline = datetime.now() + timedelta(seconds=10)
        found = []
        while datetime.now() < deadline:
            found = [r for r in reminder_rows("sched-tenant")
                     if r[4] == "due"]
            if found:
                break
            import time as _time
            _time.sleep(0.2)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0][1], "喝水")
