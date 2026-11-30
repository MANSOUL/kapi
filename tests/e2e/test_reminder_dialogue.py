"""原对话逐句场景（e2e，走 chat() 整条图，假模型替掉 ChatDeepSeek）。

场景来源：VERIFY.md 修复一节“仍需服务器实测”列的原对话。
假模型（ScriptedLLM）只按剧本回应：它按上一条用户消息和系统提示里的
历史决定问上下午、还是按技能步骤调原语（先 read 读 reminders.md，
再 write 写回）设提醒 / 改提醒、还是回显工具结果。
**断言边界**：只断言工具调用链和落盘结果（问没问上下午、行里的时间对
不对、是不是只改不新增），不硬断言模型原话——“设完不反问明天”“歧义只
问一次”这类措辞是模型行为，假模型测不出来，对应的规则由
tests/unit/test_reminder_rules.py 的提示词/技能断言覆盖（核对规则、
顺延规则、只问一次），这里不写假通过的断言。

P7：add_reminder / update_reminder 工具已撤下，ScriptedLLM 改走
read/write 原语按 skills/reminder/SKILL.md 的步骤做（读文件 → 写回）。
注意时序：图里模型先跑、save_memory 才跑确定性 extract_explicit，
所以模型自己写的那一行之后，extract_explicit 再走文件层去重，
不会多出一行；期望时间用 parse_reminder_time 现算，不硬编码日期。
"""
import re
import unittest
from datetime import datetime
from unittest import mock

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from tests.helpers import fresh_tenant_data, reminder_rows
import model.client as client_mod
from agent.graph import chat
from agent.memory import due_day_label, parse_reminder_time
from app.reminder_service import ReminderService

REMINDERS_HEADER = ("# Kapi 提醒（每行一条：- [ ] #id [pending] "
                    "YYYY-MM-DD HH:MM once|daily 文本）")
_LINE_RE = re.compile(
    r"^-\s+\[( |x)\]\s+#(\d+)\s+\[(pending|due|notified)\]\s+"
    r"(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})\s+(once|daily)\s+(.*)$")


def _due_local(time_text):
    """parse_reminder_time 的 due_at → 文件里的本地时间串 YYYY-MM-DD HH:MM。

    注意：due_at 带秒（…T19:20:00+08:00），不能直接把 T 换成空格，
    否则写出的行是 19:20:00，文件格式要求 HH:MM，读回时解析不到。
    """
    due_at = parse_reminder_time(time_text)["due_at"]
    return datetime.fromisoformat(due_at).strftime("%Y-%m-%d %H:%M")


def _due_label(time_text):
    return due_day_label(parse_reminder_time(time_text)["due_at"])


def _append_reminder(content, text, time_text):
    """在读到的 reminders.md 全文末尾加一行；文件不存在时从头写起。"""
    lines = []
    max_id = 0
    if content and content != "文件不存在":
        for line in content.splitlines():
            m = _LINE_RE.match(line.strip())
            if m:
                max_id = max(max_id, int(m.group(2)))
                lines.append(line)
            elif line.strip():
                lines.append(line)
    if not lines:
        lines = [REMINDERS_HEADER]
    lines.append(f"- [ ] #{max_id + 1} [pending] {_due_local(time_text)} "
                 f"once {text}")
    return "\n".join(lines) + "\n"


def _update_reminder(content, text, time_text):
    """把读到的 reminders.md 里那一行的文时间换成新时间，状态写回 pending。"""
    lines = []
    replaced = False
    for line in (content or "").splitlines():
        m = _LINE_RE.match(line.strip())
        if m and m.group(6).strip() == text:
            lines.append(f"- [ ] #{m.group(2)} [pending] "
                         f"{_due_local(time_text)} {m.group(5)} {text}")
            replaced = True
        else:
            lines.append(line)
    if not replaced:
        return _append_reminder(content, text, time_text)
    return "\n".join(lines) + "\n"


