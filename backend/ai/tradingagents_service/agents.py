"""TradingAgents 多智能体实现。

基于 TradingAgents 架构,使用 DeepSeek 双模型(经 ``ModelRouter`` 路由):
- Analyst(快速):市场 / 情绪 / 新闻分析
- Bull/Bear Researcher(快速):多空辩论
- Research Manager(深度):裁决研究计划
- Trader(快速):转化为交易提案
- Risk Mgmt(快速):风控辩论
- Portfolio Manager(深度):终裁

每个 agent 构造角色专属 system / user prompt,调用 ``ModelRouter.call`` 获取 LLM,
解析结构化输出(经 ``extract_json`` + Pydantic 校验)。所有调用均包裹 try/except,
单个 agent 失败降级为空报告 / 默认 schema,不阻断整条管线。

任务类型映射(与 ``model_router`` 双模型策略对齐):
- Analyst / Bull / Bear / Trader / Risk → ``CORE_DECISION``(V4-Flash 快速)
- Research Manager / Portfolio Manager → ``CORE_ANALYSIS``(V4-Pro 深度)
"""

from __future__ import annotations

import logging
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from ai.agents.llm_provider import LLMResponse, extract_json
from ai.agents.model_router import ModelRouter, TaskType
from ai.tradingagents_service.config import DEFAULT_CONFIG, TradingAgentsConfig
from ai.tradingagents_service.schemas import (
    PortfolioDecision,
    PortfolioRating,
    ResearchPlan,
    TraderAction,
    TraderProposal,
)
from ai.tradingagents_service.tool_adapter import MarketDataBundle

logger = logging.getLogger(__name__)

_T = TypeVar("_T", bound=BaseModel)

# 分析师角色 → 中文职责名(QF-P1-10:新增 fundamentals/onchain)
_ANALYST_LABELS: dict[str, str] = {
    "market": "技术分析师",
    "sentiment": "情绪分析师",
    "news": "新闻分析师",
    "fundamentals": "基本面分析师",
    "onchain": "链上数据分析师",
}


# ---------------- LLM 调用封装 ----------------


async def _call_text(
    router: ModelRouter,
    task_type: TaskType,
    system_prompt: str,
    user_prompt: str,
    config: TradingAgentsConfig,
) -> str:
    """调用 LLM 返回纯文本;失败 / 限流降级返回空串。"""
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]
    try:
        resp: LLMResponse | None = await router.call(
            task_type, messages, max_tokens=config.max_tokens
        )
    except Exception as exc:  # noqa: BLE001 - 单 agent 失败不阻断管线
        logger.warning("[agents] LLM 文本调用失败(task=%s): %s", task_type.value, exc)
        return ""
    if resp is None:
        return ""
    return resp.content or ""


async def _call_json(
    router: ModelRouter,
    task_type: TaskType,
    system_prompt: str,
    user_prompt: str,
    config: TradingAgentsConfig,
    schema_cls: type[_T],
) -> _T | None:
    """调用 LLM 并解析为 ``schema_cls``;任一步失败返回 None。"""
    text = await _call_text(router, task_type, system_prompt, user_prompt, config)
    if not text:
        return None
    try:
        data = extract_json(text)
    except ValueError as exc:
        logger.warning("[agents] JSON 提取失败(task=%s): %s", task_type.value, exc)
        return None
    try:
        return schema_cls.model_validate(data)
    except ValidationError as exc:
        logger.warning("[agents] %s 校验失败: %s", schema_cls.__name__, exc)
        return None


def _truncate(text: str, config: TradingAgentsConfig) -> str:
    """截断过长文本,避免 prompt 膨胀。"""
    if not text:
        return ""
    limit = config.report_truncate_chars
    if len(text) <= limit:
        return text
    return text[:limit] + "...[截断]"


# ---------------- Analyst ----------------


