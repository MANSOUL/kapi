"""人在回路网络授权（unit）：审批上下文、服务编排、exec 工具、SSE 事件管道。

不真起 Docker：mock tools.definitions.sandbox.sandbox_run，只验证授权
决定（once/permanent/deny/timeout）和传给沙箱的 allowed_domains。
"""
import queue
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import fresh_tenant_data
from agent.tools import make_tools
from app.network_service import NetworkService
from loop.config import AgentLoopConfig
from loop.loop import stream_graph
from security import approvals
import tools.definitions.sandbox as sandbox_def
from store import network_permissions


class _Base(unittest.TestCase):
    def setUp(self):
        self._ctx = fresh_tenant_data()
        self._ctx.__enter__()
        approvals.clear_pending()
        self.tools = {t.name: t for t in make_tools("demo")}

    def tearDown(self):
        approvals.clear_pending()
        self._ctx.__exit__(None, None, None)

    def _run_exec_with_approval(self, args, decision, timeout=5):
        ctx = approvals.ApprovalContext("demo", interactive=True,
                                       timeout_seconds=timeout)
        events = queue.Queue()
        ctx.set_event_sink(events.put)
        box = {}

        def target():
            token = approvals.set_current_context(ctx)
            try:
                box["out"] = self.tools["exec"].invoke(args)
            except Exception as e:  # noqa: BLE001 - 测试里记下异常
                box["err"] = e
            finally:
                approvals.reset_current_context(token)

        th = threading.Thread(target=target, daemon=True)
        th.start()
        ev = events.get(timeout=5)
        self.assertEqual(ev["type"], "approval_request")
        resolved = NetworkService().resolve_approval(
            ev["request_id"], decision, "demo")
        th.join(timeout=5)
        self.assertFalse(th.is_alive(), "工具线程应已唤醒")
        if "err" in box:
            raise box["err"]
        return box["out"], ev, resolved


class TestApprovalBroker(unittest.TestCase):
    def setUp(self):
        approvals.clear_pending()

    def tearDown(self):
        approvals.clear_pending()

    def test_resolve_once_and_tenant_check(self):
        snap = approvals.open_request("demo", ["pypi.org"])
        self.assertIsNone(approvals.resolve_request(
            snap["id"], "once", tenant="tenant-a"))
        # 别的租户不能处理，请求还挂着
        self.assertEqual(len(approvals.pending_requests()), 1)
        got = approvals.resolve_request(snap["id"], "once", tenant="demo")
        self.assertEqual(got["domains"], ["pypi.org"])
        self.assertEqual(approvals.wait_for_decision(snap["id"], 1), "once")
        # 二次处理/未知 id
        self.assertIsNone(approvals.resolve_request(
            snap["id"], "deny", tenant="demo"))
        self.assertIsNone(approvals.resolve_request(
            "nope", "deny", tenant="demo"))
        with self.assertRaises(ValueError):
            approvals.resolve_request(snap["id"], "always", tenant="demo")

    def test_timeout_returns_timeout(self):
        snap = approvals.open_request("demo", ["pypi.org"],
                                      timeout_seconds=0.05)
        started = time.monotonic()
        decision = approvals.wait_for_decision(snap["id"], 0.05)
        self.assertEqual(decision, "timeout")
        self.assertLess(time.monotonic() - started, 2.0)
        self.assertEqual(approvals.pending_requests(), [])

    def test_non_interactive_context(self):
        ctx = approvals.ApprovalContext("demo", interactive=False)
        self.assertEqual(ctx.request_network(["pypi.org"]),
                         "non_interactive")


