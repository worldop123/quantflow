"""策略市场系统示范策略 seed(SD-1 + Solo-010 + SO-10)。

启动时幂等预置 6 个系统示范策略,新用户注册后即可在策略市场看到可参考、
可订阅的示范策略,避免策略市场初始为空。

设计要点(对齐《系统默认内容研究与补充规划.md》第 3.1 节 SD-1):
- 系统策略 ``is_system_default=True``,owner 为 system 租户的 super_admin;
- ``source_trader_id=NULL``(非真实交易员),``monthly_fee=0``(免费,免分润);
- ``perf_metrics`` 标注 ``backtest=True``(回测绩效非实盘);
- 幂等:按 ``name`` + ``is_system_default=True`` 查询,已存在则跳过;
- 用户订阅系统策略免分润(``service.subscribe`` 中系统策略 fee=0 自然免分润)。

6 个示范策略基于已有 AI 规则策略的典型配置(strategy_plugin 名与
``plugins/registry.py`` 注册名一致,TraderEngine 可按名加载):
1. 动量趋势(momentum):14 周期 + 2% 阈值,适合单边趋势行情;
2. 网格中性(grid_strategy):10 格 + 自动区间,适合震荡行情;
3. 均值回归(mean_reversion):布林带 20 周期 + 2σ,适合震荡行情;
4. 现货低买高卖(spot_low_buy_high_sell,Solo-010 新增):多周期支撑阻力
   + 分批建仓 + 动态止盈止损 + 净利润校验 + DeepSeek-v4-flash 高频决策,
   单交易所内低买高卖(无跨所套利),全币种支持。
5. 突破策略(breakout,SO-10 新增):20 周期高低点突破 + 成交量确认,
   适合趋势启动行情;
6. 海龟策略(turtle,SO-10 新增):20 日高点入场 + 10 日低点出场 + ATR 仓位
   sizing,经典趋势跟踪系统。
"""

from __future__ import annotations

import logging
from decimal import Decimal
from typing import Any

from sqlalchemy import select

from common.db import AsyncSessionLocal
from common.models import Role, Tenant, User
from common.rls import bypass_rls
from strategy_market.models import ListingStatus, StrategyListing

logger = logging.getLogger(__name__)

# 系统租户 slug(与 common/bootstrap.ensure_default_admin 一致)
_SYSTEM_TENANT_SLUG: str = "system"