def _analyst_system_prompt(role: str) -> str:
    if role == "market":
        return (
            "你是一名专业的加密货币技术分析师。基于 K 线与技术指标"
            "(MA/EMA/RSI/MACD/布林带/ATR/成交量),判断当前趋势、关键支撑阻力位、"
            "超买超卖状态与可能的反转信号。输出应简洁、聚焦技术面,给出明确的"
            "看多/看空/中性倾向与置信度。不要编造未提供的数据。"
        )
    if role == "sentiment":
        return (
            "你是一名加密货币市场情绪分析师。基于恐惧贪婪指数、社媒与市场情绪指标,"
            "判断当前情绪偏向(贪婪/恐惧)、是否存在 FUD 或 FOMO、情绪与价格的背离。"
            "输出聚焦情绪面,给出看多/看空/中性倾向。数据缺失时如实说明。"
        )
    if role == "news":
        return (
            "你是一名加密货币新闻分析师。基于近期相关新闻与事件,评估其对标的资产"
            "价格的影响(利好/利空/中性)。聚焦催化剂事件、监管动态、项目进展与宏观"
            "联动。数据缺失时如实说明,不要编造新闻。"
        )
    if role == "fundamentals":
        return (
            "你是一名加密货币基本面分析师。基于 24h 行情基本面指标(涨跌幅/波动率/"
            "成交量/价格区间),评估资产流动性、波动特征与交易活跃度。结合知识库"
            "参考判断资产规模与市场地位。输出聚焦基本面,给出看多/看空/中性倾向。"
            "数据缺失时如实说明,不要编造未提供的数据。"
        )
    # onchain
    return (
        "你是一名加密货币链上数据分析师。基于链上指标(gas 价格/活跃地址数)"
        "与鲸鱼转账(大额资金流向/净流入交易所 USD),判断主力资金动向与链上"
        "活跃度。鲸鱼资金流入交易所通常为看跌信号(准备抛售),流出为看涨信号"
        "(囤币)。输出聚焦链上数据,给出看多/看空/中性倾向。数据缺失时如实说明。"
    )


def _analyst_user_prompt(role: str, bundle: MarketDataBundle, config: TradingAgentsConfig) -> str:
    base = (
        f"交易所: {bundle.exchange}\n交易对: {bundle.symbol}\n"
        f"当前价格: {bundle.current_price}\n"
    )
    if role == "market":
        return base + "请基于以下技术数据进行技术分析:\n" + _truncate(
            bundle.market_text, config
        )
    if role == "sentiment":
        return base + "请基于以下情绪数据进行情绪分析:\n" + _truncate(
            bundle.sentiment_text, config
        )
    if role == "news":
        return base + "请基于以下新闻数据进行分析:\n" + _truncate(bundle.news_text, config)
    if role == "fundamentals":
        return base + "请基于以下基本面数据进行分析:\n" + _truncate(
            bundle.fundamentals_text, config
        )
    # onchain
    return base + "请基于以下链上数据进行分析:\n" + _truncate(bundle.onchain_text, config)


async def run_analyst(
    agent_role: str,
    market_data: MarketDataBundle,
    symbol: str,
    llm_client: ModelRouter,
    config: TradingAgentsConfig = DEFAULT_CONFIG,
) -> str:
    """运行单个分析师,返回报告文本(失败降级为空串)。"""
    if agent_role not in _ANALYST_LABELS:
        logger.warning("[agents] 未知分析师角色: %s", agent_role)
        return ""
    system_prompt = _analyst_system_prompt(agent_role)
    user_prompt = _analyst_user_prompt(agent_role, market_data, config)
    text = await _call_text(
        llm_client, TaskType.CORE_DECISION, system_prompt, user_prompt, config
    )
    if not text:
        logger.info("[agents] 分析师 %s 无产出,降级为空报告(%s)", agent_role, symbol)
    return text


# ---------------- Bull / Bear 辩论 ----------------


def _debater_system_prompt(is_bull: bool) -> str:
    if is_bull:
        return (
            "你是多空辩论中的【多方研究员】。你的任务是寻找一切支持看多的论据:"
            "技术信号、情绪改善、资金流入、催化剂事件等。务必有理有据,引用前面"
            "分析师的结论。若空方观点合理,可适度承认并给出反驳。聚焦于论证做多"
            "或维持多头仓位的理由。"
        )
    return (
        "你是多空辩论中的【空方研究员】。你的任务是寻找一切支持看空的论据:"
        "技术破位、情绪过热、资金流出、宏观风险等。务必有理有据,引用前面分析师"
        "的结论。若多方观点合理,可适度承认并给出反驳。聚焦于论证做空或规避风险"
        "的理由。"
    )


