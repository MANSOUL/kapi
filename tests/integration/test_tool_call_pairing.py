"""工具调用配对（integration）：上限收尾 + 中断历史修复。

2026-11-30 郴州 PPT 线上故障：做 PPT 那轮用了 read → write →
exec 三轮工具调用，服务器 .env 的 MAX_TOOL_ROUNDS=3，到上限进
final_llm 时最后一条 AIMessage 带 tool_calls、后面没有
ToolMessage，DeepSeek 直接 400；而且这条没结果的调用被
checkpointer 存下来，之后每一轮都 400，会话卡死。

这里用一个像 DeepSeek 一样校验配对的假模型复现：旧代码下这两
个测试都会报 400，新代码下都通过。
"""
import os
import unittest
from datetime import datetime, timezone
from unittest import mock

from tests.helpers import fresh_tenant_data
import model.client as client_mod
from agent.tenant import checkpoint_db_path
from app.chat_service import ChatService
from infra import checkpoints as checkpoints_mod
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.checkpoint.base.id import uuid6
from session.session import SessionManager


class _ValidatingFakeLLM:
    """像 DeepSeek 一样校验：每个 tool_call 后面必须有对应的
    tool 结果，否则报 400。没 ToolMessage 的历史返回一个工具
    调用，有了就直接答——正好走完“调工具 → 收尾”两轮。"""

    def __init__(self, *args, **kwargs):
        pass

    def bind_tools(self, tools):
        return self

    def invoke(self, messages):
        answered = {m.tool_call_id for m in messages
                    if isinstance(m, ToolMessage)}
        for m in messages:
            for tc in getattr(m, "tool_calls", None) or []:
                if tc.get("id") not in answered:
                    raise RuntimeError(
                        "Error code: 400 - An assistant message with "
                        "'tool_calls' must be followed by tool messages "
                        "responding to each 'tool_call_id'.")
        if any(isinstance(m, ToolMessage) for m in messages):
            return AIMessage(content="做完了。")
        return AIMessage(content="", tool_calls=[
            {"name": "read", "args": {"path": "x.txt"}, "id": "c1",
             "type": "tool_call"}])


class _PairingCase(unittest.TestCase):
    def setUp(self):
        self._ctx = fresh_tenant_data()
        self._ctx.__enter__()
        self._llm = mock.patch.object(
            client_mod, "ChatDeepSeek", _ValidatingFakeLLM)
        self._llm.start()
        self.manager = SessionManager()

    def tearDown(self):
        self._llm.stop()
        self._ctx.__exit__(None, None, None)


class TestCapPath(_PairingCase):
    """轮数到上限：final_llm 收到的是配对的历史，不再 400。"""

    def test_cap_round_completes_without_400(self):
        service = ChatService(session_manager=self.manager)
        # 服务器 .env 的 MAX_TOOL_ROUNDS=3 是故障时的值；这里用 1
        # 让第一轮工具调用就撞上限，复现同一条路。
        with mock.patch.dict(os.environ, {"MAX_TOOL_ROUNDS": "1"}):
            result = service.chat("demo", "查一下")
        self.assertEqual(result["reply"], "做完了。")


class TestInterruptedHistory(_PairingCase):
    """上一轮被中断留下的 tool_calls，下一轮自动修好。"""

    def test_dangling_call_is_healed_on_next_turn(self):
        service = ChatService(session_manager=self.manager)
        service.chat("demo", "查一下")
        # 在 checkpoint 末尾追加一条没结果的 tool_calls，
        # 模拟上一轮在工具节点前被中断（超时/刷新/崩溃）。
        saver = checkpoints_mod.get_checkpointer(
            checkpoint_db_path("demo"))
        tup = saver.get_tuple(
            checkpoints_mod.thread_config("default"))
        ck = dict(tup.checkpoint)
        cv = dict(ck["channel_values"])
        msgs = list(cv["messages"])
        msgs.append(AIMessage(content="", tool_calls=[
            {"name": "read", "args": {"path": "x.txt"}, "id": "c9",
             "type": "tool_call"}]))
        cv["messages"] = msgs
        ck["channel_values"] = cv
        # 新 checkpoint 的 id 必须用 langgraph 自己的 uuid6（时间有序）：
        # get_tuple 取的是 checkpoint_id 字符串最大的那一行，随机
        # uuid4 可能比上一行小，写进去也读不到（2026-11-30 线上
        # heal 时实测踩过这个坑）。
        ck["id"] = str(uuid6())
        ck["ts"] = datetime.now(timezone.utc).isoformat()
        # channel_versions / versions_seen 是 langgraph 的复合版本串
        # （不是整数），原样保留：put() 只把整个 checkpoint 字典
        # 原样存下来，新版本由下一轮图执行自己写。
        # metadata 必须带 step（Pregel 恢复时读它，不带会 KeyError）：
        # 从原 checkpoint 的 metadata 复制一份，step +1。
        meta = dict(tup.metadata or {})
        meta["step"] = meta.get("step", 0) + 1
        meta["source"] = "manual-heal"
        saver.put({"configurable": {
            "thread_id": "default", "checkpoint_ns": "",
            "checkpoint_id": tup.checkpoint["id"]}}, ck, meta, {})
        checkpoints_mod.close_checkpointer(saver)
        # 下一轮：call_llm 先修历史再调模型，不再 400。
        result = service.chat("demo", "继续")
        self.assertEqual(result["reply"], "做完了。")


if __name__ == "__main__":
    unittest.main()
