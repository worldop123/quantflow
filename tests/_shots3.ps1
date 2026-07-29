$shotDir = 'c:\Users\xloin\Music\cc\.trae\knowledge-base\solo-tasks\20260728-002-3role-full-e2e-feature\screenshots\'
$cutoff = (Get-Date).AddMinutes(-10)
$recent = Get-ChildItem $shotDir -ErrorAction SilentlyContinue | Where-Object { $_.LastWriteTime -gt $cutoff } | Sort-Object LastWriteTime -Descending
if ($recent) {
    Write-Output "=== Screenshots in last 10 min ==="
    $recent | Select-Object Name, LastWriteTime | Format-Table -AutoSize
} else {
    Write-Output "=== No screenshots in last 10 min ==="
}
Write-Output ("NOW=" + (Get-Date))
