"""TradingAgents 决策服务。

对外暴露 ``run_analysis(tenant_id, symbol, exchange, trade_date)`` 异步方法,
内部运行多智能体决策管线,产出 ``PortfolioDecision`` 并落库 ``DecisionLog`` /
``EvolutionLog``。

管线(参考 TradingAgents 架构):
1. 收集市场数据(``tool_adapter``)
2. 并行运行 3 个分析师(market / sentiment / news,``asyncio.gather``)
3. Bull / Bear 辩论(``max_debate_rounds`` 轮)
4. Research Manager 裁决 → ``ResearchPlan``
5. Trader 提案 → ``TraderProposal``
6. Risk 三方辩论(``max_risk_discuss_rounds`` 轮)
7. 获取历史反思(``memory_adapter``)
8. Portfolio Manager 终裁 → ``PortfolioDecision``
9. 保存决策到 ``DecisionLog`` + ``EvolutionLog``
10. 返回 ``PortfolioDecision``

LLM 调用经 ``ModelRouter``(async 原生,httpx 非阻塞),分析师以 ``asyncio.gather``
并行执行。单个 agent 失败由各 ``run_*`` 函数内部降级,不阻断管线。
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Any, Awaitable, Callable

from ai.agents.model_router import ModelRouter, get_router
from ai.tradingagents_service import agents as ta_agents
from ai.tradingagents_service.config import DEFAULT_CONFIG, TradingAgentsConfig
from ai.tradingagents_service.memory_adapter import (
    get_reflection_context,
    record_strategy_reflection,
    save_decision,
)
from ai.tradingagents_service.schemas import PortfolioDecision
from ai.tradingagents_service.tool_adapter import (
    format_fundamentals_text,
    format_news_text,
    format_onchain_text,
    format_sentiment_text,
    gather_fundamentals_data,
    gather_market_data,
    gather_news_data,
    gather_onchain_data,
    gather_sentiment_data,
)
from common.db import AsyncSessionLocal
from common.models import EvolutionLog

logger = logging.getLogger(__name__)

# SSE 进度回调类型:(stage, status, payload) -> None
# stage 见 _STAGES;status ∈ {"start","done","error"};payload 为可选附载数据。
ProgressCallback = Callable[[str, str, dict[str, Any] | None], Awaitable[None]]


async def _emit(
    cb: ProgressCallback | None,
    stage: str,
    status: str,
    payload: dict[str, Any] | None = None,
) -> None:
    """安全触发进度回调;``cb`` 为 None 或回调异常时静默,绝不阻断管线。"""
    if cb is None:
        return
    try:
        await cb(stage, status, payload)
    except Exception as exc:  # noqa: BLE001 - 回调失败不影响决策
        logger.debug("[service] progress_cb %s/%s 异常: %s", stage, status, exc)


async def run_analysis(
    tenant_id: str | uuid.UUID,
    symbol: str,
    exchange: str,
    trade_date: str | None = None,
    trader_id: str | uuid.UUID | None = None,
    config: TradingAgentsConfig | None = None,
    router: ModelRouter | None = None,
    progress_cb: ProgressCallback | None = None,
) -> PortfolioDecision:
    """运行多智能体决策管线,返回 ``PortfolioDecision``。

    Args:
        tenant_id:租户 ID(用于落库 / 租户隔离)。
        symbol:交易对,如 ``BTC/USDT``。
        exchange:交易所标识,如 ``binance``。
        trade_date:决策参考日期(可选,仅作记录;实时决策忽略)。
        trader_id:交易员 ID(可选)。决策记忆(历史反思 / 落库)依赖此 ID;
            缺失时跳过记忆相关步骤,管线仍正常运行。
        config:决策引擎配置;默认 ``DEFAULT_CONFIG``。
        router:``ModelRouter`` 实例;默认 ``get_router()`` 单例。
        progress_cb:可选 SSE 进度回调 ``(stage, status, payload) -> None``;
            回调异常静默,绝不阻断决策管线。默认 None(行为同旧版)。

    Returns:
        ``PortfolioDecision``;管线任一环节失败均降级为有效决策,不抛错。
    """
    cfg = config or DEFAULT_CONFIG
    rt = router or get_router()
    start = time.perf_counter()

    # 1) 收集市场数据(QF-P1-10:并行拉取新闻/链上/基本面,降低总延迟)
    await _emit(progress_cb, "market_data", "start", {"symbol": symbol, "exchange": exchange})
    bundle = await gather_market_data(tenant_id, symbol, exchange)
    # 并行拉取辅助数据源(新闻/情绪/链上/基本面),互不依赖
    sentiment_data, news_data, onchain_data, fundamentals_data = await asyncio.gather(
        gather_sentiment_data(symbol),
        gather_news_data(symbol),
        gather_onchain_data(symbol),
        gather_fundamentals_data(symbol, exchange, bundle.current_price, bundle.klines),
        return_exceptions=True,
    )
    # 容错:任一数据源异常降级为空,不阻断管线
    if isinstance(sentiment_data, Exception):
        logger.debug("[service] 情绪数据异常 %s: %s", symbol, sentiment_data)
        sentiment_data = {}
    if isinstance(news_data, Exception):
        logger.debug("[service] 新闻数据异常 %s: %s", symbol, news_data)
        news_data = []
    if isinstance(onchain_data, Exception):
        logger.debug("[service] 链上数据异常 %s: %s", symbol, onchain_data)
        onchain_data = {}
    if isinstance(fundamentals_data, Exception):
        logger.debug("[service] 基本面数据异常 %s: %s", symbol, fundamentals_data)
        fundamentals_data = {}

    bundle.sentiment_data = sentiment_data
    bundle.sentiment_text = format_sentiment_text(sentiment_data)
    bundle.news_data = news_data
    bundle.news_text = format_news_text(news_data)
    bundle.onchain_data = onchain_data
    bundle.onchain_text = format_onchain_text(onchain_data)
    bundle.fundamentals_data = fundamentals_data
    bundle.fundamentals_text = format_fundamentals_text(fundamentals_data)
    bundle.whale_transfers = (onchain_data or {}).get("whale_transfers", [])

    await _emit(
        progress_cb,
        "market_data",
        "done",
        {
            "price": float(bundle.current_price) if bundle.current_price else None,
            "news_count": len(news_data) if isinstance(news_data, list) else 0,
            "onchain_snapshots": len((onchain_data or {}).get("snapshots", []))
            if isinstance(onchain_data, dict)
            else 0,
            "has_fundamentals": bool(fundamentals_data),
        },
    )

    # 2) 并行运行分析师
    selected = tuple(cfg.selected_analysts)
    await _emit(progress_cb, "analysts", "start", {"analysts": list(selected)})
    analyst_tasks = [
        ta_agents.run_analyst(role, bundle, symbol, rt, cfg) for role in selected
    ]
    if analyst_tasks:
        results = await asyncio.gather(*analyst_tasks, return_exceptions=False)
    else:
        results = []
    reports: dict[str, str] = {}
    for role, text in zip(selected, results):
        reports[role] = text
    await _emit(progress_cb, "analysts", "done", {"reports_keys": list(reports.keys())})

    # 3) Bull / Bear 辩论
    await _emit(progress_cb, "debate", "start", {"rounds": cfg.max_debate_rounds})
    bull_history: list[str] = []
    bear_history: list[str] = []
    try:
        await ta_agents.run_bull_bear_debate(
            bull_history,
            bear_history,
            reports,
            rt,
            rounds=cfg.max_debate_rounds,
            symbol=symbol,
            current_price=bundle.current_price,
            config=cfg,
        )
    except Exception as exc:  # noqa: BLE001 - 辩论失败不阻断
        logger.warning("[service] Bull/Bear 辩论异常 %s: %s", symbol, exc)
        await _emit(progress_cb, "debate", "error", {"error": "辩论阶段失败,已降级处理"})
    await _emit(
        progress_cb,
        "debate",
        "done",
        {"bull_turns": len(bull_history), "bear_turns": len(bear_history)},
    )

    # 4) Research Manager 裁决
    await _emit(progress_cb, "research", "start")
    research_plan = await ta_agents.run_research_manager(
        (bull_history, bear_history), reports, rt, symbol=symbol, config=cfg
    )
    await _emit(
        progress_cb,
        "research",
        "done",
        {"recommendation": getattr(research_plan, "recommendation", None).value
         if getattr(research_plan, "recommendation", None) else None},
    )

    # 5) Trader 提案
    await _emit(progress_cb, "trader", "start")
    trader_proposal = await ta_agents.run_trader(
        research_plan,
        reports,
        rt,
        symbol=symbol,
        current_price=bundle.current_price,
        config=cfg,
    )
    await _emit(
        progress_cb,
        "trader",
        "done",
        {
            "action": getattr(trader_proposal, "action", None).value
            if getattr(trader_proposal, "action", None) else None,
            "entry_price": getattr(trader_proposal, "entry_price", None),
            "stop_loss": getattr(trader_proposal, "stop_loss", None),
        },
    )

    # 6) Risk 辩论
    await _emit(progress_cb, "risk", "start", {"rounds": cfg.max_risk_discuss_rounds})
    try:
        risk_history = await ta_agents.run_risk_debate(
            trader_proposal,
            reports,
            rt,
            rounds=cfg.max_risk_discuss_rounds,
            research_plan=research_plan,
            symbol=symbol,
            current_price=bundle.current_price,
            config=cfg,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("[service] 风控辩论异常 %s: %s", symbol, exc)
        risk_history = []
        await _emit(progress_cb, "risk", "error", {"error": "风控辩论失败,已降级处理"})
    await _emit(progress_cb, "risk", "done", {"risk_turns": len(risk_history)})

    # 7) 历史反思
    await _emit(progress_cb, "reflection", "start")
    past_reflection = ""
    try:
        past_reflection = await get_reflection_context(
            tenant_id,
            trader_id,
            symbol,
            bundle.current_price,
            rt,
            cfg,
            exchange=exchange,
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("[service] 获取历史反思失败 %s: %s", symbol, exc)
    await _emit(
        progress_cb,
        "reflection",
        "done",
        {"has_reflection": bool(past_reflection), "chars": len(past_reflection)},
    )

    # 8) Portfolio Manager 终裁
    await _emit(progress_cb, "portfolio", "start")
    decision = await ta_agents.run_portfolio_manager(
        trader_proposal,
        research_plan,
        risk_history,
        past_reflection,
        rt,
        symbol=symbol,
        current_price=bundle.current_price,
        config=cfg,
    )

    await _emit(
        progress_cb,
        "portfolio",
        "done",
        {
            "rating": decision.rating.value,
            "price_target": decision.price_target,
            "time_horizon": decision.time_horizon,
        },
    )

    latency_ms = int((time.perf_counter() - start) * 1000)

    # 9) 落库 DecisionLog + EvolutionLog
    await _emit(progress_cb, "persist", "start")
    context = {
        **reports,
        "trader_proposal": trader_proposal,
        "research_plan": research_plan,
        "bull_final": bull_history[-1] if bull_history else "",
        "bear_final": bear_history[-1] if bear_history else "",
        "risk_history": risk_history,
        "reflection": past_reflection,
        "exchange": exchange,
        "trade_date": trade_date,
        # QF-P1-10:持久化结构化市场数据(供辩论回放页展示原始数据源)
        "market_data_bundle": {
            "current_price": float(bundle.current_price) if bundle.current_price else 0.0,
            "news_data": bundle.news_data,
            "onchain_data": bundle.onchain_data,
            "fundamentals_data": bundle.fundamentals_data,
            "whale_transfers": bundle.whale_transfers,
            "indicators": bundle.indicators,
            "knowledge_context": bundle.knowledge_context,
        },
    }
    await save_decision(
        tenant_id,
        trader_id,
        symbol,
        decision,
        context,
        model="tradingagents",
        latency_ms=latency_ms,
    )
    await _save_evolution_record(tenant_id, trader_id, symbol, decision, context)
    await _emit(progress_cb, "persist", "done", {"latency_ms": latency_ms})

    # 10) 异步触发策略记忆:拉取同品种上一条决策对应已平仓持仓的 realized_pnl,
    #     生成反思落库 StrategyMemory,反哺后续决策(失败不阻断,内部自捕获异常)
    # 2026-07-26 CLEAN-16:改用 spawn_background 持强引用,防 GC 导致策略反思
    # 静默丢失(策略记忆不积累,后续决策无法参考历史反思)。
    from common.background_tasks import spawn_background

    spawn_background(
        record_strategy_reflection(tenant_id, trader_id, symbol, exchange),
        name=f"strategy-reflection-{symbol}-{trader_id}",
    )

    logger.info(
        "[service] 决策完成 %s rating=%s latency=%dms",
        symbol,
        decision.rating.value,
        latency_ms,
    )
    return decision


async def _save_evolution_record(
    tenant_id: str | uuid.UUID,
    trader_id: str | uuid.UUID | None,
    symbol: str,
    decision: PortfolioDecision,
    context: dict[str, Any],
) -> None:
    """记录决策事件到 ``EvolutionLog``(type=reflection,审计用)。

    失败不阻断决策。``tenant_id`` 非法时跳过。
    """
    try:
        tenant_uuid = uuid.UUID(str(tenant_id))
    except (ValueError, TypeError):
        return
    trader_uuid: uuid.UUID | None = None
    if trader_id is not None:
        try:
            trader_uuid = uuid.UUID(str(trader_id))
        except (ValueError, TypeError):
            trader_uuid = None

    detail: dict[str, Any] = {
        "symbol": symbol,
        "exchange": context.get("exchange"),
        "rating": decision.rating.value,
        "executive_summary": decision.executive_summary,
        "investment_thesis": decision.investment_thesis,
        "price_target": decision.price_target,
        "time_horizon": decision.time_horizon,
        "has_reflection": bool(context.get("reflection")),
    }
    log = EvolutionLog(
        tenant_id=tenant_uuid,
        trader_id=trader_uuid,
        type="reflection",
        before_metrics={},
        after_metrics={
            "rating": decision.rating.value,
            "price_target": decision.price_target,
        },
        status="validated",
        approved=True,
        detail=detail,
    )
    try:
        async with AsyncSessionLocal() as session:
            session.add(log)
            await session.commit()
    except Exception as exc:  # noqa: BLE001
        logger.warning("[service] EvolutionLog 落库失败 %s: %s", symbol, exc)


__all__ = ["run_analysis", "ProgressCallback"]
