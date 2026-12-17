"""网络授权人在回路（integration）：HTTP 审批接口 + ChatService 流式事件。

agent 真起 127.0.0.1 随机端口测 /api/network/approvals/<id> 与
/api/network/allowlist；ChatService 用假图验证流式请求下发
approval_request 事件、等用户决定后图继续、非流式不阻塞直接拒绝。
不调真模型、不联网、不碰项目 data/。
"""
import http.client
import json
import threading
import unittest
from http.server import ThreadingHTTPServer

from langchain_core.messages import AIMessage

from tests.helpers import fresh_tenant_data, make_token
from agent.tenant import tenant_dirs
import agent.server as server_mod
from app.chat_service import ChatService
from app.network_service import NetworkService
from security import approvals
from store import network_permissions


class TestNetworkApprovalHttp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._ctx = fresh_tenant_data()
        cls._ctx.__enter__()
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), server_mod.Handler)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever,
                         daemon=True).start()
        cls.demo_token = make_token("demo")
        cls.other_token = make_token("tenant-a")

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls._ctx.__exit__(None, None, None)

    def setUp(self):
        approvals.clear_pending()
        _ws, db_path, _ = tenant_dirs("demo")
        path = db_path.parent / "network_permissions.json"
        if path.exists():
            path.unlink()

    def tearDown(self):
        approvals.clear_pending()

    def _req(self, method, path, token="USE_DEMO", body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {}
        if token == "USE_DEMO":
            token = self.demo_token
        if token:
            headers["X-Tenant-Token"] = token
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode()
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(data))
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = None
        return resp.status, parsed

    def test_approval_endpoint_requires_login(self):
        snap = approvals.open_request("demo", ["pypi.org"])
        status, data = self._req(
            "POST", f"/api/network/approvals/{snap['id']}", token=None,
            body={"decision": "once"})
        self.assertEqual(status, 401)
        self.assertEqual(data["error"]["code"], "unauthenticated")

    def test_approval_endpoint_bad_decision_400(self):
        snap = approvals.open_request("demo", ["pypi.org"])
        status, data = self._req(
            "POST", f"/api/network/approvals/{snap['id']}",
            body={"decision": "always"})
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "bad_request")
        # 请求仍挂着
        self.assertEqual(len(approvals.pending_requests()), 1)

    def test_unknown_approval_404(self):
        status, data = self._req(
            "POST", "/api/network/approvals/nope",
            body={"decision": "once"})
        self.assertEqual(status, 404)
        self.assertEqual(data["error"]["code"], "not_found")

    def test_resolve_permanent_persists_and_second_time_404(self):
        snap = approvals.open_request("demo", ["pypi.org"])
        status, data = self._req(
            "POST", f"/api/network/approvals/{snap['id']}",
            body={"decision": "permanent"})
        self.assertEqual(status, 200)
        self.assertEqual(data, {
            "ok": True, "request_id": snap["id"],
            "domains": ["pypi.org"], "decision": "permanent",
            "permanent": True})
        self.assertTrue(network_permissions.is_allowed("demo", "pypi.org"))
        status, data = self._req("GET", "/api/network/allowlist")
        self.assertEqual(status, 200)
        self.assertEqual(data, {"domains": ["pypi.org"]})
        # 同 id 再点一次是 404
        status, data = self._req(
            "POST", f"/api/network/approvals/{snap['id']}",
            body={"decision": "once"})
        self.assertEqual(status, 404)

    def test_resolve_once_does_not_persist(self):
        snap = approvals.open_request("demo", ["pypi.org"])
        status, data = self._req(
            "POST", f"/api/network/approvals/{snap['id']}",
            body={"decision": "once"})
        self.assertEqual(status, 200)
        self.assertFalse(data["permanent"])
        self.assertEqual(network_permissions.list_allowed("demo"), set())

    def test_allowlist_requires_login_and_empty_by_default(self):
        status, data = self._req("GET", "/api/network/allowlist", token=None)
        self.assertEqual(status, 401)
        status, data = self._req("GET", "/api/network/allowlist")
        self.assertEqual(status, 200)
        self.assertEqual(data, {"domains": []})
        status, data = self._req(
            "GET", "/api/network/allowlist", token=self.other_token)
        self.assertEqual(status, 401)


class _ApprovalStreamGraph:
    """假图：在 pump 线程里发审批请求，等决定后继续产出 updates。"""

    def __init__(self):
        self.decisions = []
        self.ctx_seen = False

    def stream(self, initial_state, config=None, stream_mode=None):
        ctx = approvals.current_context()
        self.ctx_seen = ctx is not None
        decision = ctx.request_network(["pypi.org"])
        self.decisions.append(decision)
        yield ("updates", {"recall_memory": {"due_notifications": []}})
        yield ("updates", {"llm": {"messages": []}})
        yield ("updates", {"save_memory": {}})


class TestChatStreamApproval(unittest.TestCase):
    def setUp(self):
        self._ctx = fresh_tenant_data()
        self._ctx.__enter__()
        approvals.clear_pending()

    def tearDown(self):
        approvals.clear_pending()
        self._ctx.__exit__(None, None, None)

    def test_stream_yields_approval_and_continues_after_decision(self):
        graph = _ApprovalStreamGraph()
        service = ChatService(graph_builder=lambda tenant: graph)
        got = []
        for ev in service.chat_stream("demo", "帮我 pip 下载一个包"):
            got.append(ev)
            if ev.get("type") == "approval_request":
                self.assertEqual(ev["domains"], ["pypi.org"])
                self.assertEqual(ev["tool"], "exec")
                self.assertIn("request_id", ev)
                snap = NetworkService().resolve_approval(
                    ev["request_id"], "once", "demo")
                self.assertIsNotNone(snap)
        kinds = [e["type"] for e in got]
        self.assertEqual(kinds[0], "status")
        self.assertIn("approval_request", kinds)
        self.assertLess(kinds.index("approval_request"), kinds.index("done"))
        self.assertEqual(kinds[-1], "done")
        self.assertEqual(graph.decisions, ["once"])
        self.assertTrue(graph.ctx_seen)
        self.assertEqual(network_permissions.list_allowed("demo"), set())

    def test_non_stream_chat_gets_non_interactive_without_hanging(self):
        class _NonInteractiveGraph:
            def invoke(self, initial_state, config=None):
                ctx = approvals.current_context()
                decision = ctx.request_network(["pypi.org"])
                return {
                    "messages": [AIMessage(content="授权状态：" + decision)],
                    "due_notifications": [],
                }

        service = ChatService(
            graph_builder=lambda tenant: _NonInteractiveGraph())
        result = service.chat("demo", "帮我下载")
        self.assertIn("non_interactive", result["reply"])
        self.assertEqual(approvals.pending_requests(), [])


if __name__ == "__main__":
    unittest.main()
