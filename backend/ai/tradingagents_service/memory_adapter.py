"""决策记忆适配器(PostgreSQL 后端)。

替代 TradingAgents 原版的 markdown 文件记忆,改为 PostgreSQL 持久化。复用现有
``DecisionLog`` 表(不新建表)。每次决策后拉取历史决策,对比历史 entry_price 与
当前价格,生成反思段落,注入下次 Portfolio Manager 提示词。

记忆链路:
1. ``save_decision``:决策落库 ``DecisionLog``(decision_json 兼容 ``Decision``
   结构:action/symbol/side/amount/price/...,并附带完整 ``PortfolioDecision``);
2. ``fetch_past_decisions``:查询该交易员 + 币种的历史决策;
3. ``generate_reflection``:基于历史决策的实现情况(对比当前价)调用 DeepSeek
   生成反思文本;
4. ``get_reflection_context``:组装反思段落供 Portfolio Manager 注入。

策略记忆进化闭环(基于实现收益):
5. ``save_strategy_memory`` / ``fetch_strategy_memories``:决策反思 + 实现收益
   + Alpha 落库 ``StrategyMemory``(新表),按租户 + 品种 + 交易所回查;
6. ``generate_reflection_from_pnl``:基于 realized_pnl / alpha 生成简短反思段落;
7. ``record_strategy_reflection``:决策完成后异步拉取上一条决策对应已平仓持仓的
   realized_pnl,生成反思落库,反哺后续决策;``get_reflection_context`` 额外
   拼接最近 5 条 ``StrategyMemory`` 反思文本作为 Portfolio Manager 上下文。

降级原则:DB / LLM 任一环节失败均返回空,不阻断决策管线。``DecisionLog.trader_id``
为 NOT NULL,``trader_id`` 缺失时跳过落库并告警。
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select

from ai.agents.llm_provider import LLMResponse
from ai.agents.model_router import ModelRouter, TaskType
from ai.tradingagents_service.config import DEFAULT_CONFIG, TradingAgentsConfig
from ai.tradingagents_service.schemas import (
    PortfolioDecision,
    TraderProposal,
    rating_to_signal,
)
from common.db import AsyncSessionLocal
from common.models import (
    DecisionLog,
    Exchange,
    Position,
    PositionStatus,
    StrategyMemory,
    Trader,
)

logger = logging.getLogger(__name__)


# ---------------- 辩论上下文序列化(2026-07-25)----------------


def _safe_json(obj: Any) -> Any:
    """递归把 Pydantic 模型 / Decimal / datetime 等转为 JSON 可序列化结构。

    用于持久化辩论上下文到 ``DecisionLog.decision_json.context`` 字段,
    确保任何 LLM 产出 / Pydantic 模型都能安全落库。
    """
    if hasattr(obj, "model_dump"):  # Pydantic v2
        return obj.model_dump(mode="json")
    if isinstance(obj, dict):
        return {str(k): _safe_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_safe_json(v) for v in obj]
    if isinstance(obj, (str, int, float, bool)) or obj is None:
        return obj
    if isinstance(obj, (Decimal, datetime)):
        return str(obj)
    return str(obj)  # 兜底:未知类型转字符串


def _serialize_debate_context(reports: dict[str, Any]) -> dict[str, Any]:
    """提取并序列化多智能体辩论完整上下文,供前端 /ai 页决策详情展示。

    从 ``service.run_analysis`` 组装的 ``context`` 字典中提取关键字段:
    - 多空辩论最终陈述(bull_final / bear_final)
    - 风控辩论历史(risk_history)
    - 历史反思(reflection)
    - 交易员提案(trader_proposal:含 entry_price / stop_loss / position_sizing)
    - 研究计划(research_plan:含 recommendation)
    - 分析师报告(reports 中其余字段:market_analysis / fundamentals / news / sentiment 等)
    - 原始市场数据快照(market_data_bundle:QF-P1-10 新增,供辩论回放页展示数据源)

    降级:任何字段缺失返回空值,不抛异常。
    """
    # 已知结构化字段(单独提取,前端按字段名展示)
    structured = {
        "bull_final": reports.get("bull_final", ""),
        "bear_final": reports.get("bear_final", ""),
        "risk_history": _safe_json(reports.get("risk_history", [])),
        "reflection": reports.get("reflection", ""),
        "exchange": reports.get("exchange", ""),
        "trade_date": reports.get("trade_date", ""),
        "trader_proposal": _safe_json(reports.get("trader_proposal")),
        "research_plan": _safe_json(reports.get("research_plan")),
    }

    # 其余字段视为分析师报告(LLM 文本输出),原样保留
    known_keys = {
        "bull_final", "bear_final", "risk_history", "reflection",
        "exchange", "trade_date", "trader_proposal", "research_plan",
        "market_data_bundle",  # QF-P1-10:单独提取到顶层 market_data 字段
    }
    analyst_reports: dict[str, Any] = {}
    for k, v in reports.items():
        if k not in known_keys and v is not None:
            analyst_reports[k] = _safe_json(v)

    # QF-P1-10:提取原始市场数据快照(供辩论回放页展示数据源,如新闻列表/链上指标)
    market_data = _safe_json(reports.get("market_data_bundle", {}))

    return {
        "debate": structured,
        "analyst_reports": analyst_reports,
        "market_data": market_data,
        "schema_version": "2026-07-25-v2",  # v2:新增 market_data 字段
    }


# ---------------- 落库 ----------------


async def save_decision(
    tenant_id: str | uuid.UUID,
    trader_id: str | uuid.UUID | None,
    symbol: str,
    decision: PortfolioDecision,
    reports: dict[str, Any],
    model: str = "",
    latency_ms: int = 0,
    token_usage: int = 0,
) -> DecisionLog | None:
    """保存决策到 ``DecisionLog``。

    Args:
        tenant_id / trader_id:租户 / 交易员 ID;``trader_id`` 为 None 时跳过
            (DecisionLog.trader_id 为 NOT NULL)。
        symbol:交易对。
        decision:终裁 ``PortfolioDecision``。
        reports:上下文字典,可含 ``trader_proposal`` / ``research_plan`` /
            分析师报告,用于审计。
        model / latency_ms / token_usage:模型与耗时元数据。

    Returns:
        落库后的 ``DecisionLog``;跳过 / 失败时返回 None。
    """
    if trader_id is None:
        logger.info("[memory] trader_id 缺失,跳过 DecisionLog 落库(%s)", symbol)
        return None
    try:
        tenant_uuid = uuid.UUID(str(tenant_id))
        trader_uuid = uuid.UUID(str(trader_id))
    except (ValueError, TypeError) as exc:
        logger.warning("[memory] tenant/trader ID 非合法 UUID,跳过落库: %s", exc)
        return None

    trader_proposal: TraderProposal | None = reports.get("trader_proposal")
    research_plan = reports.get("research_plan")
    signal = rating_to_signal(decision.rating)
    side = "long" if signal == "buy" else "short" if signal == "sell" else "none"

    # decision_json 兼容 Decision 结构,并附带 TradingAgents 完整产出
    decision_json: dict[str, Any] = {
        "action": signal,
        "symbol": symbol,
        "side": side,
        "amount": float(trader_proposal.position_sizing) if trader_proposal else 0.0,
        "price": decision.price_target,
        "take_profit": None,
        "stop_loss": float(trader_proposal.stop_loss) if trader_proposal else None,
        "confidence": 0.5,
        "reason": decision.executive_summary,
        "entry_price": float(trader_proposal.entry_price) if trader_proposal else None,
        "portfolio_decision": decision.model_dump(mode="json"),
        "rating": decision.rating.value,
        "research_recommendation": (
            research_plan.recommendation.value if research_plan else None
        ),
        # ===== 多智能体辩论历史(2026-07-25 持久化,满足"有迹可查"诉求)=====
        # 前端 /ai 页决策详情抽屉读取此字段,展示多方/空方/风控/分析师完整辩论链路。
        "context": _serialize_debate_context(reports),
    }
    prompt_summary = _build_prompt_summary(symbol, decision, reports)

    log = DecisionLog(
        tenant_id=tenant_uuid,
        trader_id=trader_uuid,
        model=model or "tradingagents",
        prompt_summary=prompt_summary,
        decision_json=decision_json,
        latency_ms=latency_ms,
        token_usage=token_usage,
    )
    try:
        async with AsyncSessionLocal() as session:
            session.add(log)
            await session.commit()
            await session.refresh(log)
        return log
    except Exception as exc:  # noqa: BLE001 - 落库失败不阻断决策
        logger.warning("[memory] DecisionLog 落库失败 %s: %s", symbol, exc)
        return None


# ---------------- 查询 ----------------


async def fetch_past_decisions(
    tenant_id: str | uuid.UUID,
    trader_id: str | uuid.UUID | None,
    symbol: str,
    limit: int = 10,
) -> list[DecisionLog]:
    """查询该交易员 + 币种的历史决策(按时间倒序)。

    ``trader_id`` 缺失或查询失败时返回空列表。
    """
    if trader_id is None:
        return []
    try:
        trader_uuid = uuid.UUID(str(trader_id))
    except (ValueError, TypeError):
        return []
    try:
        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(DecisionLog)
                .where(
                    DecisionLog.trader_id == trader_uuid,
                    DecisionLog.decision_json["symbol"].astext == symbol,
                )
                .order_by(DecisionLog.timestamp.desc())
                .limit(limit)
            )
            return list(result.scalars().all())
    except Exception as exc:  # noqa: BLE001
        logger.debug("[memory] 读取历史决策失败 %s: %s", symbol, exc)
        return []


# ---------------- 反思 ----------------


async def generate_reflection(
    past_decisions: list[DecisionLog],
    current_price: float,
    router: ModelRouter,
    config: TradingAgentsConfig = DEFAULT_CONFIG,
) -> str:
    """对比历史决策的 entry_price 与当前价格,调用 DeepSeek 生成反思文本。

    反思聚焦:历史评级 / 入场价的方向是否正确、止损是否被触发、置信度校准、
    可改进的决策模式。失败 / 无历史时返回空串。
    """
    if not past_decisions:
        return ""
    summaries = _past_decisions_summary(past_decisions)
    if not summaries:
        return ""

    system_prompt = (
        "你是一名投资决策复盘分析师。基于历史决策记录与当前价格,客观评估过往"
        "决策的准确性,提炼可复用的经验与应避免的偏差。输出一段简短中文反思"
        "(非 JSON),聚焦:方向判断是否正确、入场价 / 止损是否合理、置信度是否"
        "过度乐观或悲观、可改进的决策模式。"
    )
    user_prompt = (
        f"当前价格: {current_price}\n"
        f"=== 历史决策记录(最近 {len(past_decisions)} 条)===\n{summaries}\n"
        "请生成对本币种历史决策的反思。"
    )
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]
    try:
        resp: LLMResponse | None = await router.call(
            TaskType.CORE_ANALYSIS, messages, max_tokens=config.max_tokens
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("[memory] 反思生成失败: %s", exc)
        return ""
    if resp is None:
        return ""
    return resp.content or ""


async def get_reflection_context(
    tenant_id: str | uuid.UUID,
    trader_id: str | uuid.UUID | None,
    symbol: str,
    current_price: float,
    router: ModelRouter,
    config: TradingAgentsConfig = DEFAULT_CONFIG,
    exchange: str | None = None,
) -> str:
    """获取反思段落供 Portfolio Manager 注入。

    组装两部分反思:
    1. ``DecisionLog`` 历史决策反思(DeepSeek 生成,需 ``trader_id``);
    2. 最近 5 条 ``StrategyMemory`` 反思文本(按租户 + 品种 + 交易所,无需
       ``trader_id``),作为策略记忆反哺后续决策。

    记忆禁用(``config.memory_enabled=False``)时返回空串。任一环节失败降级为空,
    不阻断决策管线。
    """
    if not config.memory_enabled:
        return ""
    parts: list[str] = []
    if trader_id is not None:
        past = await fetch_past_decisions(
            tenant_id, trader_id, symbol, limit=config.memory_history_limit
        )
        if past:
            reflection = await generate_reflection(
                past, current_price, router, config
            )
            if reflection:
                parts.append(reflection)
    if exchange is not None:
        try:
            memories = await fetch_strategy_memories(
                tenant_id, symbol, exchange, limit=5
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("[memory] 读取策略记忆失败 %s: %s", symbol, exc)
            memories = []
        for mem in memories:
            if mem.reflection:
                parts.append(mem.reflection)
    return "\n\n".join(parts)


# ---------------- 策略记忆(实现收益反哺进化闭环) ----------------


async def save_strategy_memory(
    tenant_id: str | uuid.UUID,
    trader_id: str | uuid.UUID | None,
    symbol: str,
    exchange: str,
    decision_id: str | uuid.UUID | None,
    rating: str,
    reflection: str,
    realized_pnl: Decimal | float | None = None,
    alpha: Decimal | float | None = None,
) -> StrategyMemory | None:
    """落库一条策略记忆。

    Args:
        tenant_id / trader_id:租户 ID / 交易员(Trader)ID。``trader_id`` 经
            ``Trader.user_id`` 解析为归属用户后落库,以匹配 ``StrategyMemory.trader_id``
            的 ``users.id`` 外键(DecisionLog/Position 的 trader_id 关联 traders.id,
            与本表外键不同);解析失败或为空时置空。
        symbol / exchange:品种与交易所。
        decision_id:关联的 ``DecisionLog`` ID(软关联,可空)。
        rating:触发反思的决策评级(如 ``Buy`` / ``Sell`` / ``Hold``)。
        reflection:反思段落文本。
        realized_pnl / alpha:实现收益与超额收益(可空)。

    Returns:
        落库后的 ``StrategyMemory``;``tenant_id`` 非法或落库失败时返回 None。
    """
    try:
        tenant_uuid = uuid.UUID(str(tenant_id))
    except (ValueError, TypeError) as exc:
        logger.warning("[memory] tenant_id 非合法 UUID,跳过策略记忆落库: %s", exc)
        return None
    trader_uuid = _to_uuid(trader_id)
    decision_uuid = _to_uuid(decision_id)
    # trader_id 为 traders.id,需解析为 users.id 以满足外键约束
    user_uuid = await _resolve_trader_user_id(trader_uuid)

    mem = StrategyMemory(
        tenant_id=tenant_uuid,
        trader_id=user_uuid,
        symbol=symbol,
        exchange=exchange,
        decision_id=decision_uuid,
        rating=str(rating or "")[:32],
        reflection=reflection or "",
        realized_pnl=_to_decimal(realized_pnl),
        alpha=_to_decimal(alpha),
    )
    try:
        async with AsyncSessionLocal() as session:
            session.add(mem)
            await session.commit()
            await session.refresh(mem)
        return mem
    except Exception as exc:  # noqa: BLE001 - 落库失败不阻断决策管线
        logger.warning("[memory] StrategyMemory 落库失败 %s: %s", symbol, exc)
        return None


async def fetch_strategy_memories(
    tenant_id: str | uuid.UUID,
    symbol: str,
    exchange: str,
    limit: int = 5,
) -> list[StrategyMemory]:
    """查询同品种 + 交易所的历史策略记忆(按时间倒序)。

    供 Portfolio Manager 注入最近若干条反思文本。``tenant_id`` 非法或查询失败时
    返回空列表。
    """
    try:
        tenant_uuid = uuid.UUID(str(tenant_id))
    except (ValueError, TypeError):
        return []
    try:
        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(StrategyMemory)
                .where(
                    StrategyMemory.tenant_id == tenant_uuid,
                    StrategyMemory.symbol == symbol,
                    StrategyMemory.exchange == exchange,
                )
                .order_by(StrategyMemory.created_at.desc())
                .limit(limit)
            )
            return list(result.scalars().all())
    except Exception as exc:  # noqa: BLE001
        logger.debug("[memory] 读取策略记忆失败 %s: %s", symbol, exc)
        return []


def generate_reflection_from_pnl(
    decision_rating: str | None,
    realized_pnl: Decimal | float | None,
    alpha: Decimal | float | None,
) -> str:
    """基于实现收益生成简短反思段落(中文)。

    根据决策评级与实现盈亏方向,判断趋势是否正确并给出保持 / 复盘调整建议。
    ``realized_pnl`` 与 ``alpha`` 均为空时返回空串。``alpha`` 优先按百分比展示
    (示例:``上次 Buy 决策实现 +2.30% alpha,趋势判断准确,保持。``)。
    """
    if realized_pnl is None and alpha is None:
        return ""
    rating = str(decision_rating or "N/A").strip()
    pnl_val = _safe_float(realized_pnl)
    alpha_val = _safe_float(alpha)
    profitable = (
        (alpha_val is not None and alpha_val > 0)
        or (alpha_val is None and pnl_val is not None and pnl_val > 0)
    )
    if alpha_val is not None:
        gain_desc = f"实现 {alpha_val:+.2f}% alpha"
    elif pnl_val is not None:
        gain_desc = f"实现 {pnl_val:+.2f} 盈亏"
    else:
        gain_desc = "实现收益未知"

    rating_lower = rating.lower()
    bullish = rating_lower in ("buy", "overweight", "bullish", "mildly_bullish")
    bearish = rating_lower in ("sell", "underweight", "bearish", "mildly_bearish")
    # realized_pnl 为策略持仓实际盈亏:Sell 评级=做空,realized_pnl>0 表示做空赚钱
    # (市场跌,看空准确);realized_pnl<0 表示做空亏钱(市场涨,看空偏差)。
    # 故 bearish + profitable = 准确,bearish + not profitable = 偏差。
    if (bullish and profitable) or (bearish and profitable):
        judge, action = "趋势判断准确", "保持"
    elif (bullish and not profitable) or (bearish and not profitable):
        judge, action = "趋势判断偏差", "复盘调整"
    else:
        judge, action = "方向中性", "观望"
    return f"上次 {rating} 决策{gain_desc},{judge},{action}。"


async def record_strategy_reflection(
    tenant_id: str | uuid.UUID,
    trader_id: str | uuid.UUID | None,
    symbol: str,
    exchange: str,
) -> None:
    """决策完成后,拉取同品种上一条决策对应持仓的实现收益,生成反思并落库 StrategyMemory。

    占位但可工作的版本:查找该交易员 + 品种最近 2 条 ``DecisionLog``(最新一条为
    本次决策,次新为上一条),若存在已平仓的 ``Position``(status=closed),读取
    其 ``realized_pnl`` 生成反思段落写入 StrategyMemory。``realized_pnl`` 由
    positions/aggregator 或 ghost_patrol 在平仓时写入本地持仓表,此处直接读取,
    避免触发重聚合的交易所连接开销。同 ``decision_id`` 已存在策略记忆时跳过(去重)。

    fire-and-forget:由 ``service.run_analysis`` 经 ``asyncio.create_task`` 触发,
    内部捕获全部异常,不阻断决策管线。
    """
    try:
        if trader_id is None:
            return
        past = await fetch_past_decisions(
            tenant_id, trader_id, symbol, limit=2
        )
        if len(past) < 2:
            return  # 仅有本次决策(或无历史),无上一条可反思
        prev = past[1]
        prev_id = getattr(prev, "id", None)
        if prev_id is None:
            return
        if await _has_strategy_memory(prev_id):
            return  # 同 decision_id 已记录,跳过去重

        dj = getattr(prev, "decision_json", {}) or {}
        rating = dj.get("rating") or dj.get("action") or "N/A"
        realized = await _fetch_last_closed_realized_pnl(tenant_id, symbol, exchange)
        if realized is None:
            return  # 暂无已平仓持仓,无法评估实现收益
        reflection = generate_reflection_from_pnl(rating, realized, None)
        if not reflection:
            return
        await save_strategy_memory(
            tenant_id=tenant_id,
            trader_id=trader_id,
            symbol=symbol,
            exchange=exchange,
            decision_id=prev_id,
            rating=str(rating),
            reflection=reflection,
            realized_pnl=realized,
        )
    except Exception as exc:  # noqa: BLE001 - fire-and-forget,不阻断主流程
        logger.warning("[memory] 策略记忆反思失败 %s: %s", symbol, exc)
        return


# ---------------- 内部辅助 ----------------


def _build_prompt_summary(
    symbol: str, decision: PortfolioDecision, reports: dict[str, Any]
) -> str:
    """构建 ``DecisionLog.prompt_summary``(<=2048 字符)。"""
    parts = [
        f"TradingAgents 决策 | {symbol}",
        f"评级: {decision.rating.value}",
        f"摘要: {decision.executive_summary}",
    ]
    trader_proposal: TraderProposal | None = reports.get("trader_proposal")
    if trader_proposal is not None:
        parts.append(
            f"交易员提案: {trader_proposal.action.value} "
            f"仓位={trader_proposal.position_sizing}"
        )
    for key in ("market", "sentiment", "news"):
        val = reports.get(key)
        if isinstance(val, str) and val:
            parts.append(f"{key}: {val[:200]}")
    summary = " | ".join(parts)
    return summary[:2048]


def _past_decisions_summary(past_decisions: list[DecisionLog]) -> str:
    """将历史决策压缩为反思 prompt 可读的摘要文本。"""
    lines: list[str] = []
    for log in past_decisions:
        dj = getattr(log, "decision_json", {}) or {}
        ts = getattr(log, "timestamp", None)
        ts_str = ts.isoformat() if isinstance(ts, datetime) else str(ts)
        rating = dj.get("rating") or dj.get("action", "N/A")
        entry = dj.get("entry_price") or dj.get("price")
        stop = dj.get("stop_loss")
        reason = (dj.get("reason") or "")[:200]
        lines.append(
            f"- [{ts_str}] 评级={rating} 入场价={entry} 止损={stop} "
            f"理由={reason}"
        )
    return "\n".join(lines)


def _to_uuid(value: str | uuid.UUID | None) -> uuid.UUID | None:
    """字符串安全转 UUID;非法或 None 返回 None。"""
    if value is None:
        return None
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError):
        return None


async def _resolve_trader_user_id(trader_id: uuid.UUID | None) -> uuid.UUID | None:
    """将 Trader ID 解析为其归属用户(user_id),匹配 StrategyMemory.trader_id 的 users.id 外键。

    DecisionLog / Position 等表的 trader_id 关联 traders.id;StrategyMemory.trader_id
    外键指向 users.id,故需经 ``Trader.user_id`` 转换。解析失败或 ``trader_id`` 为空时
    返回 None(该列允许为空,不违反外键约束)。
    """
    if trader_id is None:
        return None
    try:
        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(Trader.user_id).where(Trader.id == trader_id).limit(1)
            )
            row = result.first()
            return row[0] if row is not None else None
    except Exception as exc:  # noqa: BLE001
        logger.debug("[memory] 解析 trader→user 失败 %s: %s", trader_id, exc)
        return None


def _to_decimal(val: Decimal | float | int | None) -> Decimal | None:
    """数值安全转 Decimal;None 透传,转换失败时返回 None。"""
    if val is None:
        return None
    if isinstance(val, Decimal):
        return val
    try:
        return Decimal(str(val))
    except (ValueError, ArithmeticError):  # noqa: BLE001
        return None


def _safe_float(val: Decimal | float | int | None) -> float | None:
    """数值安全转 float;None 或转换失败返回 None。"""
    if val is None:
        return None
    try:
        return float(val)
    except (ValueError, TypeError):  # noqa: BLE001
        return None


async def _has_strategy_memory(decision_id: uuid.UUID) -> bool:
    """是否已存在关联该 decision_id 的策略记忆(去重用)。"""
    try:
        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(StrategyMemory.id)
                .where(StrategyMemory.decision_id == decision_id)
                .limit(1)
            )
            return result.first() is not None
    except Exception:  # noqa: BLE001 - 去重失败按"未记录"处理,后续落库唯一约束兜底
        return False


async def _fetch_last_closed_realized_pnl(
    tenant_id: str | uuid.UUID, symbol: str, exchange: str
) -> Decimal | None:
    """读取同品种最近一条已平仓持仓的 realized_pnl(来自本地 Position 表)。

    ``Position.realized_pnl`` 由 positions/aggregator 或 ghost_patrol 在平仓时写入;
    此处直接读取,避免触发重聚合的交易所连接开销。``exchange`` 字符串转 Exchange
    枚举失败时仅按租户 + 品种匹配。
    """
    try:
        tenant_uuid = uuid.UUID(str(tenant_id))
    except (ValueError, TypeError):
        return None
    exch: Exchange | None = None
    try:
        exch = Exchange(exchange)
    except (ValueError, TypeError):
        exch = None
    try:
        async with AsyncSessionLocal() as session:
            stmt = (
                select(Position.realized_pnl)
                .where(
                    Position.tenant_id == tenant_uuid,
                    Position.symbol == symbol,
                    Position.status == PositionStatus.closed,
                    Position.closed_at.isnot(None),
                )
                .order_by(Position.closed_at.desc())
                .limit(1)
            )
            if exch is not None:
                stmt = stmt.where(Position.exchange == exch)
            result = await session.execute(stmt)
            row = result.first()
            return row[0] if row is not None else None
    except Exception as exc:  # noqa: BLE001
        logger.debug("[memory] 读取已平仓持仓 realized_pnl 失败 %s: %s", symbol, exc)
        return None


__all__ = [
    "save_decision",
    "fetch_past_decisions",
    "generate_reflection",
    "get_reflection_context",
    "save_strategy_memory",
    "fetch_strategy_memories",
    "generate_reflection_from_pnl",
    "record_strategy_reflection",
]
