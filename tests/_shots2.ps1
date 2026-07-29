$shotDir = 'c:\Users\xloin\Music\cc\.trae\knowledge-base\solo-tasks\20260728-002-3role-full-e2e-feature\screenshots\'
$cutoff = (Get-Date).AddMinutes(-3)
$recent = Get-ChildItem $shotDir -ErrorAction SilentlyContinue | Where-Object { $_.LastWriteTime -gt $cutoff }
if ($recent) {
    Write-Output "=== Screenshots in last 3 min (current run failures) ==="
    $recent | Select-Object Name, LastWriteTime | Format-Table -AutoSize
} else {
    Write-Output "=== No screenshots in last 3 min - current run has NO failures so far ==="
}
Write-Output ("NOW=" + (Get-Date))
