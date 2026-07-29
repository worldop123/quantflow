#!/usr/bin/env bash
# ============================================================
# Crypto AI Trading SaaS — 一键部署脚本(Linux / macOS Bash)
# ============================================================
# 用法:
#   bash scripts/deploy.sh                 # 交互模式(推荐首次部署)
#   bash scripts/deploy.sh --non-interactive # 非交互模式(CI / 已配置 .env)
#   bash scripts/deploy.sh --build-only    # 仅构建镜像不启动
#   bash scripts/deploy.sh --reset         # 停止并删除全部容器与卷(危险!清库)
#
# 功能:
#   1. 校验 docker / docker compose v2 前置依赖
#   2. 若 .env 不存在则从 .env.example 复制并自动生成安全密钥
#      (Fernet 主密钥 / JWT 密钥 / PG 密码),可选填入 DeepSeek Key
#   3. 构建后端 / 前端镜像(docker compose build)
#   4. 启动全部服务(docker compose up -d)
#   5. 轮询健康检查,输出访问地址与下一步指引
#
# 约束:本脚本不写入任何真实交易所 / LLM Key 明文到 .env,
#       仅生成随机占位与可选项提示;敏感 Key 由用户事后手动填入 .env。
# ============================================================
set -euo pipefail

# ---------- 参数解析 ----------
INTERACTIVE=1
BUILD_ONLY=0
RESET=0
ENV_FILE=".env"
while [[ $# -gt 0 ]]; do
    case "$1" in
        --non-interactive) INTERACTIVE=0; shift ;;
        --build-only)      BUILD_ONLY=1; shift ;;
        --reset)           RESET=1; shift ;;
        --env)             ENV_FILE="$2"; shift 2 ;;
        -h|--help)
            sed -n '2,20p' "$0"; exit 0 ;;
        *) echo "未知参数: $1"; exit 1 ;;
    esac
done

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

# ---------- 工具函数 ----------
c() { printf '\033[0;36m'; }   # cyan (step)
g() { printf '\033[0;32m'; }   # green (ok)
y() { printf '\033[0;33m'; }   # yellow (warn)
r() { printf '\033[0;31m'; }   # red (err)
n() { printf '\033[0m'; }      # reset
step() { printf "\n$(c)[*]$n %s\n" "$1"; }
ok()   { printf "    $g[OK]$n %s\n" "$1"; }
warn() { printf "    $y[!]$n %s\n" "$1"; }
die()  { printf "    $r[X]$n %s\n" "$1" >&2; exit 1; }

random_hex() {
    # $1 = 字节数,输出 hex
    openssl rand -hex "${1:-32}" 2>/dev/null || head -c "${1:-32}" /dev/urandom | xxd -p | tr -d '\n'
}
fernet_key() {
    # Fernet urlsafe base64 32 字节密钥
    python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())" 2>/dev/null \
        || openssl rand -base64 32 | tr '+/' '-_' | tr -d '='
}
set_env() {
    # $1=file $2=key $3=value:存在则替换,否则追加
    local file="$1" key="$2" val="$3"
    if grep -qE "^${key}=" "$file" 2>/dev/null; then
        # 兼容 macOS sed(需 -i '')
        if [[ "$(uname)" == "Darwin" ]]; then
            sed -i '' "s|^${key}=.*|${key}=${val}|" "$file"
        else
            sed -i "s|^${key}=.*|${key}=${val}|" "$file"
        fi
    else
        printf '%s=%s\n' "$key" "$val" >> "$file"
    fi
}

# ---------- 0. 危险重置 ----------
if [[ $RESET -eq 1 ]]; then
    step "重置:停止并删除全部容器与卷(数据将清空!)"
    if [[ $INTERACTIVE -eq 1 ]]; then
        read -rp "确认删除全部数据?(输入 YES 继续) " confirm
        [[ "$confirm" == "YES" ]] || die "已取消"
    fi
    docker compose down -v --rmi local >/dev/null 2>&1 || true
    ok "已停止并删除容器/卷/本地镜像"
    exit 0
fi

# ---------- 1. 前置依赖校验 ----------
step "校验前置依赖"
command -v docker >/dev/null 2>&1 || die "未检测到 docker。请安装:https://docs.docker.com/engine/install/"
if ! docker compose version >/dev/null 2>&1; then
    die "未检测到 docker compose v2 插件。请安装 Compose v2。"
