"""TradingAgents 结构化输出 schema。

参考 TradingAgents 的 Pydantic schema,定义多智能体管线各阶段的产出结构。
最终产出 ``PortfolioDecision`` 为对外决策;``rating`` 经 ``rating_to_signal``
映射为交易信号(buy / hold / sell),供下游执行层消费。
"""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field


class PortfolioRating(str, Enum):
    """投资组合评级(5档)。"""

    BUY = "Buy"
    OVERWEIGHT = "Overweight"
    HOLD = "Hold"
    UNDERWEIGHT = "Underweight"
    SELL = "Sell"


class TraderAction(str, Enum):
    """交易员动作(3档)。"""

    BUY = "Buy"
    HOLD = "Hold"
    SELL = "Sell"


class SentimentBand(str, Enum):
    """情绪档位(6档)。"""

    BULLISH = "Bullish"
    MILDLY_BULLISH = "Mildly Bullish"
    NEUTRAL = "Neutral"
    MIXED = "Mixed"
    MILDLY_BEARISH = "Mildly Bearish"
    BEARISH = "Bearish"


class SentimentReport(BaseModel):
    """情绪分析报告。"""

    band: SentimentBand
    score: float = Field(ge=0, le=10)


class ResearchPlan(BaseModel):
    """研究计划(Research Manager 裁决)。"""

    recommendation: PortfolioRating
    rationale: str
    strategic_actions: str


class TraderProposal(BaseModel):
    """交易员提案。"""

    action: TraderAction
    reasoning: str
    entry_price: float | None = None
    stop_loss: float | None = None
    position_sizing: float = Field(default=0.1, ge=0, le=1)


class PortfolioDecision(BaseModel):
    """最终投资组合决策(Portfolio Manager 终裁)。"""

    rating: PortfolioRating
    executive_summary: str
    investment_thesis: str
    price_target: float | None = None
    time_horizon: str = "short-term"


def rating_to_signal(rating: PortfolioRating) -> str:
    """将 ``PortfolioRating`` 映射为下游交易信号。

    - Buy → buy
    - Overweight → buy(小仓位)
    - Hold → hold
    - Underweight → sell(部分)
    - Sell → sell
    """
    if rating in (PortfolioRating.BUY, PortfolioRating.OVERWEIGHT):
        return "buy"
    if rating == PortfolioRating.HOLD:
        return "hold"
    return "sell"


__all__ = [
    "PortfolioRating",
    "TraderAction",
    "SentimentBand",
    "SentimentReport",
    "ResearchPlan",
    "TraderProposal",
    "PortfolioDecision",
    "rating_to_signal",
]
