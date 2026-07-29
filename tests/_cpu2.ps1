$proc = Get-Process -Id 19548 -ErrorAction SilentlyContinue
if ($proc) {
    $cpu1 = $proc.CPU
    $handles1 = $proc.HandleCount
    Start-Sleep -Seconds 6
    $proc.Refresh()
    $cpu2 = $proc.CPU
    Write-Output ("PID 19548 CPU delta over 6s: " + [math]::Round($cpu2 - $cpu1, 2) + "s")
    Write-Output ("HandleCount: " + $proc.HandleCount + " (was " + $handles1 + ")")
} else {
    Write-Output "PID 19548 EXITED"
}
# Check newest chrome process activity
$chrome = Get-Process -Name chrome -ErrorAction SilentlyContinue | Sort-Object StartTime -Descending | Select-Object -First 1
if ($chrome) { Write-Output ("Newest chrome PID=" + $chrome.Id + " StartTime=" + $chrome.StartTime) }
Write-Output ("NOW=" + (Get-Date))