fi
ok "Docker + Compose 就绪: $(docker compose version --short)"
if ! docker info >/dev/null 2>&1; then
    die "Docker daemon 未运行(用户是否在 docker 组?或执行 sudo systemctl start docker)"
fi
ok "Docker daemon 运行中"

# ---------- 2. .env 初始化 ----------
ENV_ABS="$REPO_ROOT/$ENV_FILE"
if [[ ! -f "$ENV_ABS" ]]; then
    step "首次部署:从 .env.example 生成 .env 并写入安全密钥"
    cp "$REPO_ROOT/.env.example" "$ENV_ABS"
    ok "已复制 .env.example -> .env"

    PG_PWD="$(random_hex 24)"
    JWT_SECRET="$(random_hex 48)"
    FERNET="$(fernet_key)"

    set_env "$ENV_ABS" "POSTGRES_PASSWORD" "$PG_PWD"
    set_env "$ENV_ABS" "DATABASE_URL" "postgresql+asyncpg://cc:${PG_PWD}@postgres:5432/cc"
    set_env "$ENV_ABS" "DATABASE_SYNC_URL" "postgresql://cc:${PG_PWD}@postgres:5432/cc"
    set_env "$ENV_ABS" "SECRET_KEY" "$JWT_SECRET"
    set_env "$ENV_ABS" "MASTER_ENCRYPTION_KEY" "$FERNET"
    ok "已生成 POSTGRES_PASSWORD / SECRET_KEY / MASTER_ENCRYPTION_KEY(随机)"

    if [[ $INTERACTIVE -eq 1 ]]; then
        echo ""
        printf "$y请填入核心 LLM Key(留空跳过,事后可编辑 .env):$n\n"
        read -rp "  DEEPSEEK_API_KEY (回车跳过): " ds_key
        if [[ -n "$ds_key" ]]; then set_env "$ENV_ABS" "DEEPSEEK_API_KEY" "$ds_key"; ok "已写入 DEEPSEEK_API_KEY"; fi
        read -rp "  FEISHU_BOT_WEBHOOK (回车跳过): " fw
        if [[ -n "$fw" ]]; then set_env "$ENV_ABS" "FEISHU_BOT_WEBHOOK" "$fw"; ok "已写入 FEISHU_BOT_WEBHOOK"; fi
        read -rp "  TELEGRAM_BOT_TOKEN (回车跳过): " tg
        if [[ -n "$tg" ]]; then set_env "$ENV_ABS" "TELEGRAM_BOT_TOKEN" "$tg"; ok "已写入 TELEGRAM_BOT_TOKEN"; fi
    fi
    warn "其余 Key(交易所 / 飞书应用 / Telegram chat_id 等)请事后编辑 .env 或经管理端「系统配置→密钥仓库」填写"
else
    ok ".env 已存在,跳过密钥生成(如需重置请删除 .env 后重跑)"
fi

# ---------- 3. 构建镜像 ----------
step "构建后端 / 前端镜像(docker compose build)"
# set +e 临时关闭,捕获构建退出码(构建日志直接输出到终端)
set +e
docker compose build --pull
build_rc=$?
set -e
if [[ $build_rc -ne 0 ]]; then
    die "镜像构建失败,见上方日志(常见:网络拉取超时,重跑本脚本即可)"
fi
ok "镜像构建完成"

if [[ $BUILD_ONLY -eq 1 ]]; then
    ok "--build-only 已指定,跳过启动"
    exit 0
fi

# ---------- 4. 启动服务 ----------
step "启动全部服务(docker compose up -d)"
docker compose up -d
ok "容器已启动"

# ---------- 5. 健康检查轮询 ----------
step "等待服务健康(最长 180s)"
BACKEND_PORT="$(grep -E '^BACKEND_PORT=' "$ENV_ABS" | cut -d= -f2- || true)"
FRONTEND_PORT="$(grep -E '^FRONTEND_PORT=' "$ENV_ABS" | cut -d= -f2- || true)"
BACKEND_PORT="${BACKEND_PORT:-8000}"
FRONTEND_PORT="${FRONTEND_PORT:-3000}"
OMNIROUTE_PORT="$(grep -E '^OMNIROUTE_PORT=' "$ENV_ABS" | cut -d= -f2- || true)"
OMNIROUTE_PORT="${OMNIROUTE_PORT:-20128}"

