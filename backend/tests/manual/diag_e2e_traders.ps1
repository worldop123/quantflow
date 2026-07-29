$ErrorActionPreference = "Continue"
$body = Get-Content "c:\Users\xloin\Music\cc\backend\diag_login.json" -Raw
$resp = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/auth/login" -ContentType "application/json" -Body $body -TimeoutSec 15
$token = $resp.access_token
$headers = @{ Authorization = "Bearer $token"; "Content-Type" = "application/json" }

$ts = Get-Date -Format "HHmmss"

# 测试 3 类交易(现货/合约/期权) + 3 个交易所(OKX/Binance/Bybit)组合(均模拟盘)
$traders = @(
    @{ name = "E2E-OKX-Spot-$ts";       exchange = "okx";    trade_type = "spot";    symbols = @("BTC/USDT");    api_key_id = "0d8b3123-8db4-4e75-918b-0909208a2935"; strategy_plugin = "trend_strategy" },
    @{ name = "E2E-OKX-Futures-$ts";    exchange = "okx";    trade_type = "futures"; symbols = @("BTC/USDT:USDT"); api_key_id = "0d8b3123-8db4-4e75-918b-0909208a2935"; strategy_plugin = "trend_strategy" },
    @{ name = "E2E-Binance-Spot-$ts";   exchange = "binance"; trade_type = "spot";    symbols = @("BTC/USDT");   api_key_id = "2aa5ad79-0a02-4ee0-a2bb-7e54a9de1178"; strategy_plugin = "trend_strategy" },
    @{ name = "E2E-Bybit-Futures-$ts";  exchange = "bybit";   trade_type = "futures"; symbols = @("BTC/USDT:USDT"); api_key_id = "be650924-7d24-49aa-9651-4b6c108656f4"; strategy_plugin = "trend_strategy" }
)

$results = @()
foreach ($t in $traders) {
    $body = @{
        name = $t.name
        exchange = $t.exchange
        trade_type = $t.trade_type
        symbols = $t.symbols
        strategy_plugin = $t.strategy_plugin
        strategy_params = @{
            symbol = $t.symbols[0]
            fast_period = 10
            slow_period = 30
            ma_type = "ema"
            timeframe = "1m"
            atr_period = 14
            atr_stop_multiple = 2.0
        }
        api_key_id = $t.api_key_id
        risk_level = "low"
        capital_usd = 50
        auto_start = $false
        stop_loss_pct = 0.05
        take_profit_pct = 0.10
        is_testnet = $true
    } | ConvertTo-Json -Depth 5

    Write-Host ""
    Write-Host "=== Creating $($t.name) ($($t.exchange) $($t.trade_type)) ==="
    try {
        $resp = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/v1/traders" -Headers $headers -Body $body -TimeoutSec 30
        Write-Host "OK: id=$($resp.id) status=$($resp.status)"
        $results += [PSCustomObject]@{ Name=$t.name; OK=$true; Id=$resp.id; Status=$resp.status; Err="" }
    } catch {
        $errBody = ""
        $status = ""
        if ($_.Exception.Response) {
            $stream = $_.Exception.Response.GetResponseStream()
            $reader = New-Object System.IO.StreamReader($stream)
            $errBody = $reader.ReadToEnd()
            $status = $_.Exception.Response.StatusCode.value__
        }
        Write-Host "FAIL status=$status err=$errBody"
        $results += [PSCustomObject]@{ Name=$t.name; OK=$false; Id=""; Status=""; Err="$status $errBody" }
    }
}

Write-Host ""
Write-Host "=== Summary ==="
$results | Format-Table -AutoSize
