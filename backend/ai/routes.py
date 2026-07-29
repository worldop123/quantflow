"""TradingAgents 决策服务路由。

路由前缀由 ``main.py`` 挂载到 ``/api/v1/ai``:
- POST /analyze         触发多智能体 AI 分析,返回 ``PortfolioDecision``
- POST /analyze/stream  SSE 实时进度流(逐阶段推送 start/done/error 事件)
- GET  /decisions       查询历史决策(租户隔离,支持 symbol / trader_id 过滤)
- GET  /agents/config   读取当前用户的决策引擎配置(合并默认值)
- PUT  /agents/config   更新当前用户的决策引擎配置(持久化到 UserConfig.strategy_overrides)
- GET  /memory          查询策略记忆(StrategyMemory,租户隔离,支持 symbol/exchange 过滤)

权限:触发分析需 tenant_admin / trader / risk 角色;历史查询任何已认证用户可读。
所有操作在租户上下文(RLS)下进行。
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ai.tradingagents_service.config import DEFAULT_CONFIG, TradingAgentsConfig
from ai.tradingagents_service.schemas import (
    PortfolioDecision,
    PortfolioRating,
    rating_to_signal,
)
from ai.tradingagents_service.service import run_analysis
from common.db import get_db
from common.errors import safe_http_detail
from common.models import DecisionLog, Role, StrategyMemory, User
from saas.dependencies import get_current_tenant, get_current_user, require_role
from saas.user_config_service import get_user_config, update_user_config

logger = logging.getLogger(__name__)
ai_router = APIRouter()


# 决策引擎配置持久化键(存于 UserConfig.strategy_overrides["tradingagents"])
_TA_CONFIG_KEY = "tradingagents"

# 分析师全集(供 selected_analysts 校验)QF-P1-10:新增 onchain
_ALL_ANALYSTS: frozenset[str] = frozenset(
    {"market", "sentiment", "news", "fundamentals", "onchain"}
)


# ---------------- schemas ----------------


class AnalyzeRequest(BaseModel):
    """触发 AI 分析请求。"""

    symbol: str = Field(..., description="交易对,如 BTC/USDT")
    exchange: str = Field("binance", description="交易所标识")
    trader_id: str | None = Field(
        None, description="交易员 ID(启用决策记忆 / 历史反思;缺失则跳过记忆)"
    )
    trade_date: str | None = Field(None, description="决策参考日期(可选)")


class AnalyzeResponse(BaseModel):
    """AI 分析响应(终裁决策 + 下游交易信号)。"""

    symbol: str
    exchange: str
    rating: PortfolioRating
    signal: str
    executive_summary: str
    investment_thesis: str
    price_target: float | None = None
    time_horizon: str = "short-term"


class DecisionRead(BaseModel):
    """历史决策条目。"""

    id: uuid.UUID
    timestamp: datetime
    model: str
    symbol: str | None = None
    rating: str | None = None
    signal: str | None = None
    price_target: float | None = None
    executive_summary: str | None = None
    decision_json: dict[str, Any]


# ---------------- 决策详情(辩论回放页用,QF-P1-10)----------------


class DebateContext(BaseModel):
    """多智能体辩论上下文(供 /decisions/{id} 详情页结构化展示)。"""

    bull_final: str = ""
    bear_final: str = ""
    risk_history: list[Any] = Field(default_factory=list)
    reflection: str = ""
    trader_proposal: dict[str, Any] | None = None
    research_plan: dict[str, Any] | None = None


class MarketDataSnapshot(BaseModel):
    """决策时刻的市场数据快照(供回放页展示原始数据源)。"""

    current_price: float | None = None
    news_data: list[dict[str, Any]] = Field(default_factory=list)
    onchain_data: dict[str, Any] = Field(default_factory=dict)
    fundamentals_data: dict[str, Any] = Field(default_factory=dict)
    whale_transfers: list[dict[str, Any]] = Field(default_factory=list)
    indicators: dict[str, Any] = Field(default_factory=dict)
    knowledge_context: str = ""


class DecisionDetail(BaseModel):
    """单条决策详情(含完整辩论上下文 + 原始市场数据快照)。

    供前端 /ai/decisions/[id] 辩论回放页消费。``decision_json`` 保留原始完整
    结构,``debate`` / ``analyst_reports`` / ``market_data`` 为结构化提取便于
    前端按字段渲染。
    """

    id: uuid.UUID
    timestamp: datetime
    model: str
    symbol: str | None = None
    rating: str | None = None
    signal: str | None = None
    price_target: float | None = None
    executive_summary: str | None = None
    investment_thesis: str | None = None
    time_horizon: str | None = None
    latency_ms: int = 0
    trader_id: uuid.UUID | None = None
    # 结构化辩论上下文
    debate: DebateContext = Field(default_factory=DebateContext)
    analyst_reports: dict[str, Any] = Field(default_factory=dict)
    market_data: MarketDataSnapshot = Field(default_factory=MarketDataSnapshot)
    schema_version: str = ""
    # 原始完整 JSON(兜底,供前端调试 / 未知字段访问)
    decision_json: dict[str, Any] = Field(default_factory=dict)


# ---------------- 热力图 schemas----------------


class MemoryHeatmapCell(BaseModel):
    """决策复盘热力图单元格(时间 × 品种 评级)。"""

    symbol: str
    rating: str
    pnl: float | None = None


class MemoryHeatmapRow(BaseModel):
    """决策复盘热力图行(时间)。"""

    time: str
    cells: list[MemoryHeatmapCell]


# ---------------- 决策引擎配置 schemas ----------------


class AgentConfig(BaseModel):
    """决策引擎配置(对外读写模型,字段与 ``TradingAgentsConfig`` 对齐)。

    持久化于 ``UserConfig.strategy_overrides["tradingagents"]``;读取时与
    ``DEFAULT_CONFIG`` 合并(用户未覆盖的字段回退默认值),保证向后兼容。
    """

    max_debate_rounds: int = Field(default=1, ge=1, le=5, description="Bull/Bear 辩论轮数")
    max_risk_discuss_rounds: int = Field(default=1, ge=1, le=5, description="风控三方辩论轮数")
    selected_analysts: list[str] = Field(
        default_factory=lambda: list(DEFAULT_CONFIG.selected_analysts),
        description="启用的分析师(market/sentiment/news/fundamentals/onchain)",
    )
    memory_enabled: bool = Field(default=True, description="是否启用决策记忆(历史反思)")
    memory_max_entries: int = Field(default=100, ge=1, le=1000, description="记忆最大条数")
    memory_history_limit: int = Field(default=10, ge=1, le=100, description="历史决策回看条数")
    report_truncate_chars: int = Field(default=1500, ge=200, le=8000, description="报告截断长度")
    max_tokens: int | None = Field(default=None, ge=1, le=8192, description="单次 LLM 最大生成 token")


class StrategyMemoryRead(BaseModel):
    """策略记忆条目(决策反思 + 实现收益 + Alpha)。"""

    id: uuid.UUID
    symbol: str
    exchange: str
    rating: str
    reflection: str
    realized_pnl: float | None = None
    alpha: float | None = None
    trader_id: uuid.UUID | None = None
    decision_id: uuid.UUID | None = None
    created_at: datetime


# ---------------- 配置合并辅助 ----------------


def _merge_ta_config(stored: dict[str, Any] | None) -> AgentConfig:
    """将持久化 dict 与默认值合并为 ``AgentConfig``。

    仅采纳白名单字段,未知字段忽略;``selected_analysts`` 过滤为合法子集。
    """
    stored = stored or {}
    analysts = stored.get("selected_analysts") or list(DEFAULT_CONFIG.selected_analysts)
    analysts = [a for a in analysts if a in _ALL_ANALYSTS] or list(DEFAULT_CONFIG.selected_analysts)
    try:
        return AgentConfig(
            max_debate_rounds=int(stored.get("max_debate_rounds", DEFAULT_CONFIG.max_debate_rounds)),
            max_risk_discuss_rounds=int(
                stored.get("max_risk_discuss_rounds", DEFAULT_CONFIG.max_risk_discuss_rounds)
            ),
            selected_analysts=analysts,
            memory_enabled=bool(stored.get("memory_enabled", DEFAULT_CONFIG.memory_enabled)),
            memory_max_entries=int(
                stored.get("memory_max_entries", DEFAULT_CONFIG.memory_max_entries)
            ),
            memory_history_limit=int(
                stored.get("memory_history_limit", DEFAULT_CONFIG.memory_history_limit)
            ),
            report_truncate_chars=int(
                stored.get("report_truncate_chars", DEFAULT_CONFIG.report_truncate_chars)
            ),
            max_tokens=stored.get("max_tokens", DEFAULT_CONFIG.max_tokens),
        )
    except (TypeError, ValueError) as exc:
        logger.warning("[agents/config] 合并配置失败,回退默认: %s", exc)
        return AgentConfig()


def _ta_config_to_dataclass(cfg: AgentConfig) -> TradingAgentsConfig:
    """将 ``AgentConfig``(Pydantic)转为 ``TradingAgentsConfig``(dataclass)供管线消费。"""
    return TradingAgentsConfig(
        max_debate_rounds=cfg.max_debate_rounds,
        max_risk_discuss_rounds=cfg.max_risk_discuss_rounds,
        selected_analysts=tuple(cfg.selected_analysts),
        memory_enabled=cfg.memory_enabled,
        memory_max_entries=cfg.memory_max_entries,
        memory_history_limit=cfg.memory_history_limit,
        report_truncate_chars=cfg.report_truncate_chars,
        max_tokens=cfg.max_tokens,
    )


# ---------------- 路由 ----------------


@ai_router.post("/analyze", response_model=AnalyzeResponse)
async def analyze(
    req: AnalyzeRequest,
    user: User = Depends(require_role(Role.tenant_admin, Role.trader, Role.risk)),
) -> AnalyzeResponse:
    """触发多智能体 AI 分析,返回 ``PortfolioDecision`` + 交易信号。

    内部运行完整 TradingAgents 管线(分析师 → 多空辩论 → 研究裁决 → 交易员提案 →
    风控辩论 → 组合经理终裁)。LLM 调用耗时较长(数十秒),前端请设置足够超时。
    """
    try:
        decision: PortfolioDecision = await run_analysis(
            tenant_id=user.tenant_id,
            symbol=req.symbol,
            exchange=req.exchange,
            trade_date=req.trade_date,
            trader_id=req.trader_id,
        )
    except Exception as exc:  # noqa: BLE001 - 管线内部已降级,此处兜底
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=safe_http_detail(exc, "AI 分析失败,请稍后重试", context="ai.analyze"),
        ) from exc

    return AnalyzeResponse(
        symbol=req.symbol,
        exchange=req.exchange,
        rating=decision.rating,
        signal=rating_to_signal(decision.rating),
        executive_summary=decision.executive_summary,
        investment_thesis=decision.investment_thesis,
        price_target=decision.price_target,
        time_horizon=decision.time_horizon,
    )


# ---------------- SSE 实时进度流 ----------------


async def _load_user_ta_config(user: User, session: AsyncSession) -> TradingAgentsConfig:
    """从 ``UserConfig.strategy_overrides`` 读取决策引擎配置,合并默认值。

    读取失败时回退 ``DEFAULT_CONFIG``,绝不阻断分析。
    """
    try:
        cfg = await get_user_config(session, user.id)
        stored = (cfg.strategy_overrides or {}).get(_TA_CONFIG_KEY) or {}
        return _ta_config_to_dataclass(_merge_ta_config(stored))
    except Exception as exc:  # noqa: BLE001
        logger.warning("[ai] 读取用户决策配置失败,回退默认: %s", exc)
        return DEFAULT_CONFIG


@ai_router.post("/analyze/stream")
async def analyze_stream(
    req: AnalyzeRequest,
    user: User = Depends(require_role(Role.tenant_admin, Role.trader, Role.risk)),
    session: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    """SSE 实时进度流:逐阶段推送 TradingAgents 管线进度 + 最终决策。

    事件格式(每行 ``data: <json>\\n\\n``):
    - ``{"stage":"market_data","status":"start",...}`` 阶段开始 / 完成 / 错误
    - ``{"event":"decision","data":{...AnalyzeResponse}}`` 终裁决策
    - ``{"event":"error","error":"..."}`` 管线异常(已降级时不发)
    - ``{"event":"done"}`` 流结束

    前端用 ``EventSource`` 或 ``fetch`` + ``ReadableStream`` 消费;LLM 耗时数十秒。
    """
    cfg = await _load_user_ta_config(user, session)
    # 会话仅用于读取配置,分析管线内部自管 session;释放以免长连接占用
    await session.close()

    queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

    async def progress_cb(stage: str, st: str, payload: dict[str, Any] | None) -> None:
        await queue.put({"stage": stage, "status": st, "data": payload or {}})

    async def _run() -> None:
        try:
            decision = await run_analysis(
                tenant_id=user.tenant_id,
                symbol=req.symbol,
                exchange=req.exchange,
                trade_date=req.trade_date,
                trader_id=req.trader_id,
                config=cfg,
                progress_cb=progress_cb,
            )
            await queue.put(
                {
                    "event": "decision",
                    "data": AnalyzeResponse(
                        symbol=req.symbol,
                        exchange=req.exchange,
                        rating=decision.rating,
                        signal=rating_to_signal(decision.rating),
                        executive_summary=decision.executive_summary,
                        investment_thesis=decision.investment_thesis,
                        price_target=decision.price_target,
                        time_horizon=decision.time_horizon,
                    ).model_dump(mode="json"),
                }
            )
        except Exception as exc:  # noqa: BLE001 - 管线异常经 SSE 通知前端
            logger.warning("[ai/stream] 分析异常 %s: %s", req.symbol, exc)
            await queue.put({"event": "error", "error": "AI 分析失败,请稍后重试"})
        finally:
            await queue.put(None)  # 哨兵:流结束

    task = asyncio.create_task(_run())

    async def event_gen():
        try:
            while True:
                item = await queue.get()
                if item is None:
                    yield "data: {\"event\":\"done\"}\n\n"
                    break
                yield f"data: {json.dumps(item, ensure_ascii=False, default=str)}\n\n"
        finally:
            if not task.done():
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",  # nginx 透传,禁缓冲
        },
    )


# ---------------- 决策引擎配置 GET/PUT ----------------


@ai_router.get("/agents/config", response_model=AgentConfig)
async def get_agent_config(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> AgentConfig:
    """读取当前用户的决策引擎配置(与默认值合并)。

    持久化于 ``UserConfig.strategy_overrides["tradingagents"]``;未配置时返回默认值。
    """
    cfg = await get_user_config(session, user.id)
    stored = (cfg.strategy_overrides or {}).get(_TA_CONFIG_KEY) or {}
    return _merge_ta_config(stored)


@ai_router.put("/agents/config", response_model=AgentConfig)
async def update_agent_config(
    body: AgentConfig,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> AgentConfig:
    """更新当前用户的决策引擎配置。

    整体覆盖 ``UserConfig.strategy_overrides["tradingagents"]``;校验由 Pydantic 完成。
    热生效:下次 ``/analyze`` / ``/analyze/stream`` 调用即读取新配置,无需重启。
    """
    # 过滤合法分析师子集(冗余保险,Pydantic 已校验类型)
    analysts = [a for a in body.selected_analysts if a in _ALL_ANALYSTS] or list(
        DEFAULT_CONFIG.selected_analysts
    )
    payload = body.model_dump()
    payload["selected_analysts"] = analysts
    cfg = await get_user_config(session, user.id)
    overrides = dict(cfg.strategy_overrides or {})
    overrides[_TA_CONFIG_KEY] = payload
    await update_user_config(session, user.id, {"strategy_overrides": overrides})
    await session.commit()
    return _merge_ta_config(payload)


# ---------------- 策略记忆查询 ----------------


@ai_router.get("/memory", response_model=list[StrategyMemoryRead])
async def list_strategy_memory(
    symbol: str | None = Query(None, description="按交易对过滤"),
    exchange: str | None = Query(None, description="按交易所过滤"),
    trader_id: uuid.UUID | None = Query(None, description="按交易员过滤"),
    limit: int = Query(50, ge=1, le=500),
    user: User = Depends(get_current_tenant),
    session: AsyncSession = Depends(get_db),
) -> list[StrategyMemoryRead]:
    """查询策略记忆(决策反思 + 实现收益 + Alpha,租户隔离)。

    按时间倒序;支持 symbol / exchange / trader_id 过滤。策略记忆由决策完成后
    异步任务 ``record_strategy_reflection`` 自动生成(拉取已平仓持仓 realized_pnl)。
    """
    q = select(StrategyMemory).where(StrategyMemory.tenant_id == user.tenant_id)
    if symbol:
        q = q.where(StrategyMemory.symbol == symbol)
    if exchange:
        q = q.where(StrategyMemory.exchange == exchange)
    if trader_id:
        q = q.where(StrategyMemory.trader_id == trader_id)
    q = q.order_by(StrategyMemory.created_at.desc()).limit(limit)
    result = await session.execute(q)
    rows = list(result.scalars().all())

    def _f(v: Any) -> float | None:
        return float(v) if v is not None else None

    return [
        StrategyMemoryRead(
            id=r.id,
            symbol=r.symbol,
            exchange=r.exchange,
            rating=r.rating,
            reflection=r.reflection or "",
            realized_pnl=_f(r.realized_pnl),
            alpha=_f(r.alpha),
            trader_id=r.trader_id,
            decision_id=r.decision_id,
            created_at=r.created_at,
        )
        for r in rows
    ]


@ai_router.get("/decisions", response_model=list[DecisionRead])
async def list_decisions(
    symbol: str | None = Query(None, description="按交易对过滤"),
    trader_id: uuid.UUID | None = Query(None, description="按交易员过滤"),
    limit: int = Query(50, ge=1, le=500),
    user: User = Depends(get_current_tenant),
    session: AsyncSession = Depends(get_db),
) -> list[DecisionRead]:
    """查询历史 AI 决策(按租户隔离)。"""
    q = select(DecisionLog).where(DecisionLog.tenant_id == user.tenant_id)
    if symbol:
        q = q.where(DecisionLog.decision_json["symbol"].astext == symbol)
    if trader_id:
        q = q.where(DecisionLog.trader_id == trader_id)
    q = q.order_by(DecisionLog.timestamp.desc()).limit(limit)
    result = await session.execute(q)
    rows = list(result.scalars().all())
    return [_to_decision_read(r) for r in rows]


@ai_router.get("/decisions/{decision_id}", response_model=DecisionDetail)
async def get_decision_detail(
    decision_id: uuid.UUID,
    user: User = Depends(get_current_tenant),
    session: AsyncSession = Depends(get_db),
) -> DecisionDetail:
    """查询单条决策详情(含完整辩论上下文 + 原始市场数据快照)。

    供前端 /ai/decisions/[id] 辩论回放页消费。返回结构化字段:
    - ``debate``: 多空辩论最终陈述 / 风控辩论历史 / 交易员提案 / 研究计划
    - ``analyst_reports``: 各分析师(market/sentiment/news/fundamentals/onchain)报告
    - ``market_data``: 决策时刻的市场数据快照(新闻列表 / 链上指标 / 鲸鱼转账 / 基本面)
    - ``decision_json``: 原始完整 JSON(兜底)

    租户隔离:仅返回当前租户的决策;越权访问返回 404(不暴露存在性)。
    """
    q = select(DecisionLog).where(
        DecisionLog.id == decision_id,
        DecisionLog.tenant_id == user.tenant_id,
    )
    result = await session.execute(q)
    log = result.scalar_one_or_none()
    if log is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="决策不存在或无权访问",
        )
    return _to_decision_detail(log)


# ---------------- 决策复盘热力图----------------


@ai_router.get("/heatmap/memory", response_model=list[MemoryHeatmapRow])
async def get_memory_heatmap(
    days: int = Query(7, ge=1, le=365, description="聚合天数"),
    user: User = Depends(get_current_tenant),
    session: AsyncSession = Depends(get_db),
) -> list[MemoryHeatmapRow]:
    """决策复盘热力图:时间(行)× 品种(列)的决策评级矩阵。

    从 DecisionLog 表按日期 + 品种分组,每组取最新一条决策的评级
    (Buy / Overweight / Hold / Underweight / Sell)。评级与品种取自
    decision_json(symbol / rating,兼容 portfolio_decision.rating)。
    """
    cutoff = datetime.now(tz=timezone.utc) - timedelta(days=days)
    stmt = (
        select(DecisionLog)
        .where(
            DecisionLog.tenant_id == user.tenant_id,
            DecisionLog.timestamp >= cutoff,
        )
        .order_by(DecisionLog.timestamp.desc())
    )
    result = await session.execute(stmt)
    rows = list(result.scalars().all())

    # 按日期 → 品种 分组,每组保留最新决策(rows 已按时间倒序,首次出现即最新)
    by_date: dict[str, dict[str, MemoryHeatmapCell]] = defaultdict(dict)
    for log in rows:
        dj: dict[str, Any] = getattr(log, "decision_json", {}) or {}
        symbol = dj.get("symbol")
        if not symbol:
            continue
        portfolio = dj.get("portfolio_decision") or {}
        rating = dj.get("rating") or portfolio.get("rating") or ""
        date_str = getattr(log, "timestamp").strftime("%Y-%m-%d")
        if symbol in by_date[date_str]:
            continue  # 已保留该品种当日最新决策
        pnl_val: float | None = None
        pnl_raw = dj.get("pnl")
        if isinstance(pnl_raw, (int, float)):
            pnl_val = float(pnl_raw)
        by_date[date_str][symbol] = MemoryHeatmapCell(
            symbol=symbol, rating=str(rating), pnl=pnl_val
        )

    return [
        MemoryHeatmapRow(time=d, cells=list(by_date[d].values()))
        for d in sorted(by_date.keys())
    ]


# ---------------- 辅助 ----------------


def _to_decision_read(log: DecisionLog) -> DecisionRead:
    """将 ``DecisionLog`` 行转为响应模型。"""
    dj: dict[str, Any] = getattr(log, "decision_json", {}) or {}
    portfolio = dj.get("portfolio_decision") or {}
    rating = dj.get("rating") or portfolio.get("rating")
    signal = dj.get("action") or (
        rating_to_signal(PortfolioRating(rating)) if rating in {r.value for r in PortfolioRating} else None
    )
    return DecisionRead(
        id=getattr(log, "id"),
        timestamp=getattr(log, "timestamp"),
        model=getattr(log, "model", ""),
        symbol=dj.get("symbol"),
        rating=rating,
        signal=signal,
        price_target=dj.get("price") or portfolio.get("price_target"),
        executive_summary=(dj.get("reason") or portfolio.get("executive_summary") or "")[:1000],
        decision_json=dj,
    )


def _to_decision_detail(log: DecisionLog) -> DecisionDetail:
    """将 ``DecisionLog`` 行转为详情响应模型(QF-P1-10 辩论回放页用)。

    从 ``decision_json.context`` 提取结构化辩论上下文(由 ``memory_adapter.
    _serialize_debate_context`` 持久化),兼容 v1(无 market_data)与 v2(含
    market_data)两种 schema_version。旧决策无 context 时返回空字段,不抛错。

    2026-07-26 STAB(solo-017):兼容 trader_engine 写入的决策日志(无 context)。
    trader_engine._log_decision 写入的 decision_json 含 action/side/price/
    stop_loss/take_profit/confidence/reason 等交易字段,但无 context。原实现
    只从 context 提取,导致 trader 决策详情页全部字段为空,前端显示
    "noDebateContext"提示 → 用户感知"AI 决策和对话上下文详情不显示"。
    现兜底:context 缺失时,从 trader 字段反向构造 debate.trader_proposal
    与 schema_version="v1-trader",让前端能展示 trader 决策基本信息。
    """
    dj: dict[str, Any] = getattr(log, "decision_json", {}) or {}
    portfolio = dj.get("portfolio_decision") or {}
    rating = dj.get("rating") or portfolio.get("rating")
    signal = dj.get("action") or (
        rating_to_signal(PortfolioRating(rating)) if rating in {r.value for r in PortfolioRating} else None
    )
    context = dj.get("context") or {}
    has_full_context = bool(context)
    debate_data = context.get("debate") or {}
    analyst_reports = context.get("analyst_reports") or {}
    market_data_raw = context.get("market_data") or {}
    schema_version = context.get("schema_version", "")

    # 构建辩论上下文
    if has_full_context:
        debate = DebateContext(
            bull_final=debate_data.get("bull_final", "") or "",
            bear_final=debate_data.get("bear_final", "") or "",
            risk_history=debate_data.get("risk_history", []) or [],
            reflection=debate_data.get("reflection", "") or "",
            trader_proposal=debate_data.get("trader_proposal"),
            research_plan=debate_data.get("research_plan"),
        )
    else:
        # 兜底:trader_engine 写入的决策(无 context),从交易字段构造 trader_proposal
        # 让前端详情页能展示基本信息(action/side/price/stop_loss/take_profit),
        # 而非显示"noDebateContext"空白。
        trader_proposal_fallback: dict[str, Any] = {
            "action": dj.get("action"),
            "side": dj.get("side"),
            "entry_price": dj.get("price"),
            "stop_loss": dj.get("stop_loss"),
            "take_profit": dj.get("take_profit"),
            "position_sizing": dj.get("amount"),
            "confidence": dj.get("confidence"),
            "risk_note": dj.get("risk_note"),
        }
        debate = DebateContext(
            bull_final="",
            bear_final="",
            risk_history=[],
            reflection="",
            trader_proposal=trader_proposal_fallback,
            research_plan=None,
        )
        if not schema_version:
            schema_version = "v1-trader"

    # 构建市场数据快照(v1 旧决策无此字段,返回空 snapshot)
    market_data = MarketDataSnapshot(
        current_price=market_data_raw.get("current_price") or dj.get("price"),
        news_data=market_data_raw.get("news_data", []) or [],
        onchain_data=market_data_raw.get("onchain_data", {}) or {},
        fundamentals_data=market_data_raw.get("fundamentals_data", {}) or {},
        whale_transfers=market_data_raw.get("whale_transfers", []) or [],
        indicators=market_data_raw.get("indicators", {}) or {},
        knowledge_context=market_data_raw.get("knowledge_context", "") or "",
    )

    return DecisionDetail(
        id=getattr(log, "id"),
        timestamp=getattr(log, "timestamp"),
        model=getattr(log, "model", ""),
        symbol=dj.get("symbol"),
        rating=rating,
        signal=signal,
        price_target=dj.get("price") or portfolio.get("price_target"),
        executive_summary=(dj.get("reason") or portfolio.get("executive_summary") or "")[:2000],
        investment_thesis=portfolio.get("investment_thesis"),
        time_horizon=portfolio.get("time_horizon"),
        latency_ms=getattr(log, "latency_ms", 0) or 0,
        trader_id=getattr(log, "trader_id", None),
        debate=debate,
        analyst_reports=analyst_reports,
        market_data=market_data,
        schema_version=schema_version,
        decision_json=dj,
    )


__all__ = ["ai_router"]
