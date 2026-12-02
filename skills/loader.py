"""技能层（P7 自家技能 + P8 vendor 技能）：按需加载 SKILL.md 全文。

内置原语只有 read/write/edit/exec/fetch 五个，
记忆/待办/提醒/做网页的能力由自家四个技能文件提供，
PDF / Word / Excel / PPT 的能力由 vendor 四个技能提供。

自家技能：skills/<name>/SKILL.md，六段结构，无 frontmatter。
vendor 技能：skills/vendor/<name>/SKILL.md，原样 vendored 的
Anthropic 官方技能（Apache-2.0，见 skills/vendor/README.md），
标准格式：SKILL.md 开头有 YAML frontmatter（name/description/
license）+ 正文 + scripts/。loader 只用标准库解析 frontmatter，
不引入 PyYAML；注入时去掉 frontmatter，只给正文，并在前面加
一段 Kapi 环境说明（脚本位置、已装依赖、未提供的能力），
vendor 文件本身一个字不动。

上下文组装时按 match_skills(user_text) 的命中结果，
用 skill_prompt_block(user_text) 把技能全文拼进系统提示。
"""
import re
from pathlib import Path

SKILL_NAMES = ("memory", "todo", "reminder", "webpage", "persona",
               "pdf", "docx", "xlsx", "pptx", "mcp")

# 自家技能（P7）：只在 skills/<name>/SKILL.md。
BUILTIN_SKILLS = ("memory", "todo", "reminder", "webpage", "persona",
                  "mcp")

# vendor 技能（P8）：Anthropic 官方技能原样 vendored 在
# skills/vendor/<name>/，见 skills/vendor/README.md。
VENDOR_SKILLS = ("pdf", "docx", "xlsx", "pptx")

SUMMARIES = {
    "memory": "记住用户说过的长期事实，需要时再查出来回答。",
    "todo": "管理用户的待办事项：加待办、列待办、完成待办。",
    "reminder": "按用户说的时间设提醒、改提醒时间；到点后在下次聊天时当面提醒。",
    "webpage": "用户让做网页/页面/HTML 时，写一个静态网页文件，并给用户能打开的链接。",
    "persona": "用户想换人设、改说话风格时，把新的人设写进 workspace/persona.md，下一轮就按新的人设说话。",
    "pdf": "读/改 PDF：提文字表格、填表、合并拆分、转图片（纯 Python，沙箱内可用；转图需 poppler，已装）。",
    "docx": "读/改 Word 文档：读取用 python-docx，合并 run、批注、校验可用；新建文档依赖 Node，本次未提供。",
    "xlsx": "读/改 Excel 表格：openpyxl/pandas 读写、markitdown 速览；公式重算依赖 LibreOffice，本次未提供，公式值需在 Excel 里打开后才显示。",
    "pptx": "读/改 PPT 演示文稿：读取用 python-pptx，复制页、校验可用；新建演示文稿依赖 Node，本次未提供。",
    "mcp": "接外部 MCP 服务器：把服务器写进 workspace/mcp_servers.json，下一轮就能调它的工具（mcp__<服务器>__<工具>）；服务器连不上时照常聊天。",
}

# 确定性关键词匹配：技能名 -> 命中词（按 SKILL_NAMES 的固定顺序返回）。
# 自家技能保持 P7 的子串匹配，一个字没动。
_KEYWORDS = {
    "memory": ("记住", "记一下", "请记住", "别忘了", "不要忘了", "你记得", "你还记得"),
    "todo": ("待办", "代办"),
    "reminder": ("提醒",),
    "webpage": ("网页", "页面", ".html", "HTML"),
    "persona": ("人设", "性格", "说话风格", "说话方式", "换个风格"),
    # vendor 技能：子串词 = 文件后缀 + 中文触发词；
    # 英文触发词见 _EN_WORDS（单词边界匹配，见 match_skills）。
    "pdf": (".pdf", "PDF 文件", "pdf 文件", "PDF文件", "pdf文件"),
    "docx": (".docx", ".dotx", "Word 文档", "word 文档", "Word文档", "word文档"),
    "xlsx": (".xlsx", ".xlsm", ".xltx", ".csv", ".tsv",
             "表格", "电子表格", "Excel 表格"),
    "pptx": (".pptx", ".potx", "PPT", "幻灯片", "演示文稿"),
    "mcp": ("MCP", "mcp", "MCP 服务器", "MCP服务器", "外部工具"),
}

# vendor 技能的英文触发词：取自各技能 frontmatter description 里的
# 关键词（见 skills/vendor/README.md），单词边界匹配、忽略大小写，
# 避免 "word" 误命中 "password" 这类子串。
_EN_WORDS = {
    "pdf": ("pdf",),
    "docx": ("word", "docx", "dotx"),
    "xlsx": ("excel", "spreadsheet", "xlsx", "xlsm", "csv", "tsv"),
    "pptx": ("ppt", "pptx", "potx", "slides", "slide", "deck",
             "presentation"),
}

# Kapi 环境说明：只在注入 vendor 技能全文时加在正文前面，
# 告诉模型脚本在哪、依赖装了什么、什么能力没有。vendor 文件本身不动。
_KAPI_ENV_NOTE = (
    "【Kapi 环境说明】以下为 Anthropic 官方技能正文（Apache-2.0，"
    "见 skills/vendor/{name}/LICENSE.txt，未改动）。在 Kapi 沙箱里运行："
    "脚本在沙箱镜像内的 /skills/{name}/scripts/，用 exec 工具跑，"
    "工作目录是租户 workspace；依赖已预装，禁止 pip install / npm install；"
    "沙箱无网络；只读写用户给的文件路径。"
    "写之前先确认输出路径——官方脚本多为无条件覆盖，"
    "默认覆盖输入前先复制备份。{extra}"
)

