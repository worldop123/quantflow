# 提权脚本:停止本地 PostgreSQL 服务并禁用自启动(释放固定端口 5432 给 cc-postgres 容器)
$result = @()
try {
    Stop-Service -Name "postgresql-x64-16" -Force -ErrorAction Stop
    $result += "OK: postgresql-x64-16 服务已停止"
} catch {
    $result += "FAIL Stop: $($_.Exception.Message)"
}
try {
    Set-Service -Name "postgresql-x64-16" -StartupType Manual -ErrorAction Stop
    $result += "OK: StartupType 已改为 Manual(不自启)"
} catch {
    $result += "FAIL Set: $($_.Exception.Message)"
}
$svc = Get-Service -Name "postgresql-x64-16" -ErrorAction SilentlyContinue
if ($svc) {
    $result += "当前状态: Status=$($svc.Status) StartType=$($svc.StartType)"
}
$result | Out-File -FilePath "c:\Users\xloin\Music\cc\scripts\pg-stop-result.txt" -Encoding utf8
