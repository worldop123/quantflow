$proc = Get-Process -Name python -ErrorAction SilentlyContinue | Where-Object { $_.Id -eq 19548 }
if ($proc) {
    Write-Output ("E2E PROCESS STILL RUNNING: PID=19548, runtime=" + [math]::Round(((Get-Date) - $proc.StartTime).TotalMinutes, 1) + " min")
} else {
    Write-Output "E2E PROCESS EXITED (19548 not found)"
}
$report = Get-Item 'c:\Users\xloin\Music\cc\.trae\knowledge-base\solo-tasks\20260728-002-3role-full-e2e-feature\e2e_report.json' -ErrorAction SilentlyContinue
if ($report) {
    Write-Output ("REPORT mtime=" + $report.LastWriteTime + " size=" + $report.Length + " NOW=" + (Get-Date))
}
