"""每会话沙箱：把任意 shell 命令放进隔离容器里跑。

两种模式（环境变量 SANDBOX_MODE）：
  docker：docker run --rm --read-only --network none --cpus 0.5 --memory 256m，
          只挂载该租户的工作区（读写），用完即销毁。需要宿主机有 Docker，
          且 agent 容器挂载了 /var/run/docker.sock。
  local ：开发回退。没有 Docker 时在 agent 本地跑命令（仍限工作区，
          但和 agent 同进程、未隔离），输出会明确标注，仅开发调试用。

安全边界就是沙箱本身：只读根文件系统、无网络、cap 全 drop、
只挂该租户的工作区。白名单已移除——命令不再按名字过滤，
隔离靠容器保证，而不是靠命令列表；本地回退模式没有这层隔离，
只能在开发环境用。

一租户一容器后，租户数据在命名卷里（SANDBOX_VOLUME，如 mt-data-demo），
卷在宿主机上没有“/app/data/…”这样的路径，所以沙箱容器不能再挂宿主机
路径；这时改成直接挂卷 `-v <卷名>:/data`，工作目录是卷内
`/data/<租户>/workspace`。没设 SANDBOX_VOLUME 时走老路：直接挂 workspace
的宿主机路径（共享 agent-api 时用 ./data 绑定挂载，那时路径在宿主机上存在）。
"""
import os
import shutil
import subprocess
from pathlib import Path

try:
    from infra import network_proxy
except ImportError:  # 以脚本方式运行 python3 agent/app.py 时
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from infra import network_proxy

SANDBOX_MODE = os.environ.get("SANDBOX_MODE", "docker")
SANDBOX_IMAGE = os.environ.get("SANDBOX_IMAGE", "python:3.12-slim")
# 一租户一容器时网关传入，如 mt-data-demo；为空表示老模式（挂宿主机路径）。
SANDBOX_VOLUME = os.environ.get("SANDBOX_VOLUME", "").strip()
TENANT_ID = os.environ.get("TENANT_ID", "").strip()
SANDBOX_NETWORK = (os.environ.get("SANDBOX_NETWORK", "").strip()
                   or os.environ.get("DOCKER_NETWORK", "").strip()
                   or "bridge")


def _sandbox_mount(workspace: str) -> tuple[list, str]:
    """沙箱容器的挂载参数和工作目录。

    有 SANDBOX_VOLUME 时挂卷（卷内路径 /data/<租户>/workspace）；
    否则挂 workspace 的宿主机路径（老模式，./data 绑定挂载时才有效）。
    返回 (docker -v/-w 参数列表, 工作目录)。
    """
    if SANDBOX_VOLUME:
        tenant = TENANT_ID or Path(workspace).parent.parent.name
        workdir = f"/data/{tenant}/workspace"
        return ["-v", f"{SANDBOX_VOLUME}:/data:rw", "-w", workdir], workdir
    return ["-v", f"{workspace}:/workspace:rw", "-w", "/workspace"], "/workspace"


def _docker_available() -> bool:
    return shutil.which("docker") is not None and (
        os.path.exists("/var/run/docker.sock")
        or os.environ.get("DOCKER_HOST", "")
    )


def _proxy_environment(allowed_domains) -> tuple[str, list]:
    """登记本次执行的允许域名并返回 (token, docker -e 环境参数)。

    代理地址指向本租户 agent 容器里的白名单代理（infra/network_proxy.py）；
    主机名默认 mt-tenant-<租户>（沙箱加入同一 Docker 网络后能解析），
    可用 NETWORK_PROXY_HOST 覆盖。
    """
    token = network_proxy.register_domains(allowed_domains)
    try:
        port = network_proxy.ensure_proxy_server()
    except Exception:
        network_proxy.unregister_token(token)
        raise
    host = os.environ.get("NETWORK_PROXY_HOST", "").strip()
    if not host:
        host = (f"mt-tenant-{TENANT_ID}" if TENANT_ID
                else "host.docker.internal")
    url = f"http://kapi:{token}@{host}:{port}"
    env_args = [
        "-e", f"HTTP_PROXY={url}",
        "-e", f"HTTPS_PROXY={url}",
        "-e", f"http_proxy={url}",
        "-e", f"https_proxy={url}",
        "-e", "NO_PROXY=localhost,127.0.0.1",
        "-e", "no_proxy=localhost,127.0.0.1",
    ]
    return token, env_args


def build_docker_cmd(command: str, workspace: str, allowed_domains=None):
    """拼 exec 的 docker run 参数（纯函数 + 代理 token 登记），返回 (argv, token)。

    没有 allowed_domains 时保持 --network none（默认无网络）；
    有授权域名时接入 SANDBOX_NETWORK 并注入 HTTP(S)_PROXY，代理只放行
    这次授权的域名。调用方负责 finally 里 unregister_token(token)。
    """
    argv = ["bash", "-c", command]
    mount_args, _workdir = _sandbox_mount(workspace)
    network_args = ["--network", "none"]
    env_args = []
    token = None
    if allowed_domains:
        token, env_args = _proxy_environment(allowed_domains)
        network_args = ["--network", SANDBOX_NETWORK]
    docker_cmd = [
        "docker", "run", "--rm",
        "--read-only",
        *network_args,
        "--cpus", "0.5",
        "--memory", "256m",
        "--cap-drop", "ALL",
        *env_args,
    ] + mount_args + [
        SANDBOX_IMAGE,
    ] + argv
    return docker_cmd, token


def run_shell(command: str, workspace: str, allowed_domains=None
              ) -> tuple[str, str]:
    """在沙箱里跑一条 shell 命令（bash -c）。返回 (输出, 模式)。

    模式只能是 docker / local：docker 可用时起短命容器跑，
    起不来或没 Docker 时回退本地（cwd=workspace，未隔离，仅开发用）。
    没有 allowed_domains 时保持 --network none；有授权域名时接网络 +
    白名单代理，见 build_docker_cmd。输出截断 4000 字符。
    """
    argv = ["bash", "-c", command]
    domains = list(allowed_domains or [])

    if SANDBOX_MODE == "docker" and _docker_available():
        # 每会话一个短命容器：只读根文件系统、禁 privileged、
        # CPU 0.5 核 / 内存 256MB 上限，只挂该租户的工作区。
        token = None
        try:
            docker_cmd, token = build_docker_cmd(
                command, workspace, allowed_domains=domains or None)
        except Exception as e:  # noqa: BLE001 - 网络授权代理起不来绝不放行
            return (f"沙箱网络代理启动失败（{e}），命令未执行", "docker")
        try:
            out = subprocess.run(
                docker_cmd, capture_output=True, text=True, timeout=15
            )
            return (
                (out.stdout or out.stderr or "(无输出)").strip()[:4000],
                "docker",
            )
        except Exception as e:  # noqa: BLE001 - 沙箱起不来就回退并说清楚
            if domains:
                # 已授权联网时绝不回退到未隔离的本地执行（本地有完整网络）。
                return (f"沙箱容器启动失败（{e}），命令未执行", "docker")
            return (f"沙箱容器启动失败（{e}），改用本地回退：\n"
                    + _run_local(argv, workspace), "local")
        finally:
            if token:
                network_proxy.unregister_token(token)

    # 本地回退：没有 Docker 时的开发模式，未隔离，输出里会标注。
    return (_run_local(argv, workspace), "local")


def _run_local(argv: list, workspace: str) -> str:
    out = subprocess.run(argv, capture_output=True, text=True, timeout=10,
                         cwd=workspace)
    return (out.stdout or out.stderr or "(无输出)").strip()[:4000]
