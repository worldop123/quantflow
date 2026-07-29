"""LLM 决策反思闭环(18.1 / 18.2):平仓结果反馈 + 策略绩效归因 + 提示词自迭代。

核心职责:
- ``reflect_on_trade``:平仓后,将交易结果与开仓决策上下文反馈给 DeepSeek 反思模块,
  产出「做对了什么 / 做错了什么 / 经验教训 / 下次决策提示」结构化反思;
- ``generate_strategy_improvement``:聚合策略绩效指标做归因分析,产出改进建议,
  并自迭代决策提示词(版本化存储,持续优化);
- 反思结论版本化持久化到 ``EvolutionLog``(``type="reflection"``),并可通过
  ``recent_reflections_summary`` 注入下次决策上下文
  (``DecisionContext.trader_config["recent_reflections"]``)。

约束(用户明确要求):
- 反思用 DeepSeek(核心决策),经 ``ModelRouter.call(CORE_DECISION)`` 路由,内部走
  ``acquire_core`` 排队限流,**绝不降级**到免费模型;DeepSeek 调用失败直接抛错
  (沿用 ``llm_provider`` 行为,绝不 mock)。
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select

from ai.agents.crypto_context import DecisionContext, historical_decisions_summary
from ai.agents.llm_provider import extract_json
from ai.agents.model_router import ModelRouter, TaskType, get_router
from common.db import AsyncSessionLocal
from common.models import EvolutionLog

logger = logging.getLogger(__name__)

# 反思 JSON schema(约束 LLM 输出结构)
_REFLECTION_JSON_SCHEMA = {
    "what_went_right": "做对了什么(中文,简短)",
    "what_went_wrong": "做错了什么 / 不足(中文,简短;盈利也需反思)",
    "lessons": ["经验教训1", "经验教训2"],
    "next_decision_hint": "下次决策应注意事项(中文,将注入下次决策上下文)",
    "prompt_suggestions": ["决策提示词改进建议1(可选,可为空数组)"],
}

# 策略改进 JSON schema
_IMPROVEMENT_JSON_SCHEMA = {
    "attribution": {
        "sharpe": "夏普归因说明",
        "drawdown": "回撤归因说明",
        "win_rate": "胜率归因说明",
    },
    "improvement_suggestions": ["改进建议1", "改进建议2"],
    "prompt_update": "自迭代后的决策提示词片段(中文;无需更新则留空字符串)",
}

# 反思 / 归因需更确定性的推理,降低采样温度
DEFAULT_REFLECTION_TEMPERATURE: float = 0.3
# 历史反思回看条数(供连续性,避免反思结论孤立)
DEFAULT_HISTORY_REFLECTIONS: int = 3
# 单次反思最大生成 token 数
DEFAULT_MAX_TOKENS: int = 1500


# ---------------- 数据结构 ----------------


@dataclass
class TradeResult:
    """单笔已平仓交易的结果(供反思输入)。

    Attributes:
        trade_id: 交易标识。
        symbol: 交易对。
        side: 持仓方向(``long`` / ``short``)。
        entry_price / exit_price: 开仓 / 平仓均价。
        amount: 成交数量(基础币种)。
        pnl: 已实现盈亏(计价币种,如 USDT)。
        pnl_pct: 盈亏百分比(如 0.05 表示 +5%)。
        fees: 手续费总额。
        duration_sec: 持仓时长(秒)。
        closed_at: 平仓时间(ISO 字符串)。
        decision_snapshot: 开仓决策快照(action / side / reason / confidence /
            agent_messages 摘要 等),供反思对照。
    """

    trade_id: str
    symbol: str
    side: str
    entry_price: float
    exit_price: float
    amount: float
    pnl: float = 0.0
    pnl_pct: float = 0.0
    fees: float = 0.0
    duration_sec: float = 0.0
    closed_at: str = ""
    decision_snapshot: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "TradeResult":
        """从字典构造(容错:缺失字段用默认值)。"""
        return cls(
            trade_id=str(d.get("trade_id", "")),
            symbol=str(d.get("symbol", "")),
            side=str(d.get("side", "long")),
            entry_price=float(d.get("entry_price", 0.0) or 0.0),
            exit_price=float(d.get("exit_price", 0.0) or 0.0),
            amount=float(d.get("amount", 0.0) or 0.0),
            pnl=float(d.get("pnl", 0.0) or 0.0),
            pnl_pct=float(d.get("pnl_pct", 0.0) or 0.0),
            fees=float(d.get("fees", 0.0) or 0.0),
            duration_sec=float(d.get("duration_sec", 0.0) or 0.0),
            closed_at=str(d.get("closed_at", "")),
            decision_snapshot=dict(d.get("decision_snapshot", {}) or {}),
        )

    def outcome(self) -> str:
        """盈亏分类:profit / loss / break_even。"""
        if self.pnl > 0:
            return "profit"
        if self.pnl < 0:
            return "loss"
        return "break_even"


@dataclass
class TradeReflection:
    """单笔交易平仓后的反思结论。

    Attributes:
        trade_id / symbol / outcome / pnl_pct: 对应交易元信息。
        what_went_right / what_went_wrong: 做对 / 做错的地方。
        lessons: 经验教训列表。
        next_decision_hint: 下次决策提示(注入下次决策上下文)。
        prompt_suggestions: 决策提示词改进建议。
        prompt_version: 本次反思所基于的提示词版本号。
        model: 实际使用的模型名(回显)。
        usage_tokens: 本次 LLM 调用 token 用量。
        latency_ms: 耗时(毫秒)。
    """

    trade_id: str
    symbol: str
    outcome: str
    pnl_pct: float
    what_went_right: str
    what_went_wrong: str
    lessons: list[str] = field(default_factory=list)
    next_decision_hint: str = ""
    prompt_suggestions: list[str] = field(default_factory=list)
    prompt_version: int = 0
    model: str = ""
    usage_tokens: int = 0
    latency_ms: int = 0


@dataclass
class StrategyImprovement:
    """策略绩效归因与改进建议。

    Attributes:
        strategy_id: 策略标识。
        attribution: 绩效归因字典(sharpe / drawdown / win_rate 等)。
        improvement_suggestions: 改进建议列表。
        prompt_update: 自迭代后的决策提示词片段(空字符串表示无需更新)。
        prompt_version: 新提示词版本号。
        model / usage_tokens / latency_ms: LLM 调用元信息。
    """

    strategy_id: str
    attribution: dict[str, Any] = field(default_factory=dict)
    improvement_suggestions: list[str] = field(default_factory=list)
    prompt_update: str = ""
    prompt_version: int = 0
    model: str = ""
    usage_tokens: int = 0
    latency_ms: int = 0


# ---------------- 反思引擎 ----------------


class ReflectionEngine:
    """LLM 决策反思引擎(DeepSeek 核心,不降级)。

    Args:
        router: ``ModelRouter`` 单例;默认 ``None`` 时自动创建。反思调用经
            ``router.call(TaskType.CORE_DECISION)`` 路由到 DeepSeek,内部走
            ``acquire_core`` 排队限流,**绝不降级**到免费模型。
    """

    def __init__(self, router: ModelRouter | None = None) -> None:
        self._router: ModelRouter = router if router is not None else get_router()

    # ---------------- 18.1 平仓后反思 ----------------

    async def reflect_on_trade(
        self,
        trade_result: TradeResult,
        decision_context: DecisionContext,
        *,
        tenant_id: uuid.UUID,
        trader_id: uuid.UUID | None = None,
    ) -> TradeReflection:
        """平仓后结果反馈反思模块,产出结构化反思结论。

        流程:
        1. 组装反思 prompt(交易结果 + 决策上下文 + 近期反思教训 + 当前提示词版本);
        2. 经 ``router.call(CORE_DECISION)`` 调用 DeepSeek(排队限流,不降级);
        3. 解析 JSON 反思结论;
        4. 版本化持久化到 ``EvolutionLog``;
        5. 返回 ``TradeReflection``。

        Args:
            trade_result: 已平仓交易结果。
            decision_context: 开仓时的决策上下文(供反思对照)。
            tenant_id: 租户 ID。
            trader_id: 交易员 ID(可选,用于隔离反思历史)。

        Returns:
            ``TradeReflection`` 反思结论。
        """
        # 当前提示词版本(连续性)
        cur_ver, cur_prompt = await self.get_latest_prompt_version(
            tenant_id, trader_id=trader_id
        )
        # 近期反思教训(连续性,避免反思结论孤立)
        recent = await self.recent_reflections_summary(
            tenant_id, trader_id=trader_id, limit=DEFAULT_HISTORY_REFLECTIONS
        )

        system_prompt = self._reflection_system_prompt()
        user_prompt = self._reflection_user_prompt(
            trade_result, decision_context, recent, cur_ver, cur_prompt
        )

        resp = await self._call_deepseek(system_prompt, user_prompt)
        data = self._safe_parse(resp.content)

        reflection = TradeReflection(
            trade_id=trade_result.trade_id,
            symbol=trade_result.symbol,
            outcome=trade_result.outcome(),
            pnl_pct=trade_result.pnl_pct,
            what_went_right=str(data.get("what_went_right", ""))[:1000],
            what_went_wrong=str(data.get("what_went_wrong", ""))[:1000],
            lessons=self._as_str_list(data.get("lessons")),
            next_decision_hint=str(data.get("next_decision_hint", ""))[:1000],
            prompt_suggestions=self._as_str_list(data.get("prompt_suggestions")),
            prompt_version=cur_ver,
            model=resp.model,
            usage_tokens=int(resp.usage.get("total_tokens", 0)),
            latency_ms=resp.latency_ms,
        )

        # 版本化持久化
        await self._write_reflection_log(
            tenant_id=tenant_id,
            trader_id=trader_id,
            reflection=reflection,
            prompt_version=cur_ver,
            kind="trade_reflection",
        )
        logger.info(
            "[reflection] 平仓反思完成 trade=%s symbol=%s outcome=%s pnl=%.2f%% "
            "prompt_v=%d tokens=%d",
            reflection.trade_id, reflection.symbol, reflection.outcome,
            reflection.pnl_pct * 100, reflection.prompt_version, reflection.usage_tokens,
        )
        return reflection

    # ---------------- 18.2 策略绩效归因 + 提示词自迭代 ----------------

    async def generate_strategy_improvement(
        self,
        strategy_metrics: dict[str, Any],
        *,
        tenant_id: uuid.UUID,
        strategy_id: str,
        trader_id: uuid.UUID | None = None,
    ) -> StrategyImprovement:
        """策略绩效归因与改进建议,LLM 自迭代提示词。

        流程:
        1. 读取当前提示词版本与近期反思教训;
        2. 组装归因 prompt(绩效指标 + 归因维度 + 累积教训);
        3. 调用 DeepSeek 产出归因 + 改进建议 + 自迭代提示词片段;
        4. 版本号 +1 持久化新提示词版本到 ``EvolutionLog``;
        5. 返回 ``StrategyImprovement``。

        Args:
            strategy_metrics: 策略绩效指标(含 sharpe / max_drawdown / total_return /
                win_rate / total_trades 等)。
            tenant_id: 租户 ID。
            strategy_id: 策略标识。
            trader_id: 交易员 ID(可选)。

        Returns:
            ``StrategyImprovement`` 含归因、建议与自迭代提示词。
        """
        cur_ver, cur_prompt = await self.get_latest_prompt_version(
            tenant_id, trader_id=trader_id
        )
        recent = await self.recent_reflections_summary(
            tenant_id, trader_id=trader_id, limit=DEFAULT_HISTORY_REFLECTIONS
        )

        system_prompt = self._improvement_system_prompt()
        user_prompt = self._improvement_user_prompt(
            strategy_metrics, strategy_id, recent, cur_ver, cur_prompt
        )

        resp = await self._call_deepseek(system_prompt, user_prompt)
        data = self._safe_parse(resp.content)

        prompt_update = str(data.get("prompt_update", "")).strip()
        new_ver = cur_ver + 1 if prompt_update else cur_ver

        improvement = StrategyImprovement(
            strategy_id=strategy_id,
            attribution=dict(data.get("attribution", {}) or {}),
            improvement_suggestions=self._as_str_list(data.get("improvement_suggestions")),
            prompt_update=prompt_update,
            prompt_version=new_ver,
            model=resp.model,
            usage_tokens=int(resp.usage.get("total_tokens", 0)),
            latency_ms=resp.latency_ms,
        )

        # 持久化改进与(可能的)新提示词版本
        await self._write_improvement_log(
            tenant_id=tenant_id,
            trader_id=trader_id,
            improvement=improvement,
            strategy_metrics=strategy_metrics,
        )
        logger.info(
            "[reflection] 策略归因完成 strategy=%s prompt_v=%d->%d tokens=%d",
            strategy_id, cur_ver, new_ver, improvement.usage_tokens,
        )
        return improvement

    # ---------------- 上下文注入(18.1 闭环关键) ----------------

    async def inject_recent_reflections(
        self,
        context: DecisionContext,
        *,
        tenant_id: uuid.UUID,
        trader_id: uuid.UUID | None = None,
        limit: int = DEFAULT_HISTORY_REFLECTIONS,
    ) -> list[dict[str, Any]]:
        """读取近期反思摘要并注入决策上下文(供下次决策使用)。

        写入 ``context.trader_config["recent_reflections"]``,多智能体编排引擎的
        交易员角色可在 prompt 中读取该字段,实现「反思 → 下次决策」闭环。

        Returns:
            注入的反思摘要列表(同时已写入 context)。
        """
        summary = await self.recent_reflections_summary(
            tenant_id, trader_id=trader_id, limit=limit
        )
        self.inject_into_context(context, summary)
        return summary

    @staticmethod
    def inject_into_context(
        context: DecisionContext, summary: list[dict[str, Any]]
    ) -> None:
        """将反思摘要写入决策上下文的 ``trader_config["recent_reflections"]``。"""
        tc = context.trader_config if isinstance(context.trader_config, dict) else {}
        tc["recent_reflections"] = summary
        context.trader_config = tc

    # ---------------- 历史反思读取 ----------------

    async def recent_reflections_summary(
        self,
        tenant_id: uuid.UUID,
        *,
        trader_id: uuid.UUID | None = None,
        limit: int = DEFAULT_HISTORY_REFLECTIONS,
    ) -> list[dict[str, Any]]:
        """读取近期反思摘要(时间正序),供连续性与上下文注入。"""
        if limit <= 0:
            return []
        async with AsyncSessionLocal() as session:
            q = select(EvolutionLog).where(
                EvolutionLog.tenant_id == tenant_id,
                EvolutionLog.type == "reflection",
            )
            if trader_id is not None:
                q = q.where(EvolutionLog.trader_id == trader_id)
            q = q.order_by(EvolutionLog.created_at.desc()).limit(limit)
            result = await session.execute(q)
            logs = list(result.scalars().all())
        # 反转为时间正序(便于 LLM 阅读连续性)
        logs.reverse()
        summaries: list[dict[str, Any]] = []
        for log in logs:
            d = log.detail or {}
            summaries.append(
                {
                    "timestamp": log.created_at.isoformat() if log.created_at else "",
                    "symbol": d.get("symbol"),
                    "outcome": (log.before_metrics or {}).get("outcome"),
                    "pnl_pct": (log.before_metrics or {}).get("pnl_pct"),
                    "next_decision_hint": d.get("next_decision_hint", ""),
                    "lessons": d.get("lessons", []),
                }
            )
        return summaries

    async def get_latest_prompt_version(
        self,
        tenant_id: uuid.UUID,
        *,
        trader_id: uuid.UUID | None = None,
    ) -> tuple[int, str]:
        """返回最新自迭代提示词版本号与片段;无则 ``(0, "")``。

        扫描近期 reflection 日志中 ``detail.prompt_update`` 非空且版本号最大的记录。
        """
        async with AsyncSessionLocal() as session:
            q = select(EvolutionLog).where(
                EvolutionLog.tenant_id == tenant_id,
                EvolutionLog.type == "reflection",
            )
            if trader_id is not None:
                q = q.where(EvolutionLog.trader_id == trader_id)
            q = q.order_by(EvolutionLog.created_at.desc()).limit(50)
            result = await session.execute(q)
            logs = list(result.scalars().all())
        version = 0
        prompt = ""
        for log in logs:
            d = log.detail or {}
            pu = str(d.get("prompt_update", "") or "").strip()
            try:
                pv = int(d.get("prompt_version", 0) or 0)
            except (TypeError, ValueError):
                pv = 0
            if pu and pv > version:
                version = pv
                prompt = pu
        return version, prompt

    # ---------------- DeepSeek 调用(CORE_DECISION,不降级) ----------------

    async def _call_deepseek(self, system_prompt: str, user_prompt: str):
        """经 ModelRouter 调用 DeepSeek(CORE_DECISION,排队限流,不降级)。

        ``router.call(CORE_DECISION)`` 内部走 ``_call_core``:``acquire_core`` 阻塞
        排队 DeepSeek 限流,随后调用 ``DeepSeekProvider.chat``;失败抛错,绝不降级。
        启用 JSON 模式约束结构化输出(DeepSeek 支持 ``response_format``)。
        """
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        return await self._router.call(
            TaskType.CORE_DECISION,
            messages,
            temperature=DEFAULT_REFLECTION_TEMPERATURE,
            max_tokens=DEFAULT_MAX_TOKENS,
            response_format={"type": "json_object"},
        )

    # ---------------- Prompt 构造 ----------------

    @staticmethod
    def _reflection_system_prompt() -> str:
        import json as _json

        return (
            "你是一名严谨的加密货币交易复盘官。基于提供的平仓交易结果与开仓决策上下文"
            "(技术指标 / 多空辩论 / 历史决策 / 此前反思教训),对该笔交易做深度反思。"
            "你必须只输出一个 JSON 对象,严格符合以下结构(不要输出任何其他文字):\n"
            + _json.dumps(_REFLECTION_JSON_SCHEMA, ensure_ascii=False, indent=2)
            + "\n\n要求:客观归因,盈利也要找不足;lessons 与 prompt_suggestions 为字符串数组;"
            "next_decision_hint 将注入下次决策上下文,务必具体可执行;不要编造未提供的数据。"
        )

    @staticmethod
    def _reflection_user_prompt(
        trade_result: TradeResult,
        context: DecisionContext,
        recent_reflections: list[dict[str, Any]],
        prompt_version: int,
        cur_prompt: str,
    ) -> str:
        import json as _json

        # 决策上下文摘要(供反思对照)
        ctx_summary = {
            "exchange": context.exchange,
            "symbol": context.symbol,
            "trade_type": context.trade_type,
            "current_price": context.current_price,
            "technical_indicators": context.technical_indicators,
            "historical_decisions": historical_decisions_summary(
                context.historical_decisions, limit=5
            ),
            "risk_level": context.trader_config.get("risk_level", "medium"),
        }
        trade_payload = {
            "trade_id": trade_result.trade_id,
            "symbol": trade_result.symbol,
            "side": trade_result.side,
            "entry_price": trade_result.entry_price,
            "exit_price": trade_result.exit_price,
            "amount": trade_result.amount,
            "pnl": trade_result.pnl,
            "pnl_pct": trade_result.pnl_pct,
            "fees": trade_result.fees,
            "duration_sec": trade_result.duration_sec,
            "closed_at": trade_result.closed_at,
            "outcome": trade_result.outcome(),
            "decision_snapshot": trade_result.decision_snapshot,
        }
        parts = [
            "=== 平仓交易结果 ===",
            _json.dumps(trade_payload, ensure_ascii=False, default=str),
            "=== 开仓决策上下文 ===",
            _json.dumps(ctx_summary, ensure_ascii=False, default=str),
        ]
        if recent_reflections:
            parts.append("=== 此前反思教训(连续性) ===")
            parts.append(_json.dumps(recent_reflections, ensure_ascii=False, default=str))
        if cur_prompt:
            parts.append(f"=== 当前决策提示词 v{prompt_version} ===")
            parts.append(cur_prompt)
        parts.append("请输出反思 JSON。")
        return "\n".join(parts)

    @staticmethod
    def _improvement_system_prompt() -> str:
        import json as _json

        return (
            "你是一名量化策略绩效归因专家。基于提供的策略绩效指标与近期交易反思教训,"
            "做绩效归因(夏普 / 回撤 / 胜率)并给出可执行的改进建议;同时可自迭代决策"
            "提示词(将增强下次决策)。你必须只输出一个 JSON 对象,严格符合以下结构:\n"
            + _json.dumps(_IMPROVEMENT_JSON_SCHEMA, ensure_ascii=False, indent=2)
            + "\n\n要求:归因客观,建议具体可执行;prompt_update 为增强后的决策提示词片段"
            "(中文,聚焦交易纪律 / 信号筛选 / 风险控制),无需更新时留空字符串。"
        )

    @staticmethod
    def _improvement_user_prompt(
        strategy_metrics: dict[str, Any],
        strategy_id: str,
        recent_reflections: list[dict[str, Any]],
        prompt_version: int,
        cur_prompt: str,
    ) -> str:
        import json as _json

        payload = {
            "strategy_id": strategy_id,
            "metrics": strategy_metrics,
            "recent_reflections": recent_reflections,
            "current_prompt_version": prompt_version,
            "current_prompt": cur_prompt,
        }
        return (
            "请基于以下策略绩效与反思教训做归因分析并自迭代提示词:\n"
            + _json.dumps(payload, ensure_ascii=False, default=str)
        )

    # ---------------- 持久化 ----------------

    @staticmethod
    async def _write_reflection_log(
        *,
        tenant_id: uuid.UUID,
        trader_id: uuid.UUID | None,
        reflection: TradeReflection,
        prompt_version: int,
        kind: str,
    ) -> uuid.UUID:
        """将单笔交易反思写入 ``EvolutionLog``。"""
        async with AsyncSessionLocal() as session:
            log = EvolutionLog(
                tenant_id=tenant_id,
                trader_id=trader_id,
                type="reflection",
                before_metrics={
                    "pnl_pct": reflection.pnl_pct,
                    "outcome": reflection.outcome,
                },
                after_metrics={
                    "prompt_version": prompt_version,
                    "usage_tokens": reflection.usage_tokens,
                },
                status="promoted",
                approved=True,
                detail={
                    "kind": kind,
                    "trade_id": reflection.trade_id,
                    "symbol": reflection.symbol,
                    "what_went_right": reflection.what_went_right,
                    "what_went_wrong": reflection.what_went_wrong,
                    "lessons": reflection.lessons,
                    "next_decision_hint": reflection.next_decision_hint,
                    "prompt_suggestions": reflection.prompt_suggestions,
                    "prompt_version": prompt_version,
                    "model": reflection.model,
                    "usage_tokens": reflection.usage_tokens,
                    "latency_ms": reflection.latency_ms,
                },
            )
            session.add(log)
            await session.commit()
            await session.refresh(log)
            return log.id

    @staticmethod
    async def _write_improvement_log(
        *,
        tenant_id: uuid.UUID,
        trader_id: uuid.UUID | None,
        improvement: StrategyImprovement,
        strategy_metrics: dict[str, Any],
    ) -> uuid.UUID:
        """将策略归因与自迭代提示词写入 ``EvolutionLog``。"""
        async with AsyncSessionLocal() as session:
            log = EvolutionLog(
                tenant_id=tenant_id,
                trader_id=trader_id,
                type="reflection",
                before_metrics=dict(strategy_metrics),
                after_metrics={
                    "prompt_version": improvement.prompt_version,
                    "usage_tokens": improvement.usage_tokens,
                },
                status="promoted" if improvement.prompt_update else "validated",
                approved=bool(improvement.prompt_update),
                detail={
                    "kind": "strategy_improvement",
                    "strategy_id": improvement.strategy_id,
                    "attribution": improvement.attribution,
                    "improvement_suggestions": improvement.improvement_suggestions,
                    "prompt_update": improvement.prompt_update,
                    "prompt_version": improvement.prompt_version,
                    "model": improvement.model,
                    "usage_tokens": improvement.usage_tokens,
                    "latency_ms": improvement.latency_ms,
                },
            )
            session.add(log)
            await session.commit()
            await session.refresh(log)
            return log.id

    # ---------------- 工具 ----------------

    @staticmethod
    def _safe_parse(content: str) -> dict[str, Any]:
        """容错解析 LLM 输出为 JSON 字典;失败返回空字典(字段降级为空)。"""
        try:
            data = extract_json(content)
        except (ValueError, TypeError):
            logger.warning("[reflection] LLM 输出 JSON 解析失败,字段降级为空")
            return {}
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _as_str_list(val: Any) -> list[str]:
        """将任意值转为字符串列表(容错)。"""
        if isinstance(val, list):
            return [str(x) for x in val][:20]
        if val is None:
            return []
        return [str(val)]


__all__ = [
    "ReflectionEngine",
    "TradeResult",
    "TradeReflection",
    "StrategyImprovement",
]
