"""修复 Binance 模拟盘: 合约保证金不足 → 改为现货

根因: Binance 测试网不支持现货→合约资金划转,合约账户余额为0
修复: 改为现货交易,使用现货余额(测试网有 USDT)
"""
import asyncio, logging, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)-7s] %(name)s | %(message)s")
logger = logging.getLogger("fix_binance_spot")

from common.db import AsyncSessionLocal
from common.models import Trader, TraderTradeType
from sqlalchemy import select

BINANCE_SPOT_SYMBOLS = [
    "BTC/USDT", "ETH/USDT", "SOL/USDT",
    "BNB/USDT", "XRP/USDT", "DOGE/USDT",
    "ADA/USDT", "AVAX/USDT", "LINK/USDT",
    "MATIC/USDT", "DOT/USDT", "LTC/USDT",
    "UNI/USDT", "ATOM/USDT", "ETC/USDT",
]

BINANCE_SPOT_CONFIG = {
    "leverage": 1,  # 现货无杠杆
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
    "allow_short": False,  # 现货不支持做空
    "enabled_roles": ["market_analyst", "trader"],
    "skip_risk_review": True,
    "kline_limit": 300,
    "strategy_params": {
        "timeframe": "1m",
        "fast_period": 2,
        "slow_period": 6,
        "min_stop_loss_pct": 0.010,
        "position_size_pct": 0.25,
        "micro_profit_threshold_pct": 0.012,
        "allow_short": False,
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

        logger.info("🔧 修复 Binance 模拟盘: futures → spot")
        logger.info("  当前 trade_type: %s", t.trade_type)

        t.trade_type = TraderTradeType.spot
        logger.info("  ✅ trade_type: futures → spot")

        t.symbols = BINANCE_SPOT_SYMBOLS
        logger.info("  ✅ symbols: 15 个现货币种")

        t.config = BINANCE_SPOT_CONFIG
        logger.info("  ✅ config: 现货模式(无杠杆,无做空)")

        await session.commit()
        logger.info("✅ Binance 改为现货交易! 重启后端生效")


asyncio.run(main())