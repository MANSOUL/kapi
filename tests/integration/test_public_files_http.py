"""文件公开权限（integration）：agent HTTP 接口 + 网关 /pub/ 免登录路由。

agent 侧真起 127.0.0.1 随机端口（TENANT_ID=demo，临时数据目录）；
网关侧用 fake handler + fake urlopen/ensure，不起真 Docker、不联网。
"""
import http.client
import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from io import BytesIO
from unittest import mock
from urllib.error import HTTPError

from tests.helpers import fresh_tenant_data, make_token
import agent.tenant as tenant_mod
import gateway.main as gateway_mod
from gateway.edge import proxy as proxy_mod

HTML = b"<!DOCTYPE html><html><body>calc</body></html>"
SUB_HTML = b"<!DOCTYPE html><html><body>sub page</body></html>"
PRIVATE_HTML = b"<!DOCTYPE html><html><body>private</body></html>"


class TestAgentPublicHttp(unittest.TestCase):
    """agent：/api/files/permission + /public-files/ 免登录访问。"""

    @classmethod
    def setUpClass(cls):
        import agent.server as server_mod
        cls._ctx = fresh_tenant_data()
        cls._ctx.__enter__()
        workspace, _, _ = tenant_mod.tenant_dirs("demo")
        (workspace / "calculator.html").write_bytes(HTML)
        (workspace / "private.html").write_bytes(PRIVATE_HTML)
        (workspace / "sub").mkdir()
        (workspace / "sub" / "页面 1.html").write_bytes(SUB_HTML)
        (workspace / "data.db").write_bytes(b"db")
        (workspace / ".env").write_bytes(b"SECRET=x")
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), server_mod.Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(
            target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.demo_token = make_token("demo")
        cls.other_token = make_token("tenant-a")

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls._ctx.__exit__(None, None, None)

    def _req(self, method, path, token="USE_DEMO", body=None, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {}
        if token == "USE_DEMO":
            token = self.demo_token
        if token:
            headers["X-Tenant-Token"] = token
        if raw is not None:
            data = raw
        elif body is not None:
            data = json.dumps(body, ensure_ascii=False).encode()
        else:
            data = None
        if data is not None:
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(data))
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        out = resp.read()
        ctype = resp.getheader("Content-Type")
        conn.close()
        try:
            parsed = json.loads(out)
        except ValueError:
            parsed = None
        return resp.status, ctype, out, parsed

    def test_01_files_default_private(self):
        status, _, _, data = self._req("GET", "/api/files")
        self.assertEqual(status, 200)
        node = [c for c in data["files"]["children"]
                if c["name"] == "calculator.html"][0]
        self.assertFalse(node["public"])
        self.assertNotIn("public_url", node)

    def test_02_permission_requires_login(self):
        status, _, _, data = self._req(
            "POST", "/api/files/permission", token=None,
            body={"path": "calculator.html", "public": True})
        self.assertEqual(status, 401)
        self.assertEqual(data["error"]["code"], "unauthenticated")

    def test_03_permission_bad_request(self):
        for payload in ({}, {"path": "calculator.html"},
                        {"path": "calculator.html", "public": "yes"},
                        {"path": "", "public": True}):
            status, _, _, data = self._req(
                "POST", "/api/files/permission", body=payload)
            self.assertEqual(status, 400, payload)
            self.assertEqual(data["error"]["code"], "bad_request")
        status, _, _, data = self._req(
            "POST", "/api/files/permission", raw=b"{not json")
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "bad_request")

    def test_04_permission_rejects_unsafe_or_missing(self):
        cases = [
            ({"path": "../memory.db", "public": True}, 403),
            ({"path": "data.db", "public": True}, 403),
            ({"path": ".env", "public": True}, 403),
            ({"path": "nope.html", "public": True}, 404),
            ({"path": "sub", "public": True}, 403),
            ({"path": "sub/", "public": True}, 404),
        ]
        for payload, expected in cases:
            status, _, _, data = self._req(
                "POST", "/api/files/permission", body=payload)
            self.assertEqual(status, expected, payload)
            self.assertEqual(data["error"]["code"],
                             "forbidden" if expected == 403
                             else "not_found")

    def test_05_set_public_then_anonymous_access(self):
        status, _, _, data = self._req(
            "POST", "/api/files/permission",
            body={"path": "calculator.html", "public": True})
        self.assertEqual(status, 200)
        self.assertEqual(data, {
            "path": "calculator.html", "public": True,
            "public_url": "/pub/demo/calculator.html"})
        # 列表里有公开标记
        _, _, _, listing = self._req("GET", "/api/files")
        node = [c for c in listing["files"]["children"]
                if c["name"] == "calculator.html"][0]
        self.assertTrue(node["public"])
        self.assertEqual(node["public_url"], "/pub/demo/calculator.html")
        # 未登录也能访问公开文件
        status, ctype, body, _ = self._req(
            "GET", "/public-files/calculator.html", token=None)
        self.assertEqual(status, 200)
        self.assertTrue(ctype.startswith("text/html"))
        self.assertEqual(body, HTML)
        # 私有文件仍然 404
        status, _, _, data = self._req(
            "GET", "/public-files/private.html", token=None)
        self.assertEqual(status, 404)
        self.assertEqual(data["error"]["code"], "not_found")
        # 路径穿越 / 白名单外后缀 403
        status, _, _, _ = self._req(
            "GET", "/public-files/..%2fmemory.db", token=None)
        self.assertEqual(status, 403)
        status, _, _, _ = self._req(
            "GET", "/public-files/data.db", token=None)
        self.assertEqual(status, 403)

    def test_06_revoke_public_immediately_404(self):
        self._req("POST", "/api/files/permission",
                  body={"path": "private.html", "public": True})
        status, _, body, _ = self._req(
            "GET", "/public-files/private.html", token=None)
        self.assertEqual(status, 200)
        self.assertEqual(body, PRIVATE_HTML)
        status, _, _, data = self._req(
            "POST", "/api/files/permission",
            body={"path": "private.html", "public": False})
        self.assertEqual(status, 200)
        self.assertEqual(data, {"path": "private.html", "public": False,
                                "public_url": ""})
        status, _, _, _ = self._req(
            "GET", "/public-files/private.html", token=None)
        self.assertEqual(status, 404)
        # 登录后 /files/ 仍可访问
        status, _, body, _ = self._req("GET", "/files/private.html")
        self.assertEqual(status, 200)
        self.assertEqual(body, PRIVATE_HTML)

    def test_07_nested_encoded_public_url(self):
        status, _, _, data = self._req(
            "POST", "/api/files/permission",
            body={"path": "sub/页面 1.html", "public": True})
        self.assertEqual(status, 200)
        self.assertEqual(
            data["public_url"],
            "/pub/demo/sub/%E9%A1%B5%E9%9D%A2%201.html")
        status, _, body, _ = self._req(
            "GET", "/public-files/sub/%E9%A1%B5%E9%9D%A2%201.html",
            token=None)
        self.assertEqual(status, 200)
        self.assertEqual(body, SUB_HTML)
        # 登录 /files/ 也保持可用
        status, _, body, _ = self._req(
            "GET", "/files/sub/%E9%A1%B5%E9%9D%A2%201.html")
        self.assertEqual(status, 200)
        self.assertEqual(body, SUB_HTML)

    def test_08_other_tenant_token_cannot_set_permission(self):
        status, _, _, data = self._req(
            "POST", "/api/files/permission", token=self.other_token,
            body={"path": "calculator.html", "public": True})
        self.assertEqual(status, 401)
        self.assertEqual(data["error"]["code"], "unauthenticated")


