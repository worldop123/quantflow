"""v14 暴力盈利配置脚本。

核心改进:
- SL 0.5% + TP 0.8% (1.6:1 盈亏比, 给1m噪音留空间)
- 信号至少2/3确认(RSI+MACD+放量)才入场
- 单仓3%降低风险, 4仓并发增加机会
- 实盘杠杆降至10x, 仓位2%保护小资金
"""
import asyncio, sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from sqlalchemy import select
from common.db import AsyncSessionLocal
from common.models import Trader, TraderStatus

# 模拟盘最优配置 (v14)
PAPER_CONFIG = {
    "is_testnet": True,
    "leverage": 20,
    "position_size_pct": 0.03,  # 3% 每仓 (降低风险)
    "max_concurrent_positions": 4,  # 最多 4 仓
    "stop_loss_pct": 0.005,  # 0.5%
    "take_profit_pct": 0.008,  # 0.8%
    "micro_profit_threshold_pct": 0.004,  # 0.4%
    "skip_ai_confidence_threshold": 0.45,  # 中等阈值
    "decision_interval_seconds": 20,  # 20s 高频决策
    "exclude_non_crypto": True,
    "trade_type": "futures",
    "kline_timeframes": ["1m", "5m"],  # 多时间框架
    "risk_level": "high",
    "enable_short": True,
    "enable_long": True,
}

# 实盘配置 (更保守, 保护小资金)
REAL_CONFIG = {
    "is_testnet": False,
    "leverage": 10,  # 10x 杠杆 (小资金安全)
    "position_size_pct": 0.02,  # 2% 每仓 (极小仓位)
    "max_concurrent_positions": 2,  # 最多 2 仓
    "stop_loss_pct": 0.005,  # 0.5%
    "take_profit_pct": 0.008,  # 0.8%
    "micro_profit_threshold_pct": 0.004,  # 0.4%
    "skip_ai_confidence_threshold": 0.50,  # 高阈值 (精选信号)
    "decision_interval_seconds": 30,  # 30s 稍慢
    "exclude_non_crypto": True,
    "trade_type": "futures",
    "kline_timeframes": ["1m", "5m"],
    "risk_level": "medium",  # 中等风险
    "enable_short": True,
    "enable_long": True,
}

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
                  f"lev={config['leverage']}x")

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

            print(f"\n[实盘] {name}: exch={trader.exchange} capital={trader.capital_usd}")
            print(f"  SL={config['stop_loss_pct']} TP={config['take_profit_pct']} "
                  f"pos={config['position_size_pct']} max={config['max_concurrent_positions']} "
                  f"lev={config['leverage']}x")

        await s.commit()
        print("\n=== v14 配置完成 ===")
        print("模拟盘: SL 0.5% | TP 0.8% | 3%/仓 | 4仓 | 20x | 2/3确认")
        print("实盘:   SL 0.5% | TP 0.8% | 2%/仓 | 2仓 | 10x | 2/3确认")

asyncio.run(configure())