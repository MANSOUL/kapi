"""文件公开权限（unit）：清单存储、路径校验、列出节点字段、公开 URL。

不启 HTTP，只测 store/public_files.py + agent/file_server.py 的纯函数，
数据用临时目录（fresh_tenant_data），不碰项目 data/。
"""
import json
import unittest
from pathlib import Path

from tests.helpers import fresh_tenant_data
from agent.file_server import (
    list_workspace,
    public_url_for,
    set_file_public,
    serve_public_file,
)
from agent.tenant import tenant_dirs
from store import public_files


class TestPublicFilesStore(unittest.TestCase):
    def test_default_private_and_toggle(self):
        with fresh_tenant_data():
            self.assertEqual(public_files.list_public("demo"), set())
            self.assertTrue(public_files.set_public(
                "demo", "calculator.html", True))
            self.assertTrue(public_files.is_public(
                "demo", "calculator.html"))
            self.assertFalse(public_files.set_public(
                "demo", "calculator.html", False))
            self.assertFalse(public_files.is_public(
                "demo", "calculator.html"))

    def test_metadata_file_lives_outside_workspace(self):
        with fresh_tenant_data():
            ws, db_path, _ = tenant_dirs("demo")
            public_files.set_public("demo", "a.html", True)
            meta = db_path.parent / "public_files.json"
            self.assertTrue(meta.is_file())
            self.assertFalse((ws / "public_files.json").exists())
            self.assertEqual(json.loads(meta.read_text(encoding="utf-8")),
                             {"files": ["a.html"]})

    def test_tenant_isolation(self):
        with fresh_tenant_data():
            public_files.set_public("demo", "a.html", True)
            self.assertTrue(public_files.is_public("demo", "a.html"))
            self.assertFalse(public_files.is_public("tenant-a", "a.html"))

    def test_malformed_metadata_fails_closed(self):
        with fresh_tenant_data():
            ws, db_path, _ = tenant_dirs("demo")
            (db_path.parent / "public_files.json").write_text(
                "{not json", encoding="utf-8")
            self.assertEqual(public_files.list_public("demo"), set())
            (db_path.parent / "public_files.json").write_text(
                json.dumps({"files": ["x.html", 3, ""]}), encoding="utf-8")
            self.assertEqual(public_files.list_public("demo"), {"x.html"})


class TestSetFilePublic(unittest.TestCase):
    def _seed(self):
        ws, _, _ = tenant_dirs("demo")
        (ws / "calculator.html").write_text("<html>calc</html>",
                                            encoding="utf-8")
        (ws / "sub").mkdir()
        (ws / "sub" / "我的 页面.html").write_text("<html>sub</html>",
                                                  encoding="utf-8")
        (ws / "data.db").write_bytes(b"db")
        (ws / ".env").write_text("SECRET=x", encoding="utf-8")
        (ws / "sub2").mkdir()
        return ws

    def test_set_public_and_list_workspace_fields(self):
        with fresh_tenant_data():
            ws = self._seed()
            result = set_file_public("demo", "calculator.html", True)
            self.assertEqual(result, {
                "path": "calculator.html", "public": True,
                "public_url": "/pub/demo/calculator.html"})
            tree = list_workspace("demo")
            node = [c for c in tree["children"]
                    if c["name"] == "calculator.html"][0]
            self.assertTrue(node["public"])
            self.assertEqual(node["public_url"],
                             "/pub/demo/calculator.html")
            # 其它文件默认私有，不带 public_url
            other = [c for c in tree["children"] if c["name"] == "sub"][0]
            self.assertNotIn("public", other)
            # 取消公开
            result = set_file_public("demo", "calculator.html", False)
            self.assertEqual(result, {
                "path": "calculator.html", "public": False,
                "public_url": ""})
            tree = list_workspace("demo")
            node = [c for c in tree["children"]
                    if c["name"] == "calculator.html"][0]
            self.assertFalse(node["public"])
            self.assertNotIn("public_url", node)

    def test_public_url_encodes_each_segment(self):
        with fresh_tenant_data():
            self._seed()
            result = set_file_public("demo", "sub/我的 页面.html", True)
            self.assertEqual(result["path"], "sub/我的 页面.html")
            self.assertNotIn(" ", result["public_url"])
            self.assertTrue(result["public_url"].startswith("/pub/demo/sub/"))
            self.assertEqual(
                public_url_for("demo", "a/b#c.html"),
                "/pub/demo/a/b%23c.html")

    def test_forbidden_paths_rejected(self):
        with fresh_tenant_data():
            ws = self._seed()
            for rel in ("../memory.db", "/etc/passwd", ".env",
                        "data.db"):
                with self.assertRaises(ValueError, msg=rel):
                    set_file_public("demo", rel, True)
            self.assertEqual(public_files.list_public("demo"), set())

    def test_missing_and_directory_rejected(self):
        with fresh_tenant_data():
            self._seed()
            # 目录不列入可设置范围（和 /files/ 同口径：有后缀白名单，
            # "sub" 按白名单外后缀 403，"sub/" 按目录路径 404）。
            with self.assertRaises(ValueError):
                set_file_public("demo", "sub", True)
            for rel in ("nope.html", "sub/"):
                with self.assertRaises(FileNotFoundError, msg=rel):
                    set_file_public("demo", rel, True)


