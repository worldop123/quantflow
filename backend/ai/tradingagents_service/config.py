"""TradingAgents 决策引擎配置。

DeepSeek 双模型策略(V4 显式模型 ID,2026-07-24 旧别名硬性退役):
- deep_think_llm: V4-Pro(deepseek-v4-pro,thinking=enabled),用于 Research Manager / Portfolio Manager 深度推理
- quick_think_llm: V4-Flash(deepseek-v4-flash,thinking=disabled),用于 Analyst / Trader / Risk 快速任务

模型名与 ``model_router`` 的 ``settings.deepseek_pro_model`` / ``deepseek_flash_model``
对齐;此处仅作决策引擎内部默认值,实际调用经 ``ModelRouter`` 路由限流。
依据:参考文档库/deepseek-v4-migration.md。
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class TradingAgentsConfig:
    """决策引擎配置。"""

    # LLM 模型(与 model_router settings 对齐,仅作记录 / 默认值)
    deep_think_model: str = "deepseek-v4-pro"  # V4-Pro
    quick_think_model: str = "deepseek-v4-flash"  # V4-Flash
    # 辩论轮数
    max_debate_rounds: int = 1  # Bull vs Bear 辩论轮数
    max_risk_discuss_rounds: int = 1  # 风控三方辩论轮数
    # 分析师选择(加密管线剔除 fundamentals)
    selected_analysts: tuple[str, ...] = ("market", "sentiment", "news")
    # 资产类型
    asset_type: str = "crypto"
    # 决策记忆
    memory_enabled: bool = True
    memory_max_entries: int = 100
    # 单次 LLM 调用最大生成 token(None=供应商默认)
    max_tokens: int | None = None
    # 历史决策回看条数(供反思)
    memory_history_limit: int = 10
    # 辩论 / 风控上下文截断长度(字符),避免 prompt 膨胀
    report_truncate_chars: int = 1500
    # 内部扩展字段(预留)
    extra: dict = field(default_factory=dict)


DEFAULT_CONFIG = TradingAgentsConfig()


__all__ = ["TradingAgentsConfig", "DEFAULT_CONFIG"]
