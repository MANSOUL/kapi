# Vendor 技能（P8）：Anthropic 官方文档技能，原样引入

本目录下的 4 个技能是 Anthropic 官方仓库
[anthropics/skills](https://github.com/anthropics/skills) 里的
pdf / docx / pptx / xlsx，**原样拷入，一个字没改**（含 LICENSE.txt
和 pdf 的 FORMS.md / REFERENCE.md）。后续升级靠重新拷，不手动改
vendor 文件；Kapi 的适配只在 `skills/loader.py`（frontmatter 解析、
触发词、注入时加 Kapi 环境说明）和 `sandbox/`（依赖进镜像）。

来源快照：2026-11-30 从上游 `git clone --depth 1` 拉取
（本地副本 `~/workspace/upstream-anthropic-skills`，不提交进本仓库）。

## 许可

4 个技能各带一份 `LICENSE.txt`，全文都是 **Apache License 2.0**
（2004 年 1 月版）；各 `SKILL.md` frontmatter 的 license 字段都是
`Complete terms in LICENSE.txt`。注意：LICENSE 附录的版权占位符
`Copyright [yyyy] [name of copyright owner]` **未填**（无具名版权人）。
按 Apache-2.0 第 4 条再分发须：附 LICENSE 副本、修改过的文件显著
注明、保留原 attribution。39 个 `.xsd` schema 文件是 ISO/IEC 29500
与 ECMA 标准数据文件，随技能一并分发、本地读取校验。

## 安全审计（2026-11-30，通读 4 份 SKILL.md 全文 + 全部脚本）

### pdf——干净，可用
- 用途：读/提文字表格、合并拆分旋转加水印、加密解密、提图片、OCR，
  核心是填表（可填字段直接填 / 不可填加 FreeText 批注）。
- 8 个脚本全部干净：无联网、无凭证读取、无外传、无破坏性操作；
  写操作只针对命令行传入的路径。
- 依赖：pypdf、pdfplumber、Pillow、pdf2image；转图（convert_pdf_to_images.py）
  间接调 poppler 的 `pdftoppm`。文档另提 reportlab、pytesseract 等，
  不在脚本 import 里。
- 残留注意：写脚本无条件覆盖输出（不要把输出路径写成和输入同一文件）；
  convert 不自动建输出目录，调用方先建好；fill_fillable_fields.py
  依赖同目录的 extract_form_field_info.py，须在 scripts/ 内运行；
  文档示例把 PDF 口令写在命令行（qpdf --password=...），不要照抄。

### docx——干净，可用（读取走 Kapi 适配，创建延期）
- 用途：创建 / 读取 / 编辑 Word 文档，另有合并 run、批注、接受修订、XSD 校验。
- 15 个 .py 脚本全部干净：无联网、无凭证读取、无外传；写操作只针对
  命令行传入的路径/解包目录。
- **创建唯一路径是 Node docx-js**，技能内无现成 .js 脚本（须现写）——
  Kapi 本次不提供 Node，创建能力延期（见下“能力分档”）。
- **读取官方只写 pandoc**（`pandoc -t markdown`），技能根本没引入
  python-docx。Kapi 适配：读取用 python-docx（已进沙箱镜像），
  不装 pandoc。
- 依赖（纯 Python 部分）：defusedxml、lxml；另需 LibreOffice 的是
  accept_changes.py（接受修订走 LO 宏）和校验转 PDF 步骤。
- 残留注意：`office/soffice.py` 含 LD_PRELOAD shim（AF_UNIX 被禁时
  gcc 现场编译 C 代码注入 LibreOffice）——沙箱里没有 soffice，
  该路径跑不到，见下；accept_changes.py 写固定 `/tmp` 路径；
  merge_runs.py / comment.py / validate.py --auto-repair 缺省覆盖输入，
  调用前先备份；validate.py 提到的 scripts/recalc.py 不在本技能
  目录中（悬空引用，属 xlsx 技能）。

### xlsx——干净，可用（公式重算延期）
- 用途：openpyxl/pandas 创建编辑表格、markitdown 速览、
  LibreOffice 重算公式并校验零公式错误。
- 11 个 .py 脚本全部干净：无联网、无凭证读取、无外传；写回只针对
  命令行传入的文件（recalc.py 用临时文件 + os.replace 原子替换）。
- 依赖（纯 Python 部分）：openpyxl、pandas、markitdown、defusedxml、lxml。
- **公式重算（recalc.py）全程依赖 LibreOffice**，无 LO 时返回
  `soffice not found on PATH`。Kapi 本次不装 LO：openpyxl 写出的公式
  无缓存值（`data_only=True` 读回为 None），“零公式错误”门禁跑不了。
  Kapi 环境说明里已写明不要跑 recalc.py，公式值在 Excel 里打开后才显示。
- 残留注意：recalc.py 原地改写传入文件（只替换公式值所在的 sheet XML），
  无自动备份；validate.py 明确拒绝校验 xlsx。

### pptx——干净，可用（创建延期）
- 用途：创建 / 读取 / 编辑 / 校验 / 视觉 QA 演示文稿。
- 17 个脚本文件全部干净：无联网、无凭证读取、无外传；
  路径安全由 `office/helpers/__init__.py` 的 safe_extract/rezip 集中把关
  （防 zip-slip、符号链接、绝对路径）。
- **创建唯一路径是 Node pptxgenjs**（SKILL 强制，不用 python-pptx 创建），
  apply_theme.js 也是 Node——Kapi 本次不提供 Node，创建能力延期。
- 读取走 `slide_text.py`（python-pptx，纯 Python）；编辑走解包 +
  add_slide.py / clean.py（纯 Python，defusedxml）；校验走 validate.py +
  本地 XSD（defusedxml + lxml）。
- 依赖（纯 Python 部分）：python-pptx、Pillow（仅 thumbnail.py）、
  defusedxml、lxml。视觉 QA / 缩略图 / .ppt 转换需 LibreOffice + pdftoppm，
  本次未提供。
- 残留注意：add_slide.py 无 `-o` 时原地重写输入包；clean.py 删孤儿文件
  （有 RefusedToClean 熔断，跑前须备份）；validate.py --auto-repair
  写回原包；`office/soffice.py` 的 LD_PRELOAD shim 与 docx 同款，
  沙箱里没有 soffice，跑不到。

### 共通：soffice.py 的 LD_PRELOAD shim
docx / pptx / xlsx 三个技能共用同一份 `office/soffice.py`，其中
`_ensure_shim()` 在 AF_UNIX 被禁时用 gcc 现场编译内嵌 C 源码为
`/tmp/lo_socket_shim.so`，再 LD_PRELOAD 注入 LibreOffice 进程。
代码本身用途正当（沙箱兼容），但属于“编译并注入原生代码”。
**本次试点沙箱镜像不装 LibreOffice，所以该路径 unreachable，
不构成实际风险。** 将来若引进 LibreOffice，须先重评是否接受该模式。

## 能力分档（Kapi 沙箱内）

| 技能 | 端到端可用 | 延期 / 未提供 |
|---|---|---|
| pdf | 读、填表、合并拆分、转图（poppler 已装） | OCR（pytesseract 未装）、qpdf/pdftk 命令行 |
| docx | 读取（python-docx，Kapi 适配）、合并 run、批注、XSD 校验 | 新建文档（Node docx-js）、接受修订与转 PDF 校验（LibreOffice） |
| xlsx | 创建、编辑、读取、速览（openpyxl/pandas/markitdown） | 公式重算（LibreOffice）、零公式错误门禁 |
| pptx | 读取（python-pptx）、复制页、编辑、XSD 校验 | 新建演示文稿（Node pptxgenjs）、缩略图/视觉 QA（LibreOffice） |

## 升级方法

上游有更新时：重新 `git clone --depth 1 anthropics/skills`，
把新的 pdf / docx / pptx / xlsx 四个目录拷过来覆盖本目录，
重跑审计（重点看新增脚本有无联网/读凭证/外传），
再按 `sandbox/requirements.txt` 补依赖。不要手动改 vendor 文件——
改了下次升级就合并不上。
