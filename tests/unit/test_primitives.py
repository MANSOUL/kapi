"""5 个原语回归（unit，P7 新增）。

覆盖：read 翻页（offset/limit）、write 全量覆盖、edit 锚点
0 命中 / 多命中报错、exec 真 shell（echo / 管道 / grep）、
fetch（假 urlopen 成功 / 两边都连不上 / 超时不吞异常 / 非 http 拒绝）。
原语走 make_tools 的真 LangChain 工具（权限 + 执行器都在链上）；
fetch 的 urlopen 注入只在 fetch_page_impl 这一层有，工具 handler
不透传 urlopen，所以 fetch 的注入测试直接调 impl。
"""
import json
import unittest
from unittest import mock
from urllib.error import URLError

from tests.helpers import fresh_tenant_data
from agent.tools import make_tools
from tools.definitions.browser import fetch_page_impl


class _PrimitiveCase(unittest.TestCase):
    def setUp(self):
        self._ctx = fresh_tenant_data()
        self._ctx.__enter__()
        self.tools = {t.name: t for t in make_tools("demo")}

    def tearDown(self):
        self._ctx.__exit__(None, None, None)


class TestReadWriteEdit(_PrimitiveCase):
    def test_read_full_and_paged(self):
        self.tools["write"].invoke(
            {"path": "notes.txt", "content": "0123456789abcdef"})
        self.assertEqual(
            self.tools["read"].invoke({"path": "notes.txt"}),
            "0123456789abcdef")
        # offset/limit 按字符切片。
        self.assertEqual(
            self.tools["read"].invoke(
                {"path": "notes.txt", "offset": 4, "limit": 4}),
            "4567")
        self.assertEqual(
            self.tools["read"].invoke(
                {"path": "notes.txt", "offset": 14, "limit": 4}),
            "ef")
        self.assertEqual(
            self.tools["read"].invoke(
                {"path": "notes.txt", "offset": 100}),
            "")

    def test_read_missing_file(self):
        self.assertEqual(
            self.tools["read"].invoke({"path": "nope.txt"}), "文件不存在")

    def test_write_overwrites_and_creates_dirs(self):
        self.tools["write"].invoke(
            {"path": "sub/dir/page.txt", "content": "第一版"})
        self.tools["write"].invoke(
            {"path": "sub/dir/page.txt", "content": "第二版"})
        self.assertEqual(
            self.tools["read"].invoke({"path": "sub/dir/page.txt"}),
            "第二版")

    def test_edit_success_replaces_once(self):
        self.tools["write"].invoke(
            {"path": "a.txt", "content": "hello world\nbye world\n"})
        out = self.tools["edit"].invoke(
            {"path": "a.txt", "old_text": "hello world",
             "new_text": "hello Kapi"})
        self.assertIn("已修改", out)
        self.assertEqual(
            self.tools["read"].invoke({"path": "a.txt"}),
            "hello Kapi\nbye world\n")

    def test_edit_zero_hits_errors_and_keeps_file(self):
        self.tools["write"].invoke(
            {"path": "a.txt", "content": "hello world\n"})
        out = self.tools["edit"].invoke(
            {"path": "a.txt", "old_text": "不存在的文本",
             "new_text": "x"})
        self.assertIn("找不到", out)
        self.assertEqual(
            self.tools["read"].invoke({"path": "a.txt"}), "hello world\n")

    def test_edit_multiple_hits_errors_and_keeps_file(self):
        self.tools["write"].invoke(
            {"path": "a.txt", "content": "world\nworld\n"})
        out = self.tools["edit"].invoke(
            {"path": "a.txt", "old_text": "world", "new_text": "x"})
        self.assertIn("不唯一", out)
        self.assertIn("2 次", out)
        self.assertEqual(
            self.tools["read"].invoke({"path": "a.txt"}), "world\nworld\n")

    def test_edit_missing_file(self):
        out = self.tools["edit"].invoke(
            {"path": "nope.txt", "old_text": "a", "new_text": "b"})
        self.assertEqual(out, "文件不存在")


class TestExec(_PrimitiveCase):
    def test_exec_echo(self):
        out = self.tools["exec"].invoke({"command": "echo hello"})
        self.assertIn("hello", out)

    def test_exec_pipe_and_grep(self):
        out = self.tools["exec"].invoke(
            {"command": "echo hello world | grep world"})
        self.assertIn("hello world", out)

    def test_exec_grep_count(self):
        out = self.tools["exec"].invoke(
            {"command": "printf 'a\\nb\\na\\n' | grep -c a"})
        self.assertIn("2", out)

    def test_exec_runs_in_workspace(self):
        # 工作区是命令的 cwd：写文件再用 shell 读回来。
        self.tools["write"].invoke(
            {"path": "w.txt", "content": "workspace-file"})
        out = self.tools["exec"].invoke({"command": "cat w.txt"})
        self.assertIn("workspace-file", out)


class _FakeResp:
    def __init__(self, payload):
        self._body = json.dumps(payload).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class TestFetch(unittest.TestCase):
    def test_fetch_success_with_fake_urlopen(self):
        payload = {"title": "Example", "text": "hello world",
                   "screenshot_path": ""}

        def fake(req, timeout=60):
            return _FakeResp(payload)

        out = fetch_page_impl("demo", "https://example.com", False,
                              urlopen=fake)
        self.assertIn("Example", out)
        self.assertIn("hello world", out)

    def test_fetch_both_endpoints_down_returns_error_text(self):
        def fake(req, timeout=60):
            raise URLError("Name or service not known")

        out = fetch_page_impl("demo", "https://example.com", False,
                              urlopen=fake)
        self.assertIn("连不上浏览器服务", out)

    def test_fetch_timeout_is_not_swallowed(self):
        # 超时不被包成普通错误文本：直接抛出来，调用方能区分。
        def fake(req, timeout=60):
            raise TimeoutError("timed out")

        with self.assertRaises(TimeoutError):
            fetch_page_impl("demo", "https://example.com", False,
                            urlopen=fake)

    def test_fetch_rejects_non_http_without_calling(self):
        calls = []

        def fake(req, timeout=60):
            calls.append(req.full_url)
            return _FakeResp({"title": "", "text": "",
                              "screenshot_path": ""})

        out = fetch_page_impl("demo", "ftp://example.com/x", False,
                              urlopen=fake)
        self.assertIn("只支持 http:// 或 https://", out)
        self.assertEqual(calls, [])

    def test_fetch_tool_exists_in_registry(self):
        tools = {t.name for t in make_tools("demo")}
        self.assertIn("fetch", tools)
        self.assertEqual(tools, {"read", "write", "edit", "exec", "fetch"})


if __name__ == "__main__":
    unittest.main()
