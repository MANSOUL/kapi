"""顺延/核对规则 + 提示词语义（unit；P7 重写）。

用例来源：VERIFY.md 修复一节“顺延/核对规则 5 项 + 例子/记忆范围 3 项”
（其中“系统提示含核对规则与顺延规则”拆成 2 个断言，“空租户 load_context
为空”和“只列三张表内容”合在 1 个测试里），外加 TOOLS_DOC 含
update_reminder（VERIFY.md 修复改动里明确写了 TOOLS_DOC 增加
update_reminder）。

P7 变化（逐条去向）：
- 顺延规则、核对规则已从 SYSTEM_PROMPT 搬进 skills/reminder/SKILL.md，
  改断言技能文件里有这些规则；SYSTEM_PROMPT 里不再断言它们。
- TOOLS_DOC 不再列 update_reminder（16 工具已撤下）：原
  test_tools_doc_lists_update_reminder 废弃，等价覆盖是 TOOLS_DOC
  列出 5 个原语 + 4 行技能摘要（test_tools_doc_lists_primitives_and_skills）。
- “例子只是格式示例”仍在 SYSTEM_PROMPT 里，继续断言提示词；
  TOOLS_DOC 里本来就没有这句，旧 test_tools_doc_marks_examples
  的断言对象改成 SYSTEM_PROMPT（test_system_prompt_marks_examples）。
- “已记下/已设好须工具成功后才说”仍在 SYSTEM_PROMPT 里，继续断言。
"""
import unittest
from datetime import datetime

from tests.helpers import fresh_tenant_data
from agent.config import SYSTEM_PROMPT, TOOLS_DOC
from agent.memory import due_day_label, extract_explicit, load_context, parse_reminder_time
from skills.loader import load_skill

NOW = datetime(2026, 11, 26, 18, 0)


class TestDeferralRules(unittest.TestCase):
    """顺延/核对规则（VERIFY.md 修复一节：顺延/核对规则 5 项，拆成 6 个断言）。

    P7：核对与顺延规则搬进 skills/reminder/SKILL.md，断言技能文件。
    """

    def test_evening_8_at_1800_is_today(self):
        r = parse_reminder_time("晚上8点", now=NOW)
        self.assertEqual(r["due_at"], "2026-11-26T20:00:00+08:00")

    def test_evening_8_at_2100_is_tomorrow(self):
        r = parse_reminder_time("晚上8点", now=datetime(2026, 11, 26, 21, 0))
        self.assertEqual(r["due_at"], "2026-11-27T20:00:00+08:00")

    def test_due_day_label_today(self):
        self.assertEqual(
            due_day_label("2026-11-26T20:00:00+08:00", now=NOW), "今天")

    def test_due_day_label_tomorrow(self):
        self.assertEqual(
            due_day_label("2026-11-27T20:00:00+08:00", now=NOW), "明天")

    def test_reminder_skill_has_verify_rule(self):
        # 核对规则：改完把工具返回的时间跟用户要的时间核对一遍。
        skill = load_skill("reminder")
        self.assertIn("核对一遍", skill)
        self.assertIn("绝不编", skill)

    def test_reminder_skill_has_deferral_rule(self):
        # 顺延规则：只有时间已过才顺延到明天，并在回显里说清楚。
        skill = load_skill("reminder")
        self.assertIn("顺延", skill)
        self.assertIn("已过", skill)
        self.assertIn("设到明天", skill)


class TestPromptExamples(unittest.TestCase):
    """例子/记忆范围（VERIFY.md 修复一节：例子/记忆范围 3 项）。"""

    def test_no_drinking_water_in_system_prompt(self):
        # 例子里的“喝水”曾被模型当成用户说过的话；提示词里不再出现这二字。
        self.assertNotIn("喝水", SYSTEM_PROMPT)

    def test_system_prompt_marks_examples(self):
        # P7：这句仍在 SYSTEM_PROMPT 里（TOOLS_DOC 里没有），断言提示词。
        self.assertIn("只是格式示例", SYSTEM_PROMPT)

    def test_system_prompt_grounds_success_claims(self):
        # grounding 仍保留：只有工具返回成功后，才能说“已记下/已设好”。
        self.assertIn("只有工具返回成功后", SYSTEM_PROMPT)
        self.assertIn("已记下/已设好", SYSTEM_PROMPT)

    def test_tools_doc_lists_primitives_and_skills(self):
        # P7：TOOLS_DOC 列 5 个原语 + 4 行技能摘要（替代旧的
        # test_tools_doc_lists_update_reminder：update_reminder 已撤下，
        # 其能力现在由 reminder 技能 + edit 原语提供）。
        for primitive in ("read(", "write(", "edit(", "exec(", "fetch("):
            self.assertIn(primitive, TOOLS_DOC)
        for skill in ("技能：memory", "技能：todo",
                      "技能：reminder", "技能：webpage"):
            self.assertIn(skill, TOOLS_DOC)
        self.assertNotIn("update_reminder", TOOLS_DOC)
        self.assertNotIn("add_reminder", TOOLS_DOC)

    def test_load_context_lists_file_state(self):
        # P7：facts / todos / reminders 改读工作区文件，load_context
        # 返回结构不变；空租户四项全空，有内容的租户只列文件里的内容。
        with fresh_tenant_data():
            ctx = load_context("nobody")
            self.assertEqual(
                (ctx["facts"], ctx["summary"], ctx["history_text"],
                 ctx["todos"], ctx["reminders"], ctx["due_notifications"]),
                ("", "", "", "", "", []))
            extract_explicit("记住，我在上海", "demo", now=NOW)
            extract_explicit("待办事项：买牛奶", "demo", now=NOW)
            extract_explicit("晚上8点提醒我喝水", "demo", now=NOW)
            ctx = load_context("demo")
            self.assertIn("上海", ctx["facts"])
            self.assertIn("买牛奶", ctx["todos"])
            self.assertIn("喝水", ctx["reminders"])
            self.assertNotIn("不存在的内容", ctx["facts"] + ctx["todos"]
                             + ctx["reminders"])