class ScriptedLLM:
    """按剧本回应的假模型：只认本文件 5 个场景的输入。

    设/改提醒时按 reminder 技能的步骤走原语：先 read 读
    memory/reminders.md，再 write 把整份文件写回；最后回显正确时间。
    """

    def __init__(self, *args, **kwargs):
        pass

    def bind_tools(self, tools):
        return self

    def invoke(self, messages):
        sys_text = ""
        last_human = ""
        tool_msgs = []
        prior_calls = []
        for m in messages:
            if isinstance(m, SystemMessage):
                sys_text = m.content if isinstance(m.content, str) else ""
            elif isinstance(m, HumanMessage):
                last_human = m.content if isinstance(m.content, str) else ""
            elif isinstance(m, ToolMessage):
                tool_msgs.append(m)
            elif isinstance(m, AIMessage):
                prior_calls.extend(m.tool_calls or [])
        # 本轮要做的事：(add/update, 内容, 时间词)。
        target = None
        if "重设成晚上七点二十分" in last_human:
            target = ("update", "喝水", "晚上七点二十分")
        elif "晚上8点提醒我开会" in last_human:
            target = ("add", "开会", "晚上8点")
        elif last_human.strip() == "晚上":
            # 正常情况下澄清捷径在模型之前就拦截了；走到这里说明
            # 没有待澄清请求时按系统提示里的历史推断目标，走模型路径。
            if "七点二十分" in sys_text:
                target = ("add", "喝水", "晚上7点20分")
            elif "8点提醒我开会" in sys_text:
                target = ("add", "开会", "晚上8点")
        if target is not None:
            kind, text, time_text = target
            names = [c.get("name", "") for c in prior_calls]
            if "write" in names:
                when = _due_local(time_text)
                label = _due_label(time_text)
                if kind == "update":
                    return AIMessage(
                        content=f"已把提醒「{text}」改成 {when}"
                                f"（{label}，一次）")
                return AIMessage(
                    content=f"已设好提醒：{text}，时间 {when}"
                            f"（{label}，一次）")
            if "read" in names:
                content = tool_msgs[-1].content if tool_msgs else ""
                if kind == "update":
                    new_content = _update_reminder(content, text, time_text)
                else:
                    new_content = _append_reminder(content, text, time_text)
                return AIMessage(content="", tool_calls=[{
                    "name": "write",
                    "args": {"path": "memory/reminders.md",
                             "content": new_content},
                    "id": "call-2", "type": "tool_call"}])
            return AIMessage(content="", tool_calls=[{
                "name": "read",
                "args": {"path": "memory/reminders.md"},
                "id": "call-1", "type": "tool_call"}])
        if tool_msgs:
            # 工具执行完：回显工具结果，不编新内容。
            return AIMessage(content=f"好的，{tool_msgs[-1].content}")
        if "七点二十分提醒我喝水" in last_human:
            return AIMessage(content="早上七点二十分还是晚上七点二十分？")
        if "8点提醒我开会" in last_human:
            return AIMessage(content="早上 8 点还是晚上 8 点？")
        return AIMessage(content="好的。")


class BuggyConfirmLLM:
    """模拟 P3 之前有 bug 的真模型行为：用户答完上下午后不调工具，
    反而再问一遍“确认一下吗”。P3 的澄清捷径（ChatService 里）
    应该在模型看到“晚上”之前就直接设好，让这句确认根本没机会出现。
    第一轮行为和 ScriptedLLM 一样（问上下午）。"""

    def __init__(self, *args, **kwargs):
        pass

    def bind_tools(self, tools):
        return self

    def invoke(self, messages):
        last_human = ""
        for m in messages:
            if isinstance(m, HumanMessage):
                last_human = m.content if isinstance(m.content, str) else ""
        if "七点二十分提醒我喝水" in last_human:
            return AIMessage(content="早上七点二十分还是晚上七点二十分？")
        if "8点提醒我开会" in last_human:
            return AIMessage(content="早上 8 点还是晚上 8 点？")
        if last_human.strip() == "晚上":
            return AIMessage(content="确认一下：晚上提醒你，对吗？")
        return AIMessage(content="好的。")


