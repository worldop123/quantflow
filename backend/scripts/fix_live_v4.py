"""实盘暴力盈利 v4: 降低仓位+并发数，确保保证金充足"""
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

# v4: 降低仓位到20%, 最大并发2仓, 确保保证金充足
# 16.6 USDT * 50x = 830 USDT 最大仓位
# 20% * 830 = 166 USDT/仓, 2仓 = 332 USDT (40%保证金利用率)
# 留60%缓冲应对价格波动和交易所margin buffer
AGGRESSIVE_CONFIG = {
    "leverage": 50,
    "leverage_limit": 50,
    "timeframe": "1m",
    "fast_period": 2,
    "slow_period": 6,
    "atr_period": 5,
    "atr_stop_multiple": 0.8,
    "min_stop_loss_pct": 0.003,
    "position_size_pct": 0.20,           # 20% (从30%降低)
    "micro_profit_threshold_pct": 0.005,
    "max_concurrent_positions": 2,       # 2仓 (从4降低)
    "agent_debate_rounds": 0,
    "exclude_non_crypto": True,
    "is_testnet": False,
    "strategy_plugin": "trend_strategy",
    "allow_short": True,
    "enabled_roles": ["market_analyst", "trader"],
    "skip_risk_review": True,
    "kline_timeframes": ["1m", "5m", "15m"],
    "kline_limit": 300,
    "decision_interval_seconds": 15,
    "strategy_params": {
        "timeframe": "1m",
        "fast_period": 2,
        "slow_period": 6,
        "min_stop_loss_pct": 0.003,
        "position_size_pct": 0.20,
        "micro_profit_threshold_pct": 0.005,
        "allow_short": True,
    },
}

BINANCE_ID = "73e71cda-f333-4802-9d94-818f4d8d6d84"
OKX_ID = "e5c3fc70-e7dd-4ea8-8aef-f4dd8e574172"


async def main():
    async with AsyncSessionLocal() as s:
        # 1. 关闭Binance多余的持仓(保留最新2个)
        r = await s.execute(text(
            "SELECT id, symbol, entry_price FROM positions "
            "WHERE trader_id=:tid AND status='open' "
            "ORDER BY entry_price DESC"
        ), {"tid": BINANCE_ID})
        rows = r.fetchall()
        print(f"  Binance 当前持仓: {len(rows)}")
        if len(rows) > 2:
            for row in rows[2:]:
                await s.execute(text(
                    "UPDATE positions SET status='closed' WHERE id=:id"
                ), {"id": row[0]})
                print(f"    关闭多余持仓: {row[1]}")
        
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
        print(f"  ✅ Binance: capital={cap_bn}, 20%仓位, 2仓并发, 12 symbols")
        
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
        print(f"  ✅ OKX: capital={cap_okx}, 20%仓位, 2仓并发, 12 symbols")
        
        await s.commit()
    
    print("\n✅ 配置已更新(下次重启生效)")

asyncio.run(main())