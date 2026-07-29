"""现状摸底诊断脚本(容器内执行,绕过 RLS 用 superadmin tenant)"""
import asyncio
import sys
sys.path.insert(0, '/app')
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy import text
from common.config import settings


async def main():
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    async with engine.begin() as conn:
        # 先看所有 tenants(此表无 RLS)
        r = await conn.execute(text(
            "SELECT id, name, plan, max_traders FROM tenants ORDER BY created_at"
        ))
        tenants = r.fetchall()
        print("=" * 60)
        print("=== TENANTS ===")
        print("=" * 60)
        for row in tenants:
            print(row)
        if not tenants:
            print("(no tenants)")
            return
        # 用第一个 tenant 的 id 设置 RLS 上下文(通常是 cc-admin)
        tid = str(tenants[0][0])
        print(f"\n[using tenant_id={tid} for RLS context]")

    # 之后每个 session 都 set app.tenant_id
    async with AsyncSession(engine) as s:
        await s.execute(text(f"SET LOCAL app.tenant_id = '{tid}'"))

        print("\n" + "=" * 60)
        print("=== USERS ===")
        print("=" * 60)
        r = await s.execute(text(
            "SELECT id, email, role, tenant_id FROM users ORDER BY created_at"
        ))
        for row in r.fetchall():
            print(row)

        print("\n" + "=" * 60)
        print("=== TRADERS ===")
        print("=" * 60)
        await s.execute(text(f"SET LOCAL app.tenant_id = '{tid}'"))
        r = await s.execute(text(
            "SELECT id, name, status, exchange, trade_type, strategy_plugin, "
            "ai_engine_plugin, llm_model, decision_model, symbols, capital_usd, "
            "api_key_id, created_at FROM traders ORDER BY created_at"
        ))
        traders = r.fetchall()
        if not traders:
            print("(no traders)")
        for row in traders:
            print(row)

        print("\n" + "=" * 60)
        print("=== API KEYS ===")
        print("=" * 60)
        await s.execute(text(f"SET LOCAL app.tenant_id = '{tid}'"))
        r = await s.execute(text(
            "SELECT id, label, exchange, is_testnet, permissions, "
            "last_patrol_at FROM api_keys ORDER BY exchange, created_at"
        ))
        keys = r.fetchall()
        if not keys:
            print("(no api keys)")
        for row in keys:
            print(row)

        print("\n" + "=" * 60)
        print("=== OPEN POSITIONS ===")
        print("=" * 60)
        await s.execute(text(f"SET LOCAL app.tenant_id = '{tid}'"))
        r = await s.execute(text(
            "SELECT id, trader_id, symbol, side, qty, entry_price, "
            "stop_loss, take_profit, status, opened_at "
            "FROM positions WHERE status = 'open' ORDER BY opened_at DESC LIMIT 30"
        ))
        positions = r.fetchall()
        if not positions:
            print("(no open positions)")
        for row in positions:
            print(row)

        print("\n" + "=" * 60)
        print("=== RECENT ORDERS (10) ===")
        print("=" * 60)
        await s.execute(text(f"SET LOCAL app.tenant_id = '{tid}'"))
        r = await s.execute(text(
            "SELECT id, trader_id, symbol, side, type, qty, price, status, created_at "
            "FROM orders ORDER BY created_at DESC LIMIT 10"
        ))
        orders = r.fetchall()
        if not orders:
            print("(no orders)")
        for row in orders:
            print(row)

    await engine.dispose()


asyncio.run(main())
