"""网络域名规则 + 永久清单 + 沙箱联网参数 + 白名单代理（unit）。

不联网、不真起 Docker：代理测试只用 127.0.0.1 上的临时 upstream/proxy；
沙箱命令用 build_docker_cmd 检查 argv 和 token 生命周期。
"""
import base64
import json
import socket
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from tests.helpers import fresh_tenant_data
from domain.network import (
    missing_domains,
    normalize_domain,
    parse_domains,
)
from store import network_permissions
from agent import sandbox
from infra import network_proxy


class TestDomainRules(unittest.TestCase):
    def test_normalize_domain(self):
        self.assertEqual(normalize_domain("PyPI.org"), "pypi.org")
        self.assertEqual(normalize_domain("https://pypi.org/simple"),
                         "pypi.org")
        self.assertEqual(normalize_domain("pypi.org:443"),
                         "pypi.org")
        self.assertEqual(normalize_domain("user:pass@files.pythonhosted.org/x"),
                         "files.pythonhosted.org")
        self.assertEqual(normalize_domain("  pypi.org. "), "pypi.org")
        self.assertEqual(normalize_domain("127.0.0.1"), "127.0.0.1")
        for bad in ("", "   ", "http://", "pypi..org", "-bad.com",
                    "bad-.com", "pypi.org:abc", "exa mple.com",
                    "https://例子.测试/", "ftp://", "a" * 260 + ".com",
                    "localhost", "[::1]:443"):
            with self.subTest(bad=bad):
                self.assertIsNone(normalize_domain(bad))

    def test_parse_domains_string_and_list(self):
        valid, invalid = parse_domains(
            "pypi.org, files.pythonhosted.org；https://github.com/x pypi.org")
        self.assertEqual(valid, ["pypi.org", "files.pythonhosted.org",
                                 "github.com"])
        self.assertEqual(invalid, [])
        valid, invalid = parse_domains(["pypi.org", "bad domain", ".."])
        self.assertEqual(valid, ["pypi.org"])
        self.assertEqual(invalid, ["bad domain", ".."])
        self.assertEqual(parse_domains(None), ([], []))
        self.assertEqual(parse_domains(""), ([], []))
        self.assertEqual(parse_domains(123), ([], ["123"]))

    def test_missing_domains_preserves_order(self):
        self.assertEqual(
            missing_domains(["b.com", "a.com", "b.com", "c.com"],
                            ["a.com"]),
            ["b.com", "c.com"])
        self.assertEqual(missing_domains(["a.com"], {"A.COM"}), [])
        self.assertEqual(missing_domains([], ["a.com"]), [])


class TestNetworkPermissionsStore(unittest.TestCase):
    def test_permanent_allowlist_persists_per_tenant(self):
        with fresh_tenant_data():
            self.assertEqual(network_permissions.list_allowed("demo"), set())
            added = network_permissions.add_allowed(
                "demo", ["PyPI.org", "pypi.org", "files.pythonhosted.org"])
            self.assertEqual(added, ["pypi.org", "files.pythonhosted.org"])
            self.assertEqual(
                network_permissions.list_allowed("demo"),
                {"pypi.org", "files.pythonhosted.org"})
            self.assertTrue(network_permissions.is_allowed("demo", "pypi.org"))
            self.assertFalse(network_permissions.is_allowed(
                "tenant-a", "pypi.org"))
            # 再写是幂等/追加
            self.assertEqual(network_permissions.add_allowed(
                "demo", ["pypi.org", "github.com"]), ["github.com"])
            from agent.tenant import tenant_dirs
            _ws, db_path, _ = tenant_dirs("demo")
            raw = json.loads(
                (db_path.parent / "network_permissions.json").read_text(
                    encoding="utf-8"))
            self.assertEqual(raw["domains"],
                             ["files.pythonhosted.org", "github.com",
                              "pypi.org"])
            self.assertTrue(network_permissions.remove_allowed(
                "demo", "github.com"))
            self.assertFalse(network_permissions.remove_allowed(
                "demo", "github.com"))

    def test_malformed_metadata_fails_closed(self):
        with fresh_tenant_data():
            from agent.tenant import tenant_dirs
            _ws, db_path, _ = tenant_dirs("demo")
            path = db_path.parent / "network_permissions.json"
            path.write_text("{bad json", encoding="utf-8")
            self.assertEqual(network_permissions.list_allowed("demo"), set())
            path.write_text(json.dumps(
                {"domains": ["ok.com", 1, "bad domain"]}),
                encoding="utf-8")
            self.assertEqual(network_permissions.list_allowed("demo"),
                             {"ok.com"})


