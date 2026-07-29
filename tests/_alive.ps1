$procs = Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -match 'e2e_3role' }
foreach ($p in $procs) {
    $proc = Get-Process -Id $p.ProcessId -ErrorAction SilentlyContinue
    if ($proc) {
        $cpu1 = $proc.CPU
        Start-Sleep -Seconds 4
        $proc.Refresh()
        Write-Output ("E2E PID=" + $p.ProcessId + " CPU/4s=" + [math]::Round($proc.CPU - $cpu1, 2) + " WS=" + [math]::Round($proc.WorkingSet64/1MB,0) + "MB")
    }
}
$chrome = (Get-Process -Name chrome -ErrorAction SilentlyContinue).Count
Write-Output ("chrome procs: " + $chrome)
Write-Output ("NOW=" + (Get-Date))
