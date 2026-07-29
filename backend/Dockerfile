# ---------- Backend Dockerfile (FastAPI + uv) ----------
# 项目要求 Python>=3.12(见 pyproject.toml),使用 uv 管理依赖。
FROM python:3.12-slim AS base

# 系统依赖:build-essential 编译 C 扩展,libpq-dev 供 asyncpg,
# curl 供容器内调试,tzdata 时区数据。
ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai

# 国内网络环境下 deb.debian.org 镜像源不稳定(频繁 500 EOF),
# 切换为阿里云镜像源提升构建可靠性(对 Debian 任意代号通用)。
RUN sed -i 's|deb.debian.org|mirrors.aliyun.com|g; s|security.debian.org|mirrors.aliyun.com|g' /etc/apt/sources.list.d/debian.sources 2>/dev/null \
        || sed -i 's|deb.debian.org|mirrors.aliyun.com|g; s|security.debian.org|mirrors.aliyun.com|g' /etc/apt/sources.list \
    || true

RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential \
        libpq-dev \
        tzdata \
        gosu \
    && rm -rf /var/lib/apt/lists/* \
    && ln -snf /usr/share/zoneinfo/$TZ /etc/localtime && echo $TZ > /etc/timezone
# M16(2026-07-26):移除 curl 调试工具,减小攻击面。
# - healthcheck 用 python urllib(docker-compose 已配),不依赖 curl;
# - entrypoint.sh 仅用 sh 内建 + chown,无 curl;
# - 临时调试可用 ``docker exec cc-backend apt-get update && apt-get install -y curl``,
#   或在 Dockerfile 顶部 ARG INSTALL_DEBUG=0 控制(生产构建默认不装)。

# H18(2026-07-26):容器安全加固 —— 创建非 root 用户 appuser(UID/GID 1000),
# 主进程以 appuser 身份运行(gosu 降权),避免容器内进程以 root 执行。
# UID 1000 对齐常见宿主机用户,便于 bind mount 文件权限互通。
RUN groupadd -r -g 1000 appgroup \
    && useradd -r -u 1000 -g appgroup -m -d /home/appuser -s /bin/bash appuser \
    && mkdir -p /home/appuser/.cache/uv \
    && chown -R appuser:appgroup /home/appuser

# 安装 uv(与项目一致,通过官方 installer)
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /app

# 先复制依赖清单(利用 Docker 层缓存:源码变动不重装依赖)
COPY pyproject.toml uv.lock ./

# 同步依赖(--frozen 锁定版本,--no-dev 不装 dev 组)
RUN uv sync --frozen --no-dev

# 复制源码
COPY . .

# H18:确保 appuser 拥有 /app 下所有文件(含 .venv / logs / 源码),
# 运行时 bind mount 覆盖 /app 但命名卷(.venv / logs)由 entrypoint 修正属主。
RUN chown -R appuser:appgroup /app

# H18:entrypoint 以 root 启动(修正命名卷属主)→ gosu 降权到 appuser 执行主进程。
COPY entrypoint.sh /entrypoint.sh
# 修正 Windows CRLF 行尾(Linux /bin/sh 无法识别 \r),并赋予执行权限。
RUN sed -i 's/\r$//' /entrypoint.sh && chmod +x /entrypoint.sh

EXPOSE 8000

ENTRYPOINT ["/entrypoint.sh"]

# 生产启动:ensure_default_admin 由 lifespan 自动调用,
# alembic 迁移(若已配置)由 docker-compose 启动钩子执行。
# 端口固定 8000(SC-15 强制约束:后端只用 8000,容器内与宿主统一)。
CMD ["uv", "run", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
