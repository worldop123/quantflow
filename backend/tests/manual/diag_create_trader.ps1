$ErrorActionPreference = "Continue"
$body = Get-Content "c:\Users\xloin\Music\cc\backend\diag_login.json" -Raw
$resp = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/auth/login" -ContentType "application/json" -Body $body -TimeoutSec 15
$token = $resp.access_token
$headers = @{ Authorization = "Bearer $token"; "Content-Type" = "application/json" }

# 创建一个新的测试交易员(OKX testnet 现货,趋势跟踪,带 SL/TP)
$traderBody = @'
{
  "name": "STAB-Test-SLTP-OKX",
  "exchange": "okx",
  "trade_type": "spot",
  "symbols": ["BTC/USDT"],
  "strategy_plugin": "trend_strategy",
  "strategy_params": {
    "symbol": "BTC/USDT",
    "fast_period": 10,
    "slow_period": 30,
    "ma_type": "ema",
    "timeframe": "1m",
    "atr_period": 14,
    "atr_stop_multiple": 2.0
  },
  "api_key_id": "0d8b3123-8db4-4e75-918b-0909208a2935",
  "risk_level": "low",
  "capital_usd": 50,
  "auto_start": true,
  "stop_loss_pct": 0.05,
  "take_profit_pct": 0.10
}
'@

Write-Host "=== Creating test trader ==="
try {
    $trader = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/v1/traders" -Headers $headers -Body $traderBody -TimeoutSec 30
    Write-Host "Created trader:"
    $trader | ConvertTo-Json -Depth 4
    $traderId = $trader.id
    Write-Host ""
    Write-Host "Trader ID: $traderId"
    $traderId | Out-File "c:\Users\xloin\Music\cc\backend\diag_new_trader_id.txt" -Encoding utf8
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
