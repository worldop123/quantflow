"""v7 修复:Binance余额与交易类型修正。

1. Binance 模拟盘现货: capital_usd 对齐实际余额(493 USDT)
2. Binance 模拟盘合约: 转为现货(无合约余额), capital=5000 USDC
"""
import asyncio
import json
from common.db import AsyncSessionLocal
from sqlalchemy import text

async def main():
    async with AsyncSessionLocal() as s:
        # 1. Binance 模拟盘现货: 修正 capital 匹配实际余额
        r = await s.execute(text(
            "SELECT id, name, config, capital_usd FROM traders "
            "WHERE id='94d20ae3-9c1d-4fb6-a898-8b0cfd44293e'"
        ))
        t = r.fetchone()
        if t:
            config = dict(t[2] or {})
            # 实际 USDT 余额约 493, 设置 capital=500 留余量
            config['capital_usd'] = 500.0
            config['position_size_pct'] = 0.20  # 每笔 100 USDT
            config['max_concurrent_positions'] = 5  # 5仓×100=500
            
            await s.execute(text(
                "UPDATE traders SET capital_usd=:cap, config=(:cfg)::jsonb WHERE id=:id"
            ), {"cap": 500.0, "cfg": json.dumps(config), "id": t[0]})
            await s.commit()
            print(f"Binance 模拟盘现货: capital 5000→500, position_size_pct=0.20")
        
        # 2. Binance 模拟盘合约: 转为现货(无合约余额)
        r = await s.execute(text(
            "SELECT id, name, config, capital_usd FROM traders "
            "WHERE id='69c87d34-8c96-463f-bf9b-2a94c76c0882'"
        ))
        t = r.fetchone()
        if t:
            config = dict(t[2] or {})
            # 转为现货: 使用 USDC 余额 5000
            config['leverage'] = 1
            config['allow_short'] = False
            config['capital_usd'] = 5000.0
            config['position_size_pct'] = 0.20
            config['max_concurrent_positions'] = 5
            config['micro_profit_threshold_pct'] = 0.004
            config['min_stop_loss_pct'] = 0.003
            # 更新 symbols 为现货格式
            config['symbols'] = [
                "BTC/USDT", "ETH/USDT", "SOL/USDT",
                "BNB/USDT", "XRP/USDT", "DOGE/USDT",
                "ADA/USDT", "AVAX/USDT", "LINK/USDT",
                "MATIC/USDT", "DOT/USDT", "LTC/USDT",
                "UNI/USDT", "ATOM/USDT", "ETC/USDT",
            ]
            if 'strategy_params' in config:
                config['strategy_params']['allow_short'] = False
                config['strategy_params']['position_size_pct'] = 0.20
            
            await s.execute(text(
                "UPDATE traders SET trade_type='spot', capital_usd=:cap, config=(:cfg)::jsonb, status='stopped' WHERE id=:id"
            ), {"cap": 5000.0, "cfg": json.dumps(config), "id": t[0]})
            await s.commit()
            print(f"Binance 模拟盘合约→现货: capital=5000, leverage=1, allow_short=False")
            print(f"  (需要重启后端使 worker 生效)")
        
        print("\n=== 修复完成 ===")
        print("请重启 cc-backend 容器使更改生效")

asyncio.run(main())