"""Optional Firecrawl search and scrape tools."""
import ipaddress
import inspect
import json
import os
import urllib.error
import urllib.request
from urllib.parse import urlsplit


API_BASE = "https://api.firecrawl.dev/v2"
API_TIMEOUT_SECONDS = 45
MAX_RESULT_CHARS = 12000


def _request(endpoint: str, payload: dict, api_key: str, urlopen=None) -> dict:
    opener = urlopen or urllib.request.urlopen
    req = urllib.request.Request(
        f"{API_BASE}/{endpoint}",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with opener(req, timeout=API_TIMEOUT_SECONDS) as response:
            result = json.loads(response.read())
    except urllib.error.HTTPError as error:
        if error.code == 401:
            raise RuntimeError(
                "Firecrawl API 认证失败，请检查 FIRECRAWL_API_KEY。") from None
        if error.code == 429:
            raise RuntimeError("Firecrawl API 请求频率或额度受限（HTTP 429）。") from None
        raise RuntimeError(
            f"Firecrawl API 请求失败（HTTP {error.code}）。") from None
    except urllib.error.URLError as error:
        raise RuntimeError(f"连接 Firecrawl API 失败：{error.reason}") from None
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise RuntimeError("Firecrawl API 返回了无效响应。") from None

    if not isinstance(result, dict) or result.get("success") is False:
        raise RuntimeError("Firecrawl API 未能完成请求。")
    return result


def _is_public_http_url(url: str) -> bool:
    try:
        parsed = urlsplit(url)
        hostname = (parsed.hostname or "").rstrip(".").lower()
        if (parsed.scheme not in ("http", "https") or not hostname
                or parsed.username or parsed.password):
            return False
        if parsed.port is not None and not 1 <= parsed.port <= 65535:
            return False
        if hostname == "localhost" or hostname.endswith(
                (".localhost", ".local", ".internal", ".test")):
            return False
        try:
            return ipaddress.ip_address(hostname).is_global
        except ValueError:
            return "." in hostname
    except ValueError:
        return False


def firecrawl_impl(action: str, url: str = "", query: str = "",
                   limit: int = 5, api_key: str | None = None,
                   urlopen=None) -> str:
    """Search the web or extract a page's main content as Markdown."""
    api_key = api_key if api_key is not None else os.environ.get(
        "FIRECRAWL_API_KEY", "").strip()
    if not api_key:
        return "Firecrawl 未配置，请在服务端设置 FIRECRAWL_API_KEY。"

    if action == "search":
        query = str(query).strip()
        if not query or len(query) > 500:
            return "search 操作需要 1 到 500 个字符的 query。"
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 10:
            return "limit 必须是 1 到 10 之间的整数。"
        result = _request("search", {
            "query": query,
            "limit": limit,
            "sources": ["web"],
        }, api_key, urlopen=urlopen)
        data = result.get("data") or {}
        matches = data.get("web", []) if isinstance(data, dict) else data
        if not isinstance(matches, list):
            raise RuntimeError("Firecrawl API 返回了无法识别的搜索结果。")
        lines = []
        for item in matches[:limit]:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "（无标题）")
            link = str(item.get("url") or "")
            description = str(item.get("description") or item.get("markdown") or "")
            lines.append(f"{title}\n{link}\n{description}".rstrip())
        return ("搜索结果：\n\n" + "\n\n".join(lines))[:MAX_RESULT_CHARS] \
            if lines else "Firecrawl 没有找到结果。"

    if action == "scrape":
        url = str(url).strip()
        if len(url) > 2048 or not _is_public_http_url(url):
            return "scrape 只支持可公开访问的 http:// 或 https:// 网页地址。"
        result = _request("scrape", {
            "url": url,
            "formats": ["markdown"],
            "onlyMainContent": True,
        }, api_key, urlopen=urlopen)
        data = result.get("data") or {}
        if not isinstance(data, dict):
            raise RuntimeError("Firecrawl API 返回了无法识别的网页内容。")
        metadata = data.get("metadata") or {}
        title = metadata.get("title", "") if isinstance(metadata, dict) else ""
        markdown = str(data.get("markdown") or "")
        if not markdown:
            return f"Firecrawl 没有提取到正文：{url}"
        header = f"标题：{title}\n网址：{url}\n\n" if title else f"网址：{url}\n\n"
        content = header + markdown
        if len(content) > MAX_RESULT_CHARS:
            content = content[:MAX_RESULT_CHARS] + "\n\n（内容已截断）"
        return content

    return "action 只能是 search 或 scrape。"


def specs(tenant: str) -> list:
    """Expose Firecrawl only when its server-side API key is configured."""
    if not os.environ.get("FIRECRAWL_API_KEY", "").strip():
        return []
    return [{
        "name": "firecrawl",
        "description": (
            "使用 Firecrawl 搜索互联网或提取网页正文。"
            "action=search 时传 query，可选 limit；"
            "action=scrape 时传 url。"),
        "params": [
            ("action", inspect.Parameter.empty, str),
            ("url", "", str),
            ("query", "", str),
            ("limit", 5, int),
        ],
        "required": ("action",),
        "handler": lambda args: firecrawl_impl(
            args["action"], args.get("url", ""), args.get("query", ""),
            args.get("limit", 5)),
    }]
