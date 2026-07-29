"""实时盈亏监控 v3 —— 纯加密币交易,过滤器修复后。

过滤孤儿持仓(trader_id NULL)使胜率准确。
"""
import asyncio
from datetime import datetime
from sqlalchemy import select, func, case
from common.db import AsyncSessionLocal
from common.models import Position as P, PositionStatus, Trader
from common.crypto_filter import is_crypto_symbol


async def snapshot():
    """采集一次快照,返回 (net, by_exchange, stock_alert)。"""
    async with AsyncSessionLocal() as s:
        # 只统计有有效 trader 的持仓(排除孤儿),且非 testnet
        r = await s.execute(
            select(P, Trader).join(Trader, P.trader_id == Trader.id)
            .where(P.status.in_([PositionStatus.open, PositionStatus.closed]))
        )
        by_ex = {}
        stock_alert = []
        for p, t in r.all():
            cfg = t.config or {}
            if cfg.get("is_testnet"):
                continue
            ex = p.exchange.value
            d = by_ex.setdefault(ex, {"r": 0.0, "u": 0.0, "n": 0, "w": 0})
            if p.status == PositionStatus.closed:
                d["r"] += float(p.realized_pnl or 0)
                d["n"] += 1
                if float(p.realized_pnl or 0) > 0:
                    d["w"] += 1
            else:
                d["u"] += float(p.unrealized_pnl or 0)
                if not await is_crypto_symbol(p.symbol):
                    stock_alert.append(f"{ex}:{p.symbol}")

        net = sum(d["r"] + d["u"] for d in by_ex.values())
        return net, by_ex, stock_alert


async def main():
    print("=== 实时盈亏监控 v3 (spot-only 过滤, 纯加密币, 排除孤儿) ===")
    print("参数: 20x杠杆, SL=0.4%, TP=0.8%(1:2), 仓位=15%, 并发=4")
    print("目标: 每交易所 +200 USDT")
    print()
    i = 0
    prev_net = 0.0
    while True:
        i += 1
        net, by_ex, stock_alert = await snapshot()
        now = datetime.now().strftime("%H:%M:%S")
        delta = net - prev_net
        ds = f"Δ={delta:+.4f}" if abs(delta) > 0.001 else ""
        parts = []
        for ex in sorted(by_ex):
            d = by_ex[ex]
            wr = d["w"] / d["n"] * 100 if d["n"] else 0
            parts.append(f"{ex}:r={d['r']:+.4f} u={d['u']:+.4f} n={d['n']} wr={wr:.0f}%")
        print(f"[{i:4}] {now} net={net:+.4f} {ds} | " + " | ".join(parts))
        if stock_alert:
            print(f"  !!! 股票预警: {stock_alert} !!!")
        for ex, d in sorted(by_ex.items()):
            total = d["r"] + d["u"]
            target = 200.0
            pct = total / target * 100
            bar_len = max(0, min(20, int(pct / 5)))
            bar = "█" * bar_len + "░" * (20 - bar_len)
            print(f"       {ex:8} {bar} {total:+7.2f}/{target} ({pct:+.1f}%)")
        prev_net = net
        await asyncio.sleep(30)


asyncio.run(main())
