"""网络授权用例（应用层）：解析域名 → 查永久清单 → 人在回路询问。

编排一次 exec 的网络授权：
- 没有 domains → 不联网，直接放行（沙箱 --network none，老行为不变）；
- domains 不合法 → 拒绝执行并说明哪个片段不合法；
- 全部在永久允许清单 → 直接放行（带网络跑沙箱）；
- 缺的域名 → 通过当前请求的 ApprovalContext 发出 approval_request
  并等待用户决定：once（仅本次）/ permanent（写入永久清单）放行，
  deny / timeout 拒绝执行；
- 非流式请求没有交互通道 → 拒绝并让模型告诉用户去流式聊天界面授权。

用户决定通过 agent/server.py 的 POST /api/network/approvals/<id> 进来，
调 resolve_approval；永久域名立即写 store/network_permissions.py。
"""
try:
    from domain.network import missing_domains, normalize_domain, parse_domains
    from security import approvals
    from store import network_permissions
except ImportError:  # 以脚本方式跑时项目根目录在 path 上
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from domain.network import (
        missing_domains, normalize_domain, parse_domains,
    )
    from security import approvals
    from store import network_permissions


def _audit(tenant: str, decision: str, reason: str, domains) -> None:
    try:
        from tools.permissions import log_audit
        log_audit(tenant, "network_approval", decision, reason,
                  {"domains": ",".join(domains or [])})
    except Exception:  # noqa: BLE001 - 审计失败绝不阻塞授权/聊天
        pass


class NetworkService:
    """网络域名授权用例。不持有状态，每次现读租户的永久清单。"""

    def list_allowed(self, tenant: str) -> list:
        return sorted(network_permissions.list_allowed(tenant))

    def authorize_exec(self, tenant: str, raw_domains, ctx=None) -> dict:
        """判断一条 exec 请求的网络授权。返回 dict：

        {"ok": bool, "domains": [全部规范化域名], "reason": ...,
         "message": 不通过时给模型看的中文说明, "approved": [本次放行的域名]}
        """
        domains, invalid = parse_domains(raw_domains)
        if invalid:
            return {
                "ok": False, "domains": domains, "missing": [],
                "reason": "invalid_domains",
                "message": (f"域名不合法：{', '.join(invalid)}。"
                            "需要联网时 domains 只填形如 pypi.org 的域名，"
                            "逗号分隔；命令未执行。"),
            }
        if not domains:
            return {"ok": True, "domains": [], "missing": [],
                    "reason": "no_network", "approved": []}
        allowed = network_permissions.list_allowed(tenant)
        missing = missing_domains(domains, allowed)
        if not missing:
            return {"ok": True, "domains": domains, "missing": [],
                    "reason": "permanent", "approved": []}
        if ctx is None or not getattr(ctx, "interactive", False):
            _audit(tenant, "ask_unavailable",
                   "非交互请求无法询问用户，需要域名：" + ",".join(missing),
                   missing)
            return {
                "ok": False, "domains": domains, "missing": missing,
                "reason": "approval_required",
                "message": (
                    "需要用户授权访问网络域名：" + "、".join(missing) +
                    "。当前请求没有可交互的聊天界面，命令未执行；"
                    "请让用户在流式聊天页面确认授权（仅本次或永久），"
                    "或先把域名加入永久允许清单。"),
            }
        _audit(tenant, "ask", "需要授权域名：" + ",".join(missing), missing)
        decision = ctx.request_network(missing)
        if decision in ("once", "permanent"):
            if decision == "permanent":
                network_permissions.add_allowed(tenant, missing)
            label = "仅本次" if decision == "once" else "永久"
            _audit(tenant, f"granted_{decision}",
                   f"{label}授权域名：" + ",".join(missing), missing)
            return {"ok": True, "domains": domains, "missing": missing,
                    "reason": decision, "approved": list(missing)}
        why = "用户拒绝" if decision == "deny" else (
            "等待用户确认超时" if decision == "timeout" else "未获得用户确认")
        _audit(tenant, "denied" if decision == "deny" else decision,
               f"{why}，域名：" + ",".join(missing), missing)
        return {
            "ok": False, "domains": domains, "missing": missing,
            "reason": decision,
            "message": (
                f"{why}访问域名 " + "、".join(missing) +
                " 的网络，命令未执行。不要重复发送授权请求；"
                "请向用户说明需要联网的域名和用途。"),
        }

    def resolve_approval(self, request_id: str, decision: str,
                         tenant: str) -> dict | None:
        """处理前端点选的决定；permanent 立即写入租户永久清单。

        返回请求快照（含 domains）；请求不存在/已处理/不属于该租户返回 None。
        """
        snap = approvals.resolve_request(request_id, decision, tenant=tenant)
        if snap is None:
            return None
        if decision == "permanent":
            network_permissions.add_allowed(tenant, snap["domains"])
        _audit(tenant, f"resolved_{decision}",
               "用户决定：" + decision + "，域名：" +
               ",".join(snap["domains"]), snap["domains"])
        return snap

    def add_permanent(self, tenant: str, domains) -> list:
        """直接加永久域名（API/管理用），返回新加入的列表。"""
        valid, invalid = parse_domains(domains)
        if invalid:
            raise ValueError(f"域名不合法：{', '.join(invalid)}")
        return network_permissions.add_allowed(tenant, valid)