class _FakeSend:
    def __init__(self):
        self.sent = []

    def _send(self, code, body, ctype="text/html; charset=utf-8",
              extra=None):
        self.sent.append((code, body, ctype, extra or {}))

    def _send_error(self, err):
        import json as _json
        self.sent.append((err.status,
                          _json.dumps(err.body(), ensure_ascii=False),
                          "application/json", {}))


class TestServePublicFile(unittest.TestCase):
    def test_public_served_private_404(self):
        with fresh_tenant_data():
            ws, _, _ = tenant_dirs("demo")
            (ws / "a.html").write_bytes(b"<html>a</html>")
            (ws / "b.html").write_bytes(b"<html>b</html>")
            set_file_public("demo", "a.html", True)
            h = _FakeSend()
            serve_public_file(h, "demo", "a.html")
            self.assertEqual(h.sent[0][0], 200)
            self.assertEqual(h.sent[0][1], b"<html>a</html>")
            self.assertTrue(h.sent[0][2].startswith("text/html"))
            self.assertEqual(h.sent[0][3].get("Cache-Control"), "no-store")
            h2 = _FakeSend()
            serve_public_file(h2, "demo", "b.html")
            self.assertEqual(h2.sent[0][0], 404)

    def test_traversal_and_blocked_suffix_rejected(self):
        with fresh_tenant_data():
            ws, _, _ = tenant_dirs("demo")
            (ws / "secret.db").write_bytes(b"db")
            h = _FakeSend()
            serve_public_file(h, "demo", "../memory.db")
            self.assertEqual(h.sent[0][0], 403)
            h2 = _FakeSend()
            serve_public_file(h2, "demo", "secret.db")
            self.assertEqual(h2.sent[0][0], 403)


class TestPublicFilesFrontend(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[2]

    def test_file_browser_permission_controls(self):
        app_js = (self.ROOT / "web" / "app.js").read_text(encoding="utf-8")
        app_css = (self.ROOT / "web" / "app.css").read_text(
            encoding="utf-8")
        self.assertIn("/api/files/permission", app_js)
        self.assertIn("togglePublic", app_js)
        self.assertIn("copyPublicLink", app_js)
        self.assertIn("public_url", app_js)
        self.assertIn("fp-badge", app_js)
        self.assertIn(".fp-perm", app_css)
        self.assertIn(".fp-badge", app_css)
        for rel in ("agent/web/chat.html", "gateway/web/login.html"):
            html = (self.ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("fp-perm", html, rel)
            self.assertIn("设为公开", html, rel)
            self.assertIn("设为私有", html, rel)
            self.assertIn("复制链接", html, rel)
            self.assertIn("selected.public_url", html, rel)


if __name__ == "__main__":
    unittest.main()
