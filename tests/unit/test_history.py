"""聊天历史（2026-11-30）：刷新后消息还在。

- get_history 读 chat_log 尾部，按时间顺序返回一问一答；
- 含已归档的行也返回（归档只是折进摘要，不是删除）；
- limit 默认 100、上限 200，非法值回退到默认，0 夹到 1；
- 空库返回 []，不抛异常。
"""
import unittest
from datetime import datetime, timezone

from tests.helpers import fresh_tenant_data
from app.chat_service import get_history
from agent.tenant import tenant_db
from store import create_store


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
