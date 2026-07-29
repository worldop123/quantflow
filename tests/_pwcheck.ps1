$pwDir = "$env:LOCALAPPDATA\ms-playwright"
if (Test-Path $pwDir) {
    Write-Output "=== ms-playwright dir ==="
    Get-ChildItem $pwDir -Directory | Select-Object Name, LastWriteTime | Format-Table -AutoSize
    $lockFiles = Get-ChildItem $pwDir -Recurse -Include "*.lock","*lock*" -ErrorAction SilentlyContinue
    if ($lockFiles) {
        Write-Output "=== Lock files ==="
        $lockFiles | Select-Object FullName, LastWriteTime
    } else {
        Write-Output "no lock files"
    }
} else {
    Write-Output "ms-playwright dir NOT FOUND at $pwDir"
    # Check alternate locations
    $pyLib = "C:\Users\xloin\AppData\Local\Python\pythoncore-3.14-64\Lib\site-packages\playwright\driver\package\local-browsers"
    if (Test-Path $pyLib) { Write-Output "Found local-browsers in py-lib"; Get-ChildItem $pyLib -Directory | Select-Object Name }
}
Write-Output "---"
# Check node.exe CPU
$node = Get-Process -Id 5176 -ErrorAction SilentlyContinue
if ($node) {
    $c1 = $node.CPU
    Start-Sleep 3
    $node.Refresh()
    Write-Output ("node.exe PID 5176 CPU/3s=" + [math]::Round($node.CPU - $c1, 3))
}
