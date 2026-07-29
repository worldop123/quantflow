$chromeProcs = Get-CimInstance Win32_Process -Filter "Name='chrome.exe'"
Write-Output ("Total chrome.exe: " + $chromeProcs.Count)
$playwright = $chromeProcs | Where-Object { $_.CommandLine -match 'playwright|headless|test-results|ms-playwright' }
Write-Output ("Playwright-related: " + $playwright.Count)
foreach ($p in $playwright) {
    Write-Output ("  PID=" + $p.ProcessId + " PARENT=" + $p.ParentProcessId + " CMD=" + ($p.CommandLine.Substring(0, [Math]::Min(200, $_.CommandLine.Length))))
}
# Check if the e2e python process has any chrome children
$e2eChildren = Get-CimInstance Win32_Process -Filter "Name='chrome.exe'" | Where-Object { $_.ParentProcessId -eq 16776 }
Write-Output ("Chrome children of e2e PID 16776: " + $e2eChildren.Count)
