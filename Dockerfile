# scholarspider 的容器镜像：Python + Edge。
#
# 为什么值得做：`tests/test_cnki_workflow.py` / `test_browser_download.py` /
# `test_anti_bot_matrix.py` 那几十条用例要一台装了 Edge 的机器，而 CI 的
# ubuntu-latest 没有 Edge——于是浏览器用例只能在 windows-latest 上跑。有了这个
# 镜像，它们在 Linux 容器里也能跑，而且装的是一份全新的依赖。
#
# 不钉 msedgedriver 的版本：Selenium 4.6+ 的 Selenium Manager 会在第一次用到
# Edge 时自己下匹配的那一份。手钉版本的话，Edge 一升级镜像就悄悄失效了。
# 基础镜像可覆盖。默认值是与项目实测环境一致的 3.13；写成 ARG 是因为
# **Docker Hub 不一定连得上**（本机就连不上，registry-1.docker.io 直接超时），
# 而镜像源里可能只有别的 tag。覆盖它就能在拉不到默认镜像的机器上把整条构建链
# 验一遍：
#
#     docker build --build-arg PYTHON_IMAGE=python:latest -t scholarspider .
#
# 覆盖只是权宜之计：默认的 python:3.13-slim 才是要发布的那份。
ARG PYTHON_IMAGE=python:3.13-slim
FROM ${PYTHON_IMAGE}

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONIOENCODING=utf-8 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# 装 Edge 用微软的 apt 仓库，而不是下载 .deb：.deb 的文件名里带版本号，
# 每次 Edge 升级都要改 Dockerfile。
#
# nodejs 也装：前端那三条检查（模块图、纯函数、真的用 node 加载每个模块）在没
# node 时会**静默跳过**。一个「用来跑完整套件」的镜像不该在没人注意的情况下少跑
# 三条检查。
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl gnupg nodejs \
 && install -d -m 0755 /etc/apt/keyrings \
 && curl -fsSL https://packages.microsoft.com/keys/microsoft.asc \
      | gpg --dearmor -o /etc/apt/keyrings/microsoft.gpg \
 && echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/microsoft.gpg] https://packages.microsoft.com/repos/edge stable main" \
      > /etc/apt/sources.list.d/microsoft-edge.list \
 && apt-get update \
 && apt-get install -y --no-install-recommends microsoft-edge-stable \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# 依赖单独一层：改代码不必重装依赖。
COPY requirements.txt requirements-dev.txt ./
RUN python -m pip install --no-cache-dir -r requirements-dev.txt

COPY pyproject.toml README.md LICENSE ./
COPY academic_spider.py spider_index.py ./
COPY spider/ ./spider/
COPY web/ ./web/
COPY tests/ ./tests/

# 装项目自己。**这一步不能省**：`pip install -r requirements.txt` 只装依赖，
# 而 `scholarspider` / `scholarspider-web` 两个命令是安装本项目时才生成的。
# 少了它，镜像构建成功、CMD 却报 "scholarspider: not found"——实测踩过。
# --no-deps 是因为依赖已经按 requirements 装好了，这里只装包本身，快且不动依赖层。
RUN python -m pip install --no-cache-dir --no-deps .

# 非 root 用户。Chromium/Edge 的沙箱在 root 下会被拒绝，而在爬虫里常驻
# --no-sandbox 是把全平台的隔离降到迁就一个容器——两者相比，建个普通用户更划算。
RUN useradd --create-home --shell /bin/bash spider \
 && mkdir -p /app/out \
 && chown -R spider:spider /app
USER spider

# 容器里没有 user namespace，Chromium 的沙箱起不来（"Chrome instance exited"）。
# 这个变量是**显式**的：make_driver 只在它被设置时才加 --no-sandbox，所以本机
# 跑的时候沙箱照旧开着。同一个开关还带上 --disable-dev-shm-usage，于是不必再要求
# `docker run --shm-size=1g`。
ENV SPIDER_NO_SANDBOX=1

# 容器里没有桌面，但 make_driver 的 headless=True 走的是 --headless=new，
# 不需要 X。PROBE 用的有头模式在容器里没有意义，这里不提供。

CMD ["scholarspider", "--help"]
