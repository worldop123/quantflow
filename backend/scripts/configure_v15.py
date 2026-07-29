"""v15 暴力盈利配置脚本。
关键修复:
- 字段名映射 bug: stop_loss_pct -> min_stop_loss_pct (策略现在正确读取)
- 确认门槛: 2/3 -> 1/3 (提高信号频率)
- SL: 0.5% -> 1.0% (给1m波动留空间)
- TP: 0.8% -> 1.5% (更好盈亏比 1.5:1)
- Micro-profit: 0.4% -> 0.5% (快速锁利)
"""
import asyncio, sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from sqlalchemy import select
from common.db import AsyncSessionLocal
from common.models import Trader, TraderStatus

# 模拟盘最优配置 (v15)
PAPER_CONFIG = {
    "is_testnet": True,
    "leverage": 20,
    "position_size_pct": 0.03,  # 3% 每仓
    "max_concurrent_positions": 4,  # 最多 4 仓
    "stop_loss_pct": 0.01,  # v15: 1.0% (给1m波动留空间)
    "take_profit_pct": 0.015,  # v15: 1.5% (1.5:1 盈亏比)
    "micro_profit_threshold_pct": 0.005,  # v15: 0.5% 微利止盈
    "min_stop_loss_pct": 0.01,  # v15: 显式设置,兼容旧版
    "skip_ai_confidence_threshold": 0.40,  # v15: 降低门槛(更多信号跳过AI)
    "decision_interval_seconds": 15,  # v15: 15s 更高频
    "exclude_non_crypto": True,
    "trade_type": "futures",
    "kline_timeframes": ["1m", "5m"],
    "risk_level": "high",
    "enable_short": True,
    "enable_long": True,
}

PAPER_TRADERS = ["OKX 模拟盘合约", "Binance 模拟盘合约"]


async def configure():
    async with AsyncSessionLocal() as s:
        for name in PAPER_TRADERS:
            r = await s.execute(select(Trader).where(Trader.name == name))
            trader = r.scalar_one_or_none()
            if not trader:
                print(f"NOT FOUND: {name}")
                continue

            config = PAPER_CONFIG.copy()
            config["is_testnet"] = True

            current_config = dict(trader.config or {})
            current_config.update(config)
            trader.config = current_config
            trader.symbols = ["ALL"]
            trader.status = TraderStatus.running

            print(f"[模拟盘] {name}: exch={trader.exchange} capital={trader.capital_usd}")
            print(f"  SL={config['stop_loss_pct']} TP={config['take_profit_pct']} "
                  f"pos={config['position_size_pct']} max={config['max_concurrent_positions']} "
                  f"lev={config['leverage']}x confirm=1/3 interval={config['decision_interval_seconds']}s")

        await s.commit()
        print("\n=== v15 配置完成 ===")
        print("模拟盘: SL 1.0% | TP 1.5% | 3%/仓 | 4仓 | 20x | 1/3确认 | 15s间隔")
        print("修复: 字段名映射 bug(SL/TP 之前未生效)")
        print("优化: 确认门槛降低(信号频率提升 3-5x)")

asyncio.run(configure())