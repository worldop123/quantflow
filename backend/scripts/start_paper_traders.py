"""启动所有模拟盘交易员"""
import asyncio
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from common.db import AsyncSessionLocal
from sqlalchemy import text
from ai.trader_engine import TraderEngine

async def main():
    engine = TraderEngine.get_instance()
    
    async with AsyncSessionLocal() as s:
        r = await s.execute(text(
            "SELECT id, name, exchange, trade_type, status FROM traders "
            "WHERE config->>'is_testnet' = 'true' AND status = 'running'"
        ))
        traders = r.all()
        print(f"找到 {len(traders)} 个运行中模拟盘交易员:")
        for t in traders:
            print(f"  {t[1]} ({t[2]}, {t[3]}): status={t[4]}")
            try:
                await engine.start_trader(t[0])
                print(f"    ✅ 已启动")
            except Exception as e:
                print(f"    ❌ 启动失败: {e}")
    
    print(f"\nWorker 数量: {len(engine._workers)}")
    for tid, w in engine._workers.items():
        print(f"  {tid}: {w.trader.name} active={w.active}")

asyncio.run(main())