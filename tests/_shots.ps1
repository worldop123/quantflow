$shotDir = 'c:\Users\xloin\Music\cc\.trae\knowledge-base\solo-tasks\20260728-002-3role-full-e2e-feature\screenshots\'
$cutoff = (Get-Date).AddMinutes(-6)
$recent = Get-ChildItem $shotDir -ErrorAction SilentlyContinue | Where-Object { $_.LastWriteTime -gt $cutoff }
if ($recent) {
    Write-Output "=== NEW screenshots in last 6 min (FAILURES) ==="
    $recent | Select-Object Name, LastWriteTime | Format-Table -AutoSize
} else {
    Write-Output "=== No new screenshots in last 6 min (no failures!) ==="
}
$all = Get-ChildItem $shotDir -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 3
Write-Output "Newest 3 screenshots:"
$all | Select-Object Name, LastWriteTime | Format-Table -AutoSize
Write-Output ("NOW=" + (Get-Date))
