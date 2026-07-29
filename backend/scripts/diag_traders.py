"""诊断所有实盘 trader 配置:杠杆、SL/TP、并发数、effective_symbols。"""

from __future__ import annotations

import asyncio
import json

from sqlalchemy import select

from common.db import AsyncSessionLocal
from common.models import Trader


async def main() -> None:
    async with AsyncSessionLocal() as s:
        r = await s.execute(
            select(Trader).order_by(Trader.exchange, Trader.name)
        )
        traders = r.scalars().all()
        if not traders:
            print("=== 无 trader ===")
            return

        print(f"=== 共 {len(traders)} 个 trader ===\n")
        for t in traders:
            cfg = t.config or {}
            is_test = cfg.get("is_testnet", False)
            if is_test:
                continue
            print(f"--- {t.name} (id={t.id}) ---")
            print(f"  exchange: {t.exchange}")
            print(f"  status: {t.status}")
            print(f"  is_testnet: {is_test}")
            print(f"  strategy: {t.strategy_plugin}")
            # 关键配置
            lev = cfg.get("leverage", "?")
            sl = cfg.get("min_stop_loss_pct", "?")
            tp = cfg.get("micro_profit_threshold_pct", "?")
            pos_pct = cfg.get("position_size_pct", "?")
            max_pos = cfg.get("max_concurrent_positions", "?")
            symbols = cfg.get("symbols", cfg.get("effective_symbols", t.symbols or []))
            print(f"  leverage: {lev}x")
            print(f"  min_stop_loss_pct: {sl}")
            print(f"  micro_profit_threshold_pct: {tp}")
            print(f"  position_size_pct: {pos_pct}")
            print(f"  max_concurrent_positions: {max_pos}")
            print(f"  symbols count: {len(symbols) if isinstance(symbols, list) else '?'}")
            if isinstance(symbols, list) and symbols:
                print(f"  symbols sample: {symbols[:8]}")
            print()

        # 检查 LocalStopMonitor 当前监控的条目
        print("\n=== LocalStopMonitor 当前监控条目 ===")
        try:
            from risk.local_stop_monitor import LocalStopMonitor
            monitor = LocalStopMonitor.get_instance()
            entries = await monitor.list_entries()
            if not entries:
                print("  (无监控条目!)")
            else:
                print(f"  共 {len(entries)} 个条目:")
                for e in entries:
                    print(
                        f"  {e.exchange_id:<7} {e.symbol:<24} {e.side:<5} "
                        f"sl={e.stop_loss:.6f} tp={e.take_profit:.6f} "
                        f"entry={e.entry_price:.6f} amt={e.amount:.6f} "
                        f"trade_type={e.trade_type} testnet={e.is_testnet}"
                    )
        except Exception as exc:
            print(f"  获取监控条目失败: {exc}")


if __name__ == "__main__":
    asyncio.run(main())
