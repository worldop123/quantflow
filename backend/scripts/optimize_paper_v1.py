"""优化模拟盘配置：50x杠杆，0.35%SL/0.5%TP，0.40信号阈值"""
import asyncio, json, sys, os
sys.path.insert(0, '/app')
os.environ['APP_ENV'] = 'development'
from common.db import AsyncSessionLocal
from sqlalchemy import text

# 2026-07-29 v8 全币种: 使用 "ALL" 通配符, trader_engine 自动从 Instrument 表
# 动态加载该交易所全部加密货币 USDT 交易对(经 crypto_filter 过滤股票/ETF/商品),
# 不再局限于 15 个主流币。用户要求"交易所有币种"。
PAPER_SYMBOLS = ["ALL"]

PAPER_CONFIG = {
    "leverage": 50,
    "leverage_limit": 50,
    "timeframe": "1m",
    "fast_period": 2,
    "slow_period": 6,
    "atr_period": 7,
    "atr_stop_multiple": 1.0,
    "min_stop_loss_pct": 0.0035,         # 0.35% 紧止损
    "position_size_pct": 0.125,           # 12.5% 仓位(8仓×12.5%=100%)
    "micro_profit_threshold_pct": 0.005, # 0.5% 微利止盈
    "max_concurrent_positions": 8,        # 8仓×12.5%=100%(全币种扩大仓位)
    "agent_debate_rounds": 0,
    "exclude_non_crypto": True,
    "is_testnet": True,
    "strategy_plugin": "trend_strategy",
    "allow_short": True,
    "enabled_roles": ["market_analyst", "trader"],
    "skip_risk_review": True,
    "kline_timeframes": ["1m", "5m", "15m"],
    "kline_limit": 300,
    "decision_interval_seconds": 10,
    "strategy_params": {
        "timeframe": "1m",
        "fast_period": 2,
        "slow_period": 6,
        "min_stop_loss_pct": 0.0035,
        "position_size_pct": 0.125,
        "micro_profit_threshold_pct": 0.005,
        "allow_short": True,
    },
}

async def main():
    async with AsyncSessionLocal() as s:
        # Binance paper contract
        cfg = dict(PAPER_CONFIG)
        cfg["symbols"] = PAPER_SYMBOLS
        cfg["capital_usd"] = 5000.0
        
        await s.execute(text(
            "UPDATE traders SET "
            "risk_level='aggressive', "
            "symbols=(:syms)::jsonb, "
            "config=(:cfg)::jsonb, "
            "capital_usd=5000, "
            "status='running' "
            "WHERE id='69c87d34-8c96-463f-bf9b-2a94c76c0882'"
        ), {
            "syms": json.dumps(PAPER_SYMBOLS),
            "cfg": json.dumps(cfg),
        })
        await s.commit()
        print("✅ Binance 模拟盘合约: 50x, 0.35%SL/0.5%TP, 8仓, 10s, ALL全币种")

        # OKX paper contract
        cfg2 = dict(PAPER_CONFIG)
        cfg2["symbols"] = PAPER_SYMBOLS
        cfg2["capital_usd"] = 5000.0
        
        await s.execute(text(
            "UPDATE traders SET "
            "risk_level='aggressive', "
            "symbols=(:syms)::jsonb, "
            "config=(:cfg)::jsonb, "
            "capital_usd=5000, "
            "status='running' "
            "WHERE id='71c3edac-7340-4b93-adbb-2c4e1c416379'"
        ), {
            "syms": json.dumps(PAPER_SYMBOLS),
            "cfg": json.dumps(cfg2),
        })
        await s.commit()
        print("✅ OKX 模拟盘合约: 50x, 0.35%SL/0.5%TP, 8仓, 10s, ALL全币种")

        # 关闭所有模拟盘旧持仓
        r = await s.execute(text(
            "UPDATE positions SET status='closed', closed_at=NOW() "
            "WHERE status='open' AND (trader_id='69c87d34-8c96-463f-bf9b-2a94c76c0882' "
            "OR trader_id='71c3edac-7340-4b93-adbb-2c4e1c416379')"
        ))
        await s.commit()
        print(f"✅ 已关闭 {r.rowcount} 个模拟盘旧持仓")

        print("\n=== 模拟盘优化完成 v8 全币种 ===")
        print("目标: 日盈利2000 USDT")
        print(f"本金: 5000+5000=10000 USDT")
        print(f"杠杆: 50x")
        print(f"交易范围: ALL 全币种(加密货币, 自动过滤股票/ETF)")
        print(f"每笔仓位: 12.5% = 625 USDT保证金 = 31,250 USDT名义")
        print(f"最大并发: 8仓 × 12.5% = 100%资金")
        print(f"0.5%止盈 = 156 USDT/笔 × 50x杠杆")
        print(f"需要13笔盈利交易/天可达到2000 USDT")

asyncio.run(main())