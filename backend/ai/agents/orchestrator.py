"""多智能体编排引擎。

参考 TradingAgents(TauricResearch/TradingAgents)的架构思路,实现自主的
多智能体协同决策流程,**不依赖 TradingAgents 包安装**,而是通过 ``LLMProvider``
直接调用 LLM API 完成各角色的推理。

决策流程(可按配置跳过部分角色):
1. ``market_analyst``:技术分析(K 线 / MA / RSI / MACD / BOLL / 成交量);
2. ``sentiment_analyst``:情绪面分析(恐惧贪婪指数 / 新闻 / 社媒);
3. ``fundamental_analyst``:基本面 / 链上分析(活跃地址 / 大额转账 / 持仓变化);
4. ``bull_researcher`` vs ``bear_researcher``:基于前三方分析进行多空辩论
   (可配轮数,每轮多方先发言、空方后反驳);
5. ``trader``:综合所有分析与辩论,输出结构化交易决策(买/卖/持有、仓位、止盈止损);
6. ``risk_manager``:审查决策的风险敞口,可否决(转 hold)或调整(缩仓位 / 降置信度)。

每个角色一次独立 LLM 调用,system prompt 定义角色职责。所有中间消息留存于
``AgentDecision.agent_messages``,供落库审计与事后复盘。
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Any, Awaitable

from ai.agents.context_compressor import preprocess_long_text
from ai.agents.crypto_context import DecisionContext, historical_decisions_summary
from ai.agents.llm_provider import ClaudeProvider, LLMProvider, LLMResponse, extract_json
from ai.agents.model_router import ModelRouter, TaskType, estimate_tokens, get_router
from ai.agents.semantic_cache import SemanticCache
from ai.kline_config import resolve_kline_timeframes
from ai.mtf.analyzer import MTFAnalyzer, MTFResult
from common.config import settings
from common.converters import to_float as _to_float_shared
from common.converters import to_positive_float_or_none as _to_pos_float_or_none_shared
from common.latency import STAGE_AI, monitor

logger = logging.getLogger(__name__)

# 交易员结构化决策 JSON schema(用于 prompt 约束)
_TRADER_JSON_SCHEMA = {
    "action": "buy|sell|hold|close",
    "side": "long|short|none",
    "amount": "下单数量(基础币种,数字;hold 时为 0)",
    "price": "限价单价格(数字或 null,null=市价)",
    "take_profit": "止盈价(数字或 null)",
    "stop_loss": "止损价(数字或 null)",
    "leverage": "合约杠杆倍数(1-125的整数;仅futures需要,spot设为null)",
    "confidence": "置信度 0~1(数字)",
    "reason": "决策理由(简短中文)",
}

# 风控审查 JSON schema
_RISK_JSON_SCHEMA = {
    "approved": "是否放行(true/false)",
    "amount_scale": "仓位调整系数 0~1(true 时按此缩放 amount,1=不调整)",
    "confidence_adjustment": "置信度调整量 -0.3~0.3",
    "note": "风控意见(中文)",
}


# ---------------- 角色 / 消息 ----------------


class AgentRole(str, Enum):
    """智能体角色。"""

    market_analyst = "market_analyst"  # 技术分析
    sentiment_analyst = "sentiment_analyst"  # 情绪 / 新闻分析
    fundamental_analyst = "fundamental_analyst"  # 基本面 / 链上分析
    bull_researcher = "bull_researcher"  # 多空辩论 - 多方
    bear_researcher = "bear_researcher"  # 多空辩论 - 空方
    trader = "trader"  # 交易决策
    risk_manager = "risk_manager"  # 风控审查


@dataclass
class AgentMessage:
    """单个智能体的中间产出消息(留存审计)。"""

    role: AgentRole
    content: str
    timestamp: datetime = field(default_factory=lambda: datetime.now(tz=timezone.utc))
    latency_ms: int = 0
    tokens: int = 0
    model: str = ""  # 实际使用的模型名(回显值)


@dataclass
class AgentDecision:
    """多智能体编排引擎的最终决策产出。

    由 ``TradingAgentsPlugin`` 转换为标准 ``Decision``。除标准决策字段外,
    保留 ``agent_messages``(各角色中间产出)、风控审查结果与累计 token / 延迟。
    """

    action: str  # buy / sell / hold / close
    symbol: str
    side: str  # long / short / none
    amount: float = 0.0
    price: float | None = None
    take_profit: float | None = None
    stop_loss: float | None = None
    leverage: int | None = None  # AI动态杠杆(仅futures;1-125)
    confidence: float = 0.0
    reason: str = ""
    model: str = ""
    latency_ms: int = 0
    token_usage: int = 0
    agent_messages: list[AgentMessage] = field(default_factory=list)
    risk_approved: bool = True
    risk_note: str = ""


# ---------------- 编排引擎 ----------------


class MultiAgentOrchestrator:
    """多智能体协同决策编排引擎。

    Args:
        llm_provider: LLM 供应商实例(由 ``get_provider`` 创建),作为 CORE DeepSeek provider
            (向后兼容)。
        model: 使用的模型名(如 ``deepseek-v4-flash``)。
        config: 编排配置,可含:
            - ``debate_rounds``:多空辩论轮数(默认取 ``settings.agent_debate_rounds``);
            - ``temperature``:采样温度(默认取 ``settings.llm_temperature``);
            - ``enabled_roles``:启用的角色名列表(默认全部),用于跳过部分角色;
            - ``max_tokens``:单次调用最大生成 token 数。
        router: ``ModelRouter`` 单例;默认 ``None`` 时自动创建。用于:
            核心 DeepSeek 限流(``acquire_core``)+ 辅助任务路由(长文本预摘要)+
            指标记录。为 ``None`` 时退化为直接调用 ``self._provider``(不接入路由/缓存)。
    """

    def __init__(
        self,
        llm_provider: LLMProvider,
        model: str,
        config: dict[str, Any] | None = None,
        router: ModelRouter | None = None,
    ) -> None:
        self._provider = llm_provider
        self._model = model
        config = config or {}
        self._debate_rounds = int(config.get("debate_rounds", settings.agent_debate_rounds))
        self._temperature = float(config.get("temperature", settings.llm_temperature))
        # 2026-07-27:默认 max_tokens=2048(此前 None 让 DeepSeek 默认 4096+,
        # 4-5 轮串行调用 = 80-110s/决策,远超实时交易要求)。
        # 2048 足以覆盖结构化 JSON 决策 + 分析摘要,生成时间约降 50%。
        self._max_tokens = config.get("max_tokens") or 2048
        # 多模型路由单例(默认自动创建);为 None 时退化为不接入路由/缓存
        self._router: ModelRouter | None = router if router is not None else get_router()
        # 语义缓存(仅对分析师/辩论角色生效;trader/risk 不缓存)
        self._cache: SemanticCache | None = (
            SemanticCache() if settings.semantic_cache_enabled else None
        )
        # 启用角色(默认全部);支持配置跳过(如只用技术分析)
        enabled = config.get("enabled_roles")
        if enabled:
            self._enabled_roles: set[AgentRole] = {
                AgentRole(r) if not isinstance(r, AgentRole) else r for r in enabled
            }
        else:
            self._enabled_roles = set(AgentRole)

    async def run(self, context: DecisionContext) -> AgentDecision:
        """执行完整多智能体决策流程,返回 ``AgentDecision``。

        全程延迟通过 ``monitor.track(STAGE_AI)`` 记录,
        供 ``trading_latency_seconds`` 直方图与 200ms 阈值告警消费。
        """
        async with monitor.track(STAGE_AI):
            return await self._run_impl(context)

    async def _run_impl(self, context: DecisionContext) -> AgentDecision:
        """``run`` 的实际实现(分离以包裹延迟监控,逻辑不变)。"""
        agent_messages: list[AgentMessage] = []
        total_tokens = 0
        total_latency = 0

        # ---- 多周期 MTF 分析:决策前注入共振评分 ----
        # 基于交易员配置的 kline_timeframes 加载多周期 K 线并分析;
        # 单周期模式下(仅一个 timeframe)仍会计算指标,但共振分趋向中性。
        mtf_result = await self._analyze_mtf(context)
        if mtf_result is not None:
            context.mtf_analysis = mtf_result.to_dict()

        # ---- 低质量数据降级:K 线质量评分 < 阈值时转 hold ----
        # 不阻断决策流程,但交易员角色会收到低质量标记,倾向于保守(hold)。
        if context.is_low_quality:
            logger.info(
                "[orchestrator] K 线低质量(score=%s),决策将降级处理 %s",
                context.data_quality.get("score"),
                context.symbol,
            )

        # ---- Solo-016 S-7:数据整理模型(agnes 默认)----
        # 在分析师阶段前,用 admin 配置的数据整理模型整理/摘要市场+新闻+链上数据,
        # 产出结构化简报写入 context.data_quality["prepared_brief"],供各分析师复用。
        # 失败/禁用时静默跳过(不阻断决策流程),分析师仍用原始数据。
        if settings.data_preparation_enabled and self._router is not None:
            try:
                await self._prepare_data_with_llm(context)
            except Exception as prep_exc:  # noqa: BLE001 - 整理失败不阻断决策
                logger.warning(
                    "[orchestrator] 数据整理模型失败 %s,跳过(用原始数据): %s",
                    settings.data_preparation_provider, prep_exc,
                )

        # ---- 分析师阶段(优化:三分析师并行 gather)----
        analyses: dict[str, str] = {}

        # 情绪分析预处理须先执行(修改 context 的 news/sentiment 数据),
        # 与 market/fundamental 无数据依赖,预处理完成后再并行三分析师
        if AgentRole.sentiment_analyst in self._enabled_roles:
            # 辅助预处理:对 news_data / sentiment_data 中的长文本用免费模型预摘要
            # (免费模型不可用时本地截断),绝不调 DeepSeek。在情绪分析前执行。
            await self._preprocess_sentiment_input(context)

        # 构建启用的分析师协程列表(三分析师互相独立,无数据依赖)
        analyst_tasks: list[tuple[AgentRole, str, Awaitable[Any]]] = []
        if AgentRole.market_analyst in self._enabled_roles:
            analyst_tasks.append((
                AgentRole.market_analyst, "technical",
                self._call_analyst(AgentRole.market_analyst, context),
            ))
        if AgentRole.sentiment_analyst in self._enabled_roles:
            analyst_tasks.append((
                AgentRole.sentiment_analyst, "sentiment",
                self._call_analyst(AgentRole.sentiment_analyst, context),
            ))
        if AgentRole.fundamental_analyst in self._enabled_roles:
            analyst_tasks.append((
                AgentRole.fundamental_analyst, "fundamental",
                self._call_analyst(AgentRole.fundamental_analyst, context),
            ))

        # 并行执行:三分析师同时调用 LLM,延迟取最慢者而非三者之和
        if analyst_tasks:
            results = await asyncio.gather(*(t[2] for t in analyst_tasks))
            for (role, key, _), resp in zip(analyst_tasks, results):
                analyses[key] = resp.content
                self._record(agent_messages, role, resp)
                total_tokens += resp.usage.get("total_tokens", 0)
                total_latency += resp.latency_ms

        # ---- 多空辩论阶段 ----
        bull_views: list[str] = []
        bear_views: list[str] = []
        debate_enabled = (
            AgentRole.bull_researcher in self._enabled_roles
            and AgentRole.bear_researcher in self._enabled_roles
        )
        if debate_enabled:
            rounds = max(1, self._debate_rounds)
            for r in range(rounds):
                # 多方先发言:首轮仅基于分析,后续轮可反驳空方上一轮观点
                bull_opp = bear_views[-1] if bear_views else ""
                bull_resp = await self._call_debater(
                    AgentRole.bull_researcher, context, analyses, bull_opp, round_idx=r
                )
                bull_views.append(bull_resp.content)
                self._record(agent_messages, AgentRole.bull_researcher, bull_resp)
                total_tokens += bull_resp.usage.get("total_tokens", 0)
                total_latency += bull_resp.latency_ms

                # 空方后发言:基于分析 + 多方本轮观点
                bear_resp = await self._call_debater(
                    AgentRole.bear_researcher,
                    context,
                    analyses,
                    bull_resp.content,
                    round_idx=r,
                )
                bear_views.append(bear_resp.content)
                self._record(agent_messages, AgentRole.bear_researcher, bear_resp)
                total_tokens += bear_resp.usage.get("total_tokens", 0)
                total_latency += bear_resp.latency_ms

        # ---- 交易员决策阶段 ----
        if AgentRole.trader not in self._enabled_roles:
            # 未启用交易员:无法产出决策,回退 hold
            return AgentDecision(
                action="hold",
                symbol=context.symbol,
                side="none",
                reason="未启用 trader 角色,无法产出交易决策",
                model=self._model,
                latency_ms=total_latency,
                token_usage=total_tokens,
                agent_messages=agent_messages,
            )

        trader_resp = await self._call_trader(
            context, analyses, bull_views[-1] if bull_views else "",
            bear_views[-1] if bear_views else "",
        )
        self._record(agent_messages, AgentRole.trader, trader_resp)
        total_tokens += trader_resp.usage.get("total_tokens", 0)
        total_latency += trader_resp.latency_ms

        decision = self._parse_trader_decision(trader_resp, context.symbol, context)

        # ---- 多周期共振评分加权:共振分作为决策置信度加权因子 ----
        # 共振分高 → 多周期方向一致 → 提升 confidence;共振分低 → 压低 confidence。
        # 低质量数据时额外压低 confidence,促使下游风控更保守。
        decision = self._apply_mtf_weighting(decision, context)

        # ---- 风控审查阶段 ----
        # 2026-07-28 v5: 模拟盘跳过风控审查(skip_risk_review=True 或 enabled_roles 排除 risk_manager)
        skip_risk = context.trader_config.get("skip_risk_review", False)
        if not skip_risk and AgentRole.risk_manager in self._enabled_roles:
            risk_resp = await self._call_risk_manager(context, decision)
            self._record(agent_messages, AgentRole.risk_manager, risk_resp)
            total_tokens += risk_resp.usage.get("total_tokens", 0)
            total_latency += risk_resp.latency_ms
            decision = self._apply_risk_review(decision, risk_resp)
        elif skip_risk:
            logger.info("[orchestrator] 模拟盘跳过风控审查(skip_risk_review=True)")

        # 保留实际核心模型名(trader 输出回显值);未设置时回退配置模型名
        decision.model = decision.model or self._model
        decision.latency_ms = total_latency
        decision.token_usage = total_tokens
        decision.agent_messages = agent_messages
        return decision

    # ---------------- 多周期 MTF 分析 ----------------

    async def _analyze_mtf(self, context: DecisionContext) -> MTFResult | None:
        """对多周期 K 线执行 MTF 分析,返回 ``MTFResult``。

        从交易员配置读取 ``kline_timeframes`` 周期组合(默认仅当前 ``timeframe``);
        各周期 K 线从 ``KlineRecord`` 表加载并清洗(复用 ``build_context`` 的清洗路径)
        后交给 ``MTFAnalyzer``。

        单周期模式(仅一个 timeframe)下仍会计算指标,但共振分趋向中性 50;
        多周期模式下共振分反映跨周期一致性。

        任何异常不阻断:失败时返回 None,决策继续(无 MTF 加权)。
        """
        trader_config = context.trader_config or {}
        timeframes_raw = trader_config.get("kline_timeframes")
        # 2026-07-27:用 resolve_kline_timeframes 展开 auto/all 特殊模式。
        # 此前用 resolve_timeframes 不展开 → ["auto"] 被当普通周期去拉 K 线 →
        # _load_klines 拿不到 "auto" 周期数据 → MTF 分析静默失败。
        # 无 kline_timeframes 时回退 trader.timeframe(MTF 退化为单周期指标)。
        if timeframes_raw:
            timeframes = resolve_kline_timeframes(timeframes_raw)
        else:
            timeframes = [str(trader_config.get("timeframe", "1h"))]
        if not timeframes:
            return None

        # 收集各周期 K 线:优先用 context 已加载的 K 线(主周期),其他周期即时加载
        per_tf_klines: dict[str, Any] = {}
        primary_tf = str(trader_config.get("timeframe", "1h"))
        if primary_tf in timeframes and context.klines:
            per_tf_klines[primary_tf] = context.klines_as_lists()

        # 加载其他周期 K 线(仅当未在 context 中)
        missing_tfs = [tf for tf in timeframes if tf not in per_tf_klines]
        if missing_tfs:
            try:
                from ai.agents.crypto_context import _load_klines, _clean_klines

                kline_limit = int(trader_config.get("kline_limit", 200))
                for tf in missing_tfs:
                    raw = await _load_klines(
                        context.exchange, context.symbol, tf, kline_limit
                    )
                    if not raw:
                        continue
                    # 复用清洗管线保证多周期数据质量一致
                    cleaned = _clean_klines(raw)
                    per_tf_klines[tf] = cleaned.klines_as_lists() if cleaned.klines else []
            except Exception as exc:  # noqa: BLE001
                logger.debug("[orchestrator] MTF 多周期 K 线加载失败: %s", exc)

        if not per_tf_klines:
            return None

        try:
            analyzer = MTFAnalyzer(timeframes=timeframes)
            return analyzer.analyze(per_tf_klines)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[orchestrator] MTF 分析失败,跳过共振加权: %s", exc)
            return None

    def _apply_mtf_weighting(
        self, decision: AgentDecision, context: DecisionContext
    ) -> AgentDecision:
        """应用多周期共振评分与数据质量加权到决策 confidence。

        2026-07-28 修复:此前 confidence *= (composite_resonance / 100) 线性压低,
        共振分 62(中性)→ confidence 降 38%,导致所有决策置信度被压到 0.3-0.4,
        AI 倾向 HOLD。现改为温和映射:
        - 共振分 >= 70:不压低(weight=1.0)
        - 共振分 50-70:轻微压低(weight=0.8-1.0)
        - 共振分 < 50:显著压低(weight=0.5-0.8)
        - 低质量数据:额外 ×0.7(非 0.5)
        - 方向不一致:额外 ×0.8(非 0.7)

        Args:
            decision: 交易员产出的原始决策;
            context: 决策上下文(含 mtf_analysis / data_quality)。

        Returns:
            调整 confidence 后的决策(其他字段不变)。
        """
        mtf = context.mtf_analysis or {}
        composite = float(mtf.get("composite_resonance", 50.0))

        # 2026-07-28:温和映射,避免中性共振分过度压低置信度
        if composite >= 70:
            weight = 1.0
        elif composite >= 50:
            # 50→0.8, 70→1.0 线性插值
            weight = 0.8 + (composite - 50) / 20.0 * 0.2
        else:
            # 0→0.5, 50→0.8 线性插值
            weight = 0.5 + composite / 50.0 * 0.3
        weight = max(0.5, min(1.0, weight))

        # 低质量数据额外压低
        if context.is_low_quality:
            weight *= 0.7

        # 方向偏置:共振方向与决策方向不一致时压低
        bias = mtf.get("direction_bias", "neutral")
        if bias == "bullish" and decision.action == "sell":
            weight *= 0.8
        elif bias == "bearish" and decision.action == "buy":
            weight *= 0.8

        original_conf = decision.confidence
        decision.confidence = max(0.0, min(1.0, original_conf * weight))
        if weight < 1.0:
            decision.reason = (
                f"{decision.reason} | [MTF] 共振={composite:.0f} "
                f"方向={bias} 质量={'低' if context.is_low_quality else '正常'} "
                f"conf {original_conf:.2f}→{decision.confidence:.2f}"
            )
        return decision

    # ---------------- 角色调用 ----------------

    async def _call_analyst(
        self, role: AgentRole, context: DecisionContext
    ) -> LLMResponse:
        """调用分析师角色(技术 / 情绪 / 基本面)。"""
        system_prompt = self._analyst_system_prompt(role)
        user_prompt = self._analyst_user_prompt(role, context)
        return await self._call_llm(role, system_prompt, user_prompt)

    async def _call_debater(
        self,
        role: AgentRole,
        context: DecisionContext,
        analyses: dict[str, str],
        opponent_view: str,
        round_idx: int,
    ) -> LLMResponse:
        """调用多空辩论角色。"""
        is_bull = role == AgentRole.bull_researcher
        system_prompt = self._debater_system_prompt(is_bull)
        user_prompt = self._debater_user_prompt(
            context, analyses, opponent_view, round_idx, is_bull
        )
        return await self._call_llm(role, system_prompt, user_prompt)

    async def _call_trader(
        self,
        context: DecisionContext,
        analyses: dict[str, str],
        bull_view: str,
        bear_view: str,
    ) -> LLMResponse:
        """调用交易员角色,输出结构化 JSON 决策。"""
        system_prompt = self._trader_system_prompt(context)
        user_prompt = self._trader_user_prompt(context, analyses, bull_view, bear_view)
        return await self._call_llm(
            AgentRole.trader, system_prompt, user_prompt, json_mode=True
        )

    async def _call_risk_manager(
        self, context: DecisionContext, decision: AgentDecision
    ) -> LLMResponse:
        """调用风控审查角色,输出结构化 JSON 审查结果。"""
        system_prompt = self._risk_system_prompt()
        user_prompt = self._risk_user_prompt(context, decision)
        return await self._call_llm(
            AgentRole.risk_manager, system_prompt, user_prompt, json_mode=True
        )

    async def _call_llm(
        self,
        role: AgentRole,
        system_prompt: str,
        user_prompt: str,
        *,
        json_mode: bool = False,
    ) -> LLMResponse:
        """统一的 LLM 调用封装(接入路由限流 + 语义缓存 + 指标)。

        核心角色强制走 DeepSeek(``self._provider``):
        - 分析师 / 辩论(market/sentiment/fundamental/bull/bear)→ ``CORE_ANALYSIS``:
          命中语义缓存直接返回(仅相同上下文);调用后写缓存。
        - 交易员 / 风控(trader / risk)→ ``CORE_DECISION``:不缓存(实时性高)。
        调用前经 ``router.acquire_core`` 排队等待 DeepSeek 限流(不降级);
        调用后记录指标。核心调用失败抛错(核心不可降级)。

        json_mode 时,对支持 response_format 的供应商(非 Claude)启用 JSON 模式;
        Claude 由 prompt 约束并通过 ``extract_json`` 解析。
        """
        task_type = self._role_task_type(role)
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        response_format: dict[str, Any] | None = None
        if json_mode and not isinstance(self._provider, ClaudeProvider):
            response_format = {"type": "json_object"}

        # 语义缓存命中(仅分析师 / 辩论角色,trader / risk 不缓存)
        if self._cache is not None and task_type == TaskType.CORE_ANALYSIS:
            try:
                cached = await self._cache.get(task_type, system_prompt, user_prompt)
            except Exception as exc:  # noqa: BLE001 - 缓存异常不阻断决策
                logger.debug("[orchestrator] 缓存读取异常: %s", exc)
                cached = None
            if cached is not None:
                logger.debug("[orchestrator] 角色 %s 命中语义缓存", role.value)
                return cached

        # 核心 DeepSeek 限流(阻塞排队,不降级)
        if self._router is not None:
            await self._router.acquire_core(estimate_tokens(messages))

        try:
            # 2026-07-27:禁用 DeepSeek V4 thinking 模式(内部推理)。
            # 此前未传 thinking 参数,V4 默认启用 thinking,每轮 LLM 调用多花 20-30s
            # 在内部推理上;4-5 轮串行 = 80-110s/决策,远超实时交易要求。
            # 禁用后每轮约 5-10s,总决策时间降至 25-40s。
            # 交易决策是结构化 JSON 输出,无需冗长内部推理(prompt 已含充分上下文)。
            resp = await self._provider.chat(
                messages,
                self._model,
                self._temperature,
                max_tokens=self._max_tokens,
                response_format=response_format,
                thinking={"type": "disabled"},
            )
        except Exception:
            if self._router is not None:
                self._router.metrics.update(
                    model=self._model,
                    task_type=task_type.value,
                    status="fail",
                )
            logger.exception("[orchestrator] 角色 %s LLM 调用失败", role.value)
            raise

        # 记录指标
        if self._router is not None:
            self._router.metrics.update(
                model=resp.model,
                task_type=task_type.value,
                status="success",
                usage=resp.usage,
                latency_ms=resp.latency_ms,
            )

        # 写缓存(仅分析师 / 辩论)
        if self._cache is not None and task_type == TaskType.CORE_ANALYSIS:
            try:
                await self._cache.set(task_type, system_prompt, user_prompt, resp)
            except Exception as exc:  # noqa: BLE001 - 缓存异常不阻断决策
                logger.debug("[orchestrator] 缓存写入异常: %s", exc)
        return resp

    # ---------------- 路由辅助 ----------------

    @staticmethod
    def _role_task_type(role: AgentRole) -> TaskType:
        """角色 → 任务类型。trader / risk 为核心决策,其余为核心分析。"""
        if role in (AgentRole.trader, AgentRole.risk_manager):
            return TaskType.CORE_DECISION
        return TaskType.CORE_ANALYSIS

    async def _prepare_data_with_llm(self, context: DecisionContext) -> None:
        """Solo-016 S-7:用数据整理模型(agnes 默认)整理市场+新闻+链上数据为结构化简报。

        流程:
        1. 汇总 context 中的 K 线摘要、技术指标、新闻标题、链上数据、情绪指数;
        2. 调用 ``TaskType.AUX_DATA_PREPARATION`` 路由到的模型(默认 agnes,
           admin 可配)生成结构化简报(JSON:市场快照 / 关键事件 / 风险提示 / 建议关注点);
        3. 把简报写入 ``context.data_quality["prepared_brief"]``,供各分析师 prompt 引用;
        4. 整理失败时静默跳过(不阻断决策),分析师仍用原始数据。

        绝不调 DeepSeek——仅路由到 admin 配置的数据整理模型(免费 AUX)。
        """
        if self._router is None:
            return
        # 组装待整理的原始数据(控制 token,避免超长)
        klines = context.klines[-60:]  # 最近 60 根 K 线
        kline_brief = (
            f"最近 {len(klines)} 根 K 线:"
            f"开={klines[0].open:.4f} ~ 末={klines[-1].close:.4f}"
            f" 最高={max(k.high for k in klines):.4f}"
            f" 最低={min(k.low for k in klines):.4f}"
            if klines else "无 K 线数据"
        )
        news_titles = [
            n.get("title") or n.get("headline") or ""
            for n in (context.news_data or [])[:10]
            if isinstance(n, dict)
        ]
        news_titles = [t for t in news_titles if t][:10]
        sentiment_brief = ""
        sd = context.sentiment_data or {}
        if isinstance(sd, dict):
            fgi = sd.get("fear_greed") or sd.get("fear_greed_index")
            sentiment_brief = f"恐惧贪婪指数={fgi}" if fgi else ""
        onchain_brief = ""
        od = context.onchain_data or {}
        if isinstance(od, dict) and od:
            onchain_brief = json.dumps(od, ensure_ascii=False, default=str)[:500]

        indicators_brief = ""
        ti = context.technical_indicators or {}
        if isinstance(ti, dict) and ti:
            indicators_brief = json.dumps(ti, ensure_ascii=False, default=str)[:600]

        user_prompt = (
            f"请整理以下交易数据为结构化简报,用于辅助 AI 交易决策。\n\n"
            f"【交易对】{context.symbol} @ {context.exchange} ({context.trade_type})\n"
            f"【当前价格】{context.current_price}\n"
            f"【K 线摘要】{kline_brief}\n"
            f"【技术指标】{indicators_brief or '无'}\n"
            f"【新闻标题】{(' | '.join(news_titles)) if news_titles else '无'}\n"
            f"【情绪指数】{sentiment_brief or '无'}\n"
            f"【链上数据】{onchain_brief or '无'}\n\n"
            f"请输出 JSON,字段:\n"
            f'- market_snapshot: 一句话市场状态总结\n'
            f'- key_events: 关键事件列表(最多 3 条)\n'
            f'- risk_alerts: 风险提示列表(最多 3 条)\n'
            f'- focus_points: 建议关注点列表(最多 3 条)\n'
            f'只输出 JSON,不要额外解释。'
        )
        system_prompt = (
            "你是量化交易数据整理助手。把杂乱的市场数据整理为简洁、结构化的简报,"
            "供下游 AI 交易决策模型使用。保持客观、数据驱动、不给出交易建议。"
        )
        try:
            resp = await self._router.call(
                TaskType.AUX_DATA_PREPARATION,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0.2,
                max_tokens=800,
            )
            brief_text = (resp.content or "").strip() if hasattr(resp, "content") else ""
            if brief_text:
                # 尝试解析 JSON,失败则保留原文
                try:
                    brief_data = json.loads(brief_text)
                except (json.JSONDecodeError, ValueError):
                    brief_data = {"raw": brief_text[:800]}
                context.data_quality["prepared_brief"] = brief_data
                logger.info(
                    "[orchestrator] 数据整理完成 %s provider=%s brief_keys=%s",
                    context.symbol,
                    settings.data_preparation_provider,
                    list(brief_data.keys()) if isinstance(brief_data, dict) else "raw",
                )
        except Exception:  # noqa: BLE001 - 路由层已处理错误,这里仅兜底
            raise

    async def _preprocess_sentiment_input(self, context: DecisionContext) -> None:
        """对 ``news_data`` / ``sentiment_data`` 中的长文本用免费模型预摘要。

        免费模型不可用时本地截断(取前 2000 字符 + ``...[截断]``)。
        **绝不调 DeepSeek**——仅路由到 ``AUX_SUMMARY`` 免费模型。
        在 sentiment_analyst 调用前执行,就地修改 context。
        """
        if self._router is None:
            return
        # news_data: list[dict],可能含 content / summary / text / body 长字段
        for item in context.news_data:
            if not isinstance(item, dict):
                continue
            for field_name in ("content", "summary", "text", "body"):
                val = item.get(field_name)
                if isinstance(val, str) and len(val) > 2000:
                    item[field_name] = await preprocess_long_text(
                        val, max_chars=2000, router=self._router
                    )
        # sentiment_data: dict,可能含长文本字段或嵌套新闻 / 社媒列表
        sent = context.sentiment_data
        if isinstance(sent, dict):
            for k, v in list(sent.items()):
                if isinstance(v, str) and len(v) > 2000:
                    sent[k] = await preprocess_long_text(
                        v, max_chars=2000, router=self._router
                    )
                elif isinstance(v, list):
                    for sub in v:
                        if not isinstance(sub, dict):
                            continue
                        for f2 in ("content", "summary", "text", "body"):
                            val = sub.get(f2)
                            if isinstance(val, str) and len(val) > 2000:
                                sub[f2] = await preprocess_long_text(
                                    val, max_chars=2000, router=self._router
                                )

    # ---------------- 结果解析 ----------------

    def _parse_trader_decision(
        self, resp: LLMResponse, symbol: str, context: DecisionContext | None = None
    ) -> AgentDecision:
        """解析交易员输出的 JSON 决策(容错)。"""
        try:
            data = extract_json(resp.content)
        except ValueError as exc:
            logger.warning("[orchestrator] 交易员输出解析失败,回退 hold: %s", exc)
            return AgentDecision(
                action="hold",
                symbol=symbol,
                side="none",
                reason=f"交易员输出解析失败: {exc}",
                model=resp.model,
            )
        if not isinstance(data, dict):
            return AgentDecision(
                action="hold",
                symbol=symbol,
                side="none",
                reason="交易员输出非 JSON 对象",
                model=resp.model,
            )

        action = str(data.get("action", "hold")).lower().strip()
        if action not in ("buy", "sell", "hold", "close"):
            action = "hold"
        side = str(data.get("side", "none")).lower().strip()
        if side not in ("long", "short", "none"):
            side = "none" if action == "hold" else "long"

        amount = self._to_float(data.get("amount"), 0.0)
        if amount < 0:
            amount = 0.0
        confidence = self._to_float(data.get("confidence"), 0.0)
        confidence = max(0.0, min(1.0, confidence))

        # AI动态杠杆:仅合约决策时解析,限制1-125倍
        # 2026-07-27:双重防护 — 同时钳制到用户配置的 leverage_limit 上限
        # (AI prompt 已被告知上限,但 LLM 可能不遵守,引擎层强制钳制)
        leverage_raw = data.get("leverage")
        leverage: int | None = None
        if leverage_raw is not None:
            try:
                leverage = int(float(leverage_raw))
                leverage = max(1, min(125, leverage))
            except (ValueError, TypeError):
                leverage = None

        # 钳制到 trader_config.leverage_limit(用户配置的杠杆上限)
        # context 可能为 None(向后兼容旧调用方),缺失时跳过钳制
        if leverage is not None and context is not None:
            trader_cfg = getattr(context, "trader_config", None) or {}
            lev_limit_raw = (
                trader_cfg.get("leverage_limit")
                or trader_cfg.get("leverage")
            )
            if lev_limit_raw is not None:
                try:
                    lev_limit = int(float(lev_limit_raw))
                    if lev_limit > 0 and leverage > lev_limit:
                        logger.info(
                            "[orchestrator] AI 杠杆 %dx 超过 leverage_limit=%dx,"
                            "钳制到 %dx(symbol=%s)",
                            leverage, lev_limit, lev_limit, symbol,
                        )
                        leverage = lev_limit
                except (ValueError, TypeError):
                    pass

        return AgentDecision(
            action=action,
            symbol=str(data.get("symbol", symbol)),
            side=side,
            amount=amount,
            price=self._to_float_or_none(data.get("price")),
            take_profit=self._to_float_or_none(data.get("take_profit")),
            stop_loss=self._to_float_or_none(data.get("stop_loss")),
            leverage=leverage,
            confidence=confidence,
            reason=str(data.get("reason", ""))[:1000],
            model=resp.model,
        )

    def _apply_risk_review(
        self, decision: AgentDecision, resp: LLMResponse
    ) -> AgentDecision:
        """应用风控审查结果:否决转 hold,或调整仓位 / 置信度。"""
        try:
            data = extract_json(resp.content)
        except ValueError as exc:
            logger.warning("[orchestrator] 风控输出解析失败,维持原决策: %s", exc)
            decision.risk_note = f"风控输出解析失败,维持原决策: {exc}"
            return decision
        if not isinstance(data, dict):
            decision.risk_note = "风控输出非 JSON 对象,维持原决策"
            return decision

        approved = bool(data.get("approved", True))
        note = str(data.get("note", ""))[:500]
        decision.risk_approved = approved
        decision.risk_note = note

        if not approved:
            # 风控否决:转为 hold,保留原决策信息供审计
            logger.info("[orchestrator] 风控否决决策: %s", note)
            decision.reason = f"[风控否决] {note} | 原决策: {decision.reason}"
            decision.action = "hold"
            decision.side = "none"
            decision.amount = 0.0
            return decision

        # 放行但可调整仓位 / 置信度
        amount_scale = self._to_float(data.get("amount_scale"), 1.0)
        amount_scale = max(0.0, min(1.0, amount_scale))
        if amount_scale < 1.0:
            decision.amount = round(decision.amount * amount_scale, 8)
        conf_adj = self._to_float(data.get("confidence_adjustment"), 0.0)
        conf_adj = max(-0.3, min(0.3, conf_adj))
        decision.confidence = max(0.0, min(1.0, decision.confidence + conf_adj))
        if note:
            decision.reason = f"{decision.reason} | [风控] {note}"
        return decision

    # ---------------- Prompt 构造 ----------------

    def _analyst_system_prompt(self, role: AgentRole) -> str:
        if role == AgentRole.market_analyst:
            return (
                "你是一名专业的加密货币技术分析师。基于提供的 K 线与技术指标"
                "(MA/EMA/RSI/MACD/布林带/ATR/成交量),判断当前趋势、关键支撑阻力位、"
                "超买超卖状态与可能的反转信号。输出应 concise、聚焦技术面,给出明确的"
                "看多/看空/中性倾向与置信度。不要编造未提供的数据。"
            )
        if role == AgentRole.sentiment_analyst:
            return (
                "你是一名加密货币市场情绪分析师。基于恐惧贪婪指数、新闻与社媒情绪数据,"
                "判断当前市场情绪偏向(贪婪/恐惧)、是否存在 FUD 或 FOMO、情绪与价格的"
                "背离。输出聚焦情绪面,给出看多/看空/中性倾向。数据缺失时如实说明。"
            )
        return (
            "你是一名加密货币基本面与链上数据分析师。基于链上指标(活跃地址、大额转账、"
            "持仓变化、交易所流入流出等)与项目基本面,评估资产的中长期价值与供需格局。"
            "输出聚焦基本面,给出看多/看空/中性倾向。链上数据缺失时如实说明。"
        )

    def _analyst_user_prompt(
        self, role: AgentRole, context: DecisionContext
    ) -> str:
        base = (
            f"交易所: {context.exchange}\n交易对: {context.symbol}\n"
            f"交易类型: {context.trade_type}\n当前价格: {context.current_price}\n"
        )
        if role == AgentRole.market_analyst:
            # 取最近 N 根 K 线摘要 + 全量技术指标
            recent = context.klines_as_lists()[-30:]
            payload = {
                "current_price": context.current_price,
                "recent_klines_ohlcv": recent,
                "technical_indicators": context.technical_indicators,
            }
            return base + "请基于以下技术数据进行技术分析:\n" + _safe_json(payload)
        if role == AgentRole.sentiment_analyst:
            payload = {
                "sentiment": context.sentiment_data,
                "news": context.news_data,
            }
            return base + "请基于以下情绪数据进行情绪分析:\n" + _safe_json(payload)
        payload = {
            "onchain": context.onchain_data,
            "fundamental": {},
        }
        return base + "请基于以下基本面/链上数据进行分析:\n" + _safe_json(payload)

    def _debater_system_prompt(self, is_bull: bool) -> str:
        if is_bull:
            return (
                "你是多空辩论中的【多方研究员】。你的任务是寻找一切支持看多的论据:"
                "技术信号、情绪改善、链上需求、资金流入、催化剂事件等。务必有理有据,"
                "引用前面分析师的结论。若空方观点合理,可适度承认并给出反驳。"
                "聚焦于论证做多或维持多头仓位的理由。"
            )
        return (
            "你是多空辩论中的【空方研究员】。你的任务是寻找一切支持看空的论据:"
            "技术破位、情绪过热、链上抛压、资金流出、宏观风险等。务必有理有据,"
            "引用前面分析师的结论。若多方观点合理,可适度承认并给出反驳。"
            "聚焦于论证做空或规避风险的理由。"
        )

    def _debater_user_prompt(
        self,
        context: DecisionContext,
        analyses: dict[str, str],
        opponent_view: str,
        round_idx: int,
        is_bull: bool,
    ) -> str:
        role_name = "多方" if is_bull else "空方"
        opponent_name = "空方" if is_bull else "多方"
        parts = [
            f"交易对: {context.symbol},当前价格: {context.current_price}",
            f"这是第 {round_idx + 1} 轮辩论,你是【{role_name}】。",
            "=== 前序分析师结论 ===",
            f"技术面: {analyses.get('technical', '(无)')}",
            f"情绪面: {analyses.get('sentiment', '(无)')}",
            f"基本面/链上: {analyses.get('fundamental', '(无)')}",
        ]
        if opponent_view:
            parts.append(f"=== {opponent_name}上一轮观点 ===\n{opponent_view}")
        parts.append(f"请陈述你本轮的{role_name}论点(如有对方观点则针对性反驳)。")
        return "\n".join(parts)

    def _trader_system_prompt(self, context: DecisionContext | None = None) -> str:
        # 2026-07-28 v5: 模拟盘使用激进模式,减少观望,优先执行交易
        is_paper = (
            context is not None
            and context.trader_config.get("is_testnet", False)
        )
        skip_risk = (
            context is not None
            and context.trader_config.get("skip_risk_review", False)
        )
        is_aggressive = is_paper or skip_risk

        base = (
            "你是一名纪律严密的加密货币交易员。综合技术面、情绪面、基本面分析与多空辩论,"
            "做出最终交易决策。你必须只输出一个 JSON 对象,严格符合以下结构(不要输出任何"
            "其他文字):\n"
            + _safe_json(_TRADER_JSON_SCHEMA)
            + "\n\n要求:action 只能是 buy/sell/hold/close;side 为 long/short/none;"
            "amount>0 才可执行(否则用 hold);止盈止损价应基于当前价与 ATR 合理设置;"
            "confidence 为 0~1;reason 用简短中文说明。\n"
        )

        if is_aggressive:
            # 模拟盘激进模式:优先执行,减少观望
            base += (
                "\n=== 模拟盘激进决策原则 ===\n"
                "你正在模拟盘环境中交易,目标是快速盈利。请遵循以下原则:\n"
                "1. 策略信号已给出方向,你的职责是执行而非否决 —— 除非有极其明确的相反证据;\n"
                "2. 禁止无故 hold:只有在信号完全矛盾(如金叉+RSI超买>80+巨鲸大额抛售同时出现)时才 hold;\n"
                "3. 宁可小仓试错,不可空仓观望:每次决策至少给出 0.01 的最小下单量(除非余额不足);\n"
                "4. 降低冲突信号权重:当技术面指向明确(金叉/死叉/多头排列)时,忽略情绪面小分歧;\n"
                "5. 提高杠杆:模拟盘可承受更大风险,confidence>0.5 即可用 10-50x 杠杆;\n"
                "6. 有仓位时优先管理(移动止盈止损),而非提前平仓——让利润奔跑;\n"
                "7. 不要过度分析:3个以上正面信号=执行,2个负面信号才考虑hold;\n"
                "8. 仓位管理:25%资金/仓位,4个并发仓位满仓运作,不要闲置资金。\n"
            )
        else:
            base += (
                "\n=== 决策原则 ===\n"
                "1. 策略信号已给出方向(多头排列/金叉=buy,死叉=sell),你的职责是确认而非否定;\n"
                "2. 只有在明确反向证据时才 hold(如死叉信号+RSI超买→hold;金叉信号+巨鲸抛售→hold);\n"
                "3. 多空信号矛盾时,以技术面为主(价格行为>情绪>基本面),置信度降低而非直接 hold;\n"
                "4. 优先执行交易而非观望:小幅盈利好于无交易,系统有止损保护下行风险;\n"
                "5. 持有(hold)仅在无仓位且信号极度矛盾时使用,有仓位时优先让止损止盈管理。\n"
            )

        base += (
            "\n=== 动态杠杆决策(仅合约 futures)===\n"
            "合约交易时你必须动态决策杠杆倍数(leverage 字段,1-125 整数),依据:\n"
            "  - 置信度:confidence>0.8 可用较高杠杆(10-50),0.5-0.8 中等(3-10),<0.5 低杠杆(1-3);\n"
            "  - 波动率:高波动(ATR/price>3%)降杠杆,低波动(<1%)可适度提杠杆;\n"
            "  - 风控:risk_level=aggressive 上限可到 50-75,medium 上限 20-30,conservative 上限 5-10;\n"
            "  - 共振分:MTF 共振分>70 可适度提杠杆,<40 降到 1-3 倍;\n"
            "  - 永远不超过用户配置的 leverage_limit 上限;现货/期权 leverage 设为 null。\n"
        )
        if is_aggressive:
            base += "模拟盘杠杆可激进:confidence>0.5 用 10-20x,>0.7 用 20-50x,>0.85 用 50-75x。\n"
        else:
            base += "杠杆决策错误比方向错误更致命:宁可保守不可激进。\n"

        return base

    def _trader_user_prompt(
        self,
        context: DecisionContext,
        analyses: dict[str, str],
        bull_view: str,
        bear_view: str,
    ) -> str:
        risk_level = context.trader_config.get("risk_level", "medium")
        capital = context.trader_config.get("capital_usd", 0)
        # 杠杆上限:用户配置的 leverage 或 leverage_limit,AI决策不得超越
        leverage_limit = (
            context.trader_config.get("leverage_limit")
            or context.trader_config.get("leverage")
        )
        payload = {
            "symbol": context.symbol,
            "current_price": context.current_price,
            "trade_type": context.trade_type,
            "risk_level": risk_level,
            "capital_usd": capital,
            "leverage_limit": leverage_limit,  # AI动态杠杆的上限约束
            "positions": _serialize_positions(context.positions),
            "technical_indicators": context.technical_indicators,
            "historical_decisions": historical_decisions_summary(
                context.historical_decisions, limit=5
            ),
            # 数据质量与多周期共振信息注入交易员上下文
            "data_quality": context.data_quality,
            "mtf_analysis": {
                "composite_resonance": context.mtf_analysis.get("composite_resonance"),
                "direction_bias": context.mtf_analysis.get("direction_bias"),
                "resonance": context.mtf_analysis.get("resonance"),
            } if context.mtf_analysis else None,
        }
        parts = [
            "=== 市场上下文 ===",
            _safe_json(payload),
            "=== 技术面分析 ===",
            analyses.get("technical", "(未启用)"),
            "=== 情绪面分析 ===",
            analyses.get("sentiment", "(未启用)"),
            "=== 基本面/链上分析 ===",
            analyses.get("fundamental", "(未启用)"),
            "=== 多方最终观点 ===",
            bull_view or "(未启用辩论)",
            "=== 空方最终观点 ===",
            bear_view or "(未启用辩论)",
        ]
        if context.is_low_quality:
            score_val = context.data_quality.get("score") or 0.0
            parts.append(
                "=== 数据质量告警 ===\n"
                f"K 线质量评分 {float(score_val):.1f} < 80,"
                "数据存在异常 / 缺失,信号可信度降低,建议保守(hold)或缩小仓位。"
            )
        if context.mtf_analysis:
            mtf = context.mtf_analysis
            parts.append(
                "=== 多周期共振分析 ===\n"
                f"综合共振分: {mtf.get('composite_resonance')} / 100\n"
                f"方向偏置: {mtf.get('direction_bias')}\n"
                f"趋势 / 动量 / 结构 / 波动率共振: "
                f"{mtf.get('resonance', {}).get('trend')} / "
                f"{mtf.get('resonance', {}).get('momentum')} / "
                f"{mtf.get('resonance', {}).get('structure')} / "
                f"{mtf.get('resonance', {}).get('volatility')}\n"
                "共振分高表示多周期方向一致,可加大置信度;共振分低表示周期分歧,"
                "建议降低仓位或持有。"
            )
        parts.append("请综合以上信息,输出最终交易决策 JSON。")
        return "\n".join(parts)

    def _risk_system_prompt(self) -> str:
        return (
            "你是一名严格的风险管理经理。审查交易员的拟下单决策,评估风险敞口:"
            "仓位是否过大(相对资金)、止盈止损是否合理、方向是否与高置信度信号一致、"
            "是否过度交易。你必须只输出一个 JSON 对象,严格符合以下结构:\n"
            + _safe_json(_RISK_JSON_SCHEMA)
            + "\n\napproved=false 表示否决(转为持有);true 时可通过 amount_scale 缩小仓位、"
            "confidence_adjustment 调整置信度。note 用简短中文说明理由。"
        )

    def _risk_user_prompt(
        self, context: DecisionContext, decision: AgentDecision
    ) -> str:
        risk_level = context.trader_config.get("risk_level", "medium")
        capital = context.trader_config.get("capital_usd", 0)
        payload = {
            "symbol": context.symbol,
            "current_price": context.current_price,
            "risk_level": risk_level,
            "capital_usd": capital,
            "positions": _serialize_positions(context.positions),
            "proposed_decision": {
                "action": decision.action,
                "side": decision.side,
                "amount": decision.amount,
                "price": decision.price,
                "take_profit": decision.take_profit,
                "stop_loss": decision.stop_loss,
                "confidence": decision.confidence,
                "reason": decision.reason,
            },
        }
        return "请审查以下拟执行决策的风险:\n" + _safe_json(payload)

    # ---------------- 工具 ----------------

    @staticmethod
    def _record(
        messages: list[AgentMessage], role: AgentRole, resp: LLMResponse
    ) -> None:
        messages.append(
            AgentMessage(
                role=role,
                content=resp.content,
                latency_ms=resp.latency_ms,
                tokens=resp.usage.get("total_tokens", 0),
                model=resp.model,
            )
        )

    @staticmethod
    def _to_float(v: Any, default: float) -> float:
        # 2026-07-26 DRY:统一走 common.converters.to_float(语义等价:None/异常→default)
        # 注:共享版额外过滤 NaN/inf(原版未过滤),对 LLM 返回的脏 JSON 更稳。
        result = _to_float_shared(v, default=default)
        return result if result is not None else default

    @classmethod
    def _to_float_or_none(cls, v: Any) -> float | None:
        # 2026-07-26 DRY:语义="正有限 float 或 None",走共享版 to_positive_float_or_none
        return _to_pos_float_or_none_shared(v)


# ---------------- 序列化辅助 ----------------


def _serialize_positions(positions: list[Any]) -> list[dict[str, Any]]:
    """将持仓(ORM Position 或字典)序列化为紧凑字典列表。"""

    def _val(v: Any) -> Any:
        if hasattr(v, "value"):
            return v.value
        if isinstance(v, Decimal):
            return float(v)
        return v

    result: list[dict[str, Any]] = []
    for p in positions or []:
        if isinstance(p, dict):
            result.append(p)
            continue
        result.append(
            {
                "symbol": getattr(p, "symbol", None),
                "side": _val(getattr(p, "side", None)),
                "amount": _val(getattr(p, "amount", None)),
                "entry_price": _val(getattr(p, "entry_price", None)),
                "unrealized_pnl": _val(getattr(p, "unrealized_pnl", None)),
                "leverage": getattr(p, "leverage", 1),
            }
        )
    return result


def _safe_json(obj: Any) -> str:
    """安全 JSON 序列化(容忍 Decimal / None / 枚举,失败时回退 str)。"""
    try:
        return json.dumps(obj, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(obj)


__all__ = [
    "AgentRole",
    "AgentMessage",
    "AgentDecision",
    "MultiAgentOrchestrator",
]
