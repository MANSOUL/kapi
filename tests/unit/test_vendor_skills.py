"""Vendor 技能（P8）：Anthropic 官方文档技能的 loader 兼容。

覆盖：frontmatter 解析（名/description/license、去 frontmatter 后
的正文）、中英文触发（单词边界，不误命中 password 里的 word）、
触发词与 description 的一致性、vendor 文件存在（SKILL.md +
LICENSE.txt、pdf 的 FORMS.md/REFERENCE.md）、注入块含 Kapi 环境说明、
自家 4 技能触发不受影响、build_system_prompt 按需注入 vendor 技能。
"""
import unittest
from pathlib import Path

from context.assembler import build_system_prompt
from skills.loader import (
    SKILL_NAMES, VENDOR_SKILLS, load_skill, match_skills,
    parse_frontmatter, skill_meta, skill_prompt_block, skill_summaries)

VENDOR_DIR = Path(__file__).resolve().parents[2] / "skills" / "vendor"

# Kapi 额外加的英文同义词：不在官方 description 里，
# 是用户口头常说的叫法（Excel、PPT），见 test_en_words_match_descriptions。
_KAPI_ADDED_SYNONYMS = {"excel", "ppt"}


def _empty_ctx():
    return {"facts": "", "summary": "", "history_text": "", "todos": "",
            "reminders": "", "due_notifications": []}


class TestFrontmatter(unittest.TestCase):
    def test_vendor_meta_has_name_description_license(self):
        for name in VENDOR_SKILLS:
            with self.subTest(name=name):
                meta = skill_meta(name)
                self.assertEqual(meta["name"], name)
                self.assertTrue(meta["description"].strip())
                self.assertEqual(meta["license"],
                                 "Complete terms in LICENSE.txt")

    def test_load_skill_strips_frontmatter(self):
        for name in VENDOR_SKILLS:
            with self.subTest(name=name):
                body = load_skill(name)
                self.assertTrue(body.strip())
                self.assertFalse(body.startswith("---"),
                                 "注入正文不应含 frontmatter")

    def test_parse_frontmatter_plain_text(self):
        meta, body = parse_frontmatter("没有 frontmatter 的正文")
        self.assertEqual(meta, {})
        self.assertEqual(body, "没有 frontmatter 的正文")

    def test_parse_frontmatter_quoted_values(self):
        text = ('---\nname: x\n'
                'description: "a \\"quoted\\" word"\n'
                "license: 'single quoted'\n---\nbody\n")
        meta, body = parse_frontmatter(text)
        self.assertEqual(meta["description"], 'a "quoted" word')
        self.assertEqual(meta["license"], "single quoted")
        self.assertEqual(body, "body\n")

    def test_builtin_skill_has_no_frontmatter(self):
        self.assertEqual(skill_meta("memory"), {})
        self.assertEqual(skill_meta("reminder"), {})

    def test_skill_names_are_ten_in_order(self):
        self.assertEqual(SKILL_NAMES, ("memory", "todo", "reminder",
                                       "webpage", "persona", "pdf", "docx",
                                       "xlsx", "pptx", "mcp"))


class TestVendorTriggers(unittest.TestCase):
    def test_pdf_triggers(self):
        for text in ("帮我读一下这个 PDF", "打开 report.pdf",
                     "这份 pdf 文件帮我提一下文字", "PDF文件怎么填表"):
            with self.subTest(text=text):
                self.assertIn("pdf", match_skills(text))

    def test_docx_triggers(self):
        for text in ("帮我做个 Word 文档", "打开 contract.docx",
                     "这份 word 文档帮我改一下", "写个 Word 报告"):
            with self.subTest(text=text):
                self.assertIn("docx", match_skills(text))

    def test_xlsx_triggers(self):
        for text in ("这张表格帮我算一下", "做个电子表格",
                     "打开 data.xlsx", "帮我做个 Excel 表",
                     "把这份 csv 整理成表格"):
            with self.subTest(text=text):
                self.assertIn("xlsx", match_skills(text))

    def test_pptx_triggers(self):
        for text in ("帮我做个 PPT", "打开 deck.pptx",
                     "这份幻灯片帮我改一下", "做个演示文稿",
                     "read these slides"):
            with self.subTest(text=text):
                self.assertIn("pptx", match_skills(text))

    def test_word_boundary_no_false_positive(self):
        # "password" 里有 word 子串，但不是单词，不能触发 docx。
        self.assertNotIn("docx", match_skills("my password is 123"))
        self.assertNotIn("docx", match_skills("密码 password 改一下"))

    def test_no_match_returns_empty(self):
        for text in ("今天天气不错", "你是谁"):
            with self.subTest(text=text):
                self.assertEqual(match_skills(text), [])

    def test_en_words_match_descriptions(self):
        # 触发用的英文词要么出自官方 description，要么是上面列出的
        # Kapi 额外同义词；description 改了触发词就得跟着改。
        from skills.loader import _EN_WORDS
        for name in VENDOR_SKILLS:
            desc = skill_meta(name)["description"].lower()
            for word in _EN_WORDS[name]:
                with self.subTest(name=name, word=word):
                    self.assertTrue(word in desc
                                    or word in _KAPI_ADDED_SYNONYMS,
                                    "%s 的触发词 %r 不在 description 里，"
                                    "也不是已登记的同义词" % (name, word))


