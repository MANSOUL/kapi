# P8 部署说明（主 agent 照做，试点不自动部署）

P8 引进 4 个 vendor 文档技能（pdf/docx/xlsx/pptx），改动分三部分：
agent 镜像（loader + vendor 文件）、沙箱镜像（新增）、
server `.env`（SANDBOX_IMAGE 指向新镜像）。

## 1. 拉代码

```bash
cd /opt/multi-tenant-agent
git pull   # 拿到 P8 提交（见 git log）
```

## 2. 构建两个镜像

```bash
# agent 镜像：loader 改了 + skills/vendor/ 进镜像（Dockerfile 已有 COPY skills/）
# 沙箱镜像：新服务，vendor 脚本与文档依赖烘在里面
docker compose --profile build build agent-image sandbox-image
```

注意：沙箱镜像较大（pandas + markitdown 会拉 onnxruntime 等，
约几百 MB），第一次构建要几分钟；构建走阿里云镜像
（sandbox/Dockerfile 里已写死 `--index-url`，和 agent 镜像一致）。
若某 pin 死版本在阿里云镜像上暂时没有，报错会指明是哪个包——
把 `sandbox/requirements.txt` 里那行的 `==x.y.z` 去掉重编即可。

先验证沙箱镜像本身（不用等聊天）：

```bash
docker run --rm multi-tenant-agent-sandbox:latest python3 -c \
  "import pypdf, pdfplumber, PIL, pdf2image, reportlab, docx, pptx, openpyxl, pandas, markitdown, defusedxml, lxml; print('deps ok')"
docker run --rm multi-tenant-agent-sandbox:latest which pdftoppm
docker run --rm multi-tenant-agent-sandbox:latest ls /skills/pdf/scripts/ /skills/docx/scripts/ /skills/xlsx/scripts/ /skills/pptx/scripts/
```

三条都过才算镜像可用。`pdftoppm` 找不到 = poppler-utils 没装上；
`/skills/...` 为空 = COPY 路径不对，不要继续往下走。

## 3. 改 server `.env`

```bash
# 把 SANDBOX_IMAGE 改成新镜像（原来是 python:3.12-slim）
SANDBOX_IMAGE=multi-tenant-agent-sandbox:latest
```

网关会把它透传给租户容器（`gateway/infra/runtime.py` 的
FORWARD_ENVS 白名单里有 SANDBOX_IMAGE，不用改代码）。

## 4. 重启网关（拿新 `.env`），租户容器自动重建

```bash
docker compose up -d --build
```

- `docker compose up -d` 会按新 `.env` 重建网关容器；
  网关重建后，下次聊天时 P2 的 digest 比对会发现 agent 镜像变了，
  自动重建租户容器——新租户容器同时拿到新 agent 镜像
  （P8 loader）和新 SANDBOX_IMAGE。
- **顺序不能反**：必须先重建网关、再让租户容器重建。
  如果某个租户容器恰好在网关重建之前被重建过，
  它拿到的还是旧 SANDBOX_IMAGE，会一直用到下一次镜像变化。
  稳妥做法是部署后直接删一次租户容器（数据在卷里，不丢）：
  `docker rm -f mt-tenant-demo mt-tenant-tenant-a`，
  下次聊天时网关按新镜像 + 新 SANDBOX_IMAGE 重建。
- 旧的 `python:3.12-slim` 沙箱镜像不用删，留着当回退：
  万一新镜像有问题，把 `.env` 改回去、重建网关、删租户容器即可。

## 5. 线上验证（按顺序，每步都过才算完）

```bash
# 租户容器里确认新镜像与新沙箱变量
docker exec mt-tenant-demo printenv SANDBOX_IMAGE
# 应输出 multi-tenant-agent-sandbox:latest
docker exec mt-tenant-demo ls /app/skills/vendor/pdf/
# 应有 SKILL.md、LICENSE.txt、FORMS.md、REFERENCE.md、scripts/
```

再用 demo 账号各聊一句（走聊天验证 exec 真进沙箱）：

1. PDF：先 `write` 一个测试方法——让 agent 用 pypdf
   读一个已有的 PDF（或先让它用 reportlab 生成一个一页 PDF 再读回来），
   回复里应出现提取出的文字，且 exec 输出带 `[沙箱容器]`。
2. XLSX：让 agent 用 openpyxl 新建一个带公式的表格再读回；
   注意公式值在 Excel 打开前显示为空是**预期内**的
   （recalc 需 LibreOffice，本次未提供），不要当成 bug。
3. DOCX：让 agent 用 python-docx 读一个 .docx；
   若它说要用 pandoc 或 npm install，让它按技能里的 Kapi 环境说明走
   python-docx——pandoc/Node 都没装。
4. PPTX：让 agent 用 slide_text.py 读一个 .pptx 的文本；
   新建演示文稿会失败是**预期内**的（需 Node，未提供）。

## 已知限制（不要当成部署失败）

- 沙箱是 `--read-only --network none`：脚本只能读写租户 workspace
  里的路径，不能写 /tmp、不能联网、不能 pip/npm install。
  recalc.py、soffice.py 走的 LibreOffice 路径在沙箱里跑不到，
  属于已知的延期项，不是镜像坏了。
- docx/pptx 的创建、xlsx 的公式重算、视觉 QA / 缩略图，
  本次试点都不提供（原因见 `skills/vendor/README.md`）。
- vendor 技能的脚本无条件覆盖输出：让 agent 写文件前先备份
  是 Kapi 环境说明里写明的要求。
