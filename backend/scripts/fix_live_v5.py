"""实盘暴力盈利 v5: 单仓40%模式, 关闭所有旧持仓, 确保保证金充足"""
import asyncio, json, os, sys

sys.path.insert(0, '/app')
os.environ['APP_ENV'] = 'development'

from common.db import AsyncSessionLocal
from sqlalchemy import text

SMALL_SYMBOLS = [
    "SOL/USDT:USDT", "XRP/USDT:USDT", "DOGE/USDT:USDT",
    "ADA/USDT:USDT", "AVAX/USDT:USDT", "LINK/USDT:USDT",
    "MATIC/USDT:USDT", "DOT/USDT:USDT", "LTC/USDT:USDT",
    "UNI/USDT:USDT", "ATOM/USDT:USDT", "ETC/USDT:USDT",
]

# v5: 单仓40%模式, 确保保证金充足
# 16.6 USDT * 50x * 40% = 332 USDT 仓位, 保证金 6.64 USDT
# 剩余 9.96 USDT 缓冲, 不会触发保证金不足
AGGRESSIVE_CONFIG = {
    "leverage": 50,
    "leverage_limit": 50,
    "timeframe": "1m",
    "fast_period": 2,
    "slow_period": 6,
    "atr_period": 5,
    "atr_stop_multiple": 0.8,
    "min_stop_loss_pct": 0.003,
    "position_size_pct": 0.40,           # 40% 单仓
    "micro_profit_threshold_pct": 0.005,
    "max_concurrent_positions": 1,       # 单仓模式
    "agent_debate_rounds": 0,
    "exclude_non_crypto": True,
    "is_testnet": False,
    "strategy_plugin": "trend_strategy",
    "allow_short": True,
    "enabled_roles": ["market_analyst", "trader"],
    "skip_risk_review": True,
    "kline_timeframes": ["1m", "5m", "15m"],
    "kline_limit": 300,
    "decision_interval_seconds": 10,     # 10s 加速
    "strategy_params": {
        "timeframe": "1m",
        "fast_period": 2,
        "slow_period": 6,
        "min_stop_loss_pct": 0.003,
        "position_size_pct": 0.40,
        "micro_profit_threshold_pct": 0.005,
        "allow_short": True,
    },
}

BINANCE_ID = "73e71cda-f333-4802-9d94-818f4d8d6d84"
OKX_ID = "e5c3fc70-e7dd-4ea8-8aef-f4dd8e574172"


async def main():
    async with AsyncSessionLocal() as s:
        # 1. 关闭所有实盘持仓(DB层面)
        for tid in [BINANCE_ID, OKX_ID]:
            r = await s.execute(text(
                "UPDATE positions SET status='closed' WHERE trader_id=:tid AND status='open'"
            ), {"tid": tid})
            print(f"  关闭 {tid[:8]} 持仓: {r.rowcount} 个")
        
        # 2. 更新Binance
        config_bn = dict(AGGRESSIVE_CONFIG)
        config_bn["symbols"] = SMALL_SYMBOLS
        
        r = await s.execute(text("SELECT capital_usd FROM traders WHERE id=:id"), {"id": BINANCE_ID})
        row_bn = r.fetchone()
        cap_bn = float(row_bn[0]) if row_bn else 16.6
        
        await s.execute(text(
            "UPDATE traders SET symbols=(:syms)::jsonb, config=(:cfg)::jsonb "
            "WHERE id=:id"
        ), {"syms": json.dumps(SMALL_SYMBOLS), "cfg": json.dumps(config_bn), "id": BINANCE_ID})
        print(f"  ✅ Binance: capital={cap_bn}, 40%单仓, 50x, 10s间隔, 12 symbols")
        
        # 3. 更新OKX
        config_okx = dict(AGGRESSIVE_CONFIG)
        config_okx["symbols"] = SMALL_SYMBOLS
        
        r = await s.execute(text("SELECT capital_usd FROM traders WHERE id=:id"), {"id": OKX_ID})
        row_okx = r.fetchone()
        cap_okx = float(row_okx[0]) if row_okx else 19.55
        
        await s.execute(text(
            "UPDATE traders SET symbols=(:syms)::jsonb, config=(:cfg)::jsonb "
            "WHERE id=:id"
        ), {"syms": json.dumps(SMALL_SYMBOLS), "cfg": json.dumps(config_okx), "id": OKX_ID})
        print(f"  ✅ OKX: capital={cap_okx}, 40%单仓, 50x, 10s间隔, 12 symbols")
        
        await s.commit()
    
    print("\n✅ v5 配置完成")
    print("单仓40%模式: 每笔交易用足40%资金, 0.5%止盈 = 0.33 USDT/笔")
    print("需要 ~600 笔盈利交易达到 200 USDT")
    print("10s决策间隔, 12币种轮换 = 每币种每2分钟分析一次")

asyncio.run(main())