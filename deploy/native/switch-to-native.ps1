# 切换到原生运行:停 Docker → 原生 PG/Memurai 改端口 → PM2 启动 → 冒烟验证
# 前提:migrate-data.ps1 完成 + frontend 已 pnpm build
$ErrorActionPreference = "Stop"
$PG_BIN = "C:\Program Files\PostgreSQL\16\bin"

Write-Host "[1/6] 检查前端生产产物 ..."
if (-not (Test-Path "$PSScriptRoot\..\..\frontend\.next\BUILD_ID")) {
    throw "frontend/.next/BUILD_ID 不存在,请先 cd frontend && pnpm build"
}

Write-Host "[2/6] 停止并移除 Docker 应用容器(保留卷,可回退) ..."
docker stop cc-frontend cc-backend 2>$null
docker rm cc-frontend cc-backend 2>$null
# postgres/redis 容器也停掉(端口让给原生服务;卷保留)
docker stop cc-postgres cc-redis 2>$null

Write-Host "[3/6] 原生 PG 切换到 5432 ..."
$pgConf = "C:\Program Files\PostgreSQL\16\data\postgresql.conf"
(Get-Content $pgConf) -replace "^#?port = \d+", "port = 5432" | Set-Content $pgConf
Restart-Service postgresql-16
Start-Sleep -Seconds 5

Write-Host "[4/6] Memurai 切到 6379 + requirepass ..."
$mmConf = "C:\Program Files\Memurai\memurai.conf"
if (Test-Path $mmConf) {
    $conf = Get-Content $mmConf
    $conf = $conf -replace "^port \d+", "port 6379"
    if ($conf -notmatch "^requirepass") {
        $conf += "requirepass 23a01009b08859d7b43f24c1e60976c3506ee0d856ccaedb"
    }
    $conf += "maxmemory 1gb"
    $conf += "maxmemory-policy allkeys-lru"
    Set-Content $mmConf $conf
    Restart-Service Memurai
} else {
    Write-Host "    [warn] memurai.conf 未找到,请手动配置 port 6379 + requirepass"
}

Write-Host "[5/6] PM2 启动前后端 ..."
New-Item -ItemType Directory -Force -Path "$PSScriptRoot\..\..\logs\native" | Out-Null
Push-Location $PSScriptRoot
pm2 delete qf-backend qf-frontend 2>$null
pm2 start ecosystem.config.js
Pop-Location

Write-Host "[6/6] 冒烟验证(最多等 120s) ..."
$ok = $false
foreach ($i in 1..24) {
    Start-Sleep -Seconds 5
    try {
        $h = Invoke-RestMethod -Uri "http://127.0.0.1:8000/health" -TimeoutSec 5
        $f = Invoke-WebRequest -Uri "http://127.0.0.1:3000/login" -TimeoutSec 5 -UseBasicParsing
        if ($h -and $f.StatusCode -eq 200) { $ok = $true; break }
    } catch { }
}
if ($ok) {
    Write-Host "原生部署成功: backend :8000 / frontend :3000"
    pm2 status
    Write-Host "下一步: pm2 save && pm2-startup install(开机自启)"
} else {
    Write-Host "冒烟失败,查看日志: pm2 logs;回退: docker compose up -d"
    exit 1
}
