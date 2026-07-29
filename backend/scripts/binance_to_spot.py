"""将Binance模拟盘从合约转为现货交易（testnet合约无余额）"""
import asyncio
import sys
import json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from common.db import AsyncSessionLocal
from sqlalchemy import text

async def main():
    async with AsyncSessionLocal() as s:
        # 停掉旧交易员
        await s.execute(text(
            "UPDATE traders SET status = 'stopped' "
            "WHERE name = 'Binance 模拟盘合约'"
        ))
        await s.commit()
        print("已停止旧 Binance 模拟盘合约")
        
        # 创建新的Binance现货模拟盘
        import uuid
        r = await s.execute(text("SELECT id FROM tenants LIMIT 1"))
        tenant_id = r.first()[0]
        r = await s.execute(text("SELECT id FROM users LIMIT 1"))
        user_id = r.first()[0]
        
        trader_id = str(uuid.uuid4())
        
        spot_config = {
            "leverage": 1,
            "timeframe": "1m",
            "fast_period": 2,
            "slow_period": 6,
            "atr_period": 7,
            "atr_stop_multiple": 1.5,
            "min_stop_loss_pct": 0.010,
            "position_size_pct": 0.25,
            "micro_profit_threshold_pct": 0.012,
            "max_concurrent_positions": 4,
            "agent_debate_rounds": 0,
            "exclude_non_crypto": True,
            "is_testnet": True,
            "capital_usd": 2000.0,
            "strategy_plugin": "trend_strategy",
            "allow_short": False,
            "enabled_roles": ["market_analyst", "trader"],
            "skip_risk_review": True,
            "kline_timeframes": ["1m", "5m", "15m"],
            "kline_limit": 300,
            "symbols": [
                "BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT",
                "XRP/USDT", "DOGE/USDT", "ADA/USDT", "AVAX/USDT",
                "LINK/USDT", "MATIC/USDT", "DOT/USDT", "LTC/USDT",
                "UNI/USDT", "ATOM/USDT", "ETC/USDT"
            ],
            "strategy_params": {
                "timeframe": "1m",
                "fast_period": 2,
                "slow_period": 6,
                "min_stop_loss_pct": 0.010,
                "position_size_pct": 0.25,
                "micro_profit_threshold_pct": 0.012,
                "allow_short": False,
            },
        }
        
        await s.execute(text(
            "INSERT INTO traders (id, tenant_id, user_id, name, exchange, trade_type, "
            "symbols, strategy_plugin, risk_level, capital_usd, status, config, created_at, updated_at) "
            "VALUES (:id, :tenant_id, :user_id, :name, :exchange, :trade_type, "
            ":symbols, :strategy_plugin, :risk_level, :capital_usd, :status, :config, NOW(), NOW())"
        ), {
            "id": trader_id,
            "tenant_id": tenant_id,
            "user_id": user_id,
            "name": "Binance 模拟盘现货",
            "exchange": "binance",
            "trade_type": "spot",
            "symbols": json.dumps(spot_config["symbols"]),
            "strategy_plugin": "trend_strategy",
            "risk_level": "aggressive",
            "capital_usd": 2000.0,
            "status": "running",
            "config": json.dumps(spot_config),
        })
        await s.commit()
        print(f"创建 Binance 模拟盘现货: id={trader_id}")
        print(f"  trade_type=spot capital=2000 leverage=1 allow_short=False")
        print(f"  symbols={len(spot_config['symbols'])}个主流币")
        print(f"  skip_risk_review=True (激进模式)")

asyncio.run(main())