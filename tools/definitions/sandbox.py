"""沙箱工具定义（工具层）：exec（P7 原语）。

只做参数校验 + 授权检查 + 调 agent/sandbox.py 的 run_shell，不再自己写
业务逻辑；执行前过 tools/executor.py 的权限检查——exec 在沙箱
（--read-only、--cap-drop ALL、只挂工作区，默认 --network none）内跑。

联网授权（人在回路）：exec 新增可选参数 domains（逗号分隔域名）。
需要联网的命令必须把所需域名如实列进来；tools 调 app/network_service.py
查租户永久允许清单，缺的域名通过当前 ApprovalContext 发 approval_request
等用户在界面选“仅本次/永久/拒绝”，没授权就不执行、网络保持 none。
"""
import inspect

try:
    from agent.sandbox import run_shell as sandbox_run
    from agent.tenant import tenant_dirs
    from app.network_service import NetworkService
    from security.approvals import current_context
except ImportError:  # 以脚本方式跑时项目根目录在 path 上
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
    from agent.sandbox import run_shell as sandbox_run
    from agent.tenant import tenant_dirs
    from app.network_service import NetworkService
    from security.approvals import current_context


def specs(tenant: str) -> list:
    """本类工具的 spec 列表：registry 按它拼 LangChain 工具。"""

    def _run(args):
        workspace, _, _ = tenant_dirs(tenant)
        raw_domains = args.get("domains", "")
        auth = NetworkService().authorize_exec(
            tenant, raw_domains, current_context())
        if not auth.get("ok"):
            return auth.get("message") or "网络授权未通过，命令未执行"
        out, mode = sandbox_run(
            args["command"], str(workspace),
            allowed_domains=auth.get("domains") or None)
        if mode == "local":
            return f"[本地回退：未隔离，仅开发用]\n{out}"
        if mode == "docker":
            return f"[沙箱容器]\n{out}"
        return out

    return [
        {"name": "exec",
         "description": (
             "在沙箱里跑一条 shell 命令（bash -c，支持管道、重定向等）。"
             "默认无网络（--network none）；需要联网时在 domains 里列出"
             "所需域名（逗号分隔，如 pypi.org, files.pythonhosted.org），"
             "系统会先请用户在界面上选择仅本次/永久授权，未授权命令不会"
             "执行。沙箱只读根文件系统、cap 全 drop、只挂工作区。"),
         "params": [("command", inspect.Parameter.empty, str),
                    ("domains", "", str)],
         "required": ("command",),
         "handler": _run},
    ]
