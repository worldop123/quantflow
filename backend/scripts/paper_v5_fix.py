"""模拟盘合约 v5 修复: 改为 ALL 模式轮换所有币种

根因: symbols=["BTC/USDT:USDT", ...] 时策略每轮只生成一个信号(总是 BTC),
15 个币种从不轮换。改为 symbols=["ALL"] 让系统从 Instrument 表动态加载
全部 USDT 交易对并轮换,每个 tick 换一个 symbol。

v5 参数不变: 2/6 EMA, 1.0%止损, 1.2%止盈, 25%仓位, 做空, 跳过风控
"""
import asyncio, logging, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)-7s] %(name)s | %(message)s")
logger = logging.getLogger("paper_v5_fix")

from common.db import AsyncSessionLocal
from common.models import Trader
from sqlalchemy import select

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

DEMO_IDS = {
    "binance": "69c87d34-8c96-463f-bf9b-2a94c76c0882",
    "okx": "71c3edac-7340-4b93-adbb-2c4e1c416379",
}


async def main():
    async with AsyncSessionLocal() as session:
        for exchange_name, tid in DEMO_IDS.items():
            result = await session.execute(select(Trader).where(Trader.id == tid))
            t = result.scalars().first()
            if not t:
                logger.error("❌ 交易员 %s 不存在", tid)
                continue

            logger.info("=" * 60)
            logger.info("🔧 修复 %s (%s)", t.name, exchange_name)

            # 改为 ALL 模式: 从 Instrument 表动态加载全部 USDT 交易对轮换
            t.symbols = ["ALL"]
            logger.info("  ✅ symbols: ['ALL'] → 动态加载全部 USDT 交易对轮换")

            # 确保 config 正确
            t.config = V5_CONFIG
            logger.info("  ✅ config: v5 激进参数")

        await session.commit()
        logger.info("\n✅ v5 修复完成! symbols=['ALL'] 模式, 每个 tick 轮换不同币种")


asyncio.run(main())