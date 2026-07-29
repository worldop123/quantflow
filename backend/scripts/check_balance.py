"""检查模拟盘余额和配置"""
import asyncio
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from common.db import AsyncSessionLocal
from sqlalchemy import text
from execution.connection_manager import get_connection_manager
from common.models import Exchange

async def main():
    cm = get_connection_manager()
    
    async with AsyncSessionLocal() as s:
        # 找有模拟盘交易员的租户
        r = await s.execute(text(
            "SELECT DISTINCT tenant_id FROM traders WHERE config->>'is_testnet' = 'true' AND trade_type = 'futures' AND status = 'running'"
        ))
        row = r.first()
        if not row:
            print("没有运行中的模拟盘交易员")
            return
        tenant_id = row[0]
        print(f"租户: {tenant_id}")
    
    # 检查Binance testnet
    print("=== Binance Testnet ===")
    try:
        conn = await cm.get_connection(tenant_id, Exchange.binance, is_testnet=True)
        balance = await conn.adapter.get_balance('binance', 'futures')
        if isinstance(balance, dict):
            total = balance.get('total', balance)
            usdt = total.get('USDT', total.get('USDT', 0))
            print(f"  USDT: {usdt}")
            btc = total.get('BTC', 0)
            if btc: print(f"  BTC: {btc}")
            for k, v in total.items():
                if v and float(v) > 0 and k not in ('USDT', 'BTC'):
                    print(f"  {k}: {v}")
        else:
            print(f"  余额: {balance}")
        
        positions = await conn.adapter.get_positions('binance', 'futures')
        print(f"  合约持仓数: {len(positions)}")
        for p in positions:
            print(f"    {p.symbol} {p.side} amount={p.amount} pnl={p.unrealized_pnl}")
    except Exception as e:
        print(f"  错误: {e}")
    
    # 检查OKX Demo
    print("\n=== OKX Demo ===")
    try:
        conn = await cm.get_connection(tenant_id, Exchange.okx, is_testnet=True)
        balance = await conn.adapter.get_balance('okx', 'futures')
        if isinstance(balance, dict):
            total = balance.get('total', balance)
            usdt = total.get('USDT', total.get('USDT', 0))
            print(f"  USDT: {usdt}")
            for k, v in total.items():
                if v and float(v) > 0 and k != 'USDT':
                    print(f"  {k}: {v}")
        else:
            print(f"  余额: {balance}")
        
        positions = await conn.adapter.get_positions('okx', 'futures')
        print(f"  合约持仓数: {len(positions)}")
        for p in positions:
            print(f"    {p.symbol} {p.side} amount={p.amount} pnl={p.unrealized_pnl}")
    except Exception as e:
        print(f"  错误: {e}")
    
    # 交易员详情
    print("\n=== 模拟盘交易员详情 ===")
    async with AsyncSessionLocal() as s:
        r = await s.execute(text(
            "SELECT id, name, exchange, trade_type, status, capital_usd, config "
            "FROM traders WHERE config->>'is_testnet' = 'true' AND trade_type = 'futures'"
        ))
        for t in r.all():
            import json
            cfg = t[6] if isinstance(t[6], dict) else {}
            print(f"\n  [{t[2]}] {t[1]} (status={t[4]})")
            print(f"    trade_type={t[3]} capital={t[5]}")
            print(f"    leverage={cfg.get('leverage')} timeframe={cfg.get('timeframe')}")
            print(f"    skip_risk_review={cfg.get('skip_risk_review')} allow_short={cfg.get('allow_short')}")
            print(f"    symbols={cfg.get('symbols')}")

asyncio.run(main())