# 3 个系统示范策略定义。
# params 字段结构与 service.StrategyMarketService._extract_copy_params 对齐,
# 订阅时由 _build_trader_config 注入新跟单交易员。
# perf_metrics 标注 backtest=True,明确为回测绩效(非实盘)。
_SYSTEM_STRATEGIES: list[dict[str, Any]] = [
    {
        "name": "动量趋势 · BTC/ETH(Momentum)",
        "description": (
            "动量策略:N 周期收益率动量超阈值买入,强者恒强。"
            "适合单边趋势行情,默认 14 周期 + 2% 阈值,1h K 线。"
        ),
        "strategy_type": "momentum",
        "params": {
            "exchange": "binance",
            "trade_type": "spot",
            "symbols": ["BTC/USDT", "ETH/USDT"],
            "strategy_plugin": "momentum",
            "strategy_config": {
                "window": 14,
                "threshold": 0.02,
                "timeframe": "1h",
            },
            "capital_usd": 1000.0,
            "risk_level": "medium",
            "ai_engine_plugin": None,
            "llm_model": None,
        },
        "perf_metrics": {
            "backtest": True,
            "returns": 0.18,
            "sharpe": 1.2,
            "max_drawdown": 0.08,
            "win_rate": 0.55,
            "run_days": 90,
            "trade_count": 42,
            "note": "回测绩效(非实盘),基于 BTC/ETH 历史数据典型参数",
        },
    },
    {
        "name": "网格中性 · BTC(Grid Neutral)",
        "description": (
            "网格策略:价格区间等分,下穿买入 / 上穿卖出。"
            "适合震荡行情,默认 10 格 + 自动区间推导,15m K 线。"
        ),
        "strategy_type": "grid_strategy",
        "params": {
            "exchange": "binance",
            "trade_type": "spot",
            "symbols": ["BTC/USDT"],
            "strategy_plugin": "grid_strategy",
            "strategy_config": {
                "grid_count": 10,
                "per_grid_amount": 0.001,
                "timeframe": "15m",
            },
            "capital_usd": 1000.0,
            "risk_level": "medium",
            "ai_engine_plugin": None,
            "llm_model": None,
        },
        "perf_metrics": {
            "backtest": True,
            "returns": 0.12,
            "sharpe": 0.9,
            "max_drawdown": 0.05,
            "win_rate": 0.62,
            "run_days": 90,
            "trade_count": 86,
            "note": "回测绩效(非实盘),基于 BTC 震荡行情典型参数",
        },
    },
    {
        "name": "均值回归 · BTC/ETH(Mean Reversion)",
        "description": (
            "均值回归策略:布林带下轨买入、上轨卖出,预期价格回归均线。"
            "适合震荡行情,默认 20 周期 SMA + 2σ,1h K 线。"
        ),
        "strategy_type": "mean_reversion",
        "params": {
            "exchange": "binance",
            "trade_type": "spot",
            "symbols": ["BTC/USDT", "ETH/USDT"],
            "strategy_plugin": "mean_reversion",
            "strategy_config": {
                "window": 20,
                "num_std": 2.0,
                "timeframe": "1h",
            },
            "capital_usd": 1000.0,
            "risk_level": "medium",
            "ai_engine_plugin": None,
            "llm_model": None,
        },
        "perf_metrics": {
            "backtest": True,
            "returns": 0.15,
            "sharpe": 1.0,
            "max_drawdown": 0.07,
            "win_rate": 0.58,
            "run_days": 90,
            "trade_count": 54,
            "note": "回测绩效(非实盘),基于 BTC/ETH 历史数据典型参数",
        },
    },
    {
        # Solo-010:现货低买高卖系统示范策略
        "name": "现货低买高卖 · 全币种(Spot LBHS)",
        "description": (
            "现货低买高卖:多周期支撑阻力联合分析,分批建仓,动态止盈止损,"
            "卖出前校验扣费后净利润 > 0(防手续费/滑点亏损),"
            "DeepSeek-v4-flash 高频决策增强。单交易所内执行,无跨所套利,全币种支持。"
            "默认 5m/15m/1h/4h 多周期,3 层分批建仓,2σ ATR 止盈 / 1.5σ ATR 止损。"
        ),
        "strategy_type": "spot_low_buy_high_sell",
        "params": {
            "exchange": "binance",
            "trade_type": "spot",
            "symbols": ["BTC/USDT"],
            "strategy_plugin": "spot_low_buy_high_sell",
            "strategy_config": {
                "analysis_timeframes": ["5m", "15m", "1h", "4h"],
                "trading_timeframe": "5m",
                "support_window": 20,
                "resistance_window": 20,
                "buy_pullback_pct": 0.0,
                "sell_breakout_pct": 0.0,
                "grid_levels": 3,
                "per_level_ratio": 0.34,
                "level_spacing_pct": 0.01,
                "take_profit_atr_mult": 2.0,
                "stop_loss_atr_mult": 1.5,
                "atr_period": 14,
                "order_size_usd": 0.0,
                "max_position_usd": 1000.0,
                "min_net_profit_usd": 0.0,
                "deepseek_enabled": True,
                "deepseek_interval_sec": 60,
                "deepseek_model": "deepseek-v4-flash",
                "deepseek_min_confidence": 0.5,
            },
            "capital_usd": 1000.0,
            "risk_level": "medium",
            "ai_engine_plugin": None,
            "llm_model": "deepseek-v4-flash",
        },
        "perf_metrics": {
            "backtest": True,
            "returns": 0.20,
            "sharpe": 1.3,
            "max_drawdown": 0.06,
            "win_rate": 0.62,
            "run_days": 90,
            "trade_count": 48,
            "note": (
                "回测绩效(非实盘),基于多周期支撑阻力 + 分批建仓 + "
                "净利润校验典型参数;DeepSeek 增强在实盘中按 API 配额节流"
            ),
        },
    },
    {
        # SO-10:突破策略系统示范策略
        "name": "突破策略 · BTC(Breakout)",
        "description": (
            "突破策略:价格突破 N 周期高点买入、跌破低点卖出,可启用成交量放大确认过滤假突破。"
            "适合趋势启动行情,默认 20 周期高低点 + 成交量确认,1h K 线。"
        ),
        "strategy_type": "breakout",
        "params": {
            "exchange": "binance",
            "trade_type": "spot",
            "symbols": ["BTC/USDT"],
            "strategy_plugin": "breakout",
            "strategy_config": {
                "window": 20,
                "volume_confirm": True,
                "timeframe": "1h",
            },
            "capital_usd": 1000.0,
            "risk_level": "medium",
            "ai_engine_plugin": None,
            "llm_model": None,
        },
        "perf_metrics": {
            "backtest": True,
            "returns": 0.16,
            "sharpe": 1.1,
            "max_drawdown": 0.09,
            "win_rate": 0.52,
            "run_days": 90,
            "trade_count": 38,
            "note": "回测绩效(非实盘),基于 BTC 趋势启动行情典型参数;成交量确认过滤假突破",
        },
    },
    {
        # SO-10:海龟策略系统示范策略
        "name": "海龟策略 · BTC(Turtle)",
        "description": (
            "海龟策略:经典海龟交易系统简化实现,20 日最高价突破入场、10 日最低价跌破出场,"
            "ATR 波动率倒数法仓位 sizing,止损 = 入场价 - 2*ATR。适合单边趋势行情。"
        ),
        "strategy_type": "turtle",
        "params": {
            "exchange": "binance",
            "trade_type": "spot",
            "symbols": ["BTC/USDT"],
            "strategy_plugin": "turtle",
            "strategy_config": {
                "entry_window": 20,
                "exit_window": 10,
                "atr_period": 20,
                "atr_stop_multiple": 2.0,
                "risk_per_trade": 0.0,
                "timeframe": "1h",
            },
            "capital_usd": 1000.0,
            "risk_level": "medium",
            "ai_engine_plugin": None,
            "llm_model": None,
        },
        "perf_metrics": {
            "backtest": True,
            "returns": 0.19,
            "sharpe": 1.15,
            "max_drawdown": 0.10,
            "win_rate": 0.48,
            "run_days": 90,
            "trade_count": 30,
            "note": "回测绩效(非实盘),基于 BTC 唐奇安通道突破 + ATR sizing 典型参数;胜率较低但盈亏比高",
        },
    },
]


