# 沙箱镜像（P8）：每会话 exec 容器的镜像。
# 基于 python:3.12-slim，只加 vendor 技能要的东西——
# apt 装 poppler-utils（pdf 转图要 pdftoppm），
# pip 装文档处理依赖（见 requirements.txt），
# 再把 vendor 技能的 scripts/ 拷进镜像内的 /skills/<技能>/scripts/。
#
# 为什么必须烘进镜像：沙箱起容器时只挂租户工作区卷（--network none，
# 见 agent/sandbox.py），宿主机路径挂不进去，技能脚本只能随镜像走。
# 镜像里没有 LibreOffice / pandoc / Node（见 skills/vendor/README.md
# 的能力分档）：docx/pptx 的创建路径和 xlsx 的公式重算本次延期。
FROM python:3.12-slim
# poppler-utils：pdf2image 转图要调 pdftoppm。
# 服务器在阿里云上，deb.debian.org 默认源经常卡死（2026-11-30 沙箱构建
# 时 apt-get update 在这一步卡了 12 分钟以上）；改走阿里云内网镜像，
# 和 pip 镜像同一个策略。
RUN sed -i 's|http://deb.debian.org|http://mirrors.cloud.aliyuncs.com|g' \
      /etc/apt/sources.list.d/debian.sources \
    && apt-get update -qq \
    && apt-get install -y --no-install-recommends poppler-utils \
    && rm -rf /var/lib/apt/lists/*
COPY sandbox/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir --index-url http://mirrors.cloud.aliyuncs.com/pypi/simple/ --trusted-host mirrors.cloud.aliyuncs.com -r requirements.txt
# vendor 技能脚本：只拷 scripts/，SKILL.md 由 agent 镜像里的 loader 读，
# 不用进沙箱。docx/pptx/xlsx 的 office/ 子目录含 39 个 .xsd schema，
# validate.py 校验时要读，一并拷入。
COPY skills/vendor/pdf/scripts/ /skills/pdf/scripts/
COPY skills/vendor/docx/scripts/ /skills/docx/scripts/
COPY skills/vendor/pptx/scripts/ /skills/pptx/scripts/
COPY skills/vendor/xlsx/scripts/ /skills/xlsx/scripts/
# 沙箱容器由 agent/sandbox.py 用 `docker run --rm --read-only
# --network none` 起，工作目录是租户 workspace；本镜像不需要 CMD，
# 也不常驻，构建出来给 SANDBOX_IMAGE 指就行。
