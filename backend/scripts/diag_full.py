"""全面诊断:余额、K线、AI决策率、手续费、盈利预期计算。"""

from __future__ import annotations

import asyncio

from sqlalchemy import select, func

from common.db import AsyncSessionLocal
from common.models import Position, PositionStatus, Trader


async def main() -> None:
    async with AsyncSessionLocal() as s:
        # 1. 余额检查
        print("=== 1. 交易所余额 ===")
        try:
            from execution.connection_manager import get_connection_manager
            from common.models import Exchange
            cm = get_connection_manager()
            for ex_name, tid in [
                ("binance", "73e71cda-f333-4802-9d94-818f4d8d6d84"),
                ("okx", "e5c3fc70-e7dd-4ea8-8aef-f4dd8e574172"),
            ]:
                try:
                    conn = await cm.get_connection(
                        __import__("uuid").UUID("288d9d30-affb-48e9-9763-348fe83d40bb"),
                        Exchange(ex_name), False,
                    )
                    bal = await conn.adapter.fetch_balance()
                    usdt = float(bal.get("USDT", {}).get("free", 0))
                    total = float(bal.get("USDT", {}).get("total", 0))
                    print(f"  {ex_name}: free={usdt:.4f} total={total:.4f} USDT")
                except Exception as e:
                    print(f"  {ex_name}: 获取余额失败 {e}")
        except Exception as e:
            print(f"  连接管理器失败: {e}")

        # 2. 当前 K 线周期和策略参数
        print("\n=== 2. 当前策略参数 ===")
        r = await s.execute(
            select(Trader).where(Trader.name.like("实盘合约AI%"))
        )
        for t in r.scalars().all():
            cfg = t.config or {}
            print(f"\n  {t.name} ({t.exchange.value}):")
            print(f"    timeframe: {cfg.get('timeframe', cfg.get('default_timeframe', '?'))}")
            print(f"    leverage: {cfg.get('leverage', '?')}x")
            print(f"    position_size_pct: {cfg.get('position_size_pct', '?')}")
            print(f"    min_stop_loss_pct: {cfg.get('min_stop_loss_pct', '?')}")
            print(f"    micro_profit_threshold_pct: {cfg.get('micro_profit_threshold_pct', '?')}")
            print(f"    fast_period: {cfg.get('fast_period', '?')}")
            print(f"    slow_period: {cfg.get('slow_period', '?')}")
            print(f"    atr_period: {cfg.get('atr_period', '?')}")
            print(f"    atr_stop_multiple: {cfg.get('atr_stop_multiple', '?')}")
            print(f"    symbols: {cfg.get('symbols', t.symbols)[:5] if isinstance(cfg.get('symbols', t.symbols), list) else cfg.get('symbols', t.symbols)}")
            # AI 相关
            print(f"    llm_model: {t.llm_model}")
            print(f"    decision_model: {t.decision_model}")
            print(f"    ai_engine_plugin: {t.ai_engine_plugin}")

        # 3. 交易统计
        print("\n=== 3. 交易统计(实盘) ===")
        for ex in ["binance", "okx"]:
            r = await s.execute(
                select(
                    func.count(Position.id).label("n"),
                    func.sum(Position.realized_pnl).label("pnl"),
                    func.avg(Position.realized_pnl).label("avg"),
                )
                .join(Trader, Position.trader_id == Trader.id)
                .where(
                    Position.exchange == ex,
                    Position.status == PositionStatus.closed,
                )
            )
            row = r.one()
            n = row.n or 0
            pnl = float(row.pnl or 0)
            avg = float(row.avg or 0)
            # 胜率
            r2 = await s.execute(
                select(func.count(Position.id))
                .join(Trader, Position.trader_id == Trader.id)
                .where(
                    Position.exchange == ex,
                    Position.status == PositionStatus.closed,
                    Position.realized_pnl > 0,
                )
            )
            wins = r2.scalar() or 0
            wr = wins / n * 100 if n else 0
            print(f"  {ex}: n={n} wins={wins} wr={wr:.1f}% total_pnl={pnl:+.4f} avg={avg:+.4f}")

        # 4. 盈利预期计算
        print("\n=== 4. 暴力优化盈利预期 ===")
        capital = 20.0  # USDT
        scenarios = [
            ("当前", 20, 0.15, 0.008, 0.004),
            ("激进", 50, 0.40, 0.020, 0.005),
            ("暴力", 100, 0.50, 0.030, 0.008),
            ("极限", 50, 0.60, 0.015, 0.004),
        ]
        fee_rate = 0.001  # 0.1% taker round trip
        for name, lev, pos_pct, tp, sl in scenarios:
            notional = capital * lev * pos_pct
            tp_profit = notional * tp
            sl_loss = notional * sl
            fee = notional * fee_rate
            net_tp = tp_profit - fee
            net_sl = sl_loss + fee
            # 盈亏平衡胜率
            be_wr = net_sl / (net_tp + net_sl) * 100 if (net_tp + net_sl) > 0 else 0
            # 假设 50% 胜率
            ev_50 = (net_tp * 0.5 - net_sl * 0.5)
            trades_to_200 = 200 / ev_50 if ev_50 > 0 else float("inf")
            print(
                f"  {name}: lev={lev}x pos={pos_pct*100:.0f}% "
                f"notional={notional:.0f} "
                f"TP={tp*100:.1f}%(+{net_tp:.2f}) SL={sl*100:.1f}%(-{net_sl:.2f}) "
                f"fee={fee:.2f} "
                f"盈亏平衡胜率={be_wr:.0f}% "
                f"50%胜率EV={ev_50:+.2f}/笔 "
                f"200U需{trades_to_200:.0f}笔"
            )


if __name__ == "__main__":
    asyncio.run(main())