# 每个 vendor 技能在 Kapi 环境下的能力边界（沙箱里有什么、缺什么）。
_VENDOR_ENV_EXTRA = {
    "pdf": "转图需 poppler，已装。",
    "docx": "读取用 python-docx（官方正文写 pandoc，沙箱未装）；"
            "新建文档依赖 Node，本次未提供，不要尝试 npm install。",
    "xlsx": "公式重算需 LibreOffice，本次未提供：写出的公式无缓存值，"
            "在 Excel 里打开后才显示，不要跑 recalc.py。",
    "pptx": "新建演示文稿依赖 Node，本次未提供；"
            "缩略图/视觉 QA 需 LibreOffice，未提供。",
}


def _skill_dir(name):
    """技能目录：自家 skills/<name>/，vendor skills/vendor/<name>/。"""
    base = Path(__file__).resolve().parent
    if name in VENDOR_SKILLS:
        return base / "vendor" / name
    return base / name


def parse_frontmatter(text):
    """解析标准 SKILL.md 开头的 YAML frontmatter（只用标准库）。

    返回 (meta, body)：meta 是 {key: value}，body 是去掉 frontmatter
    后的正文。没有 frontmatter（自家技能）时 meta={}、body=原文。
    只认最简单的 `key: value` 行，值两侧的引号会去掉，
    双引号内的 \\" 还原成 "；解析不了的行直接跳过，不报错。
    """
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return {}, text
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            meta = {}
            for line in lines[1:i]:
                if ":" not in line:
                    continue
                key, _, value = line.partition(":")
                key = key.strip()
                value = value.strip()
                if not key or not value:
                    continue
                if len(value) >= 2 and value[0] == value[-1] == '"':
                    value = value[1:-1].replace('\\"', '"')
                elif len(value) >= 2 and value[0] == value[-1] == "'":
                    value = value[1:-1].replace("''", "'")
                meta[key] = value
            return meta, "\n".join(lines[i + 1:])
    return {}, text


def skill_meta(name):
    """读技能的 frontmatter；自家技能没有 frontmatter，返回 {}。

    name 不在技能表里时抛 ValueError（与 load_skill 一致）。
    """
    if name not in SKILL_NAMES:
        raise ValueError("未知技能：%s（可用技能：%s）" % (name, "、".join(SKILL_NAMES)))
    if name in VENDOR_SKILLS:
        path = _skill_dir(name) / "SKILL.md"
        meta, _ = parse_frontmatter(path.read_text(encoding="utf-8"))
        return meta
    return {}


def load_skill(name):
    """读技能全文；vendor 技能去掉 frontmatter 只返回正文。

    name 不在技能表里时抛 ValueError。
    """
    if name not in SKILL_NAMES:
        raise ValueError("未知技能：%s（可用技能：%s）" % (name, "、".join(SKILL_NAMES)))
    path = _skill_dir(name) / "SKILL.md"
    text = path.read_text(encoding="utf-8")
    if name in VENDOR_SKILLS:
        _, text = parse_frontmatter(text)
    return text


def skill_summaries():
    """每行 "技能：<name>——<一句话>"，固定顺序：
    memory/todo/reminder/webpage/persona/pdf/docx/xlsx/pptx。
    """
    return "\n".join(
        "技能：%s——%s" % (name, SUMMARIES[name]) for name in SKILL_NAMES
    )


def _match_en_words(name, text):
    """英文触发词：单词边界匹配、忽略大小写。"""
    words = _EN_WORDS.get(name)
    if not words:
        return False
    pattern = r"\b(" + "|".join(re.escape(w) for w in words) + r")\b"
    return re.search(pattern, text, re.IGNORECASE) is not None


def match_skills(user_text):
    """确定性关键词匹配，固定顺序返回命中的技能名；无命中返回 []。

    自家技能：P7 的子串匹配，一个字没动。
    vendor 技能：子串词（后缀 + 中文）或英文单词边界匹配。
    """
    text = user_text or ""
    hit = []
    for name in SKILL_NAMES:
        if any(k in text for k in _KEYWORDS[name]):
            hit.append(name)
        elif _match_en_words(name, text):
            hit.append(name)
    return hit


def _vendor_block(name, body):
    """vendor 技能的注入块：Kapi 环境说明 + 官方正文。"""
    note = _KAPI_ENV_NOTE.format(
        name=name, extra=_VENDOR_ENV_EXTRA[name])
    return "%s\n\n%s" % (note, body)


def skill_prompt_block(user_text):
    """无命中返回 ""；有命中返回技能全文块，供拼进系统提示。

    自家技能：全文原样；vendor 技能：前面加 Kapi 环境说明。
    """
    names = match_skills(user_text)
    if not names:
        return ""
    parts = []
    for name in names:
        body = load_skill(name)
        if name in VENDOR_SKILLS:
            body = _vendor_block(name, body)
        parts.append("### %s\n%s" % (name, body))
    return "## 本轮可用的技能（全文如下，按步骤做）\n\n" + "\n\n".join(parts)
