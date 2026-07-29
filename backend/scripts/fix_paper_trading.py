"""修复模拟盘交易：停止现货、启动合约、优化配置达2000 USDT/日目标"""
import asyncio
import json
import logging
from common.db import AsyncSessionLocal
from common.models import Trader, TraderStatus, Position, PositionStatus
from sqlalchemy import select, update

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# 激进模拟盘配置 - 目标日盈利2000 USDT
AGGRESSIVE_FUTURES_CONFIG = {
    "symbols": [
        "BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT",
        "BNB/USDT:USDT", "XRP/USDT:USDT", "DOGE/USDT:USDT",
        "ADA/USDT:USDT", "AVAX/USDT:USDT", "LINK/USDT:USDT",
        "MATIC/USDT:USDT", "DOT/USDT:USDT", "LTC/USDT:USDT",
        "UNI/USDT:USDT", "ATOM/USDT:USDT", "ETC/USDT:USDT",
    ],
    # 激进参数
    "leverage": 30,                        # 30x杠杆
    "timeframe": "1m",                     # 1分钟K线
    "fast_period": 2,                      # 2周期快线
    "slow_period": 6,                      # 6周期慢线
    "atr_period": 7,                       # ATR周期
    "atr_stop_multiple": 1.0,              # 紧止损(1x ATR)
    "min_stop_loss_pct": 0.005,            # 0.5%最小止损
    "position_size_pct": 0.20,             # 20%仓位/笔
    "micro_profit_threshold_pct": 0.006,   # 0.6%微利止盈
    "max_concurrent_positions": 5,         # 5仓×20%=100%
    "agent_debate_rounds": 0,              # 无辩论,直接执行
    "exclude_non_crypto": True,            # 排除非加密货币
    "is_testnet": True,                    # 模拟盘
    "allow_short": True,                   # 允许做空
    "enabled_roles": ["market_analyst", "trader"],  # 跳过风控
    "skip_risk_review": True,              # 跳过风控审查
    "strategy_plugin": "trend_strategy",
    "kline_timeframes": ["1m", "5m", "15m"],
    "kline_limit": 300,
    "decision_interval_seconds": 20,       # 20秒决策
    "strategy_params": {
        "timeframe": "1m",
        "fast_period": 2,
        "slow_period": 6,
        "min_stop_loss_pct": 0.005,
        "position_size_pct": 0.20,
        "micro_profit_threshold_pct": 0.006,
        "allow_short": True,
    },
}


async def main():
    async with AsyncSessionLocal() as s:
        # ===== 1. 停止 Binance 模拟盘现货 =====
        r = await s.execute(
            select(Trader).where(Trader.name == "Binance 模拟盘现货")
        )
        spot_trader = r.scalars().first()
        if spot_trader and spot_trader.status == TraderStatus.running:
            spot_trader.status = TraderStatus.stopped
            logger.info("✅ 已停止 Binance 模拟盘现货 (ID=%s)", spot_trader.id)
        elif spot_trader:
            logger.info("Binance 模拟盘现货 已是停止状态")
        else:
            logger.warning("未找到 Binance 模拟盘现货")

        # ===== 2. 更新 OKX 模拟盘合约配置 =====
        r2 = await s.execute(
            select(Trader).where(Trader.name == "OKX 模拟盘合约")
        )
        okx_trader = r2.scalars().first()
        if okx_trader:
            okx_config = dict(AGGRESSIVE_FUTURES_CONFIG)
            okx_config["capital_usd"] = 5000.0  # 保持5000
            okx_trader.config = okx_config
            logger.info("✅ 已更新 OKX 模拟盘合约配置 (ID=%s)", okx_trader.id)
        else:
            logger.warning("未找到 OKX 模拟盘合约")

        # ===== 3. 更新 Binance 模拟盘合约配置并启动 =====
        r3 = await s.execute(
            select(Trader).where(Trader.name == "Binance 模拟盘合约")
        )
        binance_trader = r3.scalars().first()
        if binance_trader:
            binance_config = dict(AGGRESSIVE_FUTURES_CONFIG)
            binance_config["capital_usd"] = 2000.0  # 保持2000
            binance_trader.config = binance_config
            binance_trader.status = TraderStatus.running
            logger.info("✅ 已更新并启动 Binance 模拟盘合约 (ID=%s)", binance_trader.id)
        else:
            logger.warning("未找到 Binance 模拟盘合约")

        # ===== 4. 清理孤儿持仓(trader_id=None) =====
        r4 = await s.execute(
            select(Position).where(
                Position.status == PositionStatus.open,
                Position.trader_id.is_(None),
            )
        )
        orphan_positions = r4.scalars().all()
        for p in orphan_positions:
            p.status = PositionStatus.closed
            logger.info("✅ 已清理孤儿持仓: %s %s %s (ID=%s)", p.exchange, p.symbol, p.side, p.id)

        await s.commit()
        logger.info("=== 所有修复已完成 ===")

        # ===== 5. 验证结果 =====
        r5 = await s.execute(select(Trader).order_by(Trader.created_at.desc()))
        traders = r5.scalars().all()
        print("\n=== 最终状态 ===")
        for t in traders:
            if "模拟盘" in t.name or "实盘" in t.name:
                cfg = t.config or {}
                print(f"  {t.name}: status={t.status} is_testnet={cfg.get('is_testnet')} "
                      f"capital={t.capital_usd} leverage={cfg.get('leverage')} "
                      f"type={t.trade_type}")


asyncio.run(main())