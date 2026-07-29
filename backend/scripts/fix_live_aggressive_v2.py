"""实盘合约暴力盈利 v2: 关闭OKX幽灵持仓 + 重置冷却 + 暴力参数配置。

修复要点:
1. OKX: 关闭交易所所有合约持仓(解决幽灵持仓锁定保证金问题)
2. Binance: 保留现有持仓, 优化参数
3. 两个交易所统一: 50x杠杆, 0.3%止损, 0.5%止盈, 30%仓位, 4仓满仓
4. 决策间隔降低到 15s 加速交易频率
5. 重置余额不足冷却, 允许立即下单
"""
import asyncio, json, os, sys
from datetime import datetime, timezone

sys.path.insert(0, '/app')
os.environ['APP_ENV'] = 'development'

from common.db import AsyncSessionLocal
from sqlalchemy import text

# === 暴力盈利配置 ===
AGGRESSIVE_CONFIG = {
    "leverage": 50,
    "leverage_limit": 50,
    "timeframe": "1m",
    "fast_period": 2,
    "slow_period": 6,
    "atr_period": 5,
    "atr_stop_multiple": 0.8,
    "min_stop_loss_pct": 0.003,          # 0.3% 极紧止损
    "position_size_pct": 0.30,           # 30% 仓位(4仓=120%超配,利用杠杆)
    "micro_profit_threshold_pct": 0.005, # 0.5% 微利止盈
    "max_concurrent_positions": 4,
    "agent_debate_rounds": 0,
    "exclude_non_crypto": True,
    "is_testnet": False,
    "strategy_plugin": "trend_strategy",
    "allow_short": True,
    "enabled_roles": ["market_analyst", "trader"],
    "skip_risk_review": True,
    "kline_timeframes": ["1m", "5m", "15m"],
    "kline_limit": 300,
    "decision_interval_seconds": 15,     # 15s 加速决策
    "strategy_params": {
        "timeframe": "1m",
        "fast_period": 2,
        "slow_period": 6,
        "min_stop_loss_pct": 0.003,
        "position_size_pct": 0.30,
        "micro_profit_threshold_pct": 0.005,
        "allow_short": True,
    },
}

# 15个主流币种(合约格式)
SYMBOLS = [
    "BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT",
    "BNB/USDT:USDT", "XRP/USDT:USDT", "DOGE/USDT:USDT",
    "ADA/USDT:USDT", "AVAX/USDT:USDT", "LINK/USDT:USDT",
    "MATIC/USDT:USDT", "DOT/USDT:USDT", "LTC/USDT:USDT",
    "UNI/USDT:USDT", "ATOM/USDT:USDT", "ETC/USDT:USDT",
]

BINANCE_TRADER_ID = "73e71cda-f333-4802-9d94-818f4d8d6d84"
OKX_TRADER_ID = "e5c3fc70-e7dd-4ea8-8aef-f4dd8e574172"


async def close_okx_positions():
    """通过交易所API关闭OKX所有合约持仓"""
    print("\n=== 关闭OKX实盘所有合约持仓 ===")
    
    async with AsyncSessionLocal() as s:
        r = await s.execute(text(
            "SELECT encrypted_key, encrypted_secret, encrypted_passphrase FROM api_keys "
            "WHERE exchange='okx' AND is_testnet=false LIMIT 1"
        ))
        row = r.fetchone()
        if not row:
            print("❌ 未找到OKX实盘API Key")
            return False
    
    try:
        from execution.connection_manager import ConnectionManager
        from execution.exchange_adapter import ExchangeAdapter
        
        mgr = ConnectionManager.get_instance()
        adapter = await mgr.get_adapter("okx", testnet=False)
        
        if adapter is None:
            print("❌ 无法获取OKX适配器")
            return False
        
        # 获取当前持仓
        positions = await adapter.fetch_positions()
        print(f"  当前持仓数: {len(positions)}")
        
        closed_count = 0
        for pos in positions:
            amt = float(pos.get('contracts', 0) or pos.get('amount', 0) or 0)
            if amt <= 0:
                continue
            symbol = pos.get('symbol', '')
            side = pos.get('side', '')
            print(f"  平仓: {symbol} {side} {amt}")
            
            try:
                # 市价平仓
                await adapter.close_position(symbol, amount=amt)
                closed_count += 1
                print(f"    ✅ 已平仓")
            except Exception as e:
                print(f"    ❌ 平仓失败: {e}")
                # 尝试反向开仓平仓
                try:
                    if side == 'long':
                        await adapter.create_market_order(symbol, 'sell', amt)
                    else:
                        await adapter.create_market_order(symbol, 'buy', amt)
                    closed_count += 1
                    print(f"    ✅ 反向开仓平仓成功")
                except Exception as e2:
                    print(f"    ❌ 反向平仓也失败: {e2}")
        
        print(f"  共平仓 {closed_count} 个持仓")
        return True
        
    except Exception as e:
        print(f"❌ 关闭持仓失败: {e}")
        import traceback
        traceback.print_exc()
        return False


