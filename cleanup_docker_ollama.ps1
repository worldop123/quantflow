# Docker & Ollama 残留数据清理脚本
# 以管理员身份运行 PowerShell 后执行: powershell -ExecutionPolicy Bypass -File .\cleanup_docker_ollama.ps1

$ErrorActionPreference = "Continue"
$totalFreed = 0

function Remove-Safe {
    param([string]$Path, [string]$Label)
    if (Test-Path $Path) {
        try {
            $item = Get-Item $Path -ErrorAction Stop
            if ($item.PSIsContainer) {
                $size = (Get-ChildItem $Path -Recurse -ErrorAction SilentlyContinue | Measure-Object Length -Sum).Sum
            } else {
                $size = $item.Length
            }
            Remove-Item $Path -Recurse -Force -ErrorAction Stop
            $mb = [math]::Round($size / 1MB, 2)
            $script:totalFreed += $size
            Write-Host "[OK] $Label - 已删除 ($mb MB)" -ForegroundColor Green
        } catch {
            Write-Host "[FAIL] $Label - $_" -ForegroundColor Red
        }
    } else {
        Write-Host "[SKIP] $Label - 不存在" -ForegroundColor Gray
    }
}

Write-Host "========== Docker & Ollama 清理脚本 ==========" -ForegroundColor Cyan
Write-Host ""

# Docker 相关
Write-Host "--- Docker 残留 ---" -ForegroundColor Yellow
Remove-Safe "C:\Users\xloin\AppData\Local\Docker" "Docker AppData\Local"
Remove-Safe "C:\Users\xloin\AppData\Local\docker-secrets-engine" "Docker secrets engine (Local)"
Remove-Safe "C:\Users\xloin\AppData\Roaming\Docker" "Docker AppData\Roaming"
Remove-Safe "C:\Users\xloin\AppData\Roaming\docker-secrets-engine" "Docker secrets engine (Roaming)"
Remove-Safe "C:\Program Files\Docker" "Docker Program Files"
Remove-Safe "C:\ProgramData\DockerDesktop" "Docker Desktop ProgramData"

# Ollama 相关
Write-Host "--- Ollama 残留 ---" -ForegroundColor Yellow
Remove-Safe "C:\Users\xloin\.ollama" "Ollama 用户数据 (.ollama)"
Remove-Safe "C:\Users\xloin\AppData\Roaming\ollama app.exe" "Ollama AppData"

# 安装包
Write-Host "--- 安装包 ---" -ForegroundColor Yellow
Remove-Safe "C:\Users\xloin\Downloads\OllamaSetup (1).exe" "Ollama 安装包"
Remove-Safe "C:\Users\xloin\Downloads\Docker Desktop Installer.exe" "Docker Desktop 安装包"

# Docker WSL2 发行版
Write-Host "--- WSL2 Docker 发行版 ---" -ForegroundColor Yellow
$dockerDists = @("docker-desktop", "docker-desktop-data")
foreach ($dist in $dockerDists) {
    $result = wsl --unregister $dist 2>&1
    if ($LASTEXITCODE -eq 0) {
        Write-Host "[OK] WSL 发行版 $dist - 已注销" -ForegroundColor Green
    } else {
        Write-Host "[SKIP] WSL 发行版 $dist - 不存在或已注销" -ForegroundColor Gray
    }
}

Write-Host ""
Write-Host "========== 完成 ==========" -ForegroundColor Cyan
Write-Host "总计释放: $([math]::Round($totalFreed / 1MB, 2)) MB" -ForegroundColor White

# 清理临时文件
$tempDocker = Get-ChildItem "C:\Users\xloin\AppData\Local\Temp" -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -match "Docker|docker|Ollama|ollama" }
if ($tempDocker) {
    Write-Host "--- 临时文件 ---" -ForegroundColor Yellow
    foreach ($f in $tempDocker) {
        Remove-Safe $f.FullName "临时文件 $($f.Name)"
    }
}
Write-Host ""
Write-Host "全部清理完成！" -ForegroundColor Green