deadline=$(( $(date +%s) + 180 ))
declare -A healthy=()
expected=("postgres" "redis" "kafka" "backend" "frontend" "omniroute")
while [[ $(date +%s) -lt $deadline && ${#healthy[@]} -lt ${#expected[@]} ]]; do
    sleep 5
    while IFS= read -r line; do
        [[ -z "$line" ]] && continue
        svc=$(echo "$line" | jq -r '.Service // empty' 2>/dev/null || echo "$line" | grep -oE '"Service":"[^"]+"' | cut -d'"' -f4)
        hlth=$(echo "$line" | jq -r '.Health // empty' 2>/dev/null || echo "$line" | grep -oE '"Health":"[^"]+"' | cut -d'"' -f4)
        if [[ -n "$svc" && -n "$hlth" && "$hlth" == "healthy" && -z "${healthy[$svc]:-}" ]]; then
            healthy["$svc"]=1
            ok "$svc healthy"
        fi
    done < <(docker compose ps --format json 2>/dev/null)
done

# backend HTTP 探活
if curl -sf "http://localhost:${BACKEND_PORT}/health" -o /dev/null -m 5 2>/dev/null; then
    ok "backend /health -> 200 OK"
else
    warn "backend /health 暂未就绪(可能仍在迁移/初始化,30s 后再访问)"
fi

# ---------- 6. 输出访问指引 ----------
step "部署完成 — 访问地址与下一步"
echo ""
printf "$(c)  ===== 访问地址 =====$(n)\n"
printf "$(g)  前端控制台:    http://localhost:${FRONTEND_PORT}$(n)\n"
printf "$(g)  后端 API:      http://localhost:${BACKEND_PORT}/health$(n)\n"
printf "$(g)  OmniRoute 面板: http://localhost:${OMNIROUTE_PORT}$(n)\n"
echo ""
printf "$(c)  ===== 端口分配表(固定不变) =====$(n)\n"
printf "$(y)  前端 (frontend):    ${FRONTEND_PORT}$(n)\n"
printf "$(y)  后端 (backend):     ${BACKEND_PORT}$(n)\n"
printf "$(y)  PostgreSQL:        5432(数据层标准端口)$(n)\n"
printf "$(y)  Redis:             6379(数据层标准端口)$(n)\n"
printf "$(y)  OmniRoute:         ${OMNIROUTE_PORT}(第三方网关,容器内 20128)$(n)\n"
printf "$(y)  自建服务预留:      3001-3005(尚未分配)$(n)\n"
echo ""
printf "$(c)  ===== 默认管理员(首次登录后请立即修改密码) =====$(n)\n"
printf "$(y)  邮箱: admin@admin.com$(n)\n"
printf "$(y)  密码: adminAdmin123$(n)\n"
echo ""
printf "$(c)  ===== 国内部署提醒 =====$(n)\n"
printf "$(y)  国内直连 binance/okx 等交易所会被墙,请在 .env 配置:$(n)\n"
printf "$(y)    EXCHANGE_HTTPS_PROXY=http://127.0.0.1:7890  (改成你的本地 VPN 代理端口)$(n)\n"
printf "$(y)  海外服务器部署留空即可直连。$(n)\n"
echo ""
printf "$(c)  ===== 常用命令 =====$(n)\n"
printf "$(y)  查看状态:   docker compose ps$(n)\n"
printf "$(y)  跟踪日志:   docker compose logs -f backend$(n)\n"
printf "$(y)  停止:       docker compose down$(n)\n"
printf "$(y)  重置(清库): bash scripts/deploy.sh --reset$(n)\n"
echo ""

missing=()
for svc in "${expected[@]}"; do
    [[ -z "${healthy[$svc]:-}" ]] && missing+=("$svc")
done
if [[ ${#missing[@]} -gt 0 ]]; then
    warn "以下服务尚未 healthy: $(IFS=,; echo "${missing[*]}")(请查 docker compose logs <service>)"
fi
ok "一键部署流程结束"
