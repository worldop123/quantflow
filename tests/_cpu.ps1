$proc = Get-Process -Id 19548 -ErrorAction SilentlyContinue
if ($proc) {
    $cpu1 = $proc.CPU
    Start-Sleep -Seconds 3
    $proc.Refresh()
    $cpu2 = $proc.CPU
    Write-Output ("PID 19548 CPU delta over 3s: " + [math]::Round($cpu2 - $cpu1, 2) + "s (active if > 0.1)")
    Write-Output ("WorkingSet: " + [math]::Round($proc.WorkingSet64/1MB, 0) + "MB")
    Write-Output ("Threads: " + $proc.Threads.Count)
}
$chrome = Get-Process -Name chrome -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowTitle -or $_.Path -match "playwright" }
Write-Output ("chrome procs: " + (Get-Process -Name chrome -ErrorAction SilentlyContinue).Count)
