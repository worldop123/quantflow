"""v18 全面修复：清理幽灵持仓 + 配置所有交易员全币种暴力盈利"""
import asyncio, sys
sys.path.insert(0, '/app')

from common.db import AsyncSessionLocal
from common.models import Trader, Position, PositionStatus, RiskConfig
from sqlalchemy import select, update, delete
from datetime import datetime, timezone

async def main():
    async with AsyncSessionLocal() as s:
        print("=== 1. 清理幽灵持仓 (交易所无持仓但DB有记录) ===")
        
        # Find all open positions
        r = await s.execute(select(Position).where(Position.status == PositionStatus.open))
        all_positions = r.scalars().all()
        print(f"DB open positions: {len(all_positions)}")
        
        # Get trader info for each position
        for p in all_positions:
            tid = str(p.trader_id)[:8] if p.trader_id else 'None'
            print(f"  [{p.exchange.value}] {p.symbol} {p.side} amt={p.amount} pnl={p.unrealized_pnl} trader={tid}")
        
        # Close ALL open positions in DB (we confirmed exchange has 0 real positions)
        r = await s.execute(
            update(Position)
            .where(Position.status == PositionStatus.open)
            .values(
                status=PositionStatus.closed,
                closed_at=datetime.now(tz=timezone.utc),
                realized_pnl=0,
                unrealized_pnl=0,
            )
        )
        print(f"\nClosed {r.rowcount} DB positions (ghost cleanup)")
        await s.commit()
        
        print("\n=== 2. 配置所有交易员全币种暴力盈利 ===")
        
        # v18 暴力盈利配置
        PAPER_CONFIG = {
            "is_testnet": True,
            "leverage": 20,
            "position_size_pct": 0.04,       # 4% per position (aggressive)
            "max_concurrent_positions": 4,    # 4 concurrent positions
            "stop_loss_pct": 0.025,           # 2.5% SL (wider for volatility)
            "take_profit_pct": 0.04,          # 4.0% TP (1.6:1 ratio)
            "micro_profit_threshold_pct": 0.012,  # 1.2% micro profit
            "min_stop_loss_pct": 0.025,
            "skip_ai_confidence_threshold": 0.35,  # Lower threshold for more signals
            "decision_interval_seconds": 12,   # Faster decisions
            "exclude_non_crypto": True,
            "trade_type": "futures",
            "kline_timeframes": ["1m", "5m"],
            "risk_level": "high",
            "enable_short": True,
            "enable_long": True,
            "enabled_roles": ["market_analyst", "trader"],
            "skip_risk_review": True,
            "agent_debate_rounds": 0,
            "strategy_plugin": "trend_strategy",
            "symbols": ["ALL"],
            "strategy_params": {
                "leverage": 20,
                "timeframe": "1m",
                "allow_short": True,
                "fast_period": 2,
                "slow_period": 6,
                "position_size_pct": 0.04,
            },
        }
        
        # 实盘极小资金配置 (4.69 USDT OKX + 2.06 USDT Binance)
        REAL_OKX_CONFIG = {
            "is_testnet": False,
            "leverage": 10,
            "position_size_pct": 0.85,        # 85% (4.69 * 10 * 0.85 = 39.9 USDT)
            "max_concurrent_positions": 1,     # Only 1 position
            "stop_loss_pct": 0.03,            # 3.0% SL
            "take_profit_pct": 0.05,          # 5.0% TP (1.67:1 ratio)
            "micro_profit_threshold_pct": 0.015,
            "min_stop_loss_pct": 0.03,
            "skip_ai_confidence_threshold": 0.50,
            "decision_interval_seconds": 30,
            "exclude_non_crypto": True,
            "trade_type": "futures",
            "kline_timeframes": ["1m", "5m"],
            "risk_level": "high",
            "enable_short": True,
            "enable_long": True,
            "enabled_roles": ["market_analyst", "trader"],
            "skip_risk_review": True,
            "agent_debate_rounds": 0,
            "strategy_plugin": "trend_strategy",
            "symbols": ["ALL"],
            "strategy_params": {
                "leverage": 10,
                "timeframe": "1m",
                "allow_short": True,
                "fast_period": 2,
                "slow_period": 6,
                "position_size_pct": 0.85,
            },
        }
        
        REAL_BINANCE_CONFIG = {
            "is_testnet": False,
            "leverage": 10,
            "position_size_pct": 0.85,        # 85% (2.06 * 10 * 0.85 = 17.5 USDT)
            "max_concurrent_positions": 1,     # Only 1 position
            "stop_loss_pct": 0.03,            # 3.0% SL
            "take_profit_pct": 0.05,          # 5.0% TP
            "micro_profit_threshold_pct": 0.015,
            "min_stop_loss_pct": 0.03,
            "skip_ai_confidence_threshold": 0.50,
            "decision_interval_seconds": 30,
            "exclude_non_crypto": True,
            "trade_type": "futures",
            "kline_timeframes": ["1m", "5m"],
            "risk_level": "high",
            "enable_short": True,
            "enable_long": True,
            "enabled_roles": ["market_analyst", "trader"],
            "skip_risk_review": True,
            "agent_debate_rounds": 0,
            "strategy_plugin": "trend_strategy",
            "symbols": ["ALL"],
            "strategy_params": {
                "leverage": 10,
                "timeframe": "1m",
                "allow_short": True,
                "fast_period": 2,
                "slow_period": 6,
                "position_size_pct": 0.85,
            },
        }
        
        # Configure all traders
        r = await s.execute(select(Trader))
        traders = r.scalars().all()
        
        for t in traders:
            cfg = t.config or {}
            is_testnet = cfg.get('is_testnet')
            is_spot = cfg.get('trade_type') == 'spot'
            
            if is_spot:
                print(f"  SKIP (spot): {t.name}")
                continue
            
            if t.exchange.value not in ('okx', 'binance'):
                print(f"  SKIP (non-target): {t.name} ({t.exchange.value})")
                continue
            
            # Determine config
            if is_testnet:
                new_cfg = PAPER_CONFIG
                label = "PAPER"
            elif t.exchange.value == 'okx':
                new_cfg = REAL_OKX_CONFIG
                label = "REAL-OKX"
            else:
                new_cfg = REAL_BINANCE_CONFIG
                label = "REAL-BINANCE"
            
            # Update trader
            old_status = t.status
            t.config = new_cfg
            t.status = 'running'
            t.updated_at = datetime.now(tz=timezone.utc)
            
            print(f"  [{label}] {t.name} ({str(t.id)[:8]}): {old_status} -> running")
            print(f"    lev={new_cfg['leverage']} pos_sz={new_cfg['position_size_pct']} max_pos={new_cfg['max_concurrent_positions']}")
            print(f"    sl={new_cfg['stop_loss_pct']} tp={new_cfg['take_profit_pct']} symbols={new_cfg['symbols']}")
        
        await s.commit()
        
        print("\n=== 3. 更新风控配置 (提高回撤上限到80%) ===")
        r = await s.execute(select(RiskConfig))
        risk_configs = r.scalars().all()
        for rc in risk_configs:
            cfg = rc.config or {}
            cfg['max_drawdown_pct'] = 80.0
            cfg['circuit_breaker_drawdown_pct'] = 85.0
            rc.config = cfg
            print(f"  Updated RiskConfig for tenant={str(rc.tenant_id)[:8]}: max_drawdown=80%")
        
        await s.commit()
        
        print("\n=== 4. 清除 Redis 熔断状态 ===")
        from common.redis_client import get_redis
        redis = await get_redis()
        keys = await redis.keys("risk:cb:*")
        for k in keys:
            await redis.delete(k)
            print(f"  Deleted: {k}")
        
        print("\n=== DONE - v18 全面修复完成 ===")
        print("下一步: 重启 backend 容器使配置生效")

asyncio.run(main())