def _debater_user_prompt(
    is_bull: bool,
    symbol: str,
    current_price: float,
    reports: dict[str, str],
    opponent_view: str,
    round_idx: int,
    config: TradingAgentsConfig,
) -> str:
    role_name = "多方" if is_bull else "空方"
    opponent_name = "空方" if is_bull else "多方"
    # QF-P1-10:动态枚举所有可用分析师报告(支持 market/sentiment/news/
    # fundamentals/onchain 任意子集),不再硬编码 3 个固定角色。
    _REPORT_LABELS: dict[str, str] = {
        "market": "技术面",
        "sentiment": "情绪面",
        "news": "新闻面",
        "fundamentals": "基本面",
        "onchain": "链上数据",
    }
    parts = [
        f"交易对: {symbol},当前价格: {current_price}",
        f"这是第 {round_idx + 1} 轮辩论,你是【{role_name}】。",
        "=== 前序分析师结论 ===",
    ]
    for role, label in _REPORT_LABELS.items():
        text = reports.get(role)
        if text is None:
            continue  # 未启用的分析师跳过,避免注入"(无)"噪声
        parts.append(f"{label}: {_truncate(text, config)}")
    if opponent_view:
        parts.append(
            f"=== {opponent_name}上一轮观点 ===\n" + _truncate(opponent_view, config)
        )
    parts.append(f"请陈述你本轮的{role_name}论点(如有对方观点则针对性反驳)。")
    return "\n".join(parts)


async def run_bull_bear_debate(
    bull_history: list[str],
    bear_history: list[str],
    reports: dict[str, str],
    llm_client: ModelRouter,
    rounds: int = 1,
    symbol: str = "",
    current_price: float = 0.0,
    config: TradingAgentsConfig = DEFAULT_CONFIG,
) -> tuple[list[str], list[str]]:
    """多空辩论:每轮多方先发言、空方后反驳,历史追加到传入列表。

    Args:
        bull_history / bear_history:既有辩论历史(通常传入空列表),本轮产出追加。
        reports:分析师报告字典 {market/sentiment/news: 文本}。
        rounds:辩论轮数(>=1)。

    Returns:
        更新后的 ``(bull_history, bear_history)``;单轮失败降级为空串追加。
    """
    rounds = max(1, int(rounds))
    for r in range(rounds):
        bull_opp = bear_history[-1] if bear_history else ""
        bull_text = await _call_text(
            llm_client,
            TaskType.CORE_DECISION,
            _debater_system_prompt(True),
            _debater_user_prompt(True, symbol, current_price, reports, bull_opp, r, config),
            config,
        )
        bull_history.append(bull_text)

        bear_text = await _call_text(
            llm_client,
            TaskType.CORE_DECISION,
            _debater_system_prompt(False),
            _debater_user_prompt(False, symbol, current_price, reports, bull_text, r, config),
            config,
        )
        bear_history.append(bear_text)
    return bull_history, bear_history


# ---------------- Research Manager ----------------


_RESEARCH_MANAGER_SCHEMA = (
    '{recommendation: "Buy"|"Overweight"|"Hold"|"Underweight"|"Sell", '
    'rationale: "裁决理由(中文)", strategic_actions: "战略行动建议(中文)"}'
)


def _research_manager_system_prompt() -> str:
    return (
        "你是【研究经理】。综合多空辩论与各方分析师报告,做出研究裁决。"
        "你必须只输出一个 JSON 对象,严格符合以下结构(不要输出任何其他文字):\n"
        + _RESEARCH_MANAGER_SCHEMA
    )


def _research_manager_user_prompt(
    bull_history: list[str],
    bear_history: list[str],
    reports: dict[str, str],
    symbol: str,
    config: TradingAgentsConfig,
) -> str:
    parts = [
        f"交易对: {symbol}",
        "=== 分析师报告 ===",
        f"技术面: {_truncate(reports.get('market', '(无)'), config)}",
        f"情绪面: {_truncate(reports.get('sentiment', '(无)'), config)}",
        f"新闻面: {_truncate(reports.get('news', '(无)'), config)}",
    ]
    if bull_history:
        parts.append("=== 多方最终观点 ===\n" + _truncate(bull_history[-1], config))
    if bear_history:
        parts.append("=== 空方最终观点 ===\n" + _truncate(bear_history[-1], config))
    parts.append("请综合以上信息,输出研究裁决 JSON。")
    return "\n".join(parts)


async def run_research_manager(
    debate_history: tuple[list[str], list[str]] | None,
    reports: dict[str, str],
    llm_client: ModelRouter,
    symbol: str = "",
    config: TradingAgentsConfig = DEFAULT_CONFIG,
) -> ResearchPlan:
    """Research Manager 裁决;失败降级为中性 Hold 计划。"""
    bull_history, bear_history = debate_history or ([], [])
    system_prompt = _research_manager_system_prompt()
    user_prompt = _research_manager_user_prompt(
        bull_history, bear_history, reports, symbol, config
    )
    plan = await _call_json(
        llm_client,
        TaskType.CORE_ANALYSIS,
        system_prompt,
        user_prompt,
        config,
        ResearchPlan,
    )
    if plan is not None:
        return plan
    logger.info("[agents] Research Manager 无有效产出,降级为 Hold(%s)", symbol)
    return ResearchPlan(
        recommendation=PortfolioRating.HOLD,
        rationale="Research Manager 输出无效,降级为中性持有",
        strategic_actions="维持现仓,等待更明确信号",
    )


