"""沙箱工具定义（工具层）：exec（P7 原语）。

只做参数校验 + 调 agent/sandbox.py 的 run_shell，不再自己写业务
逻辑；执行前过 tools/executor.py 的权限检查——exec 在沙箱
（--read-only、--network none、--cap-drop ALL，只挂工作区）内跑，
破坏半径与工作区内写文件相同，所以放行，见 tools/permissions.py。
"""
import inspect

try:
    from agent.sandbox import run_shell as sandbox_run
    from agent.tenant import tenant_dirs
except ImportError:  # 以脚本方式跑时项目根目录在 path 上
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from agent.sandbox import run_shell as sandbox_run
    from agent.tenant import tenant_dirs


def specs(tenant: str) -> list:
    """本类工具的 spec 列表：registry 按它拼 LangChain 工具。"""

    def _run(args):
        workspace, _, _ = tenant_dirs(tenant)
        out, mode = sandbox_run(args["command"], str(workspace))
        if mode == "local":
            return f"[本地回退：未隔离，仅开发用]\n{out}"
        if mode == "docker":
            return f"[沙箱容器]\n{out}"
        return out

    return [
        {"name": "exec",
         "description": "在沙箱里跑一条 shell 命令（bash -c，支持管道、重定向等）。安全边界是沙箱本身（只读根文件系统、无网络、cap 全 drop、只挂工作区），不再按命令名过滤。",
         "params": [("command", inspect.Parameter.empty, str)],
         "required": ("command",),
         "handler": _run},
    ]