class _FakeResp:
    def __init__(self, status=200, body=b"", ctype="text/html; charset=utf-8"):
        self.status = status
        self._body = body
        self.headers = {"Content-Type": ctype}

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _fake_gateway_handler(path="/pub/demo/calculator.html"):
    h = object.__new__(gateway_mod.Handler)
    h.path = path
    h.headers = {}
    h.command = "GET"
    h.rfile = BytesIO(b"")
    h.sent = []
    h._send = lambda code, body, ctype="text/html; charset=utf-8", extra=None: \
        h.sent.append((code, body, ctype, extra or {}))
    h._send_error = lambda err: h.sent.append(
        (err.status, json.dumps(err.body(), ensure_ascii=False),
         "application/json", {}))
    return h


class TestGatewayPublicRoute(unittest.TestCase):
    """网关：/pub/<租户>/<路径> 免登录代理（不校验 token，只路由已知租户）。"""

    def setUp(self):
        self._users_patch = mock.patch.object(
            gateway_mod, "USERS", {"demo": "demo123", "tenant-a": "pw"})
        self._users_patch.start()

    def tearDown(self):
        self._users_patch.stop()

    def test_do_get_routes_pub_to_public_proxy(self):
        handler = _fake_gateway_handler("/pub/demo/sub/a.html?x=1")
        calls = []
        handler._proxy = lambda: calls.append("proxy")
        with mock.patch.object(
                gateway_mod, "proxy_public_file",
                lambda h, tenant, rel, ensure_fn=None:
                    calls.append((tenant, rel))):
            handler.do_GET()
        self.assertEqual(calls, [("demo", "sub/a.html")])

    def test_proxy_public_forwards_to_agent_public_endpoint(self):
        handler = _fake_gateway_handler()
        captured = {}

        def fake_urlopen(req, timeout=90):
            captured["url"] = req.full_url
            captured["headers"] = dict(req.header_items())
            return _FakeResp(200, HTML, "text/html; charset=utf-8")

        ensured = []
        with (mock.patch.object(gateway_mod, "ensure_tenant_container",
                                lambda tenant: ensured.append(tenant)),
              mock.patch("urllib.request.urlopen", fake_urlopen)):
            handler._serve_public_file()
        self.assertEqual(ensured, ["demo"])
        self.assertEqual(
            captured["url"],
            "http://mt-tenant-demo:8081/public-files/calculator.html")
        self.assertEqual(captured["headers"].get("X-tenant-id"), "demo")
        self.assertNotIn("X-tenant-token", captured["headers"])
        code, body, ctype, extra = handler.sent[0]
        self.assertEqual(code, 200)
        self.assertEqual(body, HTML)
        self.assertEqual(ctype, "text/html; charset=utf-8")
        self.assertEqual(extra.get("Cache-Control"), "no-store")

    def test_unknown_or_malformed_tenant_404_without_urlopen(self):
        for path in ("/pub/", "/pub/demo/", "/pub/ghost/a.html",
                     "/pub/../a.html", "/pub/bad tenant/a.html"):
            handler = _fake_gateway_handler(path)
            with (mock.patch.object(gateway_mod,
                                    "ensure_tenant_container") as fake_ensure,
                  mock.patch("urllib.request.urlopen") as fake_urlopen):
                handler._serve_public_file()
            self.assertEqual(handler.sent[0][0], 404, path)
            fake_ensure.assert_not_called()
            fake_urlopen.assert_not_called()

    def test_dotdot_forwarded_to_agent_for_rejection(self):
        handler = _fake_gateway_handler("/pub/demo/../secret.txt")
        with (mock.patch.object(gateway_mod, "ensure_tenant_container",
                                lambda tenant: None),
              mock.patch(
                  "urllib.request.urlopen",
                  return_value=_FakeResp(
                      403, b'{"error":{"code":"forbidden","message":"x"}}',
                      "application/json"))):
            handler._serve_public_file()
        self.assertEqual(handler.sent[0][0], 403)

    def test_ensure_failure_returns_502_error_structure(self):
        handler = _fake_gateway_handler()
        with mock.patch.object(
                gateway_mod, "ensure_tenant_container",
                side_effect=RuntimeError("起不来")):
            handler._serve_public_file()
        code, body, ctype, _ = handler.sent[0]
        self.assertEqual(code, 502)
        data = json.loads(body)
        self.assertEqual(data["error"]["code"], "upstream_unavailable")

    def test_http_error_passthrough(self):
        handler = _fake_gateway_handler()
        err = HTTPError(
            "http://mt-tenant-demo:8081/public-files/x.html", 404,
            "Not Found", {"Content-Type": "application/json"},
            BytesIO(b'{"error":{"code":"not_found","message":"nf"}}'))
        with (mock.patch.object(gateway_mod, "ensure_tenant_container",
                                lambda tenant: None),
              mock.patch("urllib.request.urlopen", side_effect=err)):
            handler._serve_public_file()
        code, body, ctype, _ = handler.sent[0]
        self.assertEqual(code, 404)
        self.assertEqual(ctype, "application/json")
        self.assertIn(b"not_found", body)


if __name__ == "__main__":
    unittest.main()
