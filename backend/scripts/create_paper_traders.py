"""创建模拟盘合约交易员 v2 - 使用ORM避免SQL转义问题"""
import asyncio
import sys
import uuid
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from common.db import AsyncSessionLocal
from common.models import Trader, TraderStatus, TraderRiskLevel, TraderTradeType, Exchange
from sqlalchemy import text, select
import logging

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)-7s] %(name)s | %(message)s")
logger = logging.getLogger("create_paper_traders")

BINANCE_TESTNET_SYMBOLS = [
    "BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT",
    "BNB/USDT:USDT", "XRP/USDT:USDT", "DOGE/USDT:USDT",
    "ADA/USDT:USDT", "AVAX/USDT:USDT", "LINK/USDT:USDT",
    "MATIC/USDT:USDT", "DOT/USDT:USDT", "LTC/USDT:USDT",
    "UNI/USDT:USDT", "ATOM/USDT:USDT", "ETC/USDT:USDT",
]

OKX_DEMO_SYMBOLS = [
    "BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT",
    "BNB/USDT:USDT", "XRP/USDT:USDT", "DOGE/USDT:USDT",
    "ADA/USDT:USDT", "AVAX/USDT:USDT", "LINK/USDT:USDT",
    "MATIC/USDT:USDT", "DOT/USDT:USDT", "LTC/USDT:USDT",
    "UNI/USDT:USDT", "ATOM/USDT:USDT", "ETC/USDT:USDT",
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

TRADER_IDS = {
    "binance": "b0000001-0001-4000-8000-000000000001",
    "okx": "b0000001-0001-4000-8000-000000000002",
}


async def main():
    async with AsyncSessionLocal() as session:
        r = await session.execute(text("SELECT id FROM tenants LIMIT 1"))
        tenant_row = r.first()
        if not tenant_row:
            logger.error("no tenant")
            return
        tenant_id = tenant_row[0]

        r = await session.execute(text("SELECT id FROM users LIMIT 1"))
        user_row = r.first()
        if not user_row:
            logger.error("no user")
            return
        user_id = user_row[0]

        # 删除旧模拟盘交易员
        r = await session.execute(text("SELECT id FROM traders WHERE config->>'is_testnet' = 'true'"))
        old_ids = [row[0] for row in r.all()]
        if old_ids:
            for oid in old_ids:
                await session.execute(text(f"DELETE FROM traders WHERE id = '{oid}'"))
            logger.info(f"deleted {len(old_ids)} old paper traders")

        # --- Binance ---
        bid = uuid.UUID(TRADER_IDS["binance"])
        t_binance = Trader(
            id=bid,
            tenant_id=tenant_id,
            user_id=user_id,
            name="Binance 模拟盘合约",
            exchange=Exchange.binance,
            trade_type=TraderTradeType.futures,
            symbols=BINANCE_TESTNET_SYMBOLS,
            strategy_plugin="trend_strategy",
            risk_level=TraderRiskLevel.aggressive,
            capital_usd=2000.0,
            status=TraderStatus.running,
            config=dict(V5_CONFIG, symbols=BINANCE_TESTNET_SYMBOLS),
        )
        session.add(t_binance)
        logger.info(f"✅ Binance trader created: {bid}")

        # --- OKX ---
        oid = uuid.UUID(TRADER_IDS["okx"])
        t_okx = Trader(
            id=oid,
            tenant_id=tenant_id,
            user_id=user_id,
            name="OKX 模拟盘合约",
            exchange=Exchange.okx,
            trade_type=TraderTradeType.futures,
            symbols=OKX_DEMO_SYMBOLS,
            strategy_plugin="trend_strategy",
            risk_level=TraderRiskLevel.aggressive,
            capital_usd=2000.0,
            status=TraderStatus.running,
            config=dict(V5_CONFIG, symbols=OKX_DEMO_SYMBOLS),
        )
        session.add(t_okx)
        logger.info(f"✅ OKX trader created: {oid}")

        await session.commit()

        # 验证
        r = await session.execute(select(Trader).order_by(Trader.name))
        traders = r.scalars().all()
        print("\n=== 当前交易员 ===")
        for t in traders:
            print(f"  {t.name:25s} | {t.exchange} | {t.trade_type} | {t.status} | capital={t.capital_usd}")
            c = t.config or {}
            print(f"    tf={c.get('timeframe')} fast={c.get('fast_period')} slow={c.get('slow_period')}")
            print(f"    sl={c.get('min_stop_loss_pct')} tp={c.get('micro_profit_threshold_pct')}")
            print(f"    lev={c.get('leverage')} short={c.get('allow_short')} testnet={c.get('is_testnet')}")
            print(f"    syms={len(c.get('symbols', []))}")

        logger.info("\n✅ Done! 两个模拟盘合约交易员已创建，目标日盈利 2000 USDT")


asyncio.run(main())