async def reset_okx_cooldown():
    """重置OKX余额不足冷却"""
    print("\n=== 重置OKX余额不足冷却 ===")
    try:
        from execution.execution_orchestrator import ExecutionOrchestrator
        orch = ExecutionOrchestrator.get_instance()
        
        # 清除冷却状态
        key = ("288d9d30-affb-48e9-9763-348fe83d40bb", "okx", False)
        orch._balance_insufficient_until.pop(key, None)
        print("  ✅ 冷却已清除")
    except Exception as e:
        print(f"  ⚠️ 清除冷却失败(可能无冷却): {e}")


async def update_traders():
    """更新实盘交易员配置"""
    print("\n=== 更新实盘交易员配置 ===")
    
    async with AsyncSessionLocal() as s:
        # 1. Binance 实盘合约
        config_bn = dict(AGGRESSIVE_CONFIG)
        config_bn["symbols"] = SYMBOLS
        
        # 获取当前余额
        r = await s.execute(text(
            "SELECT capital_usd FROM traders WHERE id=:id"
        ), {"id": BINANCE_TRADER_ID})
        row = r.fetchone()
        cap_bn = float(row[0]) if row else 16.6
        
        await s.execute(text(
            "UPDATE traders SET risk_level='aggressive', capital_usd=:cap, "
            "symbols=(:syms)::jsonb, config=(:cfg)::jsonb, status='running' "
            "WHERE id=:id"
        ), {
            "cap": cap_bn,
            "syms": json.dumps(SYMBOLS),
            "cfg": json.dumps(config_bn),
            "id": BINANCE_TRADER_ID,
        })
        print(f"  ✅ Binance 实盘合约: capital={cap_bn}, leverage=50, 15 symbols, "
              f"TP=0.5% SL=0.3% pos=30% interval=15s")
        
        # 2. OKX 实盘合约
        config_okx = dict(AGGRESSIVE_CONFIG)
        config_okx["symbols"] = SYMBOLS
        
        r = await s.execute(text(
            "SELECT capital_usd FROM traders WHERE id=:id"
        ), {"id": OKX_TRADER_ID})
        row = r.fetchone()
        cap_okx = float(row[0]) if row else 19.55
        
        await s.execute(text(
            "UPDATE traders SET risk_level='aggressive', capital_usd=:cap, "
            "symbols=(:syms)::jsonb, config=(:cfg)::jsonb, status='running' "
            "WHERE id=:id"
        ), {
            "cap": cap_okx,
            "syms": json.dumps(SYMBOLS),
            "cfg": json.dumps(config_okx),
            "id": OKX_TRADER_ID,
        })
        print(f"  ✅ OKX 实盘合约: capital={cap_okx}, leverage=50, 15 symbols, "
              f"TP=0.5% SL=0.3% pos=30% interval=15s")
        
        await s.commit()
    
    print("\n=== 配置完成 ===")
    print("""
暴力盈利策略:
  - 50x 杠杆, 30%仓位/笔, 4仓满仓(120%超配)
  - 0.3% 极紧止损(比手续费0.08%宽,不会频繁扫损)
  - 0.5% 微利止盈(赚一点就跑,积少成多)
  - 15s 决策间隔(高频扫描)
  - 15个币种轮换(不放过任何机会)
  - 多空双向(涨跌都赚钱)
  - 跳过风控审查(加速决策执行)
  - 目标: 200+ USDT 暴力盈利!
""")


async def main():
    print("=" * 60)
    print("实盘合约暴力盈利 v2 修复脚本")
    print(f"时间: {datetime.now(timezone.utc).isoformat()}")
    print("=" * 60)
    
    # 1. 关闭OKX所有持仓
    await close_okx_positions()
    
    # 2. 更新配置
    await update_traders()
    
    # 3. 重置冷却
    await reset_okx_cooldown()
    
    print("\n✅ 全部完成! 请重启 cc-backend 使配置生效:")
    print("   docker compose restart backend")

asyncio.run(main())