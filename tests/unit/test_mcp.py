"""MCP 客户端单元测试：配置解析/校验、工具名规范化、上限、
失败降级、同步执行器。不碰真实 MCP 服务器（假客户端注入）。
"""
import asyncio
import json
import os
import time
import unittest
from pathlib import Path

from tests.helpers import fresh_tenant_data


def _write_config(tenant, data):
    from agent.tenant import tenant_dirs
    workspace, _, _ = tenant_dirs(tenant)
    path = workspace / "mcp_servers.json"
    if isinstance(data, str):
        path.write_text(data, encoding="utf-8")
    else:
        path.write_text(json.dumps(data, ensure_ascii=False),
                        encoding="utf-8")
    # 保证 mtime 和上一次不同（缓存按 mtime 走）。
    os.utime(path, (time.time() + 2, time.time() + 2))
    return path


class FakeTool:
    """长得像 adapter 工具的最小替身：name 可改、ainvoke 是异步的。"""

    def __init__(self, name, result="ok", fail=None):
        self.name = name
        self.args = {"type": "object", "properties": {}}
        self._result = result
        self._fail = fail
        self.calls = []

    async def ainvoke(self, args):
        self.calls.append(dict(args))
        if self._fail is not None:
            raise self._fail
        return self._result


class FakeClient:
    """假 MultiServerMCPClient：构造时拿到连接 dict，get_tools 按
    服务器名返回预设工具或抛错。类属性 FAKE_TOOLS / FAKE_ERRORS
    由测试改。"""

    FAKE_TOOLS = {}
    FAKE_ERRORS = {}

    def __init__(self, connections):
        self.connections = connections

    async def get_tools(self, server_name=None):
        if server_name in self.FAKE_ERRORS:
            raise self.FAKE_ERRORS[server_name]
        return list(self.FAKE_TOOLS.get(server_name, []))


class TestMcpConfig(unittest.TestCase):
    def setUp(self):
        from tools import mcp_runtime
        mcp_runtime.reset_cache()

    def test_no_config_file(self):
        from tools.mcp_config import load_config
        with fresh_tenant_data():
            servers, failures = load_config("demo")
            self.assertEqual(servers, [])
            self.assertEqual(failures, [])

    def test_valid_shapes(self):
        from tools.mcp_config import load_config
        cfg = {"servers": [
            {"name": "http1", "transport": "streamable-http",
             "url": "http://127.0.0.1:8765/mcp",
             "headers": {"Authorization": "Bearer x"}},
            {"name": "sse1", "transport": "sse",
             "url": "https://example.com/sse"},
            {"name": "local", "transport": "stdio",
             "command": "python3", "args": ["-m", "srv"],
             "env": {"API_KEY": "secret-value"}},
        ]}
        with fresh_tenant_data():
            _write_config("demo", cfg)
            servers, failures = load_config("demo")
            self.assertEqual(failures, [])
            self.assertEqual([s["name"] for s in servers],
                             ["http1", "sse1", "local"])
            self.assertEqual(servers[0]["transport"], "streamable-http")
            self.assertEqual(servers[2]["args"], ["-m", "srv"])

    def test_invalid_json_and_shape(self):
        from tools.mcp_config import load_config
        with fresh_tenant_data():
            _write_config("demo", "{not json")
            servers, failures = load_config("demo")
            self.assertEqual(servers, [])
            self.assertEqual(len(failures), 1)
            _write_config("demo", {"servers": "nope"})
            servers, failures = load_config("demo")
            self.assertEqual(servers, [])
            self.assertEqual(len(failures), 1)
            _write_config("demo", {"other": []})
            servers, failures = load_config("demo")
            self.assertEqual(servers, [])

    def test_bad_entries_skipped_with_reasons(self):
        from tools.mcp_config import load_config
        cfg = {"servers": [
            {"name": "bad name!", "transport": "sse",
             "url": "https://x/sse"},
            {"name": "ok", "transport": "teleport",
             "url": "https://x/"},
            {"name": "no-cmd", "transport": "stdio"},
            {"name": "no-url", "transport": "sse"},
            {"name": "ftp", "transport": "sse",
             "url": "ftp://x/sse"},
            {"name": "dup", "transport": "sse",
             "url": "https://a/sse"},
            {"name": "dup", "transport": "sse",
             "url": "https://b/sse"},
            {"name": "good", "transport": "sse",
             "url": "https://c/sse"},
        ]}
        with fresh_tenant_data():
            _write_config("demo", cfg)
            servers, failures = load_config("demo")
            self.assertEqual([s["name"] for s in servers], ["dup", "good"])
            self.assertEqual(len(failures), 6)

    def test_max_five_servers(self):
        from tools.mcp_config import load_config, MAX_SERVERS
        cfg = {"servers": [
            {"name": f"s{i}", "transport": "sse",
             "url": f"https://x/{i}/sse"} for i in range(7)]}
        with fresh_tenant_data():
            _write_config("demo", cfg)
            servers, failures = load_config("demo")
            self.assertEqual(len(servers), MAX_SERVERS)
            self.assertTrue(any("5" in r for _n, r in failures))

    def test_secrets_never_in_descriptions_or_errors(self):
        from tools.mcp_config import describe_server, load_config
        cfg = {"servers": [
            {"name": "s", "transport": "stdio", "command": "srv",
             "env": {"API_KEY": "sk-topsecret-123"}},
            {"name": "h", "transport": "streamable-http",
             "url": "https://x/mcp?token=tok-topsecret-456",
             "headers": {"Authorization": "Bearer tok-topsecret-789"}},
        ]}
        with fresh_tenant_data():
            _write_config("demo", cfg)
            servers, failures = load_config("demo")
            blob = "\n".join(
                [describe_server(s) for s in servers]
                + [r for _n, r in failures])
            self.assertNotIn("topsecret", blob)
            self.assertNotIn("sk-topsecret", blob)
            self.assertNotIn("token=", blob)
            # 键名可以出现，值不行
            self.assertIn("API_KEY", describe_server(servers[0]))

    def test_config_mtime(self):
        from tools.mcp_config import config_mtime
        with fresh_tenant_data():
            self.assertIsNone(config_mtime("demo"))
            _write_config("demo", {"servers": []})
            self.assertIsInstance(config_mtime("demo"), float)


