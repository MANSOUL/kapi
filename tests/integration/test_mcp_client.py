"""MCP 客户端集成测试：用真实的 FastMCP 服务器（streamable HTTP /
SSE / stdio 各一个），走真实的 MultiServerMCPClient 列工具、调工具。

只连 127.0.0.1 和本地子进程，不碰外网。注意：本机有代理环境变量，
httpx 读到会把本地请求也送代理——setUp 里先把代理变量清掉。
"""
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import fresh_tenant_data

_PROXY_KEYS = ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy",
               "ALL_PROXY", "all_proxy")


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _wait_port(port, timeout=15):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            s = socket.create_connection(("127.0.0.1", port), timeout=0.5)
            s.close()
            return True
        except OSError:
            time.sleep(0.2)
    return False


def _write_config(tenant, data):
    from agent.tenant import tenant_dirs
    workspace, _, _ = tenant_dirs(tenant)
    path = workspace / "mcp_servers.json"
    path.write_text(json.dumps(data, ensure_ascii=False),
                    encoding="utf-8")
    return path


def _make_server_app(name):
    from mcp.server.fastmcp import FastMCP
    mcp = FastMCP(name)

    @mcp.tool()
    def add(a: int, b: int) -> int:
        """Add two numbers."""
        return a + b

    @mcp.tool()
    def echo(text: str) -> str:
        """Echo text back."""
        return f"echo:{text}"

    return mcp


def _serve_http(mcp, port):
    mcp.settings.host = "127.0.0.1"
    mcp.settings.port = port
    mcp.run(transport="streamable-http")


def _serve_sse(mcp, port):
    mcp.settings.host = "127.0.0.1"
    mcp.settings.port = port
    mcp.run(transport="sse")


_STDIO_SERVER = '''\
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("local")


@mcp.tool()
def multiply(a: int, b: int) -> int:
    """Multiply two numbers."""
    return a * b


if __name__ == "__main__":
    mcp.run(transport="stdio")
'''


class TestMcpClientIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # 代理变量会让 httpx 把 127.0.0.1 也送代理，先清掉。
        cls._env_patch = mock.patch.dict(
            os.environ,
            {k: "" for k in _PROXY_KEYS} |
            {"NO_PROXY": "127.0.0.1,localhost",
             "no_proxy": "127.0.0.1,localhost"})
        cls._env_patch.start()
        cls.http_port = _free_port()
        cls.sse_port = _free_port()
        cls._http_thread = threading.Thread(
            target=_serve_http,
            args=(_make_server_app("probe"), cls.http_port), daemon=True)
        cls._http_thread.start()
        cls._sse_thread = threading.Thread(
            target=_serve_sse,
            args=(_make_server_app("probe-sse"), cls.sse_port), daemon=True)
        cls._sse_thread.start()
        assert _wait_port(cls.http_port), "streamable-http 服务器没起来"
        assert _wait_port(cls.sse_port), "SSE 服务器没起来"
        cls._tmp = tempfile.TemporaryDirectory(prefix="mcp-stdio-")
        cls.stdio_path = str(
            Path(cls._tmp.name) / "stdio_server.py")
        Path(cls.stdio_path).write_text(_STDIO_SERVER, encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()
        cls._env_patch.stop()

    def setUp(self):
        from tools import mcp_runtime
        mcp_runtime.reset_cache()

    def test_streamable_http_list_and_call(self):
        from tools.mcp_runtime import load_mcp_tools, run_mcp_tool_sync
        cfg = {"servers": [{"name": "probe", "transport": "streamable-http",
                            "url": f"http://127.0.0.1:{self.http_port}/mcp"}]}
        with fresh_tenant_data():
            _write_config("demo", cfg)
            tools, failures = load_mcp_tools("demo")
            self.assertEqual(failures, [])
            names = sorted(t.name for t in tools)
            self.assertEqual(names,
                             ["mcp__probe__add", "mcp__probe__echo"])
            by_name = {t.name: t for t in tools}
            self.assertEqual(
                run_mcp_tool_sync(by_name["mcp__probe__add"],
                                  {"a": 17, "b": 25}), "42")
            self.assertEqual(
                run_mcp_tool_sync(by_name["mcp__probe__echo"],
                                  {"text": "hi"}), "echo:hi")

    def test_sse_list_and_call(self):
        from tools.mcp_runtime import load_mcp_tools, run_mcp_tool_sync
        cfg = {"servers": [{"name": "probe-sse", "transport": "sse",
                            "url": f"http://127.0.0.1:{self.sse_port}/sse"}]}
        with fresh_tenant_data():
            _write_config("demo", cfg)
            tools, failures = load_mcp_tools("demo")
            self.assertEqual(failures, [])
            self.assertEqual(sorted(t.name for t in tools),
                             ["mcp__probe-sse__add", "mcp__probe-sse__echo"])
            by_name = {t.name: t for t in tools}
            self.assertEqual(
                run_mcp_tool_sync(by_name["mcp__probe-sse__add"],
                                  {"a": 3, "b": 4}), "7")

    def test_stdio_list_and_call(self):
        from tools.mcp_runtime import load_mcp_tools, run_mcp_tool_sync
        cfg = {"servers": [{"name": "local", "transport": "stdio",
                            "command": sys.executable,
                            "args": [self.stdio_path]}]}
        with fresh_tenant_data():
            _write_config("demo", cfg)
            tools, failures = load_mcp_tools("demo")
            self.assertEqual(failures, [])
            self.assertEqual([t.name for t in tools],
                             ["mcp__local__multiply"])
            self.assertEqual(
                run_mcp_tool_sync(tools[0], {"a": 6, "b": 7}), "42")

    def test_unreachable_server_does_not_break_load(self):
        from tools.mcp_runtime import last_failures, load_mcp_tools
        dead_port = _free_port()  # 没人监听的端口
        cfg = {"servers": [
            {"name": "probe", "transport": "streamable-http",
             "url": f"http://127.0.0.1:{self.http_port}/mcp"},
            {"name": "dead", "transport": "streamable-http",
             "url": f"http://127.0.0.1:{dead_port}/mcp"},
        ]}
        with fresh_tenant_data():
            _write_config("demo", cfg)
            tools, failures = load_mcp_tools("demo")
            self.assertEqual(sorted(t.name for t in tools),
                             ["mcp__probe__add", "mcp__probe__echo"])
            self.assertEqual(len(failures), 1)
            self.assertEqual(failures[0][0], "dead")
            self.assertIn("连接不上", failures[0][1])
            self.assertEqual(last_failures("demo"), failures)


if __name__ == "__main__":
    unittest.main()
