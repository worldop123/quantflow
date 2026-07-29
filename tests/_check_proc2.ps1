$procs = Get-CimInstance Win32_Process -Filter "Name='python.exe'"
foreach ($p in $procs) {
    $start = $p.CreationDate
    $cmd = $p.CommandLine
    if ($cmd -match 'e2e_3role') {
        $now = Get-Date
        $dur = $now - $start
        Write-Output ("E2E PID=" + $p.ProcessId + " START=" + $start + " DURATION_MIN=" + [math]::Round($dur.TotalMinutes, 1))
    }
}
Write-Output "---"
Write-Output ("NOW=" + (Get-Date))
