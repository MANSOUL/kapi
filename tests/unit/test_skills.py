"""技能加载与按需注入（unit，P7 新增）。

覆盖：load_skill 四个名非空、未知名 ValueError、match_skills
各触发词与无命中 []、skill_summaries 四行、build_system_prompt
传 user_text 命中时注入技能全文、不命中时不注入。
"""
import unittest

from context.assembler import build_system_prompt
from skills.loader import (
    SKILL_NAMES, load_skill, match_skills, skill_prompt_block,
    skill_summaries)


def _empty_ctx():
    return {"facts": "", "summary": "", "history_text": "", "todos": "",
            "reminders": "", "due_notifications": []}


class TestLoadSkill(unittest.TestCase):
    def test_all_skills_load_non_empty(self):
        # P8：4 自家 + 4 vendor，共 8 个；2026-11-30 再加 persona，共 9 个；
        # MCP 客户端阶段再加 mcp，共 10 个。
        self.assertEqual(SKILL_NAMES, ("memory", "todo", "reminder",
                                       "webpage", "persona", "pdf", "docx",
                                       "xlsx", "pptx", "mcp"))
        for name in SKILL_NAMES:
            with self.subTest(name=name):
                text = load_skill(name)
                self.assertTrue(text.strip())

    def test_skill_texts_mention_their_state_files(self):
        self.assertIn("facts.md", load_skill("memory"))
        self.assertIn("todos.md", load_skill("todo"))
        self.assertIn("reminders.md", load_skill("reminder"))
        self.assertIn("/files/", load_skill("webpage"))
        self.assertIn("persona.md", load_skill("persona"))
        self.assertIn("mcp_servers.json", load_skill("mcp"))

    def test_mcp_triggers(self):
        for text in ("帮我接一个 MCP 服务器", "配置一个 mcp 服务",
                     "把这个 MCP 工具加进来"):
            with self.subTest(text=text):
                self.assertIn("mcp", match_skills(text))

    def test_unknown_skill_raises_value_error(self):
        with self.assertRaises(ValueError):
            load_skill("no_such_skill")
        with self.assertRaises(ValueError):
            load_skill("")


class TestMatchSkills(unittest.TestCase):
    def test_memory_triggers(self):
        for text in ("记住，我在上海", "请记住我的电话", "记一下这件事",
                     "别忘了带钥匙", "不要忘了开会", "你记得我吗",
                     "你还记得彩虹密码吗"):
            with self.subTest(text=text):
                self.assertIn("memory", match_skills(text))

    def test_todo_triggers(self):
        for text in ("加个待办：买牛奶", "我的代办有哪些"):
            with self.subTest(text=text):
                self.assertIn("todo", match_skills(text))

    def test_reminder_triggers(self):
        self.assertIn("reminder", match_skills("明天提醒我开会"))
        self.assertIn("reminder", match_skills("晚上8点提醒我喝水"))

    def test_webpage_triggers(self):
        for text in ("做个网页计算器", "做个页面", "写个 a.html",
                     "给我做个 HTML 页面"):
            with self.subTest(text=text):
                self.assertIn("webpage", match_skills(text))

    def test_persona_triggers(self):
        for text in ("把你的人设改成幽默一点", "换个人设",
                     "你的性格能不能活泼点", "说话风格简洁一点",
                     "换个风格"):
            with self.subTest(text=text):
                self.assertIn("persona", match_skills(text))

    def test_no_match_returns_empty(self):
        for text in ("今天天气不错", "你是谁", "晚上"):
            with self.subTest(text=text):
                self.assertEqual(match_skills(text), [])

    def test_multiple_matches_in_fixed_order(self):
        names = match_skills("记住：待办提醒我做个网页")
        self.assertEqual(names, ["memory", "todo", "reminder", "webpage"])


class TestSkillSummaries(unittest.TestCase):
    def test_summaries_are_ten_lines_in_order(self):
        # P8：4 自家 + 4 vendor，共 8 行；2026-11-30 再加 persona，共 9 行；
        # MCP 客户端阶段再加 mcp，共 10 行。
        lines = skill_summaries().splitlines()
        self.assertEqual(len(lines), 10)
        for name, line in zip(SKILL_NAMES, lines):
            self.assertTrue(line.startswith(f"技能：{name}——"), line)

    def test_prompt_block_empty_without_match(self):
        self.assertEqual(skill_prompt_block("今天天气不错"), "")
        self.assertEqual(skill_prompt_block(""), "")

    def test_prompt_block_contains_full_skill_text(self):
        block = skill_prompt_block("晚上8点提醒我喝水")
        self.assertIn("本轮可用的技能", block)
        self.assertIn("顺延", block)


class TestBuildSystemPromptSkillInjection(unittest.TestCase):
    def test_hit_injects_full_skill_text(self):
        prompt = build_system_prompt(
            _empty_ctx(), user_text="晚上8点提醒我喝水")
        self.assertIn("本轮可用的技能", prompt)
        # reminder 技能全文在里面（不只是摘要）。
        self.assertIn("顺延", prompt)
        self.assertIn("核对一遍", prompt)

    def test_memory_hit_injects_memory_skill(self):
        prompt = build_system_prompt(
            _empty_ctx(), user_text="记住，我在上海")
        self.assertIn("本轮可用的技能", prompt)
        self.assertIn("facts.md", prompt)

    def test_no_hit_injects_nothing(self):
        prompt = build_system_prompt(
            _empty_ctx(), user_text="今天天气不错")
        self.assertNotIn("本轮可用的技能", prompt)
        self.assertNotIn("顺延", prompt)

    def test_no_user_text_injects_nothing(self):
        prompt = build_system_prompt(_empty_ctx())
        self.assertNotIn("本轮可用的技能", prompt)
        prompt = build_system_prompt(_empty_ctx(), user_text=None)
        self.assertNotIn("本轮可用的技能", prompt)


if __name__ == "__main__":
    unittest.main()
