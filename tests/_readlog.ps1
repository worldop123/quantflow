$f = 'c:\Users\xloin\Music\cc\.trae\knowledge-base\solo-tasks\20260728-002-3role-full-e2e-feature\e2e_run_latest.log'
$item = Get-Item $f
Write-Output ("size=" + $item.Length + " lines=" + (Get-Content $f).Count)
Write-Output "--- FULL CONTENT ---"
Get-Content $f
