"""文件工具定义（工具层）：read / write / edit（P7 原语）。

只做参数校验 + 调 agent/tenant.py 的路径隔离函数，不再自己写业务
逻辑；执行前过 tools/executor.py 的权限检查——write/edit 在工作区内
放行（权限层先按路径判，执行时 safe_path 再拦一次），写到工作区
之外时走 ask（无审批通道 = 拒绝），见 tools/permissions.py。
"""
import inspect

try:
    from agent.tenant import safe_path
except ImportError:  # 以脚本方式跑时项目根目录在 path 上
    import sys
    from pathlib import Path as _Path
    sys.path.insert(0, str(_Path(__file__).resolve().parent.parent.parent))
    from agent.tenant import safe_path


def specs(tenant: str) -> list:
    """本类工具的 spec 列表：registry 按它拼 LangChain 工具。"""

    def _read(args):
        p = safe_path(tenant, args["path"])
        if not p.exists():
            return "文件不存在"
        text = p.read_text(encoding="utf-8")
        offset = args.get("offset", 0)
        offset = 0 if offset is None else int(offset)
        limit = args.get("limit", 4000)
        limit = 4000 if limit is None else int(limit)
        if offset >= len(text):
            return ""
        return text[offset:offset + limit]

    def _write(args):
        p = safe_path(tenant, args["path"])
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(args["content"], encoding="utf-8")
        return f"已写入 {args['path']}"

    def _edit(args):
        p = safe_path(tenant, args["path"])
        if not p.exists():
            return "文件不存在"
        text = p.read_text(encoding="utf-8")
        old_text, new_text = args["old_text"], args["new_text"]
        count = text.count(old_text)
        if count == 0:
            return f"找不到要替换的文本：{old_text!r} 在 {args['path']} 里没有出现"
        if count > 1:
            return (f"要替换的文本不唯一：{old_text!r} 在 {args['path']} 里"
                    f"出现了 {count} 次，请给更长的锚点文本")
        p.write_text(text.replace(old_text, new_text, 1), encoding="utf-8")
        return f"已修改 {args['path']}"

    return [
        {"name": "read",
         "description": "读本租户工作区里的一个文件，按字符 offset/limit 返回内容切片。只能读自己的目录。",
         "params": [("path", inspect.Parameter.empty, str),
                    ("offset", 0, int),
                    ("limit", 4000, int)],
         "required": ("path",),
         "handler": _read},
        {"name": "write",
         "description": "往本租户工作区里写一个文件，全量覆盖，自动建父目录。只能写自己的目录。",
         "params": [("path", inspect.Parameter.empty, str),
                    ("content", inspect.Parameter.empty, str)],
         "required": ("path", "content"),
         "handler": _write},
        {"name": "edit",
         "description": "按锚点文本替换文件里的一处内容：old_text 必须恰好出现 1 次（0 次或多次都报错，不改文件）。",
         "params": [("path", inspect.Parameter.empty, str),
                    ("old_text", inspect.Parameter.empty, str),
                    ("new_text", inspect.Parameter.empty, str)],
         "required": ("path", "old_text", "new_text"),
         "handler": _edit},
    ]
