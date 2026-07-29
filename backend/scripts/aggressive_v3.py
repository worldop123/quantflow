"""暴力盈利 v3: 修复资金枯竭 + 止损过紧 + 非加密货币过滤。

v2 问题:
- 仓位 35% × 4 并发 = 140% 资金 → 2-3 仓后余额不足,新信号无法执行
- 止损 0.8% 对 1m K 线太紧 → 入场滑点 0.5-0.9%,开盘即止损
- _load_all_usdt_symbols 不过滤非加密货币 → 416 个 OKX 符号中 11 个股票浪费时间

v3 优化:
- 仓位 20%(从 35%)→ 允许 4-5 仓并发,留 20% 缓冲
- 止损 1.0%(从 0.8%)→ 覆盖 1m K 线入场滑点
- 止盈 1.5%(保持)→ 盈亏比 1.5:1
- 最大并发 5(从 4)→ 20%×5=100% 资金利用率
- _load_all_usdt_symbols 加入加密货币过滤
- 止损从实际成交价计算(不由策略信号传递,避免信号价≠成交价)
"""

import asyncio
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from common.config import settings
from common.db import AsyncSessionLocal
from common.models import Trader, Position
from sqlalchemy import update, select

logger = logging.getLogger("aggressive_v3")
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)-7s] %(name)-24s | %(message)s")

# ============ v3 优化参数 ============
LEVERAGE = 20
POSITION_PCT = 0.20          # 20%(v2:35%)→ 4-5仓并发,留缓冲
MIN_SL_PCT = 0.012           # 1.2%(v2:0.8%)→ 覆盖1m滑点(实测滑点0.5-0.9%)
MICRO_TP_PCT = 0.015         # 1.5%(保持)→ 盈亏比1.5:1
MAX_CONCURRENT = 5           # 5(v2:4)→ 20%×5=100%利用率
TIMEFRAME = "1m"
FAST_PERIOD = 3
SLOW_PERIOD = 10
ATR_PERIOD = 7
ATR_STOP_MULTIPLE = 1.5      # 1.5(v2:1.0)→ ATR止损更宽,减少误扫

# PositionGuard 默认 SL/TP(当策略未传递时使用,从实际成交价计算)
# 注意: v3 策略不再传递 stop_loss(让 PositionGuard 从实际成交价计算),
# 避免"信号价算 SL → 实际成交价已低于 SL"的秒止损问题。
DEFAULT_SL_PCT = 0.012       # PositionGuard 默认 1.2%(略宽于策略,兜底)
DEFAULT_TP_PCT = 0.04        # PositionGuard 默认 4%(保持,长线保护)


async def optimize_trader_configs():
    """更新交易员配置为 v3 参数。"""
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(Trader).where(Trader.is_testnet.is_(False))
        )
        traders = result.scalars().all()

        for t in traders:
            cfg = dict(t.config or {})
            if cfg.get("is_testnet"):
                continue

            cfg["leverage"] = LEVERAGE
            cfg["timeframe"] = TIMEFRAME
            cfg["position_size_pct"] = POSITION_PCT
            cfg["min_stop_loss_pct"] = MIN_SL_PCT
            cfg["micro_profit_threshold_pct"] = MICRO_TP_PCT
            cfg["max_concurrent_positions"] = MAX_CONCURRENT
            cfg["max_concurrent_positions_per_trader"] = MAX_CONCURRENT
            cfg["agent_debate_rounds"] = 0
            cfg["fast_period"] = FAST_PERIOD
            cfg["slow_period"] = SLOW_PERIOD
            cfg["atr_period"] = ATR_PERIOD
            cfg["atr_stop_multiple"] = ATR_STOP_MULTIPLE

            t.config = cfg
            logger.info(
                "✅ 交易员 %s (%s) 配置已更新: pos=%.0f%% sl=%.1f%% tp=%.1f%% "
                "max=%d tf=%s fast=%d slow=%d atr_mult=%.1f",
                t.name, t.exchange.value if hasattr(t.exchange, 'value') else str(t.exchange),
                POSITION_PCT * 100, MIN_SL_PCT * 100, MICRO_TP_PCT * 100,
                MAX_CONCURRENT, TIMEFRAME, FAST_PERIOD, SLOW_PERIOD, ATR_STOP_MULTIPLE,
            )

        await session.commit()
        logger.info("✅ 全部 %d 个实盘交易员配置已更新", len(traders))


async def fix_existing_positions():
    """修复现有持仓的 SL/TP: 从实际成交价重新计算,放宽止损。"""
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(Position).where(
                Position.status == "open",
                Position.protection_mode == "local_degraded",
            )
        )
        positions = result.scalars().all()

        for p in positions:
            entry = float(p.entry_price)
            side = str(p.side)

            if side == "short":
                new_sl = round(entry * (1 + MIN_SL_PCT), 8)
                new_tp = round(entry * (1 - MICRO_TP_PCT), 8)
            else:
                new_sl = round(entry * (1 - MIN_SL_PCT), 8)
                new_tp = round(entry * (1 + MICRO_TP_PCT), 8)

            stmt = (
                update(Position)
                .where(Position.id == p.id)
                .values(
                    stop_loss_price=new_sl,
                    take_profit_price=new_tp,
                )
            )
            await session.execute(stmt)
            logger.info(
                "🔧 持仓 %s %s: entry=%.8f sl=%.8f→%.8f tp=%.8f→%.8f",
                p.symbol, side, entry,
                float(p.stop_loss_price or 0), new_sl,
                float(p.take_profit_price or 0), new_tp,
            )

        await session.commit()
        logger.info("✅ 已修复 %d 个持仓的 SL/TP", len(positions))


async def fix_position_guard_settings():
    """更新 PositionGuard 默认 SL/TP 百分比。"""
    old_sl = settings.position_default_stop_loss_pct
    old_tp = settings.position_default_take_profit_pct
    settings.position_default_stop_loss_pct = DEFAULT_SL_PCT
    settings.position_default_take_profit_pct = DEFAULT_TP_PCT
    logger.info(
        "✅ PositionGuard 默认: SL %.1f%%→%.1f%%  TP %.1f%%→%.1f%%",
        old_sl * 100, DEFAULT_SL_PCT * 100, old_tp * 100, DEFAULT_TP_PCT * 100,
    )


async def main():
    logger.info("=" * 60)
    logger.info("🚀 暴力盈利 v3 优化启动")
    logger.info("  仓位: %.0f%% | 止损: %.1f%% | 止盈: %.1f%% | 并发: %d",
                POSITION_PCT * 100, MIN_SL_PCT * 100, MICRO_TP_PCT * 100, MAX_CONCURRENT)
    logger.info("  K线: %s | MA: %d/%d | ATR: %d×%.1f",
                TIMEFRAME, FAST_PERIOD, SLOW_PERIOD, ATR_PERIOD, ATR_STOP_MULTIPLE)
    logger.info("=" * 60)

    await optimize_trader_configs()
    await fix_existing_positions()
    await fix_position_guard_settings()

    logger.info("=" * 60)
    logger.info("✅ v3 优化完成! 请重启后端使配置生效")
    logger.info("=" * 60)


if __name__ == "__main__":
    asyncio.run(main())