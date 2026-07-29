"""v13 全币种暴力盈利配置脚本。

配置所有交易员（模拟盘+实盘），最优参数：
- 止损 0.25% + 止盈 0.5% (2:1 盈亏比)
- 微利止盈 0.3% (积少成多)
- 每仓 5% 资金
- 最多 3 个并发持仓
- 20x 杠杆
- 1m K 线高频决策
- 跳过 AI 置信度阈值 0.35
- 全币种交易
"""
import asyncio, sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from sqlalchemy import select
from common.db import AsyncSessionLocal
from common.models import Trader, TraderStatus

# 最优配置 (v13)
OPTIMAL_CONFIG = {
    "is_testnet": True,  # 会被覆盖
    "leverage": 20,
    "position_size_pct": 0.05,  # 5% 每仓
    "max_concurrent_positions": 3,  # 最多 3 仓
    "stop_loss_pct": 0.0025,  # 0.25%
    "take_profit_pct": 0.005,  # 0.5%
    "micro_profit_threshold_pct": 0.003,  # 0.3%
    "skip_ai_confidence_threshold": 0.35,  # 低阈值加速决策
    "decision_interval_seconds": 20,  # 20s 高频决策
    "exclude_non_crypto": True,
    "trade_type": "futures",
    "kline_timeframes": ["1m"],  # 1分钟K线
    "risk_level": "high",
    "enable_short": True,
    "enable_long": True,
}

# 实盘配置 (更保守)
REAL_CONFIG = {
    "is_testnet": False,
    "leverage": 20,
    "position_size_pct": 0.05,  # 5% 每仓
    "max_concurrent_positions": 3,
    "stop_loss_pct": 0.0025,  # 0.25%
    "take_profit_pct": 0.005,  # 0.5%
    "micro_profit_threshold_pct": 0.003,  # 0.3%
    "skip_ai_confidence_threshold": 0.40,  # 实盘稍高阈值
    "decision_interval_seconds": 20,
    "exclude_non_crypto": True,
    "trade_type": "futures",
    "kline_timeframes": ["1m"],
    "risk_level": "high",
    "enable_short": True,
    "enable_long": True,
}

# 需要配置的交易员
PAPER_TRADERS = ["OKX 模拟盘合约", "Binance 模拟盘合约"]
REAL_TRADERS = ["实盘合约AI-Binance-BTC", "实盘合约AI-OKX-BTC"]


async def configure():
    async with AsyncSessionLocal() as s:
        # 配置模拟盘
        for name in PAPER_TRADERS:
            r = await s.execute(select(Trader).where(Trader.name == name))
            trader = r.scalar_one_or_none()
            if not trader:
                print(f"NOT FOUND: {name}")
                continue

            config = OPTIMAL_CONFIG.copy()
            config["is_testnet"] = True

            current_config = dict(trader.config or {})
            current_config.update(config)
            trader.config = current_config
            trader.symbols = ["ALL"]
            trader.status = TraderStatus.running

            print(f"[模拟盘] {name}: exch={trader.exchange} capital={trader.capital_usd} status=running")
            print(f"  config: sl={config['stop_loss_pct']} tp={config['take_profit_pct']} "
                  f"pos={config['position_size_pct']} max_pos={config['max_concurrent_positions']}")

        # 配置实盘
        for name in REAL_TRADERS:
            r = await s.execute(select(Trader).where(Trader.name == name))
            trader = r.scalar_one_or_none()
            if not trader:
                print(f"NOT FOUND: {name}")
                continue

            config = REAL_CONFIG.copy()
            config["is_testnet"] = False

            current_config = dict(trader.config or {})
            current_config.update(config)
            trader.config = current_config
            trader.symbols = ["ALL"]
            trader.status = TraderStatus.running

            print(f"\n[实盘] {name}: exch={trader.exchange} capital={trader.capital_usd} status=running")
            print(f"  config: sl={config['stop_loss_pct']} tp={config['take_profit_pct']} "
                  f"pos={config['position_size_pct']} max_pos={config['max_concurrent_positions']}")

        await s.commit()
        print("\n=== 配置完成 ===")
        print("模拟盘: OKX + Binance 全币种合约 (20x, 0.25% SL, 0.5% TP, 5%/仓, 3仓)")
        print("实盘: Binance + OKX 全币种合约 (20x, 0.25% SL, 0.5% TP, 5%/仓, 3仓)")

asyncio.run(configure())