class TestNetworkService(unittest.TestCase):
    def setUp(self):
        self._ctx = fresh_tenant_data()
        self._ctx.__enter__()
        approvals.clear_pending()
        self.svc = NetworkService()

    def tearDown(self):
        approvals.clear_pending()
        self._ctx.__exit__(None, None, None)

    def test_no_domains_allowed_without_network(self):
        res = self.svc.authorize_exec("demo", "", None)
        self.assertTrue(res["ok"])
        self.assertEqual(res["domains"], [])
        self.assertEqual(res["reason"], "no_network")

    def test_invalid_domains_rejected(self):
        res = self.svc.authorize_exec("demo", "pypi.org, bad domain", None)
        self.assertFalse(res["ok"])
        self.assertEqual(res["reason"], "invalid_domains")
        self.assertIn("bad", res["message"])
        self.assertIn("domain", res["message"])

    def test_permanent_domains_skip_approval(self):
        network_permissions.add_allowed("demo", ["pypi.org"])
        res = self.svc.authorize_exec("demo", "pypi.org", None)
        self.assertTrue(res["ok"])
        self.assertEqual(res["reason"], "permanent")

    def test_non_interactive_rejected_with_message(self):
        res = self.svc.authorize_exec("demo", "pypi.org", None)
        self.assertFalse(res["ok"])
        self.assertEqual(res["reason"], "approval_required")
        self.assertIn("pypi.org", res["message"])
        self.assertIn("命令未执行", res["message"])

    def test_permanent_decision_persists(self):
        snap = approvals.open_request("demo", ["pypi.org"])
        got = self.svc.resolve_approval(snap["id"], "permanent", "demo")
        self.assertEqual(got["domains"], ["pypi.org"])
        self.assertTrue(network_permissions.is_allowed("demo", "pypi.org"))


class TestExecNetworkTool(_Base):
    def tearDown(self):
        super().tearDown()

    def test_no_domains_unchanged(self):
        with mock.patch.object(sandbox_def, "sandbox_run",
                               return_value=("hello", "docker")) as run:
            out = self.tools["exec"].invoke({"command": "echo hello"})
        self.assertIn("hello", out)
        run.assert_called_once()
        self.assertEqual(run.call_args.kwargs.get("allowed_domains"), None)

    def test_invalid_domain_does_not_run(self):
        with mock.patch.object(sandbox_def, "sandbox_run") as run:
            out = self.tools["exec"].invoke(
                {"command": "curl x", "domains": "bad domain"})
        self.assertIn("域名不合法", out)
        run.assert_not_called()

    def test_once_approval_runs_without_permanent_record(self):
        with mock.patch.object(sandbox_def, "sandbox_run",
                               return_value=("downloaded", "docker")) as run:
            out, ev, resolved = self._run_exec_with_approval(
                {"command": "pip download x",
                 "domains": "pypi.org, files.pythonhosted.org"},
                "once")
        self.assertEqual(ev["domains"], ["pypi.org", "files.pythonhosted.org"])
        self.assertEqual(resolved["domains"],
                         ["pypi.org", "files.pythonhosted.org"])
        self.assertIn("downloaded", out)
        self.assertEqual(run.call_args.kwargs.get("allowed_domains"),
                         ["pypi.org", "files.pythonhosted.org"])
        self.assertEqual(network_permissions.list_allowed("demo"), set())

    def test_permanent_approval_persists_and_next_call_no_prompt(self):
        with mock.patch.object(sandbox_def, "sandbox_run",
                               return_value=("ok", "docker")) as run:
            out, ev, _ = self._run_exec_with_approval(
                {"command": "curl https://pypi.org", "domains": "pypi.org"},
                "permanent")
            self.assertIn("ok", out)
            self.assertEqual(network_permissions.list_allowed("demo"),
                             {"pypi.org"})
            # 第二次不需要询问，直接放行
            out2 = self.tools["exec"].invoke(
                {"command": "curl https://pypi.org", "domains": "pypi.org"})
        self.assertIn("ok", out2)
        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args.kwargs.get("allowed_domains"),
                         ["pypi.org"])

    def test_partial_permanent_only_asks_missing(self):
        network_permissions.add_allowed("demo", ["pypi.org"])
        with mock.patch.object(sandbox_def, "sandbox_run",
                               return_value=("ok", "docker")):
            _out, ev, _ = self._run_exec_with_approval(
                {"command": "pip install x",
                 "domains": "pypi.org, files.pythonhosted.org"},
                "once")
        self.assertEqual(ev["domains"], ["files.pythonhosted.org"])

    def test_deny_does_not_run_and_says_denied(self):
        with mock.patch.object(sandbox_def, "sandbox_run") as run:
            out, ev, _ = self._run_exec_with_approval(
                {"command": "curl https://pypi.org", "domains": "pypi.org"},
                "deny")
        self.assertIn("用户拒绝", out)
        self.assertIn("命令未执行", out)
        run.assert_not_called()
        self.assertEqual(network_permissions.list_allowed("demo"), set())

    def test_timeout_does_not_run(self):
        ctx = approvals.ApprovalContext("demo", interactive=True,
                                       timeout_seconds=0.05)
        captured = {}

        def target():
            token = approvals.set_current_context(ctx)
            try:
                with mock.patch.object(sandbox_def, "sandbox_run") as run:
                    captured["out"] = self.tools["exec"].invoke(
                        {"command": "curl https://pypi.org",
                         "domains": "pypi.org"})
                    captured["called"] = run.called
            finally:
                approvals.reset_current_context(token)

        th = threading.Thread(target=target, daemon=True)
        th.start()
        th.join(timeout=5)
        self.assertFalse(th.is_alive())
        self.assertIn("超时", captured["out"])
        self.assertIn("命令未执行", captured["out"])
        self.assertFalse(captured["called"])

    def test_non_interactive_does_not_prompt_or_run(self):
        ctx = approvals.ApprovalContext("demo", interactive=False)
        token = approvals.set_current_context(ctx)
        try:
            with mock.patch.object(sandbox_def, "sandbox_run") as run:
                out = self.tools["exec"].invoke(
                    {"command": "curl https://pypi.org",
                     "domains": "pypi.org"})
        finally:
            approvals.reset_current_context(token)
        self.assertIn("需要用户授权", out)
        self.assertIn("命令未执行", out)
        run.assert_not_called()
        self.assertEqual(approvals.pending_requests(), [])


