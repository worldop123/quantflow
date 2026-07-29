# 数据库迁移:Docker PostgreSQL(5432) → 原生 PostgreSQL(5433)
# 前提:install-deps.ps1 已完成;Docker cc-postgres 仍在运行
$ErrorActionPreference = "Stop"
$PG_BIN = "C:\Program Files\PostgreSQL\16\bin"
$env:PGPASSWORD = "cc_secret_change_me"
$DUMP = "$PSScriptRoot\quantflow.dump"

Write-Host "[1/5] 从 Docker PG 导出(custom 格式)..."
& "$PG_BIN\pg_dump.exe" -h 127.0.0.1 -p 5432 -U cc -d cc -Fc -f $DUMP
if (-not (Test-Path $DUMP)) { throw "导出失败" }
Write-Host "    导出大小: $([math]::Round((Get-Item $DUMP).Length/1MB,1)) MB"

Write-Host "[2/5] 原生 PG 建库 cc + 用户 cc ..."
& "$PG_BIN\psql.exe" -h 127.0.0.1 -p 5433 -U postgres -c "CREATE USER cc WITH PASSWORD 'cc_secret_change_me' CREATEDB;" 2>$null
& "$PG_BIN\psql.exe" -h 127.0.0.1 -p 5433 -U postgres -c "CREATE DATABASE cc OWNER cc;" 2>$null

Write-Host "[3/5] 导入到原生 PG ..."
& "$PG_BIN\pg_restore.exe" -h 127.0.0.1 -p 5433 -U cc -d cc --no-owner --no-privileges $DUMP

Write-Host "[4/5] 启用 timescaledb 扩展 ..."
& "$PG_BIN\psql.exe" -h 127.0.0.1 -p 5433 -U cc -d cc -c "CREATE EXTENSION IF NOT EXISTS timescaledb;"

Write-Host "[5/5] 行数抽查对比 ..."
$tables = @("users","tenants","traders","positions","kline_records","user_configs")
foreach ($t in $tables) {
    $src = (& "$PG_BIN\psql.exe" -h 127.0.0.1 -p 5432 -U cc -d cc -tAc "SELECT count(*) FROM $t" 2>$null)
    $dst = (& "$PG_BIN\psql.exe" -h 127.0.0.1 -p 5433 -U cc -d cc -tAc "SELECT count(*) FROM $t" 2>$null)
    $mark = if ($src -eq $dst) { "OK" } else { "MISMATCH" }
    Write-Host ("    {0,-20} docker={1,-8} native={2,-8} {3}" -f $t, $src, $dst, $mark)
}
Write-Host "迁移完成。下一步: 前端 pnpm build → .\switch-to-native.ps1"
