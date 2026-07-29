"""检查实盘交易所余额和持仓"""
import asyncio, os, json
os.environ['APP_ENV'] = 'development'
from common.db import AsyncSessionLocal
from sqlalchemy import text

async def check_okx():
    async with AsyncSessionLocal() as s:
        r = await s.execute(text(
            "SELECT encrypted_key, encrypted_secret, encrypted_passphrase FROM api_keys "
            "WHERE exchange='okx' AND is_testnet=false LIMIT 1"
        ))
        row = r.fetchone()
        if not row:
            print("❌ 未找到OKX实盘API Key")
            return
        
        from exchange.okx.client import OKXClient
        client = OKXClient(api_key=row[0], secret=row[1], passphrase=row[2], testnet=False)
        
        try:
            bal = await client.fetch_balance()
            print("=== OKX 实盘余额 ===")
            total_usdt = 0
            for k, v in bal.items():
                t = float(v.get('total', 0))
                if t > 0:
                    if k == 'USDT':
                        total_usdt += t
                    print(f"  {k}: total={t:.4f}, free={v.get('free')}, used={v.get('used')}")
            print(f"  → USDT 总权益: {total_usdt:.4f}")
        except Exception as e:
            print(f"❌ 获取余额失败: {e}")
        
        try:
            pos = await client.fetch_positions()
            print("\n=== OKX 实盘持仓 ===")
            has_pos = False
            for p in pos:
                amt = float(p.get('amount', 0) or 0)
                if amt > 0:
                    has_pos = True
                    print(f"  {p.get('symbol')}: {p.get('side')} {amt} @ {p.get('entry_price')} "
                          f"杠杆={p.get('leverage')} 未实现盈亏={p.get('unrealized_pnl')}")
            if not has_pos:
                print("  (无持仓)")
        except Exception as e:
            print(f"❌ 获取持仓失败: {e}")

async def check_binance():
    async with AsyncSessionLocal() as s:
        r = await s.execute(text(
            "SELECT encrypted_key, encrypted_secret FROM api_keys "
            "WHERE exchange='binance' AND is_testnet=false LIMIT 1"
        ))
        row = r.fetchone()
        if not row:
            print("❌ 未找到Binance实盘API Key")
            return
        
        from exchange.binance.client import BinanceClient
        client = BinanceClient(api_key=row[0], secret=row[1], testnet=False)
        
        try:
            bal = await client.fetch_balance()
            print("\n=== Binance 实盘余额 ===")
            total_usdt = 0
            for k, v in bal.items():
                t = float(v.get('total', 0))
                if t > 0:
                    if k == 'USDT':
                        total_usdt += t
                    print(f"  {k}: total={t:.4f}, free={v.get('free')}, used={v.get('used')}")
            print(f"  → USDT 总权益: {total_usdt:.4f}")
        except Exception as e:
            print(f"❌ 获取余额失败: {e}")
        
        try:
            pos = await client.fetch_positions()
            print("\n=== Binance 实盘持仓 ===")
            has_pos = False
            for p in pos:
                amt = float(p.get('amount', 0) or 0)
                if amt > 0:
                    has_pos = True
                    print(f"  {p.get('symbol')}: {p.get('side')} {amt} @ {p.get('entry_price')} "
                          f"杠杆={p.get('leverage')} 未实现盈亏={p.get('unrealized_pnl')}")
            if not has_pos:
                print("  (无持仓)")
        except Exception as e:
            print(f"❌ 获取持仓失败: {e}")

async def main():
    await check_okx()
    await check_binance()

asyncio.run(main())