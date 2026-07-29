"""加速模拟盘 - 增大资金、缩短决策间隔、更激进"""
import asyncio, sys, json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from common.db import AsyncSessionLocal
from sqlalchemy import text

async def main():
    async with AsyncSessionLocal() as s:
        # 获取两个模拟盘交易员
        r = await s.execute(text(
            "SELECT id, name, config FROM traders "
            "WHERE config->>'is_testnet' = 'true' AND status = 'running'"
        ))
        traders = r.all()
        
        for t in traders:
            tid, name, cfg = t[0], t[1], dict(t[2]) if isinstance(t[2], dict) else {}
            
            # 加速参数
            cfg['capital_usd'] = 5000.0  # 增大资金到5000
            cfg['decision_interval_seconds'] = 30  # 决策间隔30秒
            cfg['position_size_pct'] = 0.30  # 30%仓位
            cfg['max_concurrent_positions'] = 5  # 5个并发仓位
            cfg['micro_profit_threshold_pct'] = 0.008  # 0.8%微利止盈
            cfg['min_stop_loss_pct'] = 0.008  # 0.8%止损
            cfg['atr_stop_multiple'] = 1.2  # 更紧的ATR止损
            
            if 'strategy_params' in cfg:
                cfg['strategy_params']['position_size_pct'] = 0.30
                cfg['strategy_params']['micro_profit_threshold_pct'] = 0.008
                cfg['strategy_params']['min_stop_loss_pct'] = 0.008
            
            await s.execute(text(
                "UPDATE traders SET config = :config, capital_usd = :capital, "
                "updated_at = NOW() WHERE id = :id"
            ), {
                "config": json.dumps(cfg),
                "capital": 5000.0,
                "id": tid,
            })
            print(f"✅ {name}: capital=5000, interval=30s, position=30%, 5并发")

        await s.commit()
        print("\n参数已更新。需重启后端使新配置生效。")

asyncio.run(main())