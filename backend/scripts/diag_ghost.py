"""诊断幽灵持仓死循环根因(仅用内部模块,不依赖 ccxt 直连)。"""
import asyncio
import uuid

from sqlalchemy import select


async def test_trader_map():
    """直接复刻 _trader_map 逻辑,看是否返回 73e71cda。"""
    from common.db import AsyncSessionLocal
    from common.models import Trader, Exchange

    tenant_id = uuid.UUID("288d9d30-affb-48e9-9763-348fe83d40bb")
    exchange_id = "binance"

    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(Trader).where(
                Trader.tenant_id == tenant_id,
                Trader.exchange == Exchange(exchange_id),
            )
        )
        traders = result.scalars().all()
        print(f"\n========== _trader_map 诊断 ==========")
        print(f"tenant={tenant_id} exchange={exchange_id}")
        print(f"查询到 {len(traders)} 个 trader:")
        mapping = {}
        for t in traders:
            syms = t.symbols or []
            is_all = any(str(s).upper() == "ALL" for s in syms)
            print(f"  id={t.id} name={t.name} status={t.status} symbols={syms} is_all={is_all}")
            if is_all:
                if "*" not in mapping:
                    mapping["*"] = t.id
                continue
            for symbol in syms:
                if symbol not in mapping:
                    mapping[symbol] = t.id
        print(f"\n生成 mapping: {mapping}")
        print(f"  get('SOL/USDT:USDT') = {mapping.get('SOL/USDT:USDT')}")
        print(f"  get('0G/USDT:USDT') = {mapping.get('0G/USDT:USDT')}")
        print(f"  get('*') = {mapping.get('*')}")


async def check_binance_via_adapter():
    """用 backend 内部 connection_manager 查 Binance 真实持仓。"""
    print(f"\n========== Binance 实盘持仓(via adapter) ==========")
    from common.models import Exchange
    from execution.connection_manager import get_connection_manager
    from execution.exchange_adapter import TradeType

    tenant_id = uuid.UUID("288d9d30-affb-48e9-9763-348fe83d40bb")
    cm = get_connection_manager()
    try:
        conn = await cm.get_connection(tenant_id, Exchange.binance, False)
        positions = await conn.adapter.get_positions("binance", TradeType.futures)
        open_pos = [p for p in positions if p.amount and float(p.amount) != 0]
        print(f"开仓数: {len(open_pos)}")
        for p in open_pos:
            print(f"  {p.symbol} side={p.side} amt={p.amount} entry={p.entry_price} "
                  f"uPnL={p.unrealized_pnl} lev={p.leverage}")
    except Exception as e:
        print(f"查询失败: {type(e).__name__}: {e}")


async def check_local_stops():
    """查 local_stop_monitor 注册的条目。"""
    print(f"\n========== LocalStopMonitor 注册条目 ==========")
    try:
        from risk.local_stop_monitor import LocalStopMonitor
        monitor = LocalStopMonitor.get_instance()
        for attr in dir(monitor):
            if attr.startswith("_") and not attr.startswith("__"):
                val = getattr(monitor, attr, None)
                if isinstance(val, (dict, list, set)) and val:
                    print(f"  {attr}: {type(val).__name__} len={len(val)}")
                    if isinstance(val, dict):
                        for k, v in list(val.items())[:8]:
                            print(f"    {k} -> {v}")
                    elif isinstance(val, list):
                        for v in val[:8]:
                            print(f"    {v}")
    except Exception as e:
        print(f"  查询失败: {e}")


async def main():
    await test_trader_map()
    await check_binance_via_adapter()
    await check_local_stops()


if __name__ == "__main__":
    asyncio.run(main())
