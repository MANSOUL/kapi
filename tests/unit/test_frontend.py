"""前端改版（2026-12-08）：Vue 3 + marked + DOMPurify，居中窄栏，
文件两栏，新头像。

验收（只读源码，不启动浏览器；视觉与端到端另行实测）：
- 两页共用同一份前端代码（web/app.js + app.css），外壳只靠
  data-mode 区分；不再两份 UI 重复维护。
- 框架库 vendored 在 web/vendor/ 本地伺服，页面不引用任何外网 CDN
  （服务器在大陆，CDN 不可靠；部署不依赖服务器构建）。
- Markdown 走 marked + DOMPurify.sanitize（XSS 防护不退步）。
- 聊天居中窄栏（--col:780px），用户气泡右对齐、助手无气泡，
  深色模式、思考过程折叠、用量行、流式、历史恢复都在。
- 文件浏览器两栏（左导航右预览），窄屏堆叠。
- 登录页：cookie + GET /api/me 恢复，不读/存 JS token，退出清
  cookie；agent 页没有登录表单，401 提示走网关。
- 服务端：两边都有 /static/ 路由，网关 cookie Max-Age=43200。
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CHAT = (ROOT / "agent" / "web" / "chat.html").read_text(encoding="utf-8")
LOGIN = (ROOT / "gateway" / "web" / "login.html").read_text(encoding="utf-8")
APP_JS = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
APP_CSS = (ROOT / "web" / "app.css").read_text(encoding="utf-8")


class TestSharedFrontend(unittest.TestCase):
    def test_both_shells_load_same_app(self):
        for page in (CHAT, LOGIN):
            self.assertIn("/static/app.js", page)
            self.assertIn("/static/app.css", page)
            self.assertIn("/static/vendor/vue.global.prod.js", page)
            self.assertIn("/static/vendor/marked.umd.js", page)
            self.assertIn("/static/vendor/purify.min.js", page)
            self.assertIn("/static/assets/avatar.webp", page)
            self.assertIn("favicon", page)
        self.assertIn('data-mode="gateway"', LOGIN)
        self.assertIn('data-mode="agent"', CHAT)

    def test_no_external_cdn(self):
        for page in (CHAT, LOGIN, APP_JS):
            self.assertNotIn("cdn.jsdelivr", page)
            self.assertNotIn("unpkg.com", page)
            self.assertNotIn("https://cdn", page)

    def test_vendor_libs_present(self):
        for name in ("vue.global.prod.js", "marked.umd.js",
                     "purify.min.js"):
            f = ROOT / "web" / "vendor" / name
            self.assertTrue(f.is_file(), name)
            self.assertGreater(f.stat().st_size, 10000, name)
        self.assertTrue((ROOT / "web" / "assets" / "avatar.webp").is_file())
        self.assertTrue((ROOT / "web" / "assets" / "favicon.png").is_file())

    def test_markdown_sanitized(self):
        self.assertIn("marked.parse", APP_JS)
        self.assertIn("DOMPurify.sanitize", APP_JS)
        self.assertIn("/files/", APP_JS)  # 裸相对链接补链


class TestChatUi(unittest.TestCase):
    def test_centered_column_and_bubbles(self):
        self.assertIn("--col:780px", APP_CSS)
        self.assertIn("max-width:var(--col)", APP_CSS)
        self.assertIn(".msg.me", APP_CSS)
        self.assertIn("align-self:flex-end", APP_CSS)
        self.assertIn("prefers-color-scheme: dark", APP_CSS)
        self.assertIn("scrollbar-width:none", APP_CSS)

    def test_streaming_thinking_usage(self):
        self.assertIn("/api/chat/stream", APP_JS)
        self.assertIn("思考过程", LOGIN)
        self.assertIn("usageText", APP_JS)
        self.assertIn("Token：输入", APP_JS)
        self.assertIn('id="q"', LOGIN)
        # reasoning 按 token 累积成一段，不一行一个字
        self.assertIn("msg.reasoning += ev.text", APP_JS)
        # 思考过程默认折叠（details 不带 open）
        self.assertIn('<details class="think"', LOGIN)
        self.assertNotIn('<details class="think" open>', LOGIN)

    def test_textarea_autogrow(self):
        self.assertIn('<textarea id="q"', LOGIN)
        self.assertIn("autogrow", APP_JS)
        self.assertIn("Shift+Enter", LOGIN)


class TestSessionRestore(unittest.TestCase):
    def test_login_restores_from_cookie(self):
        self.assertIn("fetch('/api/me')", APP_JS)
        self.assertIn("restore", APP_JS)
        self.assertIn("max-age=0", APP_JS)
        self.assertNotIn("Bearer", APP_JS)
        self.assertNotIn("localStorage.", APP_JS)
        self.assertNotIn("localStorage[", APP_JS)
        self.assertIn('id="u"', LOGIN)
        self.assertIn('id="p"', LOGIN)
        self.assertIn("退出登录", LOGIN)

    def test_agent_mode_no_login_form(self):
        # 同一份代码靠 mode 区分：agent 模式初始进聊天、401 提示走网关
        self.assertIn("MODE === 'agent'", APP_JS)
        self.assertIn("请先通过网关", APP_JS)
        self.assertNotIn("Bearer", CHAT)


class TestServerSide(unittest.TestCase):
    def test_gateway_cookie_has_max_age(self):
        main = (ROOT / "gateway" / "main.py").read_text(encoding="utf-8")
        self.assertIn("Max-Age=43200", main)

    def test_agent_accepts_cookie(self):
        tenant = (ROOT / "agent" / "tenant.py").read_text(encoding="utf-8")
        self.assertIn('part.startswith("mt_token=")', tenant)
        self.assertIn("verify_token", tenant)

    def test_static_routes_both_sides(self):
        main = (ROOT / "gateway" / "main.py").read_text(encoding="utf-8")
        self.assertIn('"/static/"', main)
        server = (ROOT / "agent" / "server.py").read_text(encoding="utf-8")
        self.assertIn('"/static/"', server)
        self.assertIn('"/api/history"', server)
        # 两个镜像都要拷 web/，否则 /static/ 在容器里 404
        for df in ("Dockerfile", "gateway/Dockerfile"):
            self.assertIn("COPY web/ ./web/",
                          (ROOT / df).read_text(encoding="utf-8"), df)


class TestHistoryAndFiles(unittest.TestCase):
    def test_history_restore(self):
        self.assertIn("/api/history", APP_JS)
        self.assertIn("loadHistory", APP_JS)
        self.assertIn("不是 localStorage", APP_JS)

    def test_file_browser_two_columns(self):
        self.assertIn('id="filesBtn"', LOGIN)
        self.assertIn('id="filesPanel"', LOGIN)
        self.assertIn("toggleFiles", APP_JS)
        self.assertIn("loadFiles", APP_JS)
        self.assertIn("/api/files", APP_JS)
        self.assertIn("filesCount", APP_JS)
        # 两栏布局 + 窄屏堆叠
        self.assertIn("grid-template-columns:308px 1fr", APP_CSS)
        self.assertIn("@media (max-width:720px)", APP_CSS)
        # 预览：图片 / Markdown / 文本 / 二进制兜底 + 下载
        self.assertIn("preview.kind === 'image'", LOGIN)
        self.assertIn("preview.kind === 'markdown'", LOGIN)
        self.assertIn("download", LOGIN)


if __name__ == "__main__":
    unittest.main()
