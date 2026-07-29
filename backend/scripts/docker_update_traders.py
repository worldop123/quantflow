"""在 Docker 容器内管理交易员 - 停止旧交易员，更新模拟盘交易员"""
import asyncio
from common.db import AsyncSessionLocal
from common.models import Trader, TraderStatus, TraderRiskLevel, TraderTradeType, Exchange
from sqlalchemy import text, select

TARGET_TRADER_IDS = [
    "69c87d34-8c96-463f-bf9b-2a94c76c0882",  # Binance Spot Demo
    "71c3edac-7340-4b93-adbb-2c4e1c416379",  # OKX Futures Demo
]

# 实盘交易员 (需要停止)
REAL_TRADER_IDS = [
    "e5c3fc70-e7dd-4ea8-8aef-f4dd8e574172",  # 实盘合约AI-OKX-BTC
    "73e71cda-f333-4802-9d94-818f4d8d6d84",  # 实盘合约AI-Binance-BTC
    "ad6ff021-502a-4bd7-abd0-49b0928bad34",  # 实盘现货-OKX-BTC
    "b2fc2d1a-1672-4457-a803-54272f2daecc",  # Monitor-OKX-Spot-Trend
]

V5_CONFIG = {
    "leverage": 20,
    "timeframe": "1m",
    "fast_period": 2,
    "slow_period": 6,
    "atr_period": 7,
    "atr_stop_multiple": 1.5,
    "min_stop_loss_pct": 0.010,
    "position_size_pct": 0.25,
    "micro_profit_threshold_pct": 0.012,
    "max_concurrent_positions": 4,
    "agent_debate_rounds": 0,
    "exclude_non_crypto": True,
    "is_testnet": True,
    "capital_usd": 2000.0,
    "strategy_plugin": "trend_strategy",
    "allow_short": True,
    "enabled_roles": ["market_analyst", "trader"],
    "skip_risk_review": True,
    "kline_timeframes": ["1m", "5m", "15m"],
    "strategy_params": {
        "timeframe": "1m",
        "fast_period": 2,
        "slow_period": 6,
        "min_stop_loss_pct": 0.010,
        "position_size_pct": 0.25,
        "micro_profit_threshold_pct": 0.012,
        "allow_short": True,
    },
}

BINANCE_SYMBOLS = [
    "BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT",
    "BNB/USDT:USDT", "XRP/USDT:USDT", "DOGE/USDT:USDT",
    "ADA/USDT:USDT", "AVAX/USDT:USDT", "LINK/USDT:USDT",
    "MATIC/USDT:USDT", "DOT/USDT:USDT", "LTC/USDT:USDT",
    "UNI/USDT:USDT", "ATOM/USDT:USDT", "ETC/USDT:USDT",
]

OKX_SYMBOLS = [
    "BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT",
    "BNB/USDT:USDT", "XRP/USDT:USDT", "DOGE/USDT:USDT",
    "ADA/USDT:USDT", "AVAX/USDT:USDT", "LINK/USDT:USDT",
    "MATIC/USDT:USDT", "DOT/USDT:USDT", "LTC/USDT:USDT",
    "UNI/USDT:USDT", "ATOM/USDT:USDT", "ETC/USDT:USDT",
]


async def main():
    async with AsyncSessionLocal() as s:
        # 1. 停止所有实盘交易员
        for rid in REAL_TRADER_IDS:
            r = await s.execute(select(Trader).where(Trader.id == rid))
            t = r.scalars().first()
            if t:
                t.status = TraderStatus.stopped
                print(f"STOPPED real trader: {t.name} ({rid})")
        await s.flush()

        # 2. 更新 Binance Spot Demo → 合约模式
        r = await s.execute(select(Trader).where(Trader.id == "69c87d34-8c96-463f-bf9b-2a94c76c0882"))
        t_binance = r.scalars().first()
        if t_binance:
            t_binance.name = "Binance 模拟盘合约"
            t_binance.trade_type = TraderTradeType.futures
            t_binance.risk_level = TraderRiskLevel.aggressive
            t_binance.capital_usd = 2000.0
            t_binance.symbols = BINANCE_SYMBOLS
            t_binance.status = TraderStatus.running
            t_binance.config = dict(V5_CONFIG, **{"symbols": BINANCE_SYMBOLS})
            print(f"UPDATED Binance: {t_binance.name} (futures, aggressive, {len(BINANCE_SYMBOLS)} symbols)")

        # 3. 更新 OKX Futures Demo
        r = await s.execute(select(Trader).where(Trader.id == "71c3edac-7340-4b93-adbb-2c4e1c416379"))
        t_okx = r.scalars().first()
        if t_okx:
            t_okx.name = "OKX 模拟盘合约"
            t_okx.risk_level = TraderRiskLevel.aggressive
            t_okx.capital_usd = 2000.0
            t_okx.symbols = OKX_SYMBOLS
            t_okx.status = TraderStatus.running
            t_okx.config = dict(V5_CONFIG, **{"symbols": OKX_SYMBOLS})
            print(f"UPDATED OKX: {t_okx.name} (futures, aggressive, {len(OKX_SYMBOLS)} symbols)")

        await s.commit()

        # 验证
        r = await s.execute(select(Trader).where(
            Trader.id.in_([TARGET_TRADER_IDS[0], TARGET_TRADER_IDS[1]])
        ))
        for t in r.scalars().all():
            c = t.config or {}
            print(f"\n  {t.name}: {t.exchange} {t.trade_type} {t.status}")
            print(f"    tf={c.get('timeframe')} fast={c.get('fast_period')} slow={c.get('slow_period')}")
            print(f"    sl={c.get('min_stop_loss_pct')} tp={c.get('micro_profit_threshold_pct')}")
            print(f"    lev={c.get('leverage')} short={c.get('allow_short')} testnet={c.get('is_testnet')}")
            print(f"    skip_risk={c.get('skip_risk_review')} roles={c.get('enabled_roles')}")
            print(f"    syms={len(c.get('symbols', []))}")

asyncio.run(main())