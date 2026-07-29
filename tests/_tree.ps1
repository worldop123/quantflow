# Check for node.exe (Playwright driver)
$node = Get-CimInstance Win32_Process -Filter "Name='node.exe'"
Write-Output ("node.exe processes: " + $node.Count)
foreach ($n in $node) {
    Write-Output ("  PID=" + $n.ProcessId + " PARENT=" + $n.ParentProcessId + " CMD=" + ($n.CommandLine -replace '\s+',' ').Substring(0, [Math]::Min(150, $n.CommandLine.Length)))
}
Write-Output "---"
# Children of e2e PID 16776
$children = Get-CimInstance Win32_Process | Where-Object { $_.ParentProcessId -eq 16776 }
Write-Output ("Children of e2e PID 16776: " + $children.Count)
foreach ($c in $children) {
    Write-Output ("  PID=" + $c.ProcessId + " NAME=" + $c.Name + " CMD=" + ($c.CommandLine -replace '\s+',' ').Substring(0, [Math]::Min(150, $c.CommandLine.Length)))
}
