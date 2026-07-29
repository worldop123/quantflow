"""v16 暴力盈利配置 —— 宽止损+高盈亏比。
v15 问题: 1.0% SL 仍被 1m K线正常波动触发(2Z/USDT 9秒内跌 1.17%)。
v16 修复:
- SL 2.0% @20x = 40% 保证金亏损(给微盘币1m波动留足空间)
- TP 3.0% @20x = 60% 保证金盈利(1.5:1 盈亏比)
- 微利止盈 1.0%:快速锁利但不至于被噪音触发
- 确认门槛 1/3:保持高信号频率
"""
import asyncio, sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from sqlalchemy import select
from common.db import AsyncSessionLocal
from common.models import Trader, TraderStatus

PAPER_CONFIG = {
    "is_testnet": True,
    "leverage": 20,
    "position_size_pct": 0.03,
    "max_concurrent_positions": 4,
    "stop_loss_pct": 0.02,  # v16: 2.0% SL
    "take_profit_pct": 0.03,  # v16: 3.0% TP
    "micro_profit_threshold_pct": 0.01,  # v16: 1.0% 微利止盈
    "min_stop_loss_pct": 0.02,  # v16: 2.0% 最小止损
    "skip_ai_confidence_threshold": 0.40,
    "decision_interval_seconds": 15,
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
                  f"micro={config['micro_profit_threshold_pct']} "
                  f"pos={config['position_size_pct']} max={config['max_concurrent_positions']} "
                  f"lev={config['leverage']}x")

        await s.commit()
        print("\n=== v16 配置完成 ===")
        print("SL 2.0% | TP 3.0% | micro 1.0% | 3%/仓 | 4仓 | 20x | 1/3确认")
        print("预期: 胜率>40% 即可盈利, 1.5:1 盈亏比")

asyncio.run(configure())