"""模拟盘合约 v5: 全面修复 + 激进配置

问题诊断:
1. Binance 是 spot → 需改为 futures
2. 只交易 BTC → 最小下单量 0.01 BTC，AI 下单 0.0015 被拒
3. 没有做空 + 风控否决太多
4. symbols 未展开 → 只轮询 BTC

v5 修复:
1. Binance 从 spot 改为 futures
2. 使用 15 个测试网币种（小币种最小下单量更小）
3. 激进参数：2/6 EMA, 1.0%止损, 1.2%止盈, 25%仓位
4. 启用做空 + 跳过风控审查
5. 20x 杠杆, 4 并发仓位
"""
import asyncio, logging, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)-7s] %(name)s | %(message)s")
logger = logging.getLogger("paper_v5")

from common.db import AsyncSessionLocal
from common.models import Trader, TraderStatus, TraderRiskLevel, TraderTradeType
from sqlalchemy import select

# ============ 测试网验证可用的主流币种 ============
TESTNET_MAJOR_SYMBOLS = [
    "BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT",
    "BNB/USDT:USDT", "XRP/USDT:USDT", "DOGE/USDT:USDT",
    "ADA/USDT:USDT", "AVAX/USDT:USDT", "LINK/USDT:USDT",
    "MATIC/USDT:USDT", "DOT/USDT:USDT", "LTC/USDT:USDT",
    "UNI/USDT:USDT", "ATOM/USDT:USDT", "ETC/USDT:USDT",
]

# ============ v5 激进策略参数 ============
V5_CONFIG = {
    "leverage": 20,
    "timeframe": "1m",
    "fast_period": 2,
    "slow_period": 6,
    "atr_period": 7,
    "atr_stop_multiple": 1.5,
    "min_stop_loss_pct": 0.010,          # 1.0% 止损
    "position_size_pct": 0.25,           # 25% 仓位
    "micro_profit_threshold_pct": 0.012, # 1.2% 止盈
    "max_concurrent_positions": 4,        # 4仓×25%=100%
    "agent_debate_rounds": 0,
    "exclude_non_crypto": True,
    "is_testnet": True,
    "capital_usd": 2000.0,
    "strategy_plugin": "trend_strategy",
    "allow_short": True,
    "enabled_roles": ["market_analyst", "trader"],
    "skip_risk_review": True,
    "strategy_params": {
        "timeframe": "1m",
        "fast_period": 2,
        "slow_period": 6,
        "min_stop_loss_pct": 0.010,
        "position_size_pct": 0.25,
        "micro_profit_threshold_pct": 0.012,
        "allow_short": True,
    },
}

# 模拟盘交易员 ID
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
                logger.error("❌ 交易员 %s (%s) 不存在", tid, exchange_name)
                continue

            logger.info("=" * 60)
            logger.info("🔧 配置 %s (%s)", t.name, exchange_name)

            changes = []

            # 1. Binance: spot → futures
            if exchange_name == "binance" and str(t.trade_type) != "futures":
                old_type = t.trade_type
                t.trade_type = TraderTradeType.futures
                changes.append(f"trade_type: {old_type} → futures")
                logger.info("  ✅ trade_type: %s → futures", old_type)

            # 2. 设置 15 个测试网币种
            if set(t.symbols or []) != set(TESTNET_MAJOR_SYMBOLS):
                t.symbols = TESTNET_MAJOR_SYMBOLS
                changes.append(f"symbols: {len(TESTNET_MAJOR_SYMBOLS)} 个币种")
                logger.info("  ✅ symbols: %d 个主流币种", len(TESTNET_MAJOR_SYMBOLS))

            # 3. 更新激进策略参数
            t.config = V5_CONFIG
            changes.append("config: v5 激进参数")
            logger.info("  ✅ 策略: fast=%d slow=%d 止损=%.1f%% 止盈=%.1f%% 仓位=%d%% 做空=True",
                        V5_CONFIG["fast_period"], V5_CONFIG["slow_period"],
                        V5_CONFIG["min_stop_loss_pct"] * 100,
                        V5_CONFIG["micro_profit_threshold_pct"] * 100,
                        int(V5_CONFIG["position_size_pct"] * 100))

            # 4. 风险等级
            if t.risk_level != TraderRiskLevel.aggressive:
                t.risk_level = TraderRiskLevel.aggressive
                changes.append("risk_level: aggressive")
                logger.info("  ✅ 风险等级: aggressive")

            # 5. 策略插件
            t.strategy_plugin = "trend_strategy"
            t.capital_usd = 2000.0
            changes.append("capital: 2000 USDT")
            logger.info("  ✅ capital: 2000 USDT, strategy: trend_strategy")

            # 6. 状态
            if t.status != TraderStatus.running:
                t.status = TraderStatus.running
                changes.append(f"status: → running")
                logger.info("  ✅ 状态: → running")

            if not changes:
                logger.info("  ℹ️ 无需变更")

        await session.commit()
        logger.info("\n" + "=" * 60)
        logger.info("✅ v5 模拟盘配置完成！")
        logger.info("  - Binance: futures, 15 币种, 2/6 EMA, 1.0%%止损, 1.2%%止盈, 20x杠杆")
        logger.info("  - OKX: futures, 15 币种, 2/6 EMA, 1.0%%止损, 1.2%%止盈, 20x杠杆")
        logger.info("  - 两个交易所均启用做空 + 跳过风控审查")
        logger.info("  - 目标: 2000 USDT/天稳定盈利")

        # 验证
        logger.info("\n=== 验证配置 ===")
        for exchange_name, tid in DEMO_IDS.items():
            result = await session.execute(select(Trader).where(Trader.id == tid))
            t = result.scalars().first()
            if t:
                cfg = t.config or {}
                logger.info(
                    "  %s: type=%s symbols=%d status=%s fast=%s slow=%s short=%s skip_risk=%s",
                    t.name, t.trade_type,
                    len(t.symbols) if t.symbols else 0,
                    t.status.value if hasattr(t.status, 'value') else t.status,
                    cfg.get("fast_period"), cfg.get("slow_period"),
                    cfg.get("allow_short"), cfg.get("skip_risk_review"),
                )


asyncio.run(main())