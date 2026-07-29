# QuantFlow 原生依赖一键安装(需以管理员身份运行)
# 安装:PostgreSQL 16 + TimescaleDB / Memurai(Redis 兼容)/ PM2 + pm2-windows-startup
# 用法:右键 PowerShell 以管理员运行 → cd deploy\native → .\install-deps.ps1
$ErrorActionPreference = "Stop"
$DL = "$env:TEMP\qf-native-deps"
New-Item -ItemType Directory -Force -Path $DL | Out-Null

function Test-Admin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    $p = New-Object Security.Principal.WindowsPrincipal($id)
    return $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}
if (-not (Test-Admin)) { throw "请以管理员身份运行此脚本" }

# ---------- 1. PostgreSQL 16(EDB 无人值守安装) ----------
if (Get-Command psql -ErrorAction SilentlyContinue) {
    Write-Host "[skip] psql 已存在: $(psql --version)"
} else {
    $pgInstaller = "$DL\postgresql-16-installer.exe"
    if (-not (Test-Path $pgInstaller)) {
        Write-Host "[dl] PostgreSQL 16 ..."
        # EDB 官方下载(16.x 最新稳定;如 404 请到 https://www.enterprisedb.com/downloads/postgres-postgresql-downloads 更新版本号)
        $pgUrl = "https://get.enterprisedb.com/postgresql/postgresql-16.10-1-windows-x64.exe"
        Invoke-WebRequest -Uri $pgUrl -OutFile $pgInstaller -UseBasicParsing
    }
    Write-Host "[install] PostgreSQL 16(无人值守,密码与 docker 一致: cc_secret_change_me)..."
    & $pgInstaller --mode unattended --unattendedmodeui none `
        --superpassword "cc_secret_change_me" --servicename "postgresql-16" `
        --servicepassword "cc_secret_change_me" --serverport 5433 `
        --installdir "C:\Program Files\PostgreSQL\16" | Out-Null
    # 注意:装到 5433 避免与仍在运行的 Docker PG(5432)冲突,切换时再改回 5432
    $env:Path += ";C:\Program Files\PostgreSQL\16\bin"
    [Environment]::SetEnvironmentVariable("Path", $env:Path + ";C:\Program Files\PostgreSQL\16\bin", "Machine")
    Write-Host "[ok] PostgreSQL 16 已安装(临时端口 5433)"
}

# ---------- 2. TimescaleDB 扩展 ----------
$tsdDir = "C:\Program Files\PostgreSQL\16\lib"
if (Test-Path "$tsdDir\timescaledb.dll") {
    Write-Host "[skip] TimescaleDB 已存在"
} else {
    $tsZip = "$DL\timescaledb.zip"
    if (-not (Test-Path $tsZip)) {
        Write-Host "[dl] TimescaleDB 2.17.2 (pg16) ..."
        $tsUrl = "https://github.com/timescale/timescaledb/releases/download/2.17.2/timescaledb-postgresql-16_2.17.2-windows-amd64.zip"
        Invoke-WebRequest -Uri $tsUrl -OutFile $tsZip -UseBasicParsing
    }
    Write-Host "[install] TimescaleDB ..."
    Expand-Archive -Path $tsZip -DestinationPath "$DL\tsd" -Force
    # TimescaleDB Windows 包内含 setup.exe,自动拷贝 dll/sql 到 PG 目录并改 shared_preload_libraries
    & "$DL\tsd\setup.exe" /quiet | Out-Null
    Write-Host "[ok] TimescaleDB 已安装"
}

# ---------- 3. Memurai(Redis 兼容,原生 Windows 服务) ----------
if (Get-Service -Name "Memurai" -ErrorAction SilentlyContinue) {
    Write-Host "[skip] Memurai 已安装"
} else {
    $mmMsi = "$DL\memurai.msi"
    if (-not (Test-Path $mmMsi)) {
        Write-Host "[dl] Memurai Developer ..."
        $mmUrl = "https://www.memurai.com/get-memurai"  # 重定向到最新 MSI;如失效请到官网下载 Developer 版
        try {
            Invoke-WebRequest -Uri "https://download.memurai.com/memurai-latest.msi" -OutFile $mmMsi -UseBasicParsing
        } catch {
            Write-Host "[warn] Memurai 自动下载失败,请手动到 https://www.memurai.com/ 下载 Developer 版安装后重跑"
            throw $_
        }
    }
    Write-Host "[install] Memurai ..."
    Start-Process msiexec.exe -ArgumentList "/i `"$mmMsi`" /quiet /norestart" -Wait
    Write-Host "[ok] Memurai 已安装(默认端口 6380,切换时改为 6379 + requirepass)"
}

# ---------- 4. PM2 + 开机自启 ----------
if (Get-Command pm2 -ErrorAction SilentlyContinue) {
    Write-Host "[skip] pm2 已存在: $(pm2 --version)"
} else {
    Write-Host "[install] pm2 + pm2-windows-startup ..."
    npm i -g pm2 pm2-windows-startup
    Write-Host "[ok] pm2 已安装"
}

Write-Host ""
Write-Host "全部依赖就绪。下一步: .\migrate-data.ps1"
