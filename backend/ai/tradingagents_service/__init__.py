"""TradingAgents 决策服务包。

基于 TradingAgents 架构(多智能体辩论 / 结构化输出 / 决策记忆反思)自实现的
轻量级多智能体决策引擎,不依赖 TradingAgents pip 包。复用现有 ``model_router``
双模型路由与 ``DecisionLog`` 持久化。
"""

from __future__ import annotations

from ai.tradingagents_service.config import DEFAULT_CONFIG, TradingAgentsConfig
from ai.tradingagents_service.schemas import (
    PortfolioDecision,
    PortfolioRating,
    ResearchPlan,
    SentimentBand,
    SentimentReport,
    TraderAction,
    TraderProposal,
    rating_to_signal,
)

__all__ = [
    "DEFAULT_CONFIG",
    "TradingAgentsConfig",
    "PortfolioDecision",
    "PortfolioRating",
    "ResearchPlan",
    "SentimentBand",
    "SentimentReport",
    "TraderAction",
    "TraderProposal",
    "rating_to_signal",
]
