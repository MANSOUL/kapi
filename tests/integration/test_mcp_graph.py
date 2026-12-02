"""MCP 图级集成测试：走真实的 ChatService + 假模型 + 真实 FastMCP
服务器，验证 MCP 工具从建图、绑给模型、执行、返回结果整条路，
以及坏服务器不破坏会话、配置改动下一轮生效。

只连 127.0.0.1 和本地子进程，不碰外网；代理变量先清掉（见
test_mcp_client.py 的说明）。
"""
import json
import os
import socket
import threading
import time
import unittest
from unittest import mock

from langchain_core.messages import AIMessage, SystemMessage, ToolMessage

import model.client as client_mod
from session.session import SessionManager
from tests.helpers import fresh_tenant_data
from tests.integration.test_mcp_client import (
    _PROXY_KEYS, _free_port, _make_server_app, _serve_http, _wait_port,
    _write_config,
)


class _McpFakeLLM:
    """假模型：绑了哪个 MCP 工具就调哪个（add 固定算 17+25）；
    拿到工具结果就把结果原样回显进回答。没有 MCP 工具就直接回答。
    system_prompts 记下来，供断言失败提示里有没有 MCP 故障说明。
    """
    bound_tools = []
    system_prompts = []

    def __init__(self, *args, **kwargs):
        pass

    def bind_tools(self, tools):
        type(self).bound_tools = list(tools)
        return self

    def invoke(self, messages):
        for m in messages:
            if isinstance(m, SystemMessage):
                type(self).system_prompts.append(m.content or "")
        # 只看最后一轮用户消息之后的工具结果——历史里的 ToolMessage
        # 是上一轮的，不能当成这一轮刚拿到的结果（否则第二轮永远
        # 不会再调工具）。
        from langchain_core.messages import HumanMessage
        last_user = max(
            (i for i, m in enumerate(messages)
             if isinstance(m, HumanMessage)),
            default=-1)
        tool_msgs = [m for m in messages[last_user + 1:]
                     if isinstance(m, ToolMessage)]
        if tool_msgs:
            return AIMessage(
                content=f"工具返回：{tool_msgs[-1].content}")
        mcp_tools = [t for t in type(self).bound_tools
                     if t.name.startswith("mcp__")]
        if not mcp_tools:
            return AIMessage(content="没有 MCP 工具，直接回答。")
        tool = mcp_tools[0]
        return AIMessage(content="", tool_calls=[
            {"name": tool.name, "args": {"a": 17, "b": 25},
             "id": "c1", "type": "tool_call"}])


class TestMcpGraph(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._env_patch = mock.patch.dict(
            os.environ,
            {k: "" for k in _PROXY_KEYS} |
            {"NO_PROXY": "127.0.0.1,localhost",
             "no_proxy": "127.0.0.1,localhost"})
        cls._env_patch.start()
        cls.http_port = _free_port()
        cls.calls = []
        app = _make_server_app("probe")

        # 在工具里记一笔调用，证明服务端真的被调到了。
        orig_add = None
        cls._thread = threading.Thread(
            target=_serve_http, args=(app, cls.http_port), daemon=True)
        cls._thread.start()
        assert _wait_port(cls.http_port), "MCP 测试服务器没起来"

    @classmethod
    def tearDownClass(cls):
        cls._env_patch.stop()

    def setUp(self):
        self._ctx = fresh_tenant_data()
        self._ctx.__enter__()
        self._llm = mock.patch.object(client_mod, "ChatDeepSeek",
                                      _McpFakeLLM)
        self._llm.start()
        _McpFakeLLM.bound_tools = []
        _McpFakeLLM.system_prompts = []
        self.manager = SessionManager()
        from app.chat_service import ChatService
        self.service = ChatService(session_manager=self.manager)

    def tearDown(self):
        self._llm.stop()
        self._ctx.__exit__(None, None, None)

    def test_mcp_tool_called_through_chat(self):
        """真图 + 假模型调 MCP 工具：17+25=42 回到回答里。"""
        cfg = {"servers": [{"name": "probe", "transport": "streamable-http",
                            "url": f"http://127.0.0.1:{self.http_port}/mcp"}]}
        _write_config("demo", cfg)
        result = self.service.chat("demo", "用 MCP 算一下 17+25")
        self.assertIn("42", result["reply"])
        self.assertTrue(any(
            e["type"] == "tool_call"
            and e["name"] == "mcp__probe__add"
            for e in result["events"]))

    def test_dead_server_session_still_works_and_reports(self):
        """坏服务器：会话照常，系统提示里有一句故障说明，模型没拿到
        坏服务器的工具。"""
        dead_port = _free_port()
        cfg = {"servers": [{"name": "dead", "transport": "streamable-http",
                            "url": f"http://127.0.0.1:{dead_port}/mcp"}]}
        _write_config("demo", cfg)
        result = self.service.chat("demo", "你好")
        self.assertEqual(result["reply"], "没有 MCP 工具，直接回答。")
        self.assertTrue(any("MCP 服务器故障" in p
                            for p in _McpFakeLLM.system_prompts))
        self.assertTrue(any("dead" in p
                            for p in _McpFakeLLM.system_prompts))

    def test_config_change_reloads_graph_next_turn(self):
        """第一轮只接了 probe，第二轮配置改成 probe2（同个服务器，
        换名字），新工具下一轮就能调——图是按 mtime 丢掉重建的。"""
        cfg1 = {"servers": [{"name": "probe",
                             "transport": "streamable-http",
                             "url": f"http://127.0.0.1:{self.http_port}/mcp"}]}
        _write_config("demo", cfg1)
        r1 = self.service.chat("demo", "用 MCP 算一下 17+25")
        self.assertIn("42", r1["reply"])
        cfg2 = {"servers": [{"name": "probe2",
                             "transport": "streamable-http",
                             "url": f"http://127.0.0.1:{self.http_port}/mcp"}]}
        _write_config("demo", cfg2)
        # mtime 可能落在同一秒，显式改一下保证刷新逻辑被触发。
        path = _write_config("demo", cfg2)
        os.utime(path, (time.time() + 2, time.time() + 2))
        r2 = self.service.chat("demo", "再算一次 17+25")
        self.assertIn("42", r2["reply"])
        self.assertTrue(any(
            e["type"] == "tool_call"
            and e["name"] == "mcp__probe2__add"
            for e in r2["events"]))


if __name__ == "__main__":
    unittest.main()
