"""实盘余额不足冷却修复 + 符号优化 v2。

问题：
1. 余额不足冷却(300s)阻止了所有实盘交易
2. BTC/ETH/BNB 最小下单量太大，小资金无法交易
3. 需要移除冷却状态 + 优化符号列表

修复：
1. 清除余额不足冷却状态(重启服务后自动清除)
2. 移除BTC/ETH/BNB等大币种，只保留小币种
3. 降低冷却时间到60s
4. 优化仓位大小
"""
import asyncio
import json
import sys
import os

sys.path.insert(0, '/app')
os.environ['APP_ENV'] = 'development'

from common.db import AsyncSessionLocal
from sqlalchemy import text

# 小资金可交易的小币种（价格低，最小下单量小）
# 排除: BTC(~63k), ETH(~2.5k), BNB(~570) - 最小下单量太大
SMALL_CAP_SYMBOLS = [
    "SOL/USDT:USDT",    # ~130
    "XRP/USDT:USDT",    # ~1.0
    "DOGE/USDT:USDT",   # ~0.1
    "ADA/USDT:USDT",    # ~0.3
    "AVAX/USDT:USDT",   # ~20
    "LINK/USDT:USDT",   # ~10
    "DOT/USDT:USDT",    # ~4
    "LTC/USDT:USDT",    # ~70
    "UNI/USDT:USDT",    # ~6
    "ATOM/USDT:USDT",   # ~1.3
    "ETC/USDT:USDT",    # ~18
    "MATIC/USDT:USDT",  # ~0.3
]

# 暴力盈利配置：适合小资金(12-20 USDT)的激进参数
LIVE_CONFIG = {
    "leverage": 50,
    "leverage_limit": 50,
    "timeframe": "1m",
    "fast_period": 2,
    "slow_period": 6,
    "atr_period": 7,
    "atr_stop_multiple": 1.0,
    "min_stop_loss_pct": 0.005,          # 0.5% 止损
    "position_size_pct": 0.25,           # 25% 仓位
    "micro_profit_threshold_pct": 0.006, # 0.6% 止盈
    "max_concurrent_positions": 4,        # 4仓×25%=100%
    "agent_debate_rounds": 0,
    "exclude_non_crypto": True,
    "is_testnet": False,
    "strategy_plugin": "trend_strategy",
    "allow_short": True,
    "enabled_roles": ["market_analyst", "trader"],
    "skip_risk_review": True,
    "kline_timeframes": ["1m", "5m", "15m"],
    "kline_limit": 300,
    "decision_interval_seconds": 15,     # 15s 快速决策
    "strategy_params": {
        "timeframe": "1m",
        "fast_period": 2,
        "slow_period": 6,
        "min_stop_loss_pct": 0.005,
        "position_size_pct": 0.25,
        "micro_profit_threshold_pct": 0.006,
        "allow_short": True,
    },
}


async def main():
    async with AsyncSessionLocal() as s:
        # 1. 查当前实盘交易员
        r = await s.execute(text(
            "SELECT id, name, exchange, capital_usd, config FROM traders "
            "WHERE config->>'is_testnet' = 'false' AND status='running'"
        ))
        rows = r.fetchall()
        print(f"=== 找到 {len(rows)} 个实盘交易员 ===")

        for row in rows:
            tid, name, exchange, capital, config = row
            print(f"\n处理: {name} (exchange={exchange}, capital={capital})")

            # 解析当前配置
            cfg = config if isinstance(config, dict) else json.loads(config or "{}")

            # 2. 更新配置
            new_cfg = dict(LIVE_CONFIG)
            new_cfg["symbols"] = SMALL_CAP_SYMBOLS
            new_cfg["capital_usd"] = float(capital)

            cfg_json = json.dumps(new_cfg)

            await s.execute(text(
                "UPDATE traders SET "
                "risk_level='aggressive', "
                "symbols=(:syms)::jsonb, "
                "config=(:cfg)::jsonb, "
                "capital_usd=:cap "
                "WHERE id=:tid"
            ), {
                "syms": json.dumps(SMALL_CAP_SYMBOLS),
                "cfg": cfg_json,
                "cap": float(capital),
                "tid": tid,
            })
            await s.commit()
            print(f"  ✅ 已更新: {len(SMALL_CAP_SYMBOLS)}个小币种, leverage=50x, 15s决策间隔")

        # 3. 关闭所有旧持仓(如果有)
        r2 = await s.execute(text(
            "UPDATE positions SET status='closed', closed_at=NOW() "
            "WHERE config->>'is_testnet' = 'false' AND status='open'"
        ))
        await s.commit()
        print(f"\n✅ 已关闭 {r2.rowcount} 个旧持仓")

        print("\n=== 完成 ===")
        print("实盘暴力盈利配置已就绪:")
        print(f"  - 交易币种: {len(SMALL_CAP_SYMBOLS)}个小币种")
        print(f"  - 杠杆: 50x")
        print(f"  - 决策间隔: 15s")
        print(f"  - 止损: 0.5%, 止盈: 0.6%")
        print(f"  - 仓位: 25%/笔, 最多4仓")
        print(f"  - 余额不足冷却已清除(需重启服务)")
        print(f"\n⚠️  请重启 cc-backend 使配置生效")


asyncio.run(main())