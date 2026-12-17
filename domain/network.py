"""网络访问域名规则（领域层，纯函数，不碰磁盘/网络）。

沙箱默认无网络。exec 需要联网时由模型在 `domains` 参数里列出需要的
域名；这些域名要和租户的永久允许清单比对，缺的走人在回路授权。
本模块只做：
- normalize_domain：把用户/模型给的字符串规范成小写主机名（接受带
  scheme/path/端口 的写法，如 https://pypi.org/simple）；
- parse_domains：把逗号/空格分隔的字符串或列表拆成 (合法域名去重列表,
  不合法片段列表)；
- missing_domains：请求域名里不在永久允许清单里的部分（按请求顺序）。
"""
import ipaddress
import re
from urllib.parse import urlsplit

# 主机名标签：字母数字、连字符，不以连字符开头结尾；总长 253 以内。
_LABEL_RE = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")
_MAX_DOMAIN_LEN = 253


def normalize_domain(raw):
    """规范化一个域名/URL；不合法返回 None。不检查 DNS 是否存在。"""
    if not isinstance(raw, str):
        return None
    s = raw.strip().lower()
    if not s:
        return None
    if "://" in s:
        try:
            host = urlsplit(s).hostname or ""
        except ValueError:
            return None
        s = host.lower()
    # 没写 scheme 但带了路径/查询（如 pypi.org/simple）：取主机部分。
    for sep in ("/", "?", "#"):
        if sep in s:
            s = s.split(sep, 1)[0]
    # 去掉 userinfo（user:pass@host）
    if "@" in s:
        s = s.rsplit("@", 1)[1]
    # 去掉端口（保留 IPv6 不支持，直接判不合法）
    if s.startswith("["):
        return None
    if s.count(":") == 1:
        host, port = s.rsplit(":", 1)
        if port.isdigit():
            s = host
        else:
            return None
    elif ":" in s:
        return None
    s = s.strip(".")
    if not s or len(s) > _MAX_DOMAIN_LEN:
        return None
    # IPv4 地址也允许（沙箱访问某个 IP 时同样要授权）。
    try:
        return str(ipaddress.IPv4Address(s))
    except ValueError:
        pass
    labels = s.split(".")
    if "." not in s or any(not _LABEL_RE.match(label) for label in labels):
        return None
    return s


def parse_domains(raw):
    """把 domains 参数解析成 (合法域名列表, 不合法片段列表)。

    raw 可以是字符串（逗号/中文逗号/分号/空白分隔）或 list/tuple/set；
    空/None 返回 ([], [])。合法域名去重且保持出现顺序。
    """
    if raw is None:
        return [], []
    if isinstance(raw, str):
        tokens = [t for t in re.split(r"[\s,，;；]+", raw.strip()) if t]
    elif isinstance(raw, (list, tuple, set)):
        tokens = [str(t).strip() for t in raw if str(t).strip()]
    else:
        return [], [str(raw)]
    valid = []
    invalid = []
    seen = set()
    for tok in tokens:
        domain = normalize_domain(tok)
        if domain is None:
            invalid.append(tok)
        elif domain not in seen:
            seen.add(domain)
            valid.append(domain)
    return valid, invalid


def missing_domains(requested, allowed):
    """requested 里不在 allowed 的域名（保持 requested 的顺序，去重）。"""
    allowed_set = {normalize_domain(d) or d for d in (allowed or [])}
    out = []
    for d in requested or []:
        nd = normalize_domain(d)
        if nd and nd not in allowed_set and nd not in out:
            out.append(nd)
    return out
