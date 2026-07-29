"""修复 Binance 模拟盘：转为现货模式（测试网合约已废弃）"""
import asyncio
import json
import logging
from common.db import AsyncSessionLocal
from common.models import Trader, TraderStatus, TraderTradeType
from sqlalchemy import select

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# 激进现货配置 - Binance Testnet Spot
AGGRESSIVE_SPOT_CONFIG = {
    "symbols": [
        "BTC/USDT", "ETH/USDT", "SOL/USDT",
        "BNB/USDT", "XRP/USDT", "DOGE/USDT",
        "ADA/USDT", "AVAX/USDT", "LINK/USDT",
        "MATIC/USDT", "DOT/USDT", "LTC/USDT",
        "UNI/USDT", "ATOM/USDT", "ETC/USDT",
    ],
    "leverage": 1,                        # 现货无杠杆
    "timeframe": "1m",                     # 1分钟K线
    "fast_period": 2,                      # 2周期快线
    "slow_period": 6,                      # 6周期慢线
    "atr_period": 7,                       # ATR周期
    "atr_stop_multiple": 1.0,              # 紧止损
    "min_stop_loss_pct": 0.003,            # 0.3%最小止损（现货费用低）
    "position_size_pct": 0.20,             # 20%仓位/笔
    "micro_profit_threshold_pct": 0.004,   # 0.4%微利止盈
    "max_concurrent_positions": 5,         # 5仓×20%=100%
    "agent_debate_rounds": 0,              # 无辩论
    "exclude_non_crypto": True,            # 排除非加密货币
    "is_testnet": True,                    # 模拟盘
    "allow_short": False,                  # 现货不支持做空
    "enabled_roles": ["market_analyst", "trader"],
    "skip_risk_review": True,              # 跳过风控
    "strategy_plugin": "trend_strategy",
    "kline_timeframes": ["1m", "5m", "15m"],
    "kline_limit": 300,
    "decision_interval_seconds": 20,       # 20秒决策
    "strategy_params": {
        "timeframe": "1m",
        "fast_period": 2,
        "slow_period": 6,
        "min_stop_loss_pct": 0.003,
        "position_size_pct": 0.20,
        "micro_profit_threshold_pct": 0.004,
        "allow_short": False,
    },
}


async def main():
    async with AsyncSessionLocal() as s:
        # 1. Stop Binance 模拟盘合约 (futures mode)
        r = await s.execute(
            select(Trader).where(Trader.name == "Binance 模拟盘合约")
        )
        t = r.scalars().first()
        if t:
            t.status = TraderStatus.stopped
            logger.info("已停止 Binance 模拟盘合约")

        # 2. Update Binance 模拟盘现货 to aggressive spot config and start
        r2 = await s.execute(
            select(Trader).where(Trader.name == "Binance 模拟盘现货")
        )
        t2 = r2.scalars().first()
        if t2:
            t2.config = dict(AGGRESSIVE_SPOT_CONFIG)
            t2.capital_usd = 5000.0  # 确保5000 USDT
            t2.status = TraderStatus.running
            logger.info("已更新并启动 Binance 模拟盘现货 (capital=5000)")

        await s.commit()
        logger.info("=== Binance 模拟盘已转为现货激进模式 ===")

        # Verify
        r3 = await s.execute(
            select(Trader).where(
                Trader.name.in_(["Binance 模拟盘现货", "Binance 模拟盘合约", "OKX 模拟盘合约"])
            )
        )
        for t in r3.scalars().all():
            cfg = t.config or {}
            print(f"  {t.name}: status={t.status} type={t.trade_type} "
                  f"capital={t.capital_usd} leverage={cfg.get('leverage')}")


asyncio.run(main())