class _ApprovalGraph:
    """假图：在 pump 线程里发起审批请求，拿到决定后 yield 一条 updates。"""

    def stream(self, initial_state, config=None, stream_mode=None):
        ctx = approvals.current_context()
        self.ctx_seen = ctx is not None
        decision = ctx.request_network(["pypi.org"])
        yield ("updates", {"tools": {"decision": decision}})


class TestNetworkApprovalFrontend(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[2]

    def test_approval_card_and_buttons_in_both_pages(self):
        app_js = (self.ROOT / "web" / "app.js").read_text(encoding="utf-8")
        app_css = (self.ROOT / "web" / "app.css").read_text(
            encoding="utf-8")
        self.assertIn("approval_request", app_js)
        self.assertIn("/api/network/approvals/", app_js)
        self.assertIn("answerApproval", app_js)
        self.assertIn(".approval-card", app_css)
        self.assertIn(".approve-btn", app_css)
        for rel in ("agent/web/chat.html", "gateway/web/login.html"):
            html = (self.ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("approval-card", html, rel)
            self.assertIn("仅本次允许", html, rel)
            self.assertIn("永久允许", html, rel)
            self.assertIn("拒绝", html, rel)
            self.assertIn("answerApproval(a, 'once')", html, rel)
            self.assertIn("answerApproval(a, 'permanent')", html, rel)
            self.assertIn("answerApproval(a, 'deny')", html, rel)


class TestStreamGraphApproval(unittest.TestCase):
    def setUp(self):
        self._ctx = fresh_tenant_data()
        self._ctx.__enter__()
        approvals.clear_pending()

    def tearDown(self):
        approvals.clear_pending()
        self._ctx.__exit__(None, None, None)

    def test_approval_event_yielded_live_then_graph_continues(self):
        graph = _ApprovalGraph()
        ctx = approvals.ApprovalContext("demo", interactive=True,
                                       timeout_seconds=5)
        gen = stream_graph(
            graph, {}, AgentLoopConfig(timeout_seconds=10),
            approval_context=ctx)
        mode, event = next(gen)
        self.assertEqual(mode, "approval")
        self.assertEqual(event["type"], "approval_request")
        self.assertEqual(event["domains"], ["pypi.org"])
        self.assertEqual(len(approvals.pending_requests()), 1)
        NetworkService().resolve_approval(event["request_id"], "once",
                                          "demo")
        mode2, payload = next(gen)
        self.assertEqual(mode2, "updates")
        self.assertEqual(payload, {"tools": {"decision": "once"}})
        with self.assertRaises(StopIteration):
            next(gen)
        self.assertTrue(graph.ctx_seen)


if __name__ == "__main__":
    unittest.main()
