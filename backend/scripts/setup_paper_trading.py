"""配置并启动模拟盘交易员 - Binance + OKX testnet 合约交易。

优化参数(模拟盘2000USDT本金):
- 仓位: 20% × 20x杠杆 = 400USDT保证金/仓, 8000USDT头寸
- 止损: 1.2%(~96USDT), 止盈: 1.5%(~120USDT), 盈亏比1.25:1
- 并发: 5仓, 资金利用率100%
- K线: 1m, MA: 3/10, 跳过AI直接执行
- 目标: 1天盈利+2000USDT
"""
import asyncio
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)-7s] %(name)s | %(message)s")
logger = logging.getLogger("setup_paper")

# ============ 模拟盘优化参数 ============
PAPER_CAPITAL = 2000.0          # 模拟盘本金2000USDT
LEVERAGE = 20
POSITION_PCT = 0.20             # 20%仓位
MIN_SL_PCT = 0.012              # 1.2%止损
MICRO_TP_PCT = 0.015            # 1.5%止盈
MAX_CONCURRENT = 5              # 5仓并发
TIMEFRAME = "1m"
FAST_PERIOD = 3
SLOW_PERIOD = 10
ATR_PERIOD = 7
ATR_STOP_MULTIPLE = 1.5

# 模拟盘交易员ID
DEMO_TRADERS = {
    "binance": "69c87d34-8c96-463f-bf9b-2a94c76c0882",
    "okx": "71c3edac-7340-4b93-adbb-2c4e1c416379",
}


async def setup_and_start():
    from common.db import AsyncSessionLocal
    from common.models import Trader
    from sqlalchemy import select

    async with AsyncSessionLocal() as session:
        for exchange_id, trader_id in DEMO_TRADERS.items():
            result = await session.execute(
                select(Trader).where(Trader.id == trader_id)
            )
            trader = result.scalars().first()
            if not trader:
                logger.error("❌ 交易员不存在: %s", trader_id)
                continue

            # 更新策略为趋势跟踪
            trader.strategy_plugin = "trend_strategy"
            trader.capital_usd = PAPER_CAPITAL
            trader.symbols = [
                "BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT",
                "BNB/USDT:USDT", "XRP/USDT:USDT", "DOGE/USDT:USDT",
                "ADA/USDT:USDT", "AVAX/USDT:USDT", "LINK/USDT:USDT",
                "MATIC/USDT:USDT",
            ]  # 测试网主流币(避免ALL展开主网符号→测试网无此交易对)

            # 构建优化配置
            cfg = {
                "is_testnet": True,
                "leverage": LEVERAGE,
                "timeframe": TIMEFRAME,
                "position_size_pct": POSITION_PCT,
                "min_stop_loss_pct": MIN_SL_PCT,
                "micro_profit_threshold_pct": MICRO_TP_PCT,
                "max_concurrent_positions": MAX_CONCURRENT,
                "max_concurrent_positions_per_trader": MAX_CONCURRENT,
                "agent_debate_rounds": 0,
                "fast_period": FAST_PERIOD,
                "slow_period": SLOW_PERIOD,
                "atr_period": ATR_PERIOD,
                "atr_stop_multiple": ATR_STOP_MULTIPLE,
                "exclude_non_crypto": True,
                "capital_usd": PAPER_CAPITAL,
                "strategy_plugin": "trend_strategy",
                "strategy_params": {
                    "timeframe": TIMEFRAME,
                    "fast_period": FAST_PERIOD,
                    "slow_period": SLOW_PERIOD,
                    "min_stop_loss_pct": MIN_SL_PCT,
                    "position_size_pct": POSITION_PCT,
                    "micro_profit_threshold_pct": MICRO_TP_PCT,
                },
            }
            trader.config = cfg

            # 启动交易员
            trader.status = "running"

            logger.info(
                "✅ %s %s 模拟盘已配置: capital=%.0f pos=%.0f%% sl=%.1f%% tp=%.1f%% max=%d tf=%s",
                exchange_id.upper(), trader.name,
                PAPER_CAPITAL, POSITION_PCT * 100, MIN_SL_PCT * 100,
                MICRO_TP_PCT * 100, MAX_CONCURRENT, TIMEFRAME,
            )

        await session.commit()
        logger.info("✅ 全部模拟盘交易员配置完成,等待后端重启加载")


if __name__ == "__main__":
    asyncio.run(setup_and_start())