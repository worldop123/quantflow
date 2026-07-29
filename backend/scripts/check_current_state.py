"""检查当前交易员状态、持仓和决策"""
import asyncio, json
from common.db import AsyncSessionLocal
from sqlalchemy import text

async def check():
    async with AsyncSessionLocal() as s:
        # Check traders
        r = await s.execute(text(
            "SELECT id, name, exchange, trade_type, status, risk_level, "
            "capital_usd, config->>'is_testnet' as is_testnet, "
            "array_to_json(symbols) as syms "
            "FROM traders WHERE status != 'stopped' "
            "ORDER BY exchange, trade_type"
        ))
        traders = r.fetchall()
        print('=== 交易员状态 ===')
        for t in traders:
            syms = t[8] or '[]'
            print(f'  [{t[4]}] {t[1]} | {t[2]} | {t[3]} | risk={t[5]} | capital={t[6]} | testnet={t[7]} | symbols={syms[:120]}')
        
        # Check positions
        r2 = await s.execute(text(
            "SELECT p.symbol, p.side, p.amount, p.status, p.unrealized_pnl, t.name "
            "FROM positions p JOIN traders t ON p.trader_id=t.id "
            "WHERE p.status='open'"
        ))
        positions = r2.fetchall()
        print(f'\n=== 未平仓持仓 ({len(positions)} 个) ===')
        for p in positions:
            print(f'  {p[5]} | {p[0]} | {p[1]} | {p[2]}张 | {p[3]} | PnL={p[4]}')
        
        if not positions:
            print('  (无)')
        
        # Check recent decisions
        r3 = await s.execute(text(
            "SELECT d.trader_id, d.decision, d.confidence, d.created_at, t.name "
            "FROM decision_logs d JOIN traders t ON d.trader_id=t.id "
            "ORDER BY d.created_at DESC LIMIT 15"
        ))
        decisions = r3.fetchall()
        print(f'\n=== 最近决策 ===')
        for d in decisions:
            print(f'  [{d[3]}] {d[4]} | {d[1]} | conf={d[2]}')
        
        # Check balance
        r4 = await s.execute(text(
            "SELECT id, name, exchange, trade_type, status, capital_usd, "
            "config->>'is_testnet' as is_testnet "
            "FROM traders WHERE status='running'"
        ))
        running = r4.fetchall()
        print(f'\n=== 运行中交易员 ({len(running)} 个) ===')
        for t in running:
            print(f'  {t[1]} | {t[2]} | {t[3]} | capital={t[5]} | testnet={t[6]}')

asyncio.run(check())