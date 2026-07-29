$ErrorActionPreference = "Continue"
$body = Get-Content "c:\Users\xloin\Music\cc\backend\diag_login.json" -Raw
$resp = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/auth/login" -ContentType "application/json" -Body $body -TimeoutSec 15
$token = $resp.access_token

# 更新 DeepSeek API Key
$updateBody = '{"value":"sk-ef9c59d1d3264209a22115653cda3e80","enabled":true}'
$headers = @{ Authorization = "Bearer $token" }

Write-Host "=== Updating cn_model/deepseek/api_key ==="
try {
    $result = Invoke-RestMethod -Method Put -Uri "http://127.0.0.1:8000/api/v1/admin/keys/cn_model/deepseek/api_key" -Headers $headers -ContentType "application/json" -Body $updateBody -TimeoutSec 15
    Write-Host "Updated:"
    $result | ConvertTo-Json -Depth 4
} catch {
    Write-Host "FAIL: $($_.Exception.Message)"
    if ($_.Exception.Response) {
        $stream = $_.Exception.Response.GetResponseStream()
        $reader = New-Object System.IO.StreamReader($stream)
        $errorBody = $reader.ReadToEnd()
        Write-Host "Status: $($_.Exception.Response.StatusCode.value__)"
        Write-Host "Body: $errorBody"
    }
}