# ---------------- Trader ----------------


_TRADER_SCHEMA = (
    '{action: "Buy"|"Hold"|"Sell", reasoning: "理由(中文)", '
    'entry_price: 数字或null, stop_loss: 数字或null, position_sizing: "0~1 数字"}'
)


def _trader_system_prompt() -> str:
    return (
        "你是一名纪律严密的加密货币交易员。将研究计划转化为可执行的交易提案。"
        "你必须只输出一个 JSON 对象,严格符合以下结构(不要输出任何其他文字):\n"
        + _TRADER_SCHEMA
        + "\n\n要求:信号矛盾或不确定性高时优先 Hold;entry_price / stop_loss "
        "应基于当前价合理设置(无明确价位时填 null);position_sizing 为 0~1 的"
        "仓位占比(默认 0.1)。"
    )


def _trader_user_prompt(
    research_plan: ResearchPlan,
    reports: dict[str, str],
    symbol: str,
    current_price: float,
    config: TradingAgentsConfig,
) -> str:
    parts = [
        f"交易对: {symbol},当前价格: {current_price}",
        "=== 研究计划 ===",
        f"评级: {research_plan.recommendation.value}",
        f"理由: {research_plan.rationale}",
        f"战略行动: {research_plan.strategic_actions}",
        "=== 分析师报告摘要 ===",
        f"技术面: {_truncate(reports.get('market', '(无)'), config)}",
        f"情绪面: {_truncate(reports.get('sentiment', '(无)'), config)}",
        f"新闻面: {_truncate(reports.get('news', '(无)'), config)}",
    ]
    parts.append("请综合以上信息,输出交易提案 JSON。")
    return "\n".join(parts)


async def run_trader(
    research_plan: ResearchPlan,
    reports: dict[str, str],
    llm_client: ModelRouter,
    symbol: str = "",
    current_price: float = 0.0,
    config: TradingAgentsConfig = DEFAULT_CONFIG,
) -> TraderProposal:
    """Trader 产出交易提案;失败降级为 Hold 提案。"""
    system_prompt = _trader_system_prompt()
    user_prompt = _trader_user_prompt(research_plan, reports, symbol, current_price, config)
    proposal = await _call_json(
        llm_client,
        TaskType.CORE_DECISION,
        system_prompt,
        user_prompt,
        config,
        TraderProposal,
    )
    if proposal is not None:
        return proposal
    logger.info("[agents] Trader 无有效产出,降级为 Hold(%s)", symbol)
    return TraderProposal(
        action=TraderAction.HOLD,
        reasoning="Trader 输出无效,降级为持有",
        position_sizing=0.0,
    )


# ---------------- Risk 辩论 ----------------


def _risk_system_prompt() -> str:
    return (
        "你是一名严格的风险管理经理。审查交易提案的风险敞口:仓位是否过大(相对"
        "资金)、止损是否合理、方向是否与高置信度信号一致、是否过度交易、是否存在"
        "黑天鹅 / 流动性风险。输出一段简短的风险评估意见(中文,非 JSON),明确指出"
        "主要风险点与建议调整(如缩仓位、收紧止损、转为观望)。"
    )


def _risk_user_prompt(
    trader_proposal: TraderProposal,
    research_plan: ResearchPlan,
    symbol: str,
    current_price: float,
    round_idx: int,
    config: TradingAgentsConfig,
) -> str:
    parts = [
        f"交易对: {symbol},当前价格: {current_price}",
        f"这是第 {round_idx + 1} 轮风控审查。",
        "=== 研究评级 ===",
        f"{research_plan.recommendation.value}: {research_plan.rationale}",
        "=== 交易员提案 ===",
        f"动作: {trader_proposal.action.value}",
        f"理由: {trader_proposal.reasoning}",
        f"入场价: {trader_proposal.entry_price}",
        f"止损价: {trader_proposal.stop_loss}",
        f"仓位占比: {trader_proposal.position_sizing}",
    ]
    parts.append("请输出本轮风险评估意见。")
    return "\n".join(parts)