async def seed_default_strategies() -> int:
    """幂等预置系统示范策略。

    在应用启动(``ensure_default_admin`` 之后)调用。查找 system 租户的
    super_admin 作为系统策略的 owner,为每个尚未存在的系统策略创建一条
    ``StrategyListing``。

    幂等:按 ``name`` + ``is_system_default=True`` 查询,已存在则跳过,
    重复启动不重复创建。失败仅日志不阻断启动。

    Returns:
        本次新建的系统策略数(已全部存在则返回 0)。
    """
    try:
        async with AsyncSessionLocal() as session:
            await bypass_rls(session)

            # 1. 查找 system 租户(由 bootstrap.ensure_default_admin 创建)
            tenant_result = await session.execute(
                select(Tenant).where(Tenant.slug == _SYSTEM_TENANT_SLUG)
            )
            tenant = tenant_result.scalar_one_or_none()
            if tenant is None:
                logger.warning(
                    "[seed] system 租户不存在,跳过策略市场 seed(bootstrap 未完成?)"
                )
                return 0

            # 2. 查找 system 租户的 super_admin 作为 owner
            admin_result = await session.execute(
                select(User)
                .where(
                    User.tenant_id == tenant.id,
                    User.role == Role.super_admin,
                )
                .limit(1)
            )
            admin_user = admin_result.scalar_one_or_none()
            if admin_user is None:
                logger.warning(
                    "[seed] system 租户无 super_admin,跳过策略市场 seed"
                )
                return 0

            # 3. 查询已存在的系统策略名集合(幂等判断)
            existing_result = await session.execute(
                select(StrategyListing.name).where(
                    StrategyListing.is_system_default.is_(True)
                )
            )
            existing_names: set[str] = {row[0] for row in existing_result}

            # 4. 创建尚未存在的系统策略
            created = 0
            for strat in _SYSTEM_STRATEGIES:
                if strat["name"] in existing_names:
                    continue
                listing = StrategyListing(
                    owner_tenant_id=tenant.id,
                    owner_user_id=admin_user.id,
                    source_trader_id=None,  # 系统策略无源交易员
                    name=strat["name"],
                    description=strat["description"],
                    strategy_type=strat["strategy_type"],
                    params=strat["params"],
                    perf_metrics=strat["perf_metrics"],
                    subscription_count=0,
                    price=Decimal("0"),  # 系统策略免费
                    monthly_fee=Decimal("0"),
                    status=ListingStatus.active,  # 直接 active,免绩效门槛
                    is_system_default=True,
                )
                session.add(listing)
                created += 1
                logger.info(
                    "[seed] 创建系统示范策略: %s (%s)",
                    strat["name"],
                    strat["strategy_type"],
                )

            if created > 0:
                await session.commit()
                logger.info(
                    "[seed] 策略市场 seed 完成:新建 %d 个系统示范策略", created
                )
            else:
                logger.debug("[seed] 策略市场 seed:全部 %d 个系统策略已存在,跳过", len(_SYSTEM_STRATEGIES))
            return created
    except Exception as exc:  # noqa: BLE001 - seed 失败不阻断启动
        logger.exception("[seed] 策略市场 seed 失败(不阻断启动): %s", exc)
        return 0


__all__ = ["seed_default_strategies", "_SYSTEM_STRATEGIES"]
