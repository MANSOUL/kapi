"""聊天历史（2026-11-30）：刷新后消息还在。

- get_history 读 chat_log 尾部，按时间顺序返回一问一答；
- 含已归档的行也返回（归档只是折进摘要，不是删除）；
- limit 默认 100、上限 200，非法值回退到默认，0 夹到 1；
- 空库返回 []，不抛异常。
- 模型失败的一轮：用户提问仍进 chat_log（只有 user 行），刷新后
  提问不消失；重复失败不重复记（2026-11-30 的 400 那轮就是例子：
  “穿越到古代”那句只进了 checkpoint，没进 chat_log）。
"""
import unittest
from datetime import datetime, timezone
from unittest import mock

from tests.helpers import fresh_tenant_data
import app.chat_service as chat_service_mod
from app.chat_service import ChatService, get_history
from agent.tenant import tenant_db
from store import create_store


class _FailingGraph:
    """invoke / stream 都立刻抛错的假图（模拟模型 400/闪断）。"""

    def invoke(self, initial_state, config=None):
        raise RuntimeError("模型调用失败：400")

    def stream(self, initial_state, config=None, stream_mode=None):
        raise RuntimeError("模型调用失败：400")
        yield  # noqa: unreachable - 让它成为生成器函数


def _seed(tenant, pairs):
    now = datetime.now(timezone.utc).isoformat()
    with tenant_db(tenant) as conn:
        store = create_store(conn)
        for user_text, reply_text in pairs:
            store.append_chat(now, "user", user_text)
            store.append_chat(now, "assistant", reply_text)


class TestGetHistory(unittest.TestCase):
    def test_returns_tail_in_order(self):
        with fresh_tenant_data():
            _seed("demo", [(f"问{i}", f"答{i}") for i in range(5)])
            msgs = get_history("demo", limit=4)
            self.assertEqual(
                [(m["role"], m["content"]) for m in msgs],
                [("user", "问3"), ("assistant", "答3"),
                 ("user", "问4"), ("assistant", "答4")])

    def test_includes_archived_rows(self):
        with fresh_tenant_data():
            _seed("demo", [("问0", "答0"), ("问1", "答1")])
            with tenant_db("demo") as conn:
                store = create_store(conn)
                rows = store.list_all_chat_rows()
                store.archive_turns([rows[0][0], rows[1][0]], rows[1][1])
            msgs = get_history("demo")
            self.assertEqual(len(msgs), 4)
            self.assertEqual(msgs[0]["content"], "问0")

    def test_empty_store_returns_empty(self):
        with fresh_tenant_data():
            self.assertEqual(get_history("demo"), [])

    def test_limit_clamped_and_fallback(self):
        with fresh_tenant_data():
            _seed("demo", [("问", "答")] * 3)
            self.assertEqual(len(get_history("demo", limit=999)), 6)
            self.assertEqual(len(get_history("demo", limit=0)), 1)
            self.assertEqual(len(get_history("demo", limit="abc")), 6)
            self.assertEqual(len(get_history("demo", limit=None)), 6)


class TestFailedTurnKeepsQuestion(unittest.TestCase):
    def test_chat_failure_records_user_message(self):
        with fresh_tenant_data():
            with mock.patch.object(chat_service_mod, "has_api_key",
                                   return_value=True):
                svc = ChatService(graph_builder=lambda tenant: _FailingGraph())
                with self.assertRaises(RuntimeError):
                    svc.chat("demo", "如果穿越到了古代，古人能听懂我说话吗")
            msgs = get_history("demo")
            self.assertEqual([(m["role"], m["content"]) for m in msgs],
                             [("user", "如果穿越到了古代，古人能听懂我说话吗")])

    def test_repeat_failure_does_not_duplicate(self):
        with fresh_tenant_data():
            with mock.patch.object(chat_service_mod, "has_api_key",
                                   return_value=True):
                svc = ChatService(graph_builder=lambda tenant: _FailingGraph())
                for _ in range(2):
                    with self.assertRaises(RuntimeError):
                        svc.chat("demo", "同一句问两遍")
            self.assertEqual(len(get_history("demo")), 1)

    def test_stream_failure_records_user_message(self):
        with fresh_tenant_data():
            with mock.patch.object(chat_service_mod, "has_api_key",
                                   return_value=True):
                svc = ChatService(graph_builder=lambda tenant: _FailingGraph())
                events = list(svc.chat_stream("demo", "流式也失败"))
            self.assertEqual(events[-1]["type"], "error")
            msgs = get_history("demo")
            self.assertEqual([(m["role"], m["content"]) for m in msgs],
                             [("user", "流式也失败")])
