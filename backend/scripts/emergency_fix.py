"""紧急修复：暂停Binance模拟盘 + 修复实盘仓位配置"""
import asyncio, sys, uuid
sys.path.insert(0, '/app')
from common.db import AsyncSessionLocal
from common.models import Trader, Position, PositionStatus
from sqlalchemy import select, update
from datetime import datetime, timezone

REAL_MICRO_CONFIG = {
    'is_testnet': False, 'leverage': 10, 'position_size_pct': 0.90,
    'max_concurrent_positions': 1, 'stop_loss_pct': 0.02, 'take_profit_pct': 0.03,
    'micro_profit_threshold_pct': 0.01, 'min_stop_loss_pct': 0.02,
    'skip_ai_confidence_threshold': 0.50, 'decision_interval_seconds': 30,
    'exclude_non_crypto': True, 'trade_type': 'futures',
    'kline_timeframes': ['1m', '5m'], 'risk_level': 'high',
    'enable_short': True, 'enable_long': True,
    'enabled_roles': ['market_analyst', 'trader'],
    'skip_risk_review': True, 'agent_debate_rounds': 0,
    'strategy_plugin': 'trend_strategy', 'symbols': ['ALL'],
    'strategy_params': {'leverage': 10, 'timeframe': '1m', 'allow_short': True, 'fast_period': 2, 'slow_period': 6, 'position_size_pct': 0.90},
}

async def main():
    async with AsyncSessionLocal() as s:
        # 1. Pause Binance 模拟盘 (balance=0, can't trade, saves memory)
        binance_paper_id = uuid.UUID('69c87d34-8c96-463f-bf9b-2a94c76c0882')
        r = await s.execute(select(Trader).where(Trader.id == binance_paper_id))
        t = r.scalar_one_or_none()
        if t:
            t.status = 'paused'
            t.updated_at = datetime.now(tz=timezone.utc)
            print(f'Paused: {t.name} (balance=0, saves memory)')
        
        # 2. Fix real traders position_size
        for tid_str, name in [
            ('73e71cda-f333-4802-9d94-818f4d8d6d84', 'Binance 实盘'),
            ('e5c3fc70-e7dd-4ea8-8aef-f4dd8e574172', 'OKX 实盘'),
        ]:
            tid = uuid.UUID(tid_str)
            r = await s.execute(select(Trader).where(Trader.id == tid))
            t = r.scalar_one_or_none()
            if t:
                old_ps = dict(t.config or {}).get('position_size_pct')
                t.config = REAL_MICRO_CONFIG
                t.capital_usd = 2.12 if 'Binance' in name else 4.55
                t.updated_at = datetime.now(tz=timezone.utc)
                print(f'{name}: pos_size {old_ps} -> 0.90, capital={t.capital_usd}')
        
        # 3. Clean ghost positions
        r = await s.execute(
            update(Position)
            .where(Position.status == PositionStatus.open)
            .values(status=PositionStatus.closed, closed_at=datetime.now(tz=timezone.utc))
        )
        await s.commit()
        print(f'Cleaned {r.rowcount} ghost positions')
        print('Done! Restart backend to apply.')

asyncio.run(main())