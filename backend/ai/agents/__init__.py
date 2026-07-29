"""AI 智能体子模块:多 Agent 编排、LLM 供应商抽象、决策上下文组装。

导出多智能体 AI 决策引擎的核心类:
- ``TradingAgentsPlugin``:AIEnginePlugin 实现(注册到插件总线);
- ``MultiAgentOrchestrator`` / ``AgentRole`` / ``AgentDecision``:多智能体编排引擎;
- ``DecisionContext`` / ``build_context``:决策上下文与数据组装;
- 各 ``LLMProvider`` 与 ``get_provider``:LLM 供应商抽象层。
"""

from __future__ import annotations

from ai.agents.crypto_context import (
    DecisionContext,
    Kline,
    build_context,
    compute_technical_indicators,
)
from ai.agents.llm_provider import (
    ClaudeProvider,
    CerebrasProvider,
    CloudflareAIProvider,
    CustomLLMProvider,
    DeepSeekProvider,
    GroqProvider,
    LLM7Provider,
    LLMProvider,
    LLMResponse,
    MistralProvider,
    OmniRouteProvider,
    OpenAIProvider,
    QwenProvider,
    SambaNovaProvider,
    ZhipuProvider,
    extract_json,
    get_provider,
)
from ai.agents.orchestrator import (
    AgentDecision,
    AgentMessage,
    AgentRole,
    MultiAgentOrchestrator,
)
from ai.agents.trading_agents_plugin import SUPPORTED_MODELS, TradingAgentsPlugin

__all__ = [
    # 插件
    "TradingAgentsPlugin",
    "SUPPORTED_MODELS",
    # 编排引擎
    "MultiAgentOrchestrator",
    "AgentRole",
    "AgentMessage",
    "AgentDecision",
    # 决策上下文
    "DecisionContext",
    "Kline",
    "build_context",
    "compute_technical_indicators",
    # LLM 供应商
    "LLMProvider",
    "LLMResponse",
    "DeepSeekProvider",
    "QwenProvider",
    "ZhipuProvider",
    "OpenAIProvider",
    "ClaudeProvider",
    "CustomLLMProvider",
    # 免费模型 provider(2026-07-24 集成)
    "GroqProvider",
    "CerebrasProvider",
    "SambaNovaProvider",
    "MistralProvider",
    "LLM7Provider",
    "CloudflareAIProvider",
    "OmniRouteProvider",
    "get_provider",
    "extract_json",
]
