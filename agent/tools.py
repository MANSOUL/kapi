"""工具（兼容薄层，P7）：原来 306 行的 agent/tools.py 已拆走。

- 注册表 + LangChain 工具拼装：tools/registry.py（P7 起只剩 5 个原语：
  read / write / edit / exec / fetch）
- 每类工具定义：tools/definitions/*.py（file/browser/sandbox），
  工具只做参数校验 + 调 service
- 权限管线：tools/permissions.py（deny > ask > allow）
- 执行检查点：tools/executor.py（参数校验 → 权限 → 执行 → 审计）
- 业务逻辑：app/reminder_service.py、app/todo_service.py

本文件只剩兼容导出：tests 和旧调用方 import 的 make_tools /
fetch_page_impl 还在这里找得到，行为和拆之前一致；
browse_page_impl 是 fetch_page_impl 的别名（防其他地方引用）。
"""
try:
    from tools.definitions.browser import fetch_page_impl
    from tools.registry import ToolRegistry, make_tools
except ImportError:  # 以脚本方式运行 python3 agent/app.py 时
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from tools.definitions.browser import fetch_page_impl
    from tools.registry import ToolRegistry, make_tools

browse_page_impl = fetch_page_impl

__all__ = ["ToolRegistry", "browse_page_impl", "fetch_page_impl",
           "make_tools"]