class TestVendorFiles(unittest.TestCase):
    def test_vendor_files_exist(self):
        for name in VENDOR_SKILLS:
            with self.subTest(name=name):
                self.assertTrue((VENDOR_DIR / name / "SKILL.md").is_file())
                self.assertTrue((VENDOR_DIR / name / "LICENSE.txt").is_file())
                self.assertTrue((VENDOR_DIR / name / "scripts").is_dir())

    def test_pdf_extra_docs_exist(self):
        self.assertTrue((VENDOR_DIR / "pdf" / "FORMS.md").is_file())
        self.assertTrue((VENDOR_DIR / "pdf" / "REFERENCE.md").is_file())

    def test_vendor_scripts_present(self):
        # 每个技能至少有一个可执行脚本；pdf 8 个、docx 15 个 .py、
        # pptx 5 个顶层脚本 + office/、xlsx recalc.py + office/。
        for name in VENDOR_SKILLS:
            scripts = list((VENDOR_DIR / name / "scripts").rglob("*.py"))
            scripts += list((VENDOR_DIR / name / "scripts").rglob("*.js"))
            with self.subTest(name=name, count=len(scripts)):
                self.assertGreater(len(scripts), 0)

    def test_vendor_license_is_apache(self):
        for name in VENDOR_SKILLS:
            text = (VENDOR_DIR / name / "LICENSE.txt").read_text()
            with self.subTest(name=name):
                self.assertIn("Apache License", text)
                self.assertIn("Version 2.0", text)


class TestVendorInjection(unittest.TestCase):
    def test_prompt_block_has_kapi_env_note(self):
        block = skill_prompt_block("帮我读一下这个 PDF")
        self.assertIn("Kapi 环境说明", block)
        self.assertIn("/skills/pdf/scripts/", block)
        self.assertIn("PDF Processing Guide", block)

    def test_vendor_env_note_states_limits(self):
        self.assertIn("Node，本次未提供",
                      skill_prompt_block("帮我做个 Word 文档"))
        self.assertIn("不要跑 recalc.py",
                      skill_prompt_block("打开 data.xlsx"))
        self.assertIn("Node，本次未提供",
                      skill_prompt_block("帮我做个 PPT"))

    def test_builtin_block_has_no_env_note(self):
        block = skill_prompt_block("晚上8点提醒我喝水")
        self.assertNotIn("Kapi 环境说明", block)

    def test_summaries_are_ten_lines_in_order(self):
        lines = skill_summaries().splitlines()
        self.assertEqual(len(lines), 10)
        for name, line in zip(SKILL_NAMES, lines):
            self.assertTrue(line.startswith(f"技能：{name}——"), line)
        self.assertIn("pdf", lines[5])
        self.assertIn("xlsx", lines[7])

    def test_builtin_triggers_unaffected(self):
        # 自家 4 技能的触发与 P7 一致，且不误触发 vendor 技能。
        self.assertEqual(match_skills("晚上8点提醒我喝水"), ["reminder"])
        self.assertEqual(match_skills("记住，我在上海"), ["memory"])
        self.assertEqual(match_skills("做个网页计算器"), ["webpage"])
        self.assertEqual(match_skills("加个待办：买牛奶"), ["todo"])

    def test_mixed_builtin_and_vendor_in_order(self):
        # 按 SKILL_NAMES 的固定顺序返回：webpage 在 pdf 之前。
        names = match_skills("记住：把这份 PDF 的内容做成网页")
        self.assertEqual(names, ["memory", "webpage", "pdf"])


class TestBuildSystemPromptVendorInjection(unittest.TestCase):
    def test_pdf_hit_injects_vendor_skill(self):
        prompt = build_system_prompt(
            _empty_ctx(), user_text="帮我读一下这个 PDF")
        self.assertIn("本轮可用的技能", prompt)
        self.assertIn("Kapi 环境说明", prompt)
        self.assertIn("PDF Processing Guide", prompt)

    def test_no_hit_injects_nothing(self):
        prompt = build_system_prompt(
            _empty_ctx(), user_text="今天天气不错")
        self.assertNotIn("本轮可用的技能", prompt)
        self.assertNotIn("Kapi 环境说明", prompt)


if __name__ == "__main__":
    unittest.main()
