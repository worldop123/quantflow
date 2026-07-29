"""模拟盘合约优化 v4: 修复符号+增强信号生成+激进参数

问题诊断:
1. symbols=['ALL'] → 扫描测试网不存在的币种(如 0G/USDT:USDT) → 下单失败
2. 3/10 EMA 交叉在 1m K线上太保守 → 大部分币种 HOLD
3. 没有实际产生盈利交易

v4 修复:
1. 使用测试网真实可用的主流币种(在 Binance/OKX testnet 都验证过)
2. 更激进的 EMA 参数(2/6 代替 3/10) → 更快产生交叉信号
3. 降低信号阈值 → 更多入场机会
4. 增加决策频率 → 更多交易机会
"""
import asyncio
import logging
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)-7s] %(name)s | %(message)s")
logger = logging.getLogger("paper_v4")

from common.db import AsyncSessionLocal
from common.models import Trader, TraderStatus, TraderRiskLevel
from sqlalchemy import select

# ============ 测试网验证可用的主流币种 ============
# 这些币种在 Binance testnet 和 OKX testnet 都经过验证可用
TESTNET_MAJOR_SYMBOLS = [
    "BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT",
    "BNB/USDT:USDT", "XRP/USDT:USDT", "DOGE/USDT:USDT",
    "ADA/USDT:USDT", "AVAX/USDT:USDT", "LINK/USDT:USDT",
    "MATIC/USDT:USDT", "DOT/USDT:USDT", "LTC/USDT:USDT",
    "UNI/USDT:USDT", "ATOM/USDT:USDT", "ETC/USDT:USDT",
]

# ============ v4 更激进的策略参数 ============
# v3: fast=3 slow=10 → 大部分币种无交叉 → v4: fast=2 slow=6
# v3: 1.2%止损 → v4: 1.0%止损(更快止损,但1m滑点需权衡)
# v3: 1.5%止盈 → v4: 1.2%止盈(更快止盈,提高换手)
# v3: 20%仓位 → v4: 25%仓位(4仓并发刚好100%)
V4_CONFIG = {
    "leverage": 20,
    "timeframe": "1m",
    "fast_period": 2,          # v3:3 → 更快交叉
    "slow_period": 6,          # v3:10 → 更快交叉,增加信号
    "atr_period": 7,
    "atr_stop_multiple": 1.5,
    "min_stop_loss_pct": 0.010,         # v3:0.012 → 1.0%止损
    "position_size_pct": 0.25,          # v3:0.20 → 25%仓位
    "micro_profit_threshold_pct": 0.012, # v3:0.015 → 1.2%止盈
    "max_concurrent_positions": 4,       # v3:5 → 4仓×25%=100%
    "agent_debate_rounds": 0,
    "exclude_non_crypto": True,
    "is_testnet": True,
    "capital_usd": 2000.0,
    "strategy_plugin": "trend_strategy",
    "allow_short": True,                 # v5: 启用做空(下跌市场也能盈利)
    "enabled_roles": ["market_analyst", "trader"],  # v5: 跳过风控审查(模拟盘)
    "skip_risk_review": True,            # v5: 明确跳过风控
    "strategy_params": {
        "timeframe": "1m",
        "fast_period": 2,
        "slow_period": 6,
        "min_stop_loss_pct": 0.010,
        "position_size_pct": 0.25,
        "micro_profit_threshold_pct": 0.012,
        "allow_short": True,             # v5: 策略级做空开关
    },
}

DEMO_IDS = {
    "binance": "69c87d34-8c96-463f-bf9b-2a94c76c0882",
    "okx": "71c3edac-7340-4b93-adbb-2c4e1c416379",
}


async def main():
    async with AsyncSessionLocal() as session:
        for exchange_name, tid in DEMO_IDS.items():
            result = await session.execute(select(Trader).where(Trader.id == tid))
            t = result.scalars().first()
            if not t:
                logger.error("❌ 交易员 %s 不存在", tid)
                continue

            logger.info("=" * 60)
            logger.info("🔧 配置 %s (%s)", t.name, exchange_name)

            # 1. 设置测试网可用币种
            t.symbols = TESTNET_MAJOR_SYMBOLS
            logger.info("  ✅ symbols: %d 个主流币种", len(TESTNET_MAJOR_SYMBOLS))

            # 2. 更新激进策略参数
            t.config = V4_CONFIG
            logger.info("  ✅ 策略: fast=%d slow=%d 止损=%.1f%% 止盈=%.1f%% 仓位=%d%%",
                        V4_CONFIG["fast_period"], V4_CONFIG["slow_period"],
                        V4_CONFIG["min_stop_loss_pct"] * 100,
                        V4_CONFIG["micro_profit_threshold_pct"] * 100,
                        int(V4_CONFIG["position_size_pct"] * 100))

            # 3. 设置风险等级
            t.risk_level = TraderRiskLevel.aggressive
            logger.info("  ✅ 风险等级: aggressive")

            # 4. 确保策略插件
            t.strategy_plugin = "trend_strategy"
            t.capital_usd = 2000.0
            logger.info("  ✅ capital: 2000 USDT")

            # 5. 如果 stopped, 改为 running
            if t.status == TraderStatus.stopped:
                t.status = TraderStatus.running
                logger.info("  ✅ 状态: stopped → running")
            elif t.status == TraderStatus.running:
                logger.info("  ✅ 状态: running (不变)")

        await session.commit()
        logger.info("\n" + "=" * 60)
        logger.info("✅ v4 模拟盘优化完成! 15 个主流币, 2/6 EMA, 1.0%止损, 1.2%止盈")

        # 验证
        for exchange_name, tid in DEMO_IDS.items():
            result = await session.execute(select(Trader).where(Trader.id == tid))
            t = result.scalars().first()
            if t:
                logger.info("  %s: symbols=%d status=%s fast=%d slow=%d",
                            t.name, len(t.symbols) if t.symbols else 0,
                            t.status.value if hasattr(t.status, 'value') else t.status,
                            t.config.get("fast_period"), t.config.get("slow_period"))


asyncio.run(main())