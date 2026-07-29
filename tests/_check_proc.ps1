Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='chrome.exe'" |
    ForEach-Object { Write-Output ("PID=" + $_.ProcessId + " NAME=" + $_.Name + " CMD=" + $_.CommandLine) }
