"""v6 修复:重启Binance模拟盘合约,清理孤儿持仓,修复余额问题。

修复项:
1. 重启 Binance 模拟盘合约 (69c87d34)
2. 清理孤儿持仓 (trader_id=None)
3. 检查 Binance 现货余额问题
"""
import asyncio
from common.db import AsyncSessionLocal
from sqlalchemy import text

async def main():
    async with AsyncSessionLocal() as s:
        # 1. 清理孤儿持仓
        r = await s.execute(text(
            "SELECT id, symbol, exchange, trader_id FROM positions WHERE trader_id IS NULL AND status='open'"
        ))
        orphans = r.all()
        print(f"=== 孤儿持仓 ({len(orphans)}) ===")
        for o in orphans:
            print(f"  ID={o[0]} symbol={o[1]} exchange={o[2]}")
            await s.execute(text(
                "UPDATE positions SET status='closed', closed_at=NOW() WHERE id=:id"
            ), {"id": o[0]})
            print(f"    → 已清理")
        await s.commit()

        # 2. 重启 Binance 模拟盘合约
        r = await s.execute(text(
            "SELECT id, name, status FROM traders WHERE id='69c87d34-8c96-463f-bf9b-2a94c76c0882'"
        ))
        t = r.fetchone()
        if t:
            print(f"\n=== Binance 模拟盘合约 ===")
            print(f"  ID={t[0]} name={t[1]} status={t[2]}")
            if t[2] == 'stopped':
                await s.execute(text(
                    "UPDATE traders SET status='running' WHERE id=:id"
                ), {"id": t[0]})
                await s.commit()
                print(f"  → 状态已更新为 running")
            else:
                print(f"  → 状态已为 {t[2]},无需修改")

        # 3. 检查Binance现货余额
        r = await s.execute(text(
            "SELECT id, name, status, capital_usd, config FROM traders "
            "WHERE id='94d20ae3-9c1d-4fb6-a898-8b0cfd44293e'"
        ))
        t = r.fetchone()
        if t:
            print(f"\n=== Binance 模拟盘现货 ===")
            print(f"  ID={t[0]} name={t[1]} status={t[2]}")
            print(f"  capital={t[3]} config={t[4]}")

        # 4. 检查最新的决策日志
        r = await s.execute(text(
            "SELECT trader_id, decision_json, timestamp FROM decision_logs "
            "ORDER BY timestamp DESC LIMIT 5"
        ))
        print(f"\n=== 最近决策 ===")
        for row in r:
            dj = row[1] or {}
            action = dj.get("action", "N/A") if isinstance(dj, dict) else "N/A"
            symbol = dj.get("symbol", "N/A") if isinstance(dj, dict) else "N/A"
            reason = str(dj.get("reason", "")[:100]) if isinstance(dj, dict) else "N/A"
            print(f"  trader={row[0][:8]}... symbol={symbol} action={action} reason={reason}")

asyncio.run(main())