async def run_risk_debate(
    trader_proposal: TraderProposal,
    reports: dict[str, str],
    llm_client: ModelRouter,
    rounds: int = 1,
    research_plan: ResearchPlan | None = None,
    symbol: str = "",
    current_price: float = 0.0,
    config: TradingAgentsConfig = DEFAULT_CONFIG,
) -> list[str]:
    """风控辩论:运行 ``rounds`` 轮风险评估,返回意见文本列表(失败降级为空串)。

    本期为 TradingAgents 三方风控辩论的轻量等效:每轮由一名风控经理基于交易提案
    与研究计划产出风险评估文本,累积为 ``risk_history``。
    """
    rounds = max(1, int(rounds))
    plan = research_plan or ResearchPlan(
        recommendation=PortfolioRating.HOLD, rationale="", strategic_actions=""
    )
    history: list[str] = []
    for r in range(rounds):
        text = await _call_text(
            llm_client,
            TaskType.CORE_DECISION,
            _risk_system_prompt(),
            _risk_user_prompt(
                trader_proposal, plan, symbol, current_price, r, config
            ),
            config,
        )
        history.append(text)
    return history


# ---------------- Portfolio Manager ----------------


_PORTFOLIO_SCHEMA = (
    '{rating: "Buy"|"Overweight"|"Hold"|"Underweight"|"Sell", '
    'executive_summary: "执行摘要(中文)", investment_thesis: "投资逻辑(中文)", '
    'price_target: 数字或null, time_horizon: "short-term"|"medium-term"|"long-term"}'
)


def _portfolio_manager_system_prompt() -> str:
    return (
        "你是【投资组合经理】,对本次决策做最终裁决。综合研究计划、交易员提案、"
        "风控意见与历史决策反思,产出最终投资组合决策。你必须只输出一个 JSON "
        "对象,严格符合以下结构(不要输出任何其他文字):\n"
        + _PORTFOLIO_SCHEMA
        + "\n\n要求:若历史反思显示过往决策偏差较大,应更加审慎;风控意见强烈"
        "警示时倾向于下调评级;price_target 为目标价(无明确判断时填 null)。"
    )


def _portfolio_manager_user_prompt(
    trader_proposal: TraderProposal,
    research_plan: ResearchPlan,
    risk_history: list[str],
    past_reflection: str,
    symbol: str,
    current_price: float,
    config: TradingAgentsConfig,
) -> str:
    parts = [
        f"交易对: {symbol},当前价格: {current_price}",
        "=== 研究计划 ===",
        f"评级: {research_plan.recommendation.value}",
        f"理由: {research_plan.rationale}",
        f"战略行动: {research_plan.strategic_actions}",
        "=== 交易员提案 ===",
        f"动作: {trader_proposal.action.value}",
        f"理由: {trader_proposal.reasoning}",
        f"入场价: {trader_proposal.entry_price}",
        f"止损价: {trader_proposal.stop_loss}",
        f"仓位占比: {trader_proposal.position_sizing}",
    ]
    if risk_history:
        joined = "\n---\n".join(h for h in risk_history if h)
        parts.append("=== 风控意见 ===\n" + _truncate(joined, config))
    if past_reflection:
        parts.append("=== 历史决策反思 ===\n" + _truncate(past_reflection, config))
    parts.append("请综合以上信息,输出最终投资组合决策 JSON。")
    return "\n".join(parts)


async def run_portfolio_manager(
    trader_proposal: TraderProposal,
    research_plan: ResearchPlan,
    risk_history: list[str],
    past_reflection: str,
    llm_client: ModelRouter,
    symbol: str = "",
    current_price: float = 0.0,
    config: TradingAgentsConfig = DEFAULT_CONFIG,
) -> PortfolioDecision:
    """Portfolio Manager 终裁;失败降级为中性 Hold 决策。"""
    system_prompt = _portfolio_manager_system_prompt()
    user_prompt = _portfolio_manager_user_prompt(
        trader_proposal,
        research_plan,
        risk_history,
        past_reflection,
        symbol,
        current_price,
        config,
    )
    decision = await _call_json(
        llm_client,
        TaskType.CORE_ANALYSIS,
        system_prompt,
        user_prompt,
        config,
        PortfolioDecision,
    )
    if decision is not None:
        return decision
    logger.info("[agents] Portfolio Manager 无有效产出,降级为 Hold(%s)", symbol)
    return PortfolioDecision(
        rating=PortfolioRating.HOLD,
        executive_summary="Portfolio Manager 输出无效,降级为中性持有",
        investment_thesis="决策管线降级,建议人工复核",
        price_target=None,
        time_horizon="short-term",
    )


__all__ = [
    "run_analyst",
    "run_bull_bear_debate",
    "run_research_manager",
    "run_trader",
    "run_risk_debate",
    "run_portfolio_manager",
]
