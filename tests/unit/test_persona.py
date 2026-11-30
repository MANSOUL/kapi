"""Kapi 人设可改（2026-11-30）：人设在 agent/persona.md 里，改文件换人设。

- config.SYSTEM_PROMPT 就是 persona.md 的内容（文件顶上的注释不发给模型）；
- 文件没了、读不出来、空文件，都回退到内置默认人设。
- 2026-11-30 晚：每租户的人设改到 workspace/persona.md，用户跟
  Kapi 说一声就能改（skills/persona），拼系统提示时优先用它。
"""
import re
import tempfile
import unittest
from pathlib import Path

import agent.config as config_mod
from agent.config import _DEFAULT_SYSTEM_PROMPT, _load_persona
from context.assembler import build_system_prompt, get_tenant_persona
from tests.helpers import fresh_tenant_data
from agent.tenant import tenant_dirs


def _persona_text() -> str:
    raw = Path("agent/persona.md").read_text(encoding="utf-8")
    return re.sub(r"<!--.*?-->", "", raw, flags=re.S).strip()


class TestPersona(unittest.TestCase):
    def test_prompt_comes_from_persona_file(self):
        persona = _persona_text()
        self.assertIn("你是 Kapi 的个人助手", persona)
        self.assertNotIn("<!--", config_mod.SYSTEM_PROMPT)
        self.assertEqual(config_mod.SYSTEM_PROMPT, persona)

    def test_fallback_when_file_missing(self):
        self.assertEqual(
            _load_persona(Path("/nonexistent/persona.md")),
            _DEFAULT_SYSTEM_PROMPT)

    def test_fallback_when_file_empty(self):
        with tempfile.NamedTemporaryFile(
                "w", suffix=".md", delete=False, encoding="utf-8") as f:
            f.write("  \n")
            name = f.name
        try:
            self.assertEqual(_load_persona(Path(name)),
                             _DEFAULT_SYSTEM_PROMPT)
        finally:
            Path(name).unlink()

    def test_custom_persona_loads(self):
        with tempfile.NamedTemporaryFile(
                "w", suffix=".md", delete=False, encoding="utf-8") as f:
            f.write("你是一只猫。")
            name = f.name
        try:
            self.assertEqual(_load_persona(Path(name)), "你是一只猫。")
        finally:
            Path(name).unlink()


def _empty_ctx(tenant=None):
    ctx = {"facts": "", "summary": "", "history_text": "", "todos": "",
           "reminders": "", "due_notifications": []}
    if tenant:
        ctx["tenant_id"] = tenant
    return ctx


class TestTenantPersona(unittest.TestCase):
    def test_no_file_falls_back_to_default(self):
        with fresh_tenant_data():
            self.assertEqual(get_tenant_persona("demo"),
                             config_mod.SYSTEM_PROMPT)
            self.assertEqual(get_tenant_persona(None),
                             config_mod.SYSTEM_PROMPT)

    def test_workspace_file_wins(self):
        with fresh_tenant_data():
            ws, _, _ = tenant_dirs("demo")
            (ws / "persona.md").write_text(
                "<!-- 说明 -->\n你是一只猫，说话带喵。\n", encoding="utf-8")
            persona = get_tenant_persona("demo")
            self.assertIn("你是一只猫", persona)
            self.assertNotIn("<!--", persona)
            self.assertNotIn("Kapi 的个人助手", persona)

    def test_empty_workspace_file_falls_back(self):
        with fresh_tenant_data():
            ws, _, _ = tenant_dirs("demo")
            (ws / "persona.md").write_text("  \n", encoding="utf-8")
            self.assertEqual(get_tenant_persona("demo"),
                             config_mod.SYSTEM_PROMPT)

    def test_build_system_prompt_uses_tenant_persona(self):
        with fresh_tenant_data():
            ws, _, _ = tenant_dirs("demo")
            (ws / "persona.md").write_text("你是一只猫，说话带喵。\n",
                                           encoding="utf-8")
            prompt = build_system_prompt(_empty_ctx("demo"))
            self.assertTrue(prompt.startswith("你是一只猫"),
                            prompt[:60])
            # 默认人设没被拼进来，租户人设是替换、不是追加。
            self.assertNotIn("你是 Kapi 的个人助手", prompt)

    def test_build_system_prompt_without_tenant_uses_default(self):
        prompt = build_system_prompt(_empty_ctx())
        self.assertIn("你是 Kapi 的个人助手", prompt)


if __name__ == "__main__":
    unittest.main()