class TestSanitizeToolName(unittest.TestCase):
    def test_sanitize(self):
        from tools.mcp_runtime import sanitize_tool_name
        self.assertEqual(sanitize_tool_name("srv", "add"),
                         "mcp__srv__add")
        self.assertEqual(sanitize_tool_name("srv", "my.tool v2"),
                         "mcp__srv__my_tool_v2")
        name = sanitize_tool_name("srv", "x" * 100)
        self.assertLessEqual(len(name), 64)
        self.assertTrue(name.startswith("mcp__srv__"))
        self.assertEqual(sanitize_tool_name("srv", "..."),
                         "mcp__srv__tool")


class TestLoadMcpTools(unittest.TestCase):
    def setUp(self):
        from tools import mcp_runtime
        mcp_runtime.reset_cache()
        FakeClient.FAKE_TOOLS = {}
        FakeClient.FAKE_ERRORS = {}

    def test_unreachable_server_degrades(self):
        from tools.mcp_runtime import load_mcp_tools
        cfg = {"servers": [
            {"name": "dead", "transport": "sse",
             "url": "https://127.0.0.1:9/sse"}]}
        with fresh_tenant_data():
            _write_config("demo", cfg)
            tools, failures = load_mcp_tools("demo",
                                             client_factory=FakeClient)
            # 假客户端没配 dead 的工具，返回空列表——但 load 本身不炸
            self.assertEqual(tools, [])
            # 真实不可达时 adapter 抛连接错，原因应是“连接不上服务器”
            FakeClient.FAKE_ERRORS = {
                "dead": ConnectionError("connection refused")}
            from tools import mcp_runtime
            mcp_runtime.reset_cache()
            tools, failures = load_mcp_tools("demo",
                                             client_factory=FakeClient)
            self.assertEqual(tools, [])
            self.assertEqual(len(failures), 1)
            self.assertEqual(failures[0][0], "dead")
            self.assertIn("连接不上", failures[0][1])

    def test_mixed_good_and_bad_servers(self):
        from tools.mcp_runtime import load_mcp_tools
        FakeClient.FAKE_TOOLS = {"good": [FakeTool("add")]}
        FakeClient.FAKE_ERRORS = {"bad": ConnectionError("refused")}
        cfg = {"servers": [
            {"name": "good", "transport": "sse",
             "url": "https://good/sse"},
            {"name": "bad", "transport": "sse",
             "url": "https://bad/sse"},
        ]}
        with fresh_tenant_data():
            _write_config("demo", cfg)
            tools, failures = load_mcp_tools("demo",
                                             client_factory=FakeClient)
            self.assertEqual([t.name for t in tools],
                             ["mcp__good__add"])
            self.assertEqual(len(failures), 1)
            self.assertEqual(failures[0][0], "bad")

    def test_name_collision_skipped(self):
        from tools.mcp_runtime import load_mcp_tools
        FakeClient.FAKE_TOOLS = {"s": [FakeTool("a.b"), FakeTool("a_b")]}
        cfg = {"servers": [{"name": "s", "transport": "sse",
                            "url": "https://x/sse"}]}
        with fresh_tenant_data():
            _write_config("demo", cfg)
            tools, failures = load_mcp_tools("demo",
                                             client_factory=FakeClient)
            self.assertEqual(len(tools), 1)
            self.assertTrue(any("冲突" in r for _n, r in failures))

    def test_tool_cap(self):
        from tools.mcp_runtime import MAX_TOOLS, load_mcp_tools
        FakeClient.FAKE_TOOLS = {
            "s": [FakeTool(f"t{i}") for i in range(MAX_TOOLS + 10)]}
        cfg = {"servers": [{"name": "s", "transport": "sse",
                            "url": "https://x/sse"}]}
        with fresh_tenant_data():
            _write_config("demo", cfg)
            tools, failures = load_mcp_tools("demo",
                                             client_factory=FakeClient)
            self.assertEqual(len(tools), MAX_TOOLS)
            self.assertTrue(any(str(MAX_TOOLS) in r
                                for _n, r in failures))

    def test_cache_by_mtime(self):
        from tools import mcp_runtime
        FakeClient.FAKE_TOOLS = {"s": [FakeTool("add")]}
        cfg = {"servers": [{"name": "s", "transport": "sse",
                            "url": "https://x/sse"}]}
        with fresh_tenant_data():
            _write_config("demo", cfg)
            tools1, _ = mcp_runtime.load_mcp_tools(
                "demo", client_factory=FakeClient)
            tools2, _ = mcp_runtime.load_mcp_tools(
                "demo", client_factory=FakeClient)
            self.assertIs(tools1, tools2)
            # 配置变了（mtime 变了）就重新加载
            FakeClient.FAKE_TOOLS = {"s": [FakeTool("add"),
                                           FakeTool("echo")]}
            _write_config("demo", cfg)
            tools3, _ = mcp_runtime.load_mcp_tools(
                "demo", client_factory=FakeClient)
            self.assertEqual(len(tools3), 2)


