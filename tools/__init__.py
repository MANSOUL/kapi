"""工具层入口：注册表 + 执行器 + 权限管线。

make_tools(tenant) 是给一个租户建一套 LangChain 工具的入口
（见 tools/registry.py）；工具定义在 tools/definitions/*.py，
业务逻辑在 app/*_service.py，权限在 tools/permissions.py，
执行检查点在 tools/executor.py。
MCP 客户端在 tools/mcp_config.py（配置）+ tools/mcp_runtime.py
（加载/执行）：load_mcp_tools(tenant) 返回外部 MCP 服务器的工具，
和原语一起绑给模型；run_mcp_tool_sync 同步跑一个 MCP 工具。
"""
try:
    from .mcp_runtime import (
        load_mcp_tools,
        run_mcp_tool_sync,
    )
    from .registry import ToolRegistry, make_tools
except ImportError:  # 以脚本方式跑时项目根目录在 path 上
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from tools.mcp_runtime import (
        load_mcp_tools,
        run_mcp_tool_sync,
    )
    from tools.registry import ToolRegistry, make_tools

__all__ = ["ToolRegistry", "make_tools", "load_mcp_tools",
           "run_mcp_tool_sync"]
