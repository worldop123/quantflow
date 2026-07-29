$ErrorActionPreference = "Continue"
$body = Get-Content "c:\Users\xloin\Music\cc\backend\diag_login.json" -Raw
$resp = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/auth/login" -ContentType "application/json" -Body $body -TimeoutSec 15
$token = $resp.access_token
$headers = @{ Authorization = "Bearer $token" }
Write-Host "=== /api/v1/positions ==="
try {
    $positions = Invoke-RestMethod -Method Get -Uri "http://127.0.0.1:8000/api/v1/positions" -Headers $headers -TimeoutSec 90
    Write-Host ("positions count: " + $positions.positions.Count)
    $positions | ConvertTo-Json -Depth 5 | Out-File "c:\Users\xloin\Music\cc\backend\diag_positions_resp.json" -Encoding utf8
    Write-Host "Positions saved to diag_positions_resp.json"
} catch {
    Write-Host "Positions FAIL: $_"
}
Write-Host ""
Write-Host "=== /api/v1/traders ==="
try {
    $traders = Invoke-RestMethod -Method Get -Uri "http://127.0.0.1:8000/api/v1/traders" -Headers $headers -TimeoutSec 30
    Write-Host ("traders count: " + $traders.Count)
    $traders | ConvertTo-Json -Depth 4 | Out-File "c:\Users\xloin\Music\cc\backend\diag_traders_resp.json" -Encoding utf8
    Write-Host "Traders saved to diag_traders_resp.json"
} catch {
    Write-Host "Traders FAIL: $_"
}