class TestRunAsyncAndNormalize(unittest.TestCase):
    def test_run_async_plain(self):
        from tools.mcp_runtime import _run_async

        async def coro():
            return 42

        self.assertEqual(_run_async(coro(), 5), 42)

    def test_run_async_timeout(self):
        from tools.mcp_runtime import _run_async

        async def slow():
            await asyncio.sleep(10)
            return 1

        with self.assertRaises(TimeoutError):
            _run_async(slow(), 0.2)

    def test_run_async_inside_running_loop(self):
        from tools.mcp_runtime import _run_async

        async def outer():
            async def inner():
                return "from-thread"
            return _run_async(inner(), 5)

        self.assertEqual(asyncio.run(outer()), "from-thread")

    def test_normalize_result(self):
        from tools.mcp_runtime import _normalize_result
        self.assertEqual(_normalize_result("hello"), "hello")
        self.assertEqual(_normalize_result(
            [{"type": "text", "text": "5"}, {"type": "text", "text": "!"}]),
            "5\n!")
        self.assertEqual(_normalize_result(([{"type": "text", "text": "x"}],
                                            None)), "x")
        self.assertEqual(_normalize_result({"text": "y"}), "y")
        self.assertEqual(_normalize_result(None), "（MCP 工具没有返回内容）")
        self.assertEqual(_normalize_result(""), "（MCP 工具没有返回内容）")
        self.assertIn("42", _normalize_result({"answer": 42}))

    def test_run_mcp_tool_sync_success(self):
        from tools.mcp_runtime import run_mcp_tool_sync
        tool = FakeTool("add", result=[{"type": "text", "text": "42"}])
        self.assertEqual(run_mcp_tool_sync(tool, {"a": 17, "b": 25}),
                         "42")
        self.assertEqual(tool.calls, [{"a": 17, "b": 25}])

    def test_run_mcp_tool_sync_propagates_error(self):
        from tools.mcp_runtime import run_mcp_tool_sync
        tool = FakeTool("boom", fail=RuntimeError("server blew up"))
        with self.assertRaises(RuntimeError):
            run_mcp_tool_sync(tool, {})


if __name__ == "__main__":
    unittest.main()
