"""实盘暴力盈利 v2 快速修复: 更新DB配置 + 关闭OKX持仓"""
import asyncio, json, os, sys

sys.path.insert(0, '/app')
os.environ['APP_ENV'] = 'development'

from common.db import AsyncSessionLocal
from sqlalchemy import text

AGGRESSIVE_CONFIG = {
    "leverage": 50,
    "leverage_limit": 50,
    "timeframe": "1m",
    "fast_period": 2,
    "slow_period": 6,
    "atr_period": 5,
    "atr_stop_multiple": 0.8,
    "min_stop_loss_pct": 0.003,
    "position_size_pct": 0.30,
    "micro_profit_threshold_pct": 0.005,
    "max_concurrent_positions": 4,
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
        "position_size_pct": 0.30,
        "micro_profit_threshold_pct": 0.005,
        "allow_short": True,
    },
}

SYMBOLS = [
    "BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT",
    "BNB/USDT:USDT", "XRP/USDT:USDT", "DOGE/USDT:USDT",
    "ADA/USDT:USDT", "AVAX/USDT:USDT", "LINK/USDT:USDT",
    "MATIC/USDT:USDT", "DOT/USDT:USDT", "LTC/USDT:USDT",
    "UNI/USDT:USDT", "ATOM/USDT:USDT", "ETC/USDT:USDT",
]

BINANCE_ID = "73e71cda-f333-4802-9d94-818f4d8d6d84"
OKX_ID = "e5c3fc70-e7dd-4ea8-8aef-f4dd8e574172"


async def main():
    async with AsyncSessionLocal() as s:
        # 1. 关闭OKX实盘所有open持仓(标记为closed)
        r = await s.execute(text(
            "UPDATE positions SET status='closed' "
            "WHERE trader_id=:tid AND status='open'"
        ), {"tid": OKX_ID})
        print(f"  ✅ OKX: 关闭 {r.rowcount} 个持仓")
        
        # 2. 更新Binance实盘配置
        config_bn = dict(AGGRESSIVE_CONFIG)
        config_bn["symbols"] = SYMBOLS
        
        r = await s.execute(text(
            "SELECT capital_usd FROM traders WHERE id=:id"
        ), {"id": BINANCE_ID})
        row = r.fetchone()
        cap_bn = float(row[0]) if row else 16.6
        
        await s.execute(text(
            "UPDATE traders SET risk_level='aggressive', capital_usd=:cap, "
            "symbols=(:syms)::jsonb, config=(:cfg)::jsonb, status='running' "
            "WHERE id=:id"
        ), {
            "cap": cap_bn,
            "syms": json.dumps(SYMBOLS),
            "cfg": json.dumps(config_bn),
            "id": BINANCE_ID,
        })
        print(f"  ✅ Binance: capital={cap_bn}, 50x, TP=0.5%, SL=0.3%, "
              f"pos=30%, interval=15s, 15 symbols")
        
        # 3. 更新OKX实盘配置
        config_okx = dict(AGGRESSIVE_CONFIG)
        config_okx["symbols"] = SYMBOLS
        
        r = await s.execute(text(
            "SELECT capital_usd FROM traders WHERE id=:id"
        ), {"id": OKX_ID})
        row = r.fetchone()
        cap_okx = float(row[0]) if row else 19.55
        
        await s.execute(text(
            "UPDATE traders SET risk_level='aggressive', capital_usd=:cap, "
            "symbols=(:syms)::jsonb, config=(:cfg)::jsonb, status='running' "
            "WHERE id=:id"
        ), {
            "cap": cap_okx,
            "syms": json.dumps(SYMBOLS),
            "cfg": json.dumps(config_okx),
            "id": OKX_ID,
        })
        print(f"  ✅ OKX: capital={cap_okx}, 50x, TP=0.5%, SL=0.3%, "
              f"pos=30%, interval=15s, 15 symbols")
        
        await s.commit()
    
    print("\n=== 配置完成 ===")
    print("""
暴力盈利 v2:
  50x杠杆 | 30%仓位 | 0.3%止损 | 0.5%止盈
  15s决策 | 15币种轮换 | 多空双向 | 跳过风控
  目标: 200+ USDT! 💰
""")

asyncio.run(main())