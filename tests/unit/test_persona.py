"""Kapi 人设可改（2026-11-30）：人设在 agent/persona.md 里，改文件换人设。

- config.SYSTEM_PROMPT 就是 persona.md 的内容（文件顶上的注释不发给模型）；
- 文件没了、读不出来、空文件，都回退到内置默认人设。
"""
import re
import tempfile
import unittest
from pathlib import Path

import agent.config as config_mod
from agent.config import _DEFAULT_SYSTEM_PROMPT, _load_persona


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


if __name__ == "__main__":
    unittest.main()
