"""技能层（P7）：按需加载 skills/<name>/SKILL.md 全文。

内置原语只有 read/write/edit/exec/fetch 五个，
记忆/待办/提醒/做网页的能力由这四个技能文件提供。
上下文组装时按 match_skills(user_text) 的命中结果，
用 skill_prompt_block(user_text) 把技能全文拼进系统提示。
"""
from pathlib import Path

SKILL_NAMES = ("memory", "todo", "reminder", "webpage")

SUMMARIES = {
    "memory": "记住用户说过的长期事实，需要时再查出来回答。",
    "todo": "管理用户的待办事项：加待办、列待办、完成待办。",
    "reminder": "按用户说的时间设提醒、改提醒时间；到点后在下次聊天时当面提醒。",
    "webpage": "用户让做网页/页面/HTML 时，写一个静态网页文件，并给用户能打开的链接。",
}

# 确定性关键词匹配：技能名 -> 命中词（按 SKILL_NAMES 的固定顺序返回）。
_KEYWORDS = {
    "memory": ("记住", "记一下", "请记住", "别忘了", "不要忘了", "你记得", "你还记得"),
    "todo": ("待办", "代办"),
    "reminder": ("提醒",),
    "webpage": ("网页", "页面", ".html", "HTML"),
}


def load_skill(name):
    """读 skills/<name>/SKILL.md 全文；name 不在技能表里时抛 ValueError。"""
    if name not in SKILL_NAMES:
        raise ValueError("未知技能：%s（可用技能：%s）" % (name, "、".join(SKILL_NAMES)))
    path = Path(__file__).resolve().parent / name / "SKILL.md"
    return path.read_text(encoding="utf-8")


def skill_summaries():
    """每行 "技能：<name>——<一句话>"，固定顺序 memory/todo/reminder/webpage。"""
    return "\n".join(
        "技能：%s——%s" % (name, SUMMARIES[name]) for name in SKILL_NAMES
    )


def match_skills(user_text):
    """确定性关键词匹配，固定顺序返回命中的技能名；无命中返回 []。"""
    text = user_text or ""
    return [name for name in SKILL_NAMES if any(k in text for k in _KEYWORDS[name])]


def skill_prompt_block(user_text):
    """无命中返回 ""；有命中返回技能全文块，供拼进系统提示。"""
    names = match_skills(user_text)
    if not names:
        return ""
    parts = ["### %s\n%s" % (name, load_skill(name)) for name in names]
    return "## 本轮可用的技能（全文如下，按步骤做）\n\n" + "\n\n".join(parts)
