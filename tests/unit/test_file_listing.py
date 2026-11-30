"""工作区文件浏览器（2026-11-30）：/api/files 列目录树，/files/ 放行办公文档。

- 只列 /files/ 能打开的文件：点开头、.db/.env、符号链接、__pycache__ 不列；
- 目录在前、文件在后，各按名字排；文件带 size 和 mtime；
- .pptx/.docx/.xlsx/.pdf/.py/.csv 在放行白名单里（郴州 PPT 要能下载）。
"""
import unittest

from tests.helpers import fresh_tenant_data
from agent.file_server import ALLOWED, list_workspace
from agent.tenant import tenant_dirs


class TestListWorkspace(unittest.TestCase):
    def _seed(self, tenant="demo"):
        ws, _, _ = tenant_dirs(tenant)
        (ws / "a.md").write_text("hi")
        (ws / "b.pptx").write_bytes(b"PK")
        (ws / "sub").mkdir()
        (ws / "sub" / "c.pdf").write_bytes(b"%PDF")
        (ws / ".hidden").write_text("x")
        (ws / "x.db").write_text("x")
        (ws / "memory").mkdir()
        (ws / "memory" / "facts.md").write_text("f")
        return ws

    def test_tree_shape_and_order(self):
        with fresh_tenant_data():
            self._seed()
            tree = list_workspace("demo")
            names = [c["name"] for c in tree["children"]]
            # 目录在前（memory、sub），文件在后（a.md、b.pptx），各按名字排
            self.assertEqual(names, ["memory", "sub", "a.md", "b.pptx"])
            sub = tree["children"][1]
            self.assertEqual(sub["type"], "dir")
            self.assertEqual([c["name"] for c in sub["children"]], ["c.pdf"])
            f = tree["children"][3]
            self.assertEqual(f["type"], "file")
            self.assertEqual(f["path"], "b.pptx")
            self.assertEqual(f["size"], 2)
            self.assertIsInstance(f["mtime"], int)

    def test_blocked_entries_hidden(self):
        with fresh_tenant_data():
            ws = self._seed()
            (ws / "link").symlink_to(ws / "a.md")
            tree = list_workspace("demo")
            names = [c["name"] for c in tree["children"]]
            self.assertNotIn(".hidden", names)
            self.assertNotIn("x.db", names)
            self.assertNotIn("link", names)

    def test_empty_workspace(self):
        with fresh_tenant_data():
            tree = list_workspace("demo")
            self.assertEqual(tree["children"], [])

    def test_office_suffixes_allowed(self):
        for suffix in (".pdf", ".docx", ".xlsx", ".pptx", ".py", ".csv"):
            self.assertIn(suffix, ALLOWED)


if __name__ == "__main__":
    unittest.main()
