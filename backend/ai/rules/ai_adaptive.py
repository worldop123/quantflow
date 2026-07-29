"""AI 自适应决策策略。

调用 TradingAgents 多智能体决策引擎,产出 PortfolioDecision,
映射 rating 为交易信号(Buy→buy/Sell→sell/Hold→hold)。

支持 "ALL" 符号:遍历全币种调用决策引擎,选择最优信号执行。

设计要点:
- 策略本身即 AI 决策入口:``generate_signal`` 调用
  ``tradingagents_service.run_analysis`` 获取 ``PortfolioDecision``,再经
  ``rating_to_signal`` 映射为 buy / hold / sell;
- 仓位系数按评级分档:Buy 满仓 / Overweight 半仓 / Hold 不动 /
  Underweight 半平 / Sell 全平;
- ``analysis_interval_sec`` 节流:决策循环每 ``decision_interval`` 触发一次,
  但昂贵的多智能体分析按本参数限频(默认 5 分钟一次),其余轮次直接返回 hold;
- "ALL" 符号:遍历 ``market_data`` 中全部 symbol 并发调用决策引擎
  (``asyncio.Semaphore`` 限流),选择评级最优者执行,避免同时分析数百币种;
- 仓位上限 ``max_positions``:已达上限时禁止开新多仓,仅允许卖出 / 持有。
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Any

from ai.rules.base_strategy import BaseStrategy, StrategySignal
from ai.tradingagents_service.config import TradingAgentsConfig
from ai.tradingagents_service.schemas import PortfolioDecision, PortfolioRating
from ai.tradingagents_service.service import run_analysis
from plugins.base import PluginMetadata, PluginType

logger = logging.getLogger(__name__)

# 评级排序权重:数值越大越优(Buy > Overweight > Hold > Underweight > Sell)
_RATING_RANK: dict[PortfolioRating, int] = {
    PortfolioRating.BUY: 5,
    PortfolioRating.OVERWEIGHT: 4,
    PortfolioRating.HOLD: 3,
    PortfolioRating.UNDERWEIGHT: 2,
    PortfolioRating.SELL: 1,
}

# 评级 → 仓位系数(Buy 满仓 / Overweight 半仓 / Hold 不动 / Underweight 半平 / Sell 全平)
_RATING_POSITION_RATIO: dict[PortfolioRating, float] = {
    PortfolioRating.BUY: 1.0,
    PortfolioRating.OVERWEIGHT: 0.5,
    PortfolioRating.HOLD: 0.0,
    PortfolioRating.UNDERWEIGHT: 0.5,
    PortfolioRating.SELL: 1.0,
}


def _rating_to_action(rating: PortfolioRating) -> str:
    """评级映射为交易动作(复用 schemas.rating_to_signal 语义)。"""
    from ai.tradingagents_service.schemas import rating_to_signal

    return rating_to_signal(rating)


class AIAdaptiveStrategy(BaseStrategy):
    """AI 自适应决策策略:调用多智能体引擎产出交易信号。"""

    metadata = PluginMetadata(
        name="ai_adaptive",
        version="0.1.0",
        type=PluginType.strategy,
        description="AI 自决策:调用 TradingAgents 多智能体引擎,评级映射为买卖信号",
        author="cc",
        dependencies=[],
        display_name="AI 自决策",
        display_name_en="AI Adaptive",
        category="AI",
        config_schema={
            "type": "object",
            "properties": {
                "symbol": {
                    "type": "string",
                    "title": "目标交易对",
                    "description": "如 BTC/USDT;填 ALL 遍历全币种择优",
                },
                "exchange": {"type": "string", "title": "目标交易所", "default": "binance", "description": "如 binance / okx / bybit"},
                "debate_rounds": {
                    "type": "integer",
                    "title": "辩论轮数",
                    "minimum": 1,
                    "default": 1,
                    "description": "Bull/Bear 多空辩论轮数",
                },
                "risk_discuss_rounds": {
                    "type": "integer",
                    "title": "风控辩论轮数",
                    "minimum": 1,
                    "default": 1,
                    "description": "风控三方辩论轮数",
                },
                "analysis_interval_sec": {
                    "type": "integer",
                    "title": "分析间隔(秒)",
                    "minimum": 1,
                    "default": 300,
                    "description": "多智能体分析最小间隔,避免每轮决策都触发 LLM",
                },
                "max_positions": {
                    "type": "integer",
                    "title": "最大持仓数",
                    "minimum": 1,
                    "default": 10,
                    "description": "达上限后禁止开新多仓",
                },
                "amount_per_position_usd": {
                    "type": "number",
                    "title": "单仓预算(USD)",
                    "minimum": 0,
                    "default": 100,
                    "description": "按仓位系数折算下单数量",
                },
                "max_concurrent_analysis": {
                    "type": "integer",
                    "title": "最大并发分析数",
                    "minimum": 1,
                    "default": 5,
                    "description": "ALL 模式下并发调用决策引擎的上限",
                },
            },
            "required": [],
        },
    )

    def __init__(self) -> None:
        super().__init__()
        self._symbol: str = "BTC/USDT"
        self._exchange: str = "binance"
        self._debate_rounds: int = 1
        self._risk_discuss_rounds: int = 1
        self._analysis_interval_sec: int = 300
        self._max_positions: int = 10
        self._amount_per_position_usd: float = 100.0
        self._max_concurrent: int = 5
        # 决策引擎上下文(由 TraderEngine 注入,用于决策记忆与落库)
        self._tenant_id: str | uuid.UUID | None = None
        self._trader_id: str | uuid.UUID | None = None
        # 节流:最近一次执行多智能体分析的时刻(monotonic)
        self._last_analysis_ts: float = 0.0

    async def initialize(self, config: dict[str, Any]) -> None:
        await super().initialize(config)
        self._symbol = config.get("symbol") or (
            (config.get("symbols") or ["BTC/USDT"])[0]
        )
        self._exchange = config.get("exchange", "binance")
        self._debate_rounds = int(config.get("debate_rounds", 1))
        self._risk_discuss_rounds = int(config.get("risk_discuss_rounds", 1))
        self._analysis_interval_sec = int(config.get("analysis_interval_sec", 300))
        self._max_positions = int(config.get("max_positions", 10))
        self._amount_per_position_usd = float(
            config.get("amount_per_position_usd", 100.0)
        )
        self._max_concurrent = int(config.get("max_concurrent_analysis", 5))
        self._tenant_id = config.get("tenant_id")
        self._trader_id = config.get("trader_id")

    def get_config_schema(self) -> dict[str, Any]:
        return dict(self.metadata.config_schema)

    def _build_ta_config(self) -> TradingAgentsConfig:
        """构造决策引擎配置(注入辩论轮数)。"""
        cfg = TradingAgentsConfig()
        cfg.max_debate_rounds = self._debate_rounds
        cfg.max_risk_discuss_rounds = self._risk_discuss_rounds
        return cfg

    async def generate_signal(
        self, market_data: dict[str, Any], positions: Any
    ) -> StrategySignal:
        # 节流:未到分析周期直接持有,避免每个决策周期都触发 LLM
        now = time.monotonic()
        if now - self._last_analysis_ts < self._analysis_interval_sec:
            return self.hold_signal(self._symbol, "未到分析周期,持有")

        open_positions = list(positions or [])
        positions_full = len(open_positions) >= self._max_positions

        if str(self._symbol).upper() == "ALL":
            signal = await self._signal_for_all(
                market_data, open_positions, positions_full
            )
        else:
            signal = await self._signal_for_symbol(
                self._symbol, market_data, open_positions, positions_full
            )
        # 仅在真正执行了分析后才刷新节流时间戳(失败也刷新,避免紧密重试)
        self._last_analysis_ts = now
        return signal

    async def _signal_for_all(
        self,
        market_data: dict[str, Any],
        positions: list[Any],
        positions_full: bool,
    ) -> StrategySignal:
        """ALL 模式:并发分析全部币种,选择评级最优者执行。"""
        tickers = market_data.get("tickers") or {}
        symbols = list(tickers.keys())
        if not symbols:
            return self.hold_signal("ALL", "无可用交易对行情")

        sem = asyncio.Semaphore(self._max_concurrent)
        cfg = self._build_ta_config()

        async def _analyze(sym: str) -> tuple[str, PortfolioDecision | None]:
            async with sem:
                try:
                    decision = await run_analysis(
                        tenant_id=self._tenant_id,
                        symbol=sym,
                        exchange=self._exchange,
                        trader_id=self._trader_id,
                        config=cfg,
                    )
                    return sym, decision
                except Exception as exc:  # noqa: BLE001 - 单币种失败不影响整体
                    logger.warning("[ai_adaptive] %s 决策失败: %s", sym, exc)
                    return sym, None

        results = await asyncio.gather(*[_analyze(s) for s in symbols])
        # 选择评级最优的 symbol
        best_sym: str | None = None
        best_decision: PortfolioDecision | None = None
        best_rank = -1
        for sym, decision in results:
            if decision is None:
                continue
            rank = _RATING_RANK.get(decision.rating, 0)
            if rank > best_rank:
                best_rank = rank
                best_sym = sym
                best_decision = decision
        if best_sym is None or best_decision is None:
            return self.hold_signal("ALL", "全部币种决策失败")
        return self._decision_to_signal(
            best_sym, best_decision, market_data, positions, positions_full
        )

    async def _signal_for_symbol(
        self,
        symbol: str,
        market_data: dict[str, Any],
        positions: list[Any],
        positions_full: bool,
    ) -> StrategySignal:
        """单币种模式:调用决策引擎并映射为信号。"""
        try:
            decision = await run_analysis(
                tenant_id=self._tenant_id,
                symbol=symbol,
                exchange=self._exchange,
                trader_id=self._trader_id,
                config=self._build_ta_config(),
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("[ai_adaptive] %s 决策异常: %s", symbol, exc)
            return self.hold_signal(symbol, f"决策异常: {exc}")
        return self._decision_to_signal(
            symbol, decision, market_data, positions, positions_full
        )

    def _decision_to_signal(
        self,
        symbol: str,
        decision: PortfolioDecision,
        market_data: dict[str, Any],
        positions: list[Any],
        positions_full: bool,
    ) -> StrategySignal:
        """将 PortfolioDecision 映射为 StrategySignal。"""
        action = _rating_to_action(decision.rating)
        ratio = _RATING_POSITION_RATIO.get(decision.rating, 0.0)
        summary = decision.executive_summary or ""
        reason = (
            f"{decision.rating.value}: {summary[:120]}" if summary
            else f"AI 决策评级 {decision.rating.value}"
        )

        if action == "hold":
            return self.hold_signal(symbol, reason)

        price = self._get_last_price(market_data, symbol)

        if action == "buy":
            if positions_full:
                return self.hold_signal(symbol, "持仓数已达上限,不开新仓")
            side = "long"
            confidence = 0.8 if decision.rating == PortfolioRating.BUY else 0.6
            amount = 0.0
            if price and price > 0:
                amount = (self._amount_per_position_usd * ratio) / price
            if amount <= 0:
                return self.hold_signal(symbol, f"{decision.rating.value} 但无可执行数量")
            return self._make_signal(
                action="buy",
                symbol=symbol,
                side=side,
                amount=amount,
                price=None,
                take_profit=decision.price_target,
                stop_loss=None,
                confidence=confidence,
                reason=reason,
                extra={
                    "rating": decision.rating.value,
                    "investment_thesis": decision.investment_thesis,
                    "price_target": decision.price_target,
                    "time_horizon": decision.time_horizon,
                    "position_ratio": ratio,
                },
            )

        # action == "sell":按持仓数量 * 平仓比例
        side = "flat"
        confidence = 0.8 if decision.rating == PortfolioRating.SELL else 0.6
        pos = self._get_position(positions, symbol)
        pos_amount = float(getattr(pos, "amount", 0) or 0) if pos else 0.0
        amount = pos_amount * ratio
        if amount <= 0:
            return self.hold_signal(symbol, f"{decision.rating.value} 但无持仓可平")
        return self._make_signal(
            action="sell",
            symbol=symbol,
            side=side,
            amount=amount,
            price=None,
            take_profit=None,
            stop_loss=None,
            confidence=confidence,
            reason=reason,
            extra={
                "rating": decision.rating.value,
                "investment_thesis": decision.investment_thesis,
                "price_target": decision.price_target,
                "time_horizon": decision.time_horizon,
                "position_ratio": ratio,
            },
        )


__all__ = ["AIAdaptiveStrategy"]