class TestSandboxNetworkArgs(unittest.TestCase):
    def tearDown(self):
        network_proxy.stop_proxy_server()

    def test_default_cmd_still_no_network(self):
        with fresh_tenant_data():
            with mock.patch.object(sandbox, "SANDBOX_MODE", "docker"), \
                    mock.patch.object(sandbox, "_docker_available",
                                      return_value=True), \
                    mock.patch.object(sandbox.subprocess, "run") as run, \
                    mock.patch.object(network_proxy, "ensure_proxy_server",
                                      return_value=18080):
                run.return_value = mock.Mock(stdout="ok", stderr="")
                out, mode = sandbox.run_shell(
                    "curl https://pypi.org", "/tmp/ws")
                cmd = run.call_args.args[0]
        self.assertEqual((out, mode), ("ok", "docker"))
        self.assertIn("--network", cmd)
        self.assertEqual(cmd[cmd.index("--network") + 1], "none")
        self.assertFalse(any("HTTP_PROXY=" in c for c in cmd))

    def test_allowed_domains_enables_network_with_proxy_token(self):
        with fresh_tenant_data():
            with mock.patch.object(sandbox, "SANDBOX_MODE", "docker"), \
                    mock.patch.object(sandbox, "_docker_available",
                                      return_value=True), \
                    mock.patch.object(sandbox, "TENANT_ID", "demo"), \
                    mock.patch.object(sandbox, "SANDBOX_NETWORK",
                                      "test-net"), \
                    mock.patch.object(sandbox.subprocess, "run") as run, \
                    mock.patch.object(network_proxy, "ensure_proxy_server",
                                      return_value=18080):
                run.return_value = mock.Mock(stdout="download ok",
                                             stderr="")
                out, mode = sandbox.run_shell(
                    "curl https://pypi.org/simple", "/tmp/ws",
                    allowed_domains=["pypi.org"])
                cmd = run.call_args.args[0]
        self.assertEqual((out, mode), ("download ok", "docker"))
        self.assertEqual(cmd[cmd.index("--network") + 1], "test-net")
        proxy_args = [c for c in cmd if "HTTP_PROXY=" in c]
        self.assertEqual(len(proxy_args), 1)
        self.assertIn("http://kapi:", proxy_args[0])
        self.assertIn("mt-tenant-demo:18080", proxy_args[0])
        # 执行完 token 立即失效
        token = proxy_args[0].split("http://kapi:", 1)[1].split("@", 1)[0]
        self.assertIsNone(network_proxy.token_domains(token))
        # 这次调用没有残留 token
        self.assertEqual(network_proxy._TOKENS, {})

    def test_network_call_does_not_fall_back_to_local_on_docker_failure(self):
        with fresh_tenant_data():
            with mock.patch.object(sandbox, "SANDBOX_MODE", "docker"), \
                    mock.patch.object(sandbox, "_docker_available",
                                      return_value=True), \
                    mock.patch.object(sandbox.subprocess, "run",
                                      side_effect=RuntimeError("no docker")), \
                    mock.patch.object(network_proxy, "ensure_proxy_server",
                                      return_value=18080), \
                    mock.patch.object(sandbox, "_run_local") as local:
                out, mode = sandbox.run_shell(
                    "curl https://pypi.org", "/tmp/ws",
                    allowed_domains=["pypi.org"])
        self.assertEqual(mode, "docker")
        self.assertIn("命令未执行", out)
        local.assert_not_called()


class _UpstreamHandler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        body = ("upstream:" + self.path).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class TestAllowlistProxy(unittest.TestCase):
    def setUp(self):
        network_proxy._TOKENS.clear()
        self.upstream = ThreadingHTTPServer(
            ("127.0.0.1", 0), _UpstreamHandler)
        self.up_port = self.upstream.server_address[1]
        threading.Thread(target=self.upstream.serve_forever,
                         daemon=True).start()
        self.proxy = ThreadingHTTPServer(
            ("127.0.0.1", 0), network_proxy._ProxyHandler)
        self.proxy_port = self.proxy.server_address[1]
        threading.Thread(target=self.proxy.serve_forever,
                         daemon=True).start()

    def tearDown(self):
        self.proxy.shutdown()
        self.proxy.server_close()
        self.upstream.shutdown()
        self.upstream.server_close()
        network_proxy._TOKENS.clear()

    def _auth(self, token):
        return "Basic " + base64.b64encode(
            f"kapi:{token}".encode()).decode()

    def _proxy_get(self, token, url):
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", self.proxy_port,
                                          timeout=5)
        headers = {}
        if token is not None:
            headers["Proxy-Authorization"] = self._auth(token)
        conn.request("GET", url, headers=headers)
        resp = conn.getresponse()
        body = resp.read()
        status = resp.status
        conn.close()
        return status, body

    def test_allowed_host_forwarded(self):
        token = network_proxy.register_domains(["127.0.0.1"])
        status, body = self._proxy_get(
            token, f"http://127.0.0.1:{self.up_port}/hello")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"upstream:/hello")

    def test_domain_not_in_token_allowlist_403(self):
        token = network_proxy.register_domains(["pypi.org"])
        status, body = self._proxy_get(
            token, f"http://127.0.0.1:{self.up_port}/hello")
        self.assertEqual(status, 403)
        self.assertIn(b"domain not allowed", body)

    def test_missing_or_unknown_token_407(self):
        status, _ = self._proxy_get(
            None, f"http://127.0.0.1:{self.up_port}/hello")
        self.assertEqual(status, 407)
        status, _ = self._proxy_get(
            "not-a-token", f"http://127.0.0.1:{self.up_port}/hello")
        self.assertEqual(status, 407)

    def test_connect_disallowed_domain_403(self):
        token = network_proxy.register_domains(["pypi.org"])
        sock = socket.create_connection(("127.0.0.1", self.proxy_port),
                                        timeout=5)
        try:
            req = (f"CONNECT evil.example:443 HTTP/1.1\r\n"
                   f"Host: evil.example:443\r\n"
                   f"Proxy-Authorization: {self._auth(token)}\r\n\r\n")
            sock.sendall(req.encode())
            data = sock.recv(4096)
        finally:
            sock.close()
        self.assertIn(b"403", data)

    def test_unregister_invalidates_token(self):
        token = network_proxy.register_domains(["pypi.org"])
        self.assertEqual(network_proxy.token_domains(token), {"pypi.org"})
        network_proxy.unregister_token(token)
        self.assertIsNone(network_proxy.token_domains(token))


if __name__ == "__main__":
    unittest.main()
