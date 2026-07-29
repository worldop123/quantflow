"""修复 Binance 模拟盘: K线数据不足导致全部 HOLD

根因: ALL 模式跳过 K 线预加载,即时加载仅 1-2 根 → EMA fast=slow → 全部 HOLD
修复: 改回 15 个主流币种(非 ALL),确保 K 线预加载 → 策略可计算 EMA → 生成信号
"""
import asyncio, logging, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)-7s] %(name)s | %(message)s")
logger = logging.getLogger("fix_binance")

from common.db import AsyncSessionLocal
from common.models import Trader
from sqlalchemy import select

# 15 个主流币种(测试网验证可用)
BINANCE_SYMBOLS = [
    "BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT",
    "BNB/USDT:USDT", "XRP/USDT:USDT", "DOGE/USDT:USDT",
    "ADA/USDT:USDT", "AVAX/USDT:USDT", "LINK/USDT:USDT",
    "MATIC/USDT:USDT", "DOT/USDT:USDT", "LTC/USDT:USDT",
    "UNI/USDT:USDT", "ATOM/USDT:USDT", "ETC/USDT:USDT",
]

BINANCE_CONFIG = {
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
    "kline_limit": 300,  # 预加载 300 根 K 线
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

BINANCE_ID = "69c87d34-8c96-463f-bf9b-2a94c76c0882"


async def main():
    async with AsyncSessionLocal() as session:
        result = await session.execute(select(Trader).where(Trader.id == BINANCE_ID))
        t = result.scalars().first()
        if not t:
            logger.error("❌ Binance 交易员不存在")
            return

        logger.info("🔧 修复 Binance 模拟盘")
        logger.info("  当前 symbols: %s", t.symbols)

        # 改回 15 个主流币种(非 ALL)
        t.symbols = BINANCE_SYMBOLS
        logger.info("  ✅ symbols: ALL → 15 个主流币种(预加载 K 线)")

        # 更新配置
        t.config = BINANCE_CONFIG
        logger.info("  ✅ kline_limit: 300(确保 EMA 可计算)")

        await session.commit()
        logger.info("✅ 修复完成! 重启后端后 Binance 将预加载 K 线并生成信号")


asyncio.run(main())