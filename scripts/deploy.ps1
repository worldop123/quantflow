# ============================================================
# Crypto AI Trading SaaS — 一键部署脚本(Windows PowerShell)
# ============================================================
# 用法:
#   .\scripts\deploy.ps1                 # 交互模式(推荐首次部署)
#   .\scripts\deploy.ps1 -NonInteractive # 非交互模式(CI / 已配置 .env)
#   .\scripts\deploy.ps1 -BuildOnly      # 仅构建镜像不启动
#   .\scripts\deploy.ps1 -Reset          # 停止并删除全部容器与卷(危险!清库)
#
# 功能:
#   1. 校验 Docker / Docker Compose 前置依赖
#   2. 若 .env 不存在则从 .env.example 复制并自动生成安全密钥
#      (Fernet 主密钥 / JWT 密钥 / PG 密码),可选填入 DeepSeek Key
#   3. 构建后端 / 前端镜像(docker compose build)
#   4. 启动全部服务(docker compose up -d)
#   5. 轮询健康检查,输出访问地址与下一步指引
#
# 约束:本脚本不写入任何真实交易所 / LLM Key 明文到 .env,
#       仅生成随机占位与可选项提示;敏感 Key 由用户事后手动填入 .env。
# ============================================================

[CmdletBinding()]
param(
    [switch]$NonInteractive,
    [switch]$BuildOnly,
    [switch]$Reset,
    [string]$EnvFile = ".env"
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

# ---------- 工具函数 ----------
function Write-Step($msg) { Write-Host "`n[*] $msg" -ForegroundColor Cyan }
function Write-Ok($msg)   { Write-Host "    [OK] $msg" -ForegroundColor Green }
function Write-Warn2($msg){ Write-Host "    [!] $msg" -ForegroundColor Yellow }
function Write-Err($msg)   { Write-Host "    [X] $msg" -ForegroundColor Red; exit 1 }

function Test-Command($name) {
    return [bool](Get-Command $name -ErrorAction SilentlyContinue)
}

function New-RandomHex($bytes = 32) {
    # 密码学安全的随机 hex 字符串(小写)
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    $buf = New-Object byte[] $bytes
    $rng.GetBytes($buf)
    # BitConverter.ToString 输出大写带连字符(如 "A1B2-..."),需去连字符 + 转小写
    return ([BitConverter]::ToString($buf) -replace '-', '').ToLower()
}

function New-FernetKey {
    # Fernet urlsafe base64 32 字节密钥
    $key = New-Object byte[] 32
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($key)
    return [Convert]::ToBase64String($key)
}

function Set-EnvVar($file, $key, $value) {
    # .env 是 KEY=VALUE 纯文本;若 key 已存在则替换值,否则追加。
    $content = if (Test-Path $file) { Get-Content $file -Raw -ErrorAction SilentlyContinue } else { "" }
    if ($content -match "(?m)^$key\s*=") {
        $content = $content -replace "(?m)^$key\s*=.*$", "$key=$value"
    } else {
        $content = $content.TrimEnd("`r", "`n") + "`r`n$key=$value`r`n"
    }
    Set-Content -Path $file -Value $content -NoNewline:$false -Encoding UTF8
}

# ---------- 0. 危险重置 ----------
if ($Reset) {
    Write-Step "重置:停止并删除全部容器与卷(数据将清空!)"
    if (-not $NonInteractive) {
        $confirm = Read-Host "确认删除全部数据?(输入 YES 继续)"
        if ($confirm -ne "YES") { Write-Err "已取消" }
    }
    docker compose down -v --rmi local 2>&1 | Out-Null
    Write-Ok "已停止并删除容器/卷/本地镜像"
    exit 0
}

# ---------- 1. 前置依赖校验 ----------
Write-Step "校验前置依赖"
if (-not (Test-Command docker)) {
    Write-Err "未检测到 docker。请安装 Docker Desktop:https://www.docker.com/products/docker-desktop/"
}
$dcVer = docker compose version 2>&1
if ($LASTEXITCODE -ne 0) {
    Write-Err "未检测到 docker compose v2 插件。请升级 Docker Desktop 至最新版。"
}
Write-Ok "Docker + Compose 就绪: $dcVer".Trim()

# docker daemon 是否运行
$daemonOk = docker info 2>&1 | Out-String
if ($daemonOk -notmatch "Server Version") {
    Write-Err "Docker daemon 未运行,请先启动 Docker Desktop。"
}
Write-Ok "Docker daemon 运行中"

# ---------- 2. .env 初始化 ----------
$envAbs = Join-Path $RepoRoot $EnvFile
if (-not (Test-Path $envAbs)) {
    Write-Step "首次部署:从 .env.example 生成 .env 并写入安全密钥"
    Copy-Item (Join-Path $RepoRoot ".env.example") $envAbs -Force
    Write-Ok "已复制 .env.example -> .env"

    $pgPwd = New-RandomHex 24
    $jwtSecret = New-RandomHex 48
    $fernet = New-FernetKey

    Set-EnvVar $envAbs "POSTGRES_PASSWORD" $pgPwd
    Set-EnvVar $envAbs "DATABASE_URL" "postgresql+asyncpg://cc:${pgPwd}@postgres:5432/cc"
    Set-EnvVar $envAbs "DATABASE_SYNC_URL" "postgresql://cc:${pgPwd}@postgres:5432/cc"
    Set-EnvVar $envAbs "SECRET_KEY" $jwtSecret
    Set-EnvVar $envAbs "MASTER_ENCRYPTION_KEY" $fernet

    Write-Ok "已生成 POSTGRES_PASSWORD / SECRET_KEY / MASTER_ENCRYPTION_KEY(随机)"

    if (-not $NonInteractive) {
        Write-Host ""
        Write-Host "请填入核心 LLM Key(留空跳过,事后可编辑 .env):" -ForegroundColor Yellow
        $dsKey = Read-Host "  DEEPSEEK_API_KEY (回车跳过)"
        if ($dsKey.Trim()) {
            Set-EnvVar $envAbs "DEEPSEEK_API_KEY" $dsKey.Trim()
            Write-Ok "已写入 DEEPSEEK_API_KEY"
        }
        $feishuWebhook = Read-Host "  FEISHU_BOT_WEBHOOK (回车跳过)"
        if ($feishuWebhook.Trim()) {
            Set-EnvVar $envAbs "FEISHU_BOT_WEBHOOK" $feishuWebhook.Trim()
            Write-Ok "已写入 FEISHU_BOT_WEBHOOK"
        }
        $tgToken = Read-Host "  TELEGRAM_BOT_TOKEN (回车跳过)"
        if ($tgToken.Trim()) {
            Set-EnvVar $envAbs "TELEGRAM_BOT_TOKEN" $tgToken.Trim()
            Write-Ok "已写入 TELEGRAM_BOT_TOKEN"
        }
    }
    Write-Warn2 "其余 Key(交易所 / 飞书应用 / Telegram chat_id 等)请事后编辑 .env 或经管理端「系统配置→密钥仓库」填写"
} else {
    Write-Ok ".env 已存在,跳过密钥生成(如需重置请删除 .env 后重跑)"
}

# ---------- 3. 构建镜像 ----------
Write-Step "构建后端 / 前端镜像(docker compose build)"
# docker/compose 把进度信息输出到 stderr(非错误),PowerShell 在 ErrorActionPreference=Stop 下
# 会把 stderr 当 terminating error 中断脚本。临时切到 Continue,构建完再恢复。
$prevEAP = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
docker compose build --pull 2>&1 | ForEach-Object {
    if ($_ -match "ERROR") { Write-Host $_ -ForegroundColor Red }
    else { Write-Host $_ -ForegroundColor DarkGray }
}
$buildExit = $LASTEXITCODE
$ErrorActionPreference = $prevEAP
if ($buildExit -ne 0) { Write-Err "镜像构建失败,见上方日志(常见:网络拉取超时,重跑本脚本即可)" }
Write-Ok "镜像构建完成"

if ($BuildOnly) {
    Write-Ok "-BuildOnly 已指定,跳过启动"
    exit 0
}

# ---------- 4. 启动服务 ----------
Write-Step "启动全部服务(docker compose up -d)"
$prevEAP = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
docker compose up -d 2>&1 | ForEach-Object {
    Write-Host $_ -ForegroundColor DarkGray
}
$upExit = $LASTEXITCODE
$ErrorActionPreference = $prevEAP
if ($upExit -ne 0) { Write-Err "服务启动失败" }
Write-Ok "容器已启动"

# ---------- 5. 健康检查轮询 ----------
# 默认 profile 启动的服务:kafka(frontend profile-gated)/ frontend(frontend profile-gated)
# 不在默认 $expected 内,避免脚本误报"未 healthy"。
# 若用 --profile kafka 或 --profile frontend 启动,脚本会动态把实际运行的服务加入期望列表。
Write-Step "等待服务健康(最长 180s)"
$deadline = (Get-Date).AddSeconds(180)
$healthy = @{}
$expected = @("postgres", "redis", "backend", "omniroute")
while ((Get-Date) -lt $deadline -and $healthy.Count -lt $expected.Count) {
    Start-Sleep -Seconds 5
    $ps = docker compose ps --format json 2>$null | ForEach-Object {
        try { $_ | ConvertFrom-Json } catch { }
    }
    # 动态纳入 profile 启动的可选服务(kafka / frontend),仅在它们实际运行时才要求 healthy
    foreach ($row in $ps) {
        if ($row.Service -and ($row.Service -eq "kafka" -or $row.Service -eq "frontend") -and $expected -notcontains $row.Service) {
            $expected += $row.Service
        }
    }
    foreach ($svc in $expected) {
        if ($healthy.ContainsKey($svc)) { continue }
        $row = $ps | Where-Object { $_.Service -eq $svc }
        if ($row -and $row.Health -eq "healthy") {
            $healthy[$svc] = $true
            Write-Ok "$svc healthy"
        }
    }
}

# backend HTTP 探活(最终确认)
$backendPort = (Select-String -Path $envAbs -Pattern "^BACKEND_PORT=(.*)$").Matches.Groups[1].Value.Trim()
if (-not $backendPort) { $backendPort = "8000" }
$frontendPort = (Select-String -Path $envAbs -Pattern "^FRONTEND_PORT=(.*)$").Matches.Groups[1].Value.Trim()
if (-not $frontendPort) { $frontendPort = "3000" }
$omniroutePort = (Select-String -Path $envAbs -Pattern "^OMNIROUTE_PORT=(.*)$").Matches.Groups[1].Value.Trim()
if (-not $omniroutePort) { $omniroutePort = "20128" }

try {
    $resp = Invoke-WebRequest -Uri "http://localhost:$backendPort/health" -TimeoutSec 5 -UseBasicParsing
    if ($resp.StatusCode -eq 200) { Write-Ok "backend /health -> 200 OK" }
} catch {
    Write-Warn2 "backend /health 暂未就绪(可能仍在迁移/初始化,30s 后再访问)"
}

# ---------- 6. 输出访问指引 ----------
Write-Step "部署完成 — 访问地址与下一步"
Write-Host ""
Write-Host "  ===== 访问地址 =====" -ForegroundColor Cyan
Write-Host "  前端控制台:    http://localhost:$frontendPort" -ForegroundColor Green
Write-Host "  后端 API:      http://localhost:$backendPort/health" -ForegroundColor Green
Write-Host "  OmniRoute 面板: http://localhost:$omniroutePort" -ForegroundColor Green
Write-Host ""
Write-Host "  ===== 端口分配表(固定不变) =====" -ForegroundColor Cyan
Write-Host "  前端 (frontend):    $frontendPort" -ForegroundColor Yellow
Write-Host "  后端 (backend):     $backendPort" -ForegroundColor Yellow
Write-Host "  PostgreSQL:        5432(数据层标准端口)" -ForegroundColor Yellow
Write-Host "  Redis:             6379(数据层标准端口)" -ForegroundColor Yellow
Write-Host "  OmniRoute:         $omniroutePort(第三方网关,容器内 20128)" -ForegroundColor Yellow
Write-Host "  自建服务预留:      3001-3005(尚未分配)" -ForegroundColor Yellow
Write-Host ""
Write-Host "  ===== 默认管理员(首次登录后请立即修改密码) =====" -ForegroundColor Cyan
Write-Host "  邮箱: admin@admin.com" -ForegroundColor Yellow
Write-Host "  密码: adminAdmin123" -ForegroundColor Yellow
Write-Host ""
Write-Host "  ===== 国内部署提醒 =====" -ForegroundColor Cyan
Write-Host "  国内直连 binance/okx 等交易所会被墙,请在 .env 配置:" -ForegroundColor Yellow
Write-Host "    EXCHANGE_HTTPS_PROXY=http://127.0.0.1:7890  (改成你的本地 VPN 代理端口)" -ForegroundColor Yellow
Write-Host "  海外服务器部署留空即可直连。" -ForegroundColor Yellow
Write-Host ""
Write-Host "  ===== 常用命令 =====" -ForegroundColor Cyan
Write-Host "  查看状态:   docker compose ps" -ForegroundColor Yellow
Write-Host "  跟踪日志:   docker compose logs -f backend" -ForegroundColor Yellow
Write-Host "  停止:       docker compose down" -ForegroundColor Yellow
Write-Host "  重置(清库): .\scripts\deploy.ps1 -Reset" -ForegroundColor Yellow
Write-Host ""
if ($healthy.Count -lt $expected.Count) {
    $missing = $expected | Where-Object { -not $healthy.ContainsKey($_) }
    Write-Warn2 "以下服务尚未 healthy: $($missing -join ', ')(请查 docker compose logs <service>)"
}
Write-Ok "一键部署流程结束"
