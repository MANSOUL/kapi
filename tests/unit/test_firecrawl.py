"""Firecrawl API wrapper and optional tool registration tests."""
import json
import os
import unittest
from unittest import mock
from urllib.error import HTTPError

from tools.definitions.firecrawl import firecrawl_impl
from tools.registry import ToolRegistry


class _FakeResponse:
    def __init__(self, payload):
        self.body = json.dumps(payload).encode()

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class TestFirecrawl(unittest.TestCase):
    def test_search_posts_to_firecrawl_and_formats_results(self):
        requests = []

        def fake(req, timeout):
            requests.append((req, timeout))
            return _FakeResponse({
                "success": True,
                "data": {"web": [{
                    "title": "Example",
                    "url": "https://example.com",
                    "description": "Useful result",
                }]},
            })

        result = firecrawl_impl("search", query="example query", limit=3,
                                api_key="test-key", urlopen=fake)
        req, timeout = requests[0]
        self.assertEqual(req.full_url, "https://api.firecrawl.dev/v2/search")
        self.assertEqual(req.get_header("Authorization"), "Bearer test-key")
        self.assertEqual(json.loads(req.data), {
            "query": "example query", "limit": 3, "sources": ["web"]})
        self.assertEqual(timeout, 45)
        self.assertIn("https://example.com", result)
        self.assertIn("Useful result", result)

    def test_scrape_extracts_main_markdown_and_caps_output(self):
        requests = []

        def fake(req, timeout):
            requests.append(req)
            return _FakeResponse({
                "success": True,
                "data": {
                    "metadata": {"title": "Article"},
                    "markdown": "body " + "x" * 13000,
                },
            })

        result = firecrawl_impl("scrape", url="https://example.com/page",
                                api_key="test-key", urlopen=fake)
        self.assertEqual(requests[0].full_url,
                         "https://api.firecrawl.dev/v2/scrape")
        self.assertEqual(json.loads(requests[0].data), {
            "url": "https://example.com/page",
            "formats": ["markdown"],
            "onlyMainContent": True,
        })
        self.assertIn("标题：Article", result)
        self.assertIn("（内容已截断）", result)
        self.assertLessEqual(len(result), 12040)

    def test_invalid_inputs_do_not_call_api(self):
        called = []

        def fake(req, timeout):
            called.append(req)
            return _FakeResponse({})

        self.assertIn("需要 1 到 500", firecrawl_impl(
            "search", api_key="test-key", urlopen=fake))
        self.assertIn("http:// 或 https://", firecrawl_impl(
            "scrape", url="file:///etc/passwd",
            api_key="test-key", urlopen=fake))
        self.assertIn("可公开访问", firecrawl_impl(
            "scrape", url="http://127.0.0.1/admin",
            api_key="test-key", urlopen=fake))
        self.assertIn("整数", firecrawl_impl(
            "search", query="ok", limit=20,
            api_key="test-key", urlopen=fake))
        self.assertEqual(called, [])

    def test_missing_key_and_api_auth_error_are_clear(self):
        with mock.patch.dict(os.environ, {"FIRECRAWL_API_KEY": ""}):
            self.assertIn("未配置", firecrawl_impl("search", query="test"))

        def unauthorized(req, timeout):
            raise HTTPError(req.full_url, 401, "unauthorized", {}, None)

        with self.assertRaisesRegex(RuntimeError, "认证失败"):
            firecrawl_impl("search", query="test", api_key="bad-key",
                           urlopen=unauthorized)

    def test_tool_is_only_registered_when_key_exists(self):
        with mock.patch.dict(os.environ, {"FIRECRAWL_API_KEY": ""}):
            self.assertNotIn("firecrawl", ToolRegistry("demo").names())
        with mock.patch.dict(os.environ, {"FIRECRAWL_API_KEY": "test-key"}):
            self.assertIn("firecrawl", ToolRegistry("demo").names())


if __name__ == "__main__":
    unittest.main()
