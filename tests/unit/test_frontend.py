"""前端改版（2026-11-27）：新聊天界面 + Markdown + 刷新免登录。

验收（只读页面源码和服务端源码，不启动浏览器）：
- 两页都有无依赖的 renderMarkdown：标题/粗体/代码块/列表/表格/
  引用/链接/裸链接，且先转义 HTML（XSS 防护在代码块正则之前）。
- 两页都是新界面：气泡（msg me / msg ai）、深色模式、流式聊天、
  思考过程、用量行。
- 登录页：刷新后靠 cookie + GET /api/me 恢复（不再读/存 JS token，
  不用 Bearer 头）；退出清 cookie；登录表单还在。
- agent 页：没有登录表单，靠 cookie 认身份，401 提示走网关登录。
- 服务端：网关 Set-Cookie 带 Max-Age=43200（12 小时）；
  agent 的 get_tenant 也认 mt_token cookie。
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CHAT = (ROOT / "agent" / "web" / "chat.html").read_text(encoding="utf-8")
LOGIN = (ROOT / "gateway" / "web" / "login.html").read_text(encoding="utf-8")


class TestMarkdownRenderer(unittest.TestCase):
    def test_both_pages_have_renderer(self):
        for page in (CHAT, LOGIN):
            self.assertIn("function renderMarkdown", page)
            self.assertIn("function linkify", page)
            self.assertIn("[/]files[/]", page)
            # 先转义再渲染：esc 定义在 renderMarkdown 之前使用
            self.assertLess(page.index("function esc"),
                            page.index("function renderMarkdown"))
            self.assertIn("```", page)
            self.assertIn("<table>", page)
            self.assertIn("<blockquote>", page)
            self.assertIn("<strong>", page)

    def test_no_external_markdown_dependency(self):
        for page in (CHAT, LOGIN):
            self.assertNotIn("marked", page)
            self.assertNotIn("cdn.jsdelivr", page)
            self.assertNotIn("unpkg.com", page)


class TestNewChatUi(unittest.TestCase):
    def test_bubbles_and_dark_mode(self):
        for page in (CHAT, LOGIN):
            self.assertIn("msg me", page)
            self.assertIn("msg ai", page)
            self.assertIn("prefers-color-scheme: dark", page)
            self.assertIn("思考过程", page)
            self.assertIn("/api/chat/stream", page)
            self.assertIn("function usageText", page)
            self.assertIn("function showUsage", page)
            self.assertIn("Token：输入", page)
            self.assertIn('id="q"', page)


class TestReasoningCoalesced(unittest.TestCase):
    """思考过程：reasoning 按 token 流，不能每个 chunk 一行。

    回归（2026-11-27）：之前每个 reasoning chunk 都新建一个 div，
    一句话被拆成几十行单字，特别占地方。现在所有 reasoning 文本
    追加进同一个 div，成一段话；status/tool_call 等离散阶段仍各占一行。
    """
    def test_reasoning_appended_to_one_element(self):
        for page in (CHAT, LOGIN):
            self.assertIn("thinkReasoning", page)
            self.assertIn("reasonEl", page)
            self.assertNotIn("thinkLine(tlog, '💭 '+ev.text)", page)

    def test_stage_lines_still_separate(self):
        for page in (CHAT, LOGIN):
            self.assertIn("thinkLine(tlog, ev.text||ev.stage)", page)
            self.assertIn("thinkLine(tlog, '🔧 调用工具 '", page)


class TestThinkingCollapsed(unittest.TestCase):
    """思考过程默认折叠（2026-11-30）：工具调用、权限拒绝、exec 输出
    这些施工记录不能默认摊开占地方，想看再点“思考过程”展开。

    回归：模板里曾经带 open，生成时整段摊开；现在去掉 open，生成
    时也折着；回答完成后 finish() 本来就会关，保留。
    """
    def test_thinking_starts_collapsed(self):
        for page in (CHAT, LOGIN):
            self.assertIn(
                '<details class="think"><summary>思考过程</summary>',
                page)
            self.assertNotIn('<details class="think" open>', page)

    def test_finish_still_closes_thinking(self):
        for page in (CHAT, LOGIN):
            self.assertIn("thinking.open=false", page)


class TestSessionRestore(unittest.TestCase):
    def test_login_page_restores_from_cookie(self):
        # 刷新后：问一句 /api/me，认得出就进聊天；JS 不读不存 token。
        self.assertIn("fetch('/api/me')", LOGIN)
        self.assertIn("function restore", LOGIN)
        self.assertIn("DOMContentLoaded", LOGIN)
        self.assertIn("function logout", LOGIN)
        self.assertIn("max-age=0", LOGIN)
        self.assertNotIn("Bearer", LOGIN)
        # 不用 localStorage 存身份：只禁 API 调用（localStorage./[），
        # 注释里提一句“不是 localStorage”不算用（历史恢复的说明文案）。
        self.assertNotIn("localStorage.", LOGIN)
        self.assertNotIn("localStorage[", LOGIN)
        # 登录表单还在
        self.assertIn('id="u"', LOGIN)
        self.assertIn('id="p"', LOGIN)

    def test_agent_page_has_no_login_form(self):
        self.assertNotIn('id="u"', CHAT)
        self.assertNotIn("/api/login", CHAT)
        self.assertNotIn("Bearer", CHAT)
        self.assertIn("401", CHAT)


class TestServerSideCookie(unittest.TestCase):
    def test_gateway_cookie_has_max_age(self):
        main = (ROOT / "gateway" / "main.py").read_text(encoding="utf-8")
        self.assertIn("Max-Age=43200", main)

    def test_agent_accepts_cookie(self):
        tenant = (ROOT / "agent" / "tenant.py").read_text(encoding="utf-8")
        self.assertIn('part.startswith("mt_token=")', tenant)
        self.assertIn("verify_token", tenant)


class TestChatHistory(unittest.TestCase):
    """刷新后历史还在（2026-11-30）：两页进页都拉 /api/history 恢复气泡。

    两页都是聊天入口：agent 页（直连）和网关登录页（:8080，用户实际
    用的那页）各有一份聊天 UI，历史恢复两边都要有，漏一处就是修了
    个寂寞——2026-11-30 第一版只改了 agent 页，线上验证才发现。
    """

    def test_both_pages_load_history(self):
        for page in (CHAT, LOGIN):
            self.assertIn("/api/history", page)
            self.assertIn("loadHistory", page)
            self.assertIn("function addHistoryBubble", page)
            # 历史只恢复文本气泡：没有思考过程和用量行（chat_log 只存文本）
            self.assertIn("不是 localStorage", page)

    def test_login_page_loads_history_on_show_chat(self):
        self.assertIn("loadHistory();", LOGIN)

    def test_server_has_history_route(self):
        server = (ROOT / "agent" / "server.py").read_text(encoding="utf-8")
        self.assertIn('"/api/history"', server)
        self.assertIn("get_history", server)


class TestChatBeautify(unittest.TestCase):
    """前端美化（2026-11-30）：去 header、悬浮头像、隐藏滚动条、
    全屏、自适应输入框。两页都要有。"""

    def test_no_header_fullscreen_no_scrollbar(self):
        for page in (CHAT, LOGIN):
            self.assertNotIn("<header", page)
            self.assertNotIn("max-width:780px", page)
            self.assertIn("scrollbar-width:none", page)
            self.assertIn("::-webkit-scrollbar{display:none}", page)

    def test_avatar_present(self):
        for page in (CHAT, LOGIN):
            self.assertIn('class="avatar"', page)
            self.assertIn("AVATAR_SVG", page)
            self.assertIn("mini-avatar", page)

    def test_textarea_autogrow(self):
        for page in (CHAT, LOGIN):
            self.assertIn('<textarea id="q"', page)
            self.assertIn("function autogrow", page)
            self.assertIn("Shift+Enter", page)
            self.assertNotIn('<input id="q"', page)

    def test_login_menu_keeps_logout(self):
        # header 没了，退出收进头像菜单：用户名和退出按钮还在。
        self.assertIn('id="menu"', LOGIN)
        self.assertIn('id="who"', LOGIN)
        self.assertIn("toggleMenu", LOGIN)
        self.assertIn("logout()", LOGIN)


class TestFileBrowser(unittest.TestCase):
    """工作区文件浏览器（2026-11-30）：两页都有文件按钮和抽屉。"""

    def test_file_browser_ui(self):
        for page in (CHAT, LOGIN):
            self.assertIn('id="filesBtn"', page)
            self.assertIn('id="filesPanel"', page)
            self.assertIn("toggleFiles", page)
            self.assertIn("loadFiles", page)
            self.assertIn("/api/files", page)
            self.assertIn("filesCount", page)


if __name__ == "__main__":
    unittest.main()