class _BuggyDialogueCase(unittest.TestCase):
    def setUp(self):
        self._ctx = fresh_tenant_data()
        self._ctx.__enter__()
        self._llm = mock.patch.object(client_mod, "ChatDeepSeek",
                                      BuggyConfirmLLM)
        self._llm.start()

    def tearDown(self):
        self._llm.stop()
        self._ctx.__exit__(None, None, None)


class TestClarificationSetsDirectly(_BuggyDialogueCase):
    """P3 bug 1：答完上下午还要再确认一次——澄清回答后直接设，
    不许再问确认（澄清捷径，见 app/chat_service.py）。"""

    def test_evening_answer_sets_1920_without_reconfirm(self):
        chat("demo", "七点二十分提醒我喝水")
        reply = chat("demo", "晚上")
        self.assertIn("19:20", reply)
        self.assertNotIn("确认", reply)
        rows = reminder_rows("demo")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][1], "喝水")
        self.assertEqual(rows[0][2], _expected_due("晚上7点20分"))

    def test_bare_8_evening_answer_sets_2000_without_reconfirm(self):
        chat("demo", "8点提醒我开会")
        reply = chat("demo", "晚上")
        self.assertIn("20:00", reply)
        self.assertNotIn("确认", reply)
        rows = [r for r in reminder_rows("demo") if r[1] == "开会"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][2], _expected_due("晚上8点"))


def _expected_due(text):
    """以同一份解析在断言时刻算期望（工具层用真实当前时间，不硬编码日期）。"""
    return parse_reminder_time(text)["due_at"]


class _DialogueCase(unittest.TestCase):
    def setUp(self):
        self._ctx = fresh_tenant_data()
        self._ctx.__enter__()
        # P0 后模型创建收进 model/client.py，假模型贴在新的缝上。
        self._llm = mock.patch.object(client_mod, "ChatDeepSeek", ScriptedLLM)
        self._llm.start()

    def tearDown(self):
        self._llm.stop()
        self._ctx.__exit__(None, None, None)


class TestReminderDialogue(_DialogueCase):
    """原对话 5 步（VERIFY.md 修复一节“仍需服务器实测”）。"""

    def test_720_asks_am_pm(self):
        reply = chat("demo", "七点二十分提醒我喝水")
        self.assertIn("早上", reply)
        self.assertIn("晚上", reply)
        self.assertEqual(reminder_rows("demo"), [])  # 歧义不落盘

    def test_evening_answer_sets_1920(self):
        chat("demo", "七点二十分提醒我喝水")
        reply = chat("demo", "晚上")
        self.assertIn("19:20", reply)
        rows = reminder_rows("demo")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][1], "喝水")
        self.assertEqual(rows[0][2], _expected_due("晚上7点20分"))

    def test_reset_to_1920_echoes(self):
        ReminderService().set_reminder("demo", "喝水", "晚上7点")
        reply = chat("demo", "把喝水的提醒重设成晚上七点二十分")
        self.assertIn("19:20", reply)
        rows = [r for r in reminder_rows("demo") if r[1] == "喝水"]
        self.assertEqual(len(rows), 1)  # 是改，不是新设一条
        self.assertEqual(rows[0][2], _expected_due("晚上七点二十分"))

    def test_set_8pm_echoes_time(self):
        reply = chat("demo", "晚上8点提醒我开会")
        self.assertIn("20:00", reply)
        rows = [r for r in reminder_rows("demo") if r[1] == "开会"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][2], _expected_due("晚上8点"))

    def test_bare_8_asks_once_then_sets(self):
        reply = chat("demo", "8点提醒我开会")
        self.assertIn("早上", reply)
        self.assertEqual(reminder_rows("demo"), [])  # 问完之前不落盘
        reply = chat("demo", "晚上")
        self.assertIn("20:00", reply)
        rows = [r for r in reminder_rows("demo") if r[1] == "开会"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][2], _expected_due("晚上8点"))

    def test_bare_evening_without_pending_goes_to_model(self):
        # 澄清捷径是 fail-closed 的：没有待澄清的提醒请求时，
        # 裸“晚上”不设提醒、不猜，走正常模型路径。
        reply = chat("demo", "晚上")
        self.assertEqual(reply, "好的。")
        self.assertEqual(reminder_rows("demo"), [])
