"""持仓路由:聚合查询 / WebSocket 实时推送 / 幽灵巡检触发(12.2 后端 API)。

路由前缀由 ``main.py`` 挂载到 ``/api/v1/positions``:
- GET  /{tenant_id}                跨所聚合持仓(优先读 Redis 缓存,可强制刷新)
- WS   /{tenant_id}/stream         实时持仓推送(订阅 Redis pub/sub 频道转发)
- POST /ghost-patrol/run           手动触发幽灵持仓巡检

权限:
- GET / WS:tenant_admin / trader / risk / viewer 可读;
- POST 巡检:仅 risk / tenant_admin(可能产生接管写库 + 补挂交易所原生条件单)。

WebSocket 鉴权:OAuth2 Bearer 依赖 HTTP header,WS 无法传递,改用 query 参数
``?token=<access_token>``,解析后校验 token 中 tid 与路径 tenant_id 一致
(或为 tenant_admin 跨租户访问)。所有持仓来自交易所真实 API,绝不 mock。
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections import defaultdict
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from pydantic import BaseModel, Field
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from common.db import AsyncSessionLocal, get_db
from common.models import (
    Exchange,
    Position,
    PositionStatus,
    ReconciliationLog,
    Role,
    Trader,
    TraderTradeType,
    User,
)
from common.redis_client import get_redis
from common.rls import set_tenant_id
from common.security import TOKEN_TYPE_ACCESS, TokenError, decode_token
from execution.connection_manager import get_connection_manager
from execution.exchange_adapter import ExchangeError
from positions.aggregator import PositionAggregator
from positions.ghost_patrol import GhostPatrol
from risk.position_guard import get_position_guard
from saas.dependencies import require_role

logger = logging.getLogger(__name__)

positions_router = APIRouter()

# 2026-07-29 SWR 后台刷新任务表:per-tenant 去重(同一租户同时只允许一个后台聚合),
# 强引用防 GC(与 market_data.bus._spawn_background 同款语义)。
_bg_aggregate_tasks: dict[str, asyncio.Task[None]] = {}


def _spawn_bg_aggregate(tenant_id: uuid.UUID) -> None:
    """后台异步刷新持仓聚合(结果写入鲜/陈缓存,前端下轮请求即取到新数据)。"""
    key = str(tenant_id)
    existing = _bg_aggregate_tasks.get(key)
    if existing is not None and not existing.done():
        return  # 已有在跑任务,去重

    async def _run() -> None:
        try:
            await PositionAggregator().aggregate(tenant_id)
        except Exception as exc:  # noqa: BLE001 - 后台刷新失败不影响请求链路
            logger.warning("后台持仓聚合失败 tenant=%s: %s", tenant_id, exc)

    task = asyncio.create_task(_run(), name=f"bg-aggregate-{key[:8]}")
    _bg_aggregate_tasks[key] = task
    task.add_done_callback(lambda _: _bg_aggregate_tasks.pop(key, None))


# ---------------- schemas ----------------


class PositionItem(BaseModel):
    """聚合持仓条目(对应 ``AggregatedPosition``)。"""

    tenant_id: str
    exchange: str
    is_testnet: bool
    symbol: str
    trade_type: str
    side: str
    amount: float
    entry_price: float | None = None
    current_price: float | None = None
    unrealized_pnl: float
    realized_pnl: float
    # 2026-07-28:与 aggregator.AggregatedPosition 对齐允许 None
    # (Binance 现货/部分合约持仓交易所不返回杠杆;原 float 必填导致 /positions 500)
    leverage: float | None = None
    margin: float | None = None
    liquidation_price: float | None = None
    source: str = "exchange"
    trader_id: str | None = None
    api_key_id: str | None = None
    extra: dict[str, Any] = Field(default_factory=dict)
    # 持仓保护(止盈止损,solo-006 续):native / local_degraded / skipped / null
    stop_loss_price: float | None = None
    take_profit_price: float | None = None
    protection_mode: str | None = None
    # 本地 Position 行 ID(前端调 /positions/{id}/protection 用)
    position_id: str | None = None


class PositionsResponse(BaseModel):
    """聚合持仓响应。"""

    tenant_id: str
    timestamp: str
    cached: bool
    positions: list[PositionItem]


# ---------------- 余额聚合 schemas(QF-P1-4)----------------


class BalanceItem(BaseModel):
    """单币种在某交易所的余额条目。"""

    exchange: str
    is_testnet: bool
    asset: str
    free: float
    used: float
    total: float
    usdt_value: float | None = None
    price: float | None = None
    account_type: str = "spot"


class ExchangeBalanceGroupResponse(BaseModel):
    """某交易所(含 testnet/mainnet)的余额汇总。"""

    exchange: str
    is_testnet: bool
    balances: list[BalanceItem] = Field(default_factory=list)
    total_usdt_value: float = 0.0
    error: str | None = None


class AssetTotalItem(BaseModel):
    """跨所同币种聚合汇总。"""

    asset: str
    total_free: float
    total_used: float
    total_amount: float
    usdt_value: float | None = None
    price: float | None = None
    exchange_count: int = 0


class BalancesResponse(BaseModel):
    """跨所账户余额聚合响应(QF-P1-4)。"""

    tenant_id: str
    timestamp: str
    cached: bool
    total_usdt_value: float
    exchanges: list[ExchangeBalanceGroupResponse]
    assets: list[AssetTotalItem]


class GhostPatrolRunRequest(BaseModel):
    """手动触发巡检请求体。"""

    tenant_id: uuid.UUID


class GhostDiffItem(BaseModel):
    """巡检差异条目(对应 ``GhostDiff``)。"""

    kind: str
    tenant_id: str
    exchange: str
    is_testnet: bool
    symbol: str
    side: str
    remote_amount: float = 0.0
    local_amount: float = 0.0
    entry_price: float | None = None
    detail: str = ""
    taken_over: bool = False
    conditional_placed: str = ""
    trader_id: str | None = None
    extra: dict[str, Any] = Field(default_factory=dict)


class GhostPatrolRunResponse(BaseModel):
    """巡检结果响应。"""

    tenant_id: str
    diffs: list[GhostDiffItem]
    triggered_at: str


# ---------------- 对账日志 schemas(solo-019 S-3,2026-07-26)----------------


class ReconciliationLogItem(BaseModel):
    """单条对账日志(对应 ReconciliationLog ORM)。"""

    id: str
    tenant_id: str
    exchange: str
    is_testnet: bool
    trade_type: str
    kind: str
    symbol: str
    side: str
    local_amount: float | None = None
    remote_amount: float | None = None
    detail: str
    detected_at: str
    resolved_at: str | None = None
    resolution: str | None = None
    position_id: str | None = None
    trader_id: str | None = None


class ReconciliationLogsResponse(BaseModel):
    """对账日志列表响应(分页)。"""

    items: list[ReconciliationLogItem]
    total: int
    limit: int
    offset: int


class ReconciliationSummaryItem(BaseModel):
    """对账日志按 kind 聚合的统计条目。"""

    kind: str
    count: int
    last_detected_at: str | None = None


class ReconciliationSummaryResponse(BaseModel):
    """对账日志统计响应(按 kind 聚合)。"""

    total: int
    unresolved: int
    by_kind: list[ReconciliationSummaryItem]
    last_detected_at: str | None = None


# ---------------- 热力图 schemas----------------


class TradingHeatmapCell(BaseModel):
    """交易热力图单元格(品种 × 时间段 盈亏)。"""

    time: str
    pnl: float
    count: int


class TradingHeatmapRow(BaseModel):
    """交易热力图行(品种)。"""

    symbol: str
    cells: list[TradingHeatmapCell]


class StrategyHeatmapCell(BaseModel):
    """策略热力图单元格(策略 × 品种 胜率)。"""

    symbol: str
    win_rate: float
    trades: int


class StrategyHeatmapRow(BaseModel):
    """策略热力图行(策略)。"""

    strategy: str
    cells: list[StrategyHeatmapCell]


# ---------------- 聚合持仓查询 ----------------


@positions_router.get("", response_model=PositionsResponse)
async def get_my_positions(
    refresh: bool = Query(False, description="强制刷新(忽略缓存,实时聚合)"),
    trader_id: str | None = Query(
        None,
        description="按交易员过滤持仓(solo-019 S-2:/traders/[id] 用,只返回该交易员关联的真实持仓)",
    ),
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)
    ),
    session: AsyncSession = Depends(get_db),
) -> PositionsResponse:
    """查询当前登录用户租户的跨所聚合持仓(从 JWT 推断 tenant_id)。

    与 GET /{tenant_id} 功能相同,但无需前端传 tenant_id。

    2026-07-26 S-2:新增 ``trader_id`` 过滤参数。前端 /traders/[id] 详情页改用本端点
    (替代 executionApi.listPositions 查本地 Position 表),避免显示 phantom 持仓
    (本地有但交易所已平仓的残留行)。aggregator 返回的持仓含 trader_id 字段
    (本地推断,从 Position 表关联),按此过滤即得该交易员的真实持仓。
    """
    return await get_positions(
        tenant_id=user.tenant_id,
        refresh=refresh,
        trader_id=trader_id,
        user=user,
        session=session,
    )


# ---------------- 跨所余额聚合(QF-P1-4)----------------


@positions_router.get("/balances", response_model=BalancesResponse)
async def get_my_balances(
    refresh: bool = Query(False, description="强制刷新(忽略缓存,实时聚合)"),
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)
    ),
) -> BalancesResponse:
    """查询当前登录用户租户的跨所账户余额聚合(从 JWT 推断 tenant_id)。

    遍历租户所有已托管 API Key 的交易所,拉取现货 + 合约余额,按币种聚合
    并以 USDT 估值。默认优先读 Redis 缓存(15s TTL),``refresh=true``
    或缓存 miss 时实时聚合(交易所真实 API)。

    响应结构:
    - ``exchanges``:按交易所分组的余额明细(含 testnet / mainnet 区分);
    - ``assets``:跨所同币种汇总(总量 / USDT 估值 / 出现在几个交易所);
    - ``total_usdt_value``:全部资产 USDT 估值总计。

    所有余额来自交易所真实 API,绝不 mock。
    """
    from positions.balance_aggregator import BalanceAggregator  # noqa: PLC0415

    aggregator = BalanceAggregator()
    cached = None if refresh else await aggregator.get_cached(user.tenant_id)
    if cached is not None:
        return _balances_snapshot_to_response(cached, cached_flag=True)

    snapshot = await aggregator.aggregate(user.tenant_id)
    return _balances_snapshot_to_response(snapshot, cached_flag=False)


def _balances_snapshot_to_response(
    snapshot: "BalancesSnapshotLike", cached_flag: bool
) -> BalancesResponse:
    """将 ``BalancesSnapshot`` dataclass 转为 ``BalancesResponse`` Pydantic 模型。"""

    return BalancesResponse(
        tenant_id=snapshot.tenant_id,
        timestamp=snapshot.timestamp,
        cached=cached_flag,
        total_usdt_value=snapshot.total_usdt_value,
        exchanges=[
            ExchangeBalanceGroupResponse(
                exchange=g.exchange,
                is_testnet=g.is_testnet,
                balances=[
                    BalanceItem(
                        exchange=b.exchange,
                        is_testnet=b.is_testnet,
                        asset=b.asset,
                        free=b.free,
                        used=b.used,
                        total=b.total,
                        usdt_value=b.usdt_value,
                        price=b.price,
                        account_type=b.account_type,
                    )
                    for b in g.balances
                ],
                total_usdt_value=g.total_usdt_value,
                error=g.error,
            )
            for g in snapshot.exchanges
        ],
        assets=[
            AssetTotalItem(
                asset=a.asset,
                total_free=a.total_free,
                total_used=a.total_used,
                total_amount=a.total_amount,
                usdt_value=a.usdt_value,
                price=a.price,
                exchange_count=a.exchange_count,
            )
            for a in snapshot.assets
        ],
    )


@positions_router.get(
    "/{tenant_id}",
    response_model=PositionsResponse,
)
async def get_positions(
    tenant_id: uuid.UUID,
    refresh: bool = Query(False, description="强制刷新(忽略缓存,实时聚合)"),
    trader_id: str | None = Query(
        None,
        description="按交易员过滤持仓(solo-019 S-2):仅返回 trader_id 匹配的持仓,"
        "用于 /traders/[id] 详情页避免显示 phantom 本地残留",
    ),
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)
    ),
    session: AsyncSession = Depends(get_db),
) -> PositionsResponse:
    """查询租户跨所聚合持仓。

    默认优先读 Redis 缓存(15s TTL,见 ``PositionAggregator``);
    ``refresh=true`` 或缓存 miss 时实时聚合(交易所真实 API)。

    2026-07-26 S-2:``trader_id`` 非空时,按 ``AggregatedPosition.trader_id`` 过滤。
    aggregator 返回的持仓 trader_id 从本地 Position 表关联(可能为 None 表示外部开仓),
    过滤后只返回该交易员关联的真实持仓,避免前端 /traders/[id] 显示本地残留的 phantom。
    过滤在缓存与实时两条路径都生效,确保一致性。
    """
    await set_tenant_id(session, user.tenant_id)
    # 跨租户访问仅 tenant_admin(实际生产由 RLS 兜底)
    if user.tenant_id != tenant_id and user.role != Role.tenant_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="无权访问该租户持仓"
        )

    aggregator = PositionAggregator()
    cached = None if refresh else await aggregator.get_cached(tenant_id)
    if cached is not None:
        # S-2:缓存路径也按 trader_id 过滤
        filtered = (
            [p for p in cached if p.trader_id == trader_id]
            if trader_id
            else cached
        )
        return PositionsResponse(
            tenant_id=str(tenant_id),
            timestamp=datetime.now(tz=timezone.utc).isoformat(),
            cached=True,
            positions=[PositionItem(**asdict(p)) for p in filtered],
        )

    # 2026-07-29 SWR:鲜缓存 miss 时先返回陈旧缓存(10min TTL)并后台异步刷新,
    # 避免同步 aggregate() 串行调交易所 API 卡死请求(实测 30s+,首页/持仓页卡死根因)。
    stale = None if refresh else await aggregator.get_stale(tenant_id)
    if stale is not None:
        _spawn_bg_aggregate(tenant_id)
        filtered = (
            [p for p in stale if p.trader_id == trader_id]
            if trader_id
            else stale
        )
        return PositionsResponse(
            tenant_id=str(tenant_id),
            timestamp=datetime.now(tz=timezone.utc).isoformat(),
            cached=True,
            positions=[PositionItem(**asdict(p)) for p in filtered],
        )

    # 无任何缓存(首次):限时聚合,超时返回空列表而非挂死请求
    try:
        positions = await asyncio.wait_for(
            aggregator.aggregate(tenant_id), timeout=12.0
        )
    except TimeoutError:
        logger.warning(
            "持仓聚合超时(12s) tenant=%s,返回空列表兜底(后台重试刷新)", tenant_id
        )
        _spawn_bg_aggregate(tenant_id)
        positions = []
    # S-2:实时路径按 trader_id 过滤
    if trader_id:
        positions = [p for p in positions if p.trader_id == trader_id]
    return PositionsResponse(
        tenant_id=str(tenant_id),
        timestamp=datetime.now(tz=timezone.utc).isoformat(),
        cached=False,
        positions=[PositionItem(**asdict(p)) for p in positions],
    )


# ---------------- 热力图聚合----------------


@positions_router.get("/heatmap/trading", response_model=list[TradingHeatmapRow])
async def get_trading_heatmap(
    days: int = Query(7, ge=1, le=365, description="聚合天数"),
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)
    ),
    session: AsyncSession = Depends(get_db),
) -> list[TradingHeatmapRow]:
    """交易热力图:品种(行)× 时间段(列)的盈亏矩阵。

    从 Position 表按品种 + 开仓日期聚合,盈亏 = 已实现 + 未实现。
    排除幽灵持仓(is_ghost),仅统计真实成交。
    """
    await set_tenant_id(session, user.tenant_id)
    cutoff = datetime.now(tz=timezone.utc) - timedelta(days=days)
    day = func.date_trunc("day", Position.opened_at)
    stmt = (
        select(
            Position.symbol,
            day.label("day"),
            func.coalesce(
                func.sum(Position.realized_pnl + Position.unrealized_pnl), 0
            ).label("pnl"),
            func.count(Position.id).label("cnt"),
        )
        .where(
            Position.tenant_id == user.tenant_id,
            Position.opened_at >= cutoff,
            Position.is_ghost.is_(False),
        )
        .group_by(Position.symbol, day)
        .order_by(Position.symbol, day)
    )
    result = await session.execute(stmt)
    rows = result.all()

    by_symbol: dict[str, list[TradingHeatmapCell]] = defaultdict(list)
    for symbol, day_val, pnl, cnt in rows:
        time_str = day_val.strftime("%Y-%m-%d") if day_val is not None else ""
        by_symbol[symbol].append(
            TradingHeatmapCell(
                time=time_str,
                pnl=float(pnl or 0),
                count=int(cnt or 0),
            )
        )
    return [
        TradingHeatmapRow(symbol=s, cells=cells)
        for s, cells in sorted(by_symbol.items())
    ]


@positions_router.get("/heatmap/strategy", response_model=list[StrategyHeatmapRow])
async def get_strategy_heatmap(
    days: int = Query(7, ge=1, le=365, description="聚合天数"),
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)
    ),
    session: AsyncSession = Depends(get_db),
) -> list[StrategyHeatmapRow]:
    """策略热力图:策略(行)× 品种(列)的胜率矩阵。

    从 Position + Trader 关联聚合:已平仓持仓(realized_pnl > 0 计为胜)。
    策略取自 Trader.strategy_plugin,trader_id 缺失时归为"未关联策略"。
    """
    await set_tenant_id(session, user.tenant_id)
    cutoff = datetime.now(tz=timezone.utc) - timedelta(days=days)
    stmt = (
        select(
            Trader.strategy_plugin,
            Position.symbol,
            func.count(Position.id).label("trades"),
            func.sum(case((Position.realized_pnl > 0, 1), else_=0)).label("wins"),
        )
        .select_from(Position)
        .outerjoin(Trader, Position.trader_id == Trader.id)
        .where(
            Position.tenant_id == user.tenant_id,
            Position.status == PositionStatus.closed,
            Position.closed_at >= cutoff,
            Position.is_ghost.is_(False),
        )
        .group_by(Trader.strategy_plugin, Position.symbol)
        .order_by(Trader.strategy_plugin, Position.symbol)
    )
    result = await session.execute(stmt)
    rows = result.all()

    by_strategy: dict[str, list[StrategyHeatmapCell]] = defaultdict(list)
    for strategy, symbol, trades, wins in rows:
        t = int(trades or 0)
        w = int(wins or 0)
        by_strategy[strategy or "未关联策略"].append(
            StrategyHeatmapCell(
                symbol=symbol,
                win_rate=(w / t) if t > 0 else 0.0,
                trades=t,
            )
        )
    return [
        StrategyHeatmapRow(strategy=s, cells=cells)
        for s, cells in sorted(by_strategy.items())
    ]


# ---------------- WebSocket 实时推送 ----------------


async def _ws_safe_send_text(websocket: WebSocket, data: str) -> bool:
    """安全发送 WS 文本帧;客户端已断开返回 False(不抛 RuntimeError)。

    2026-07-25 STAB:与 main.py._ws_safe_send 同款。客户端断开时 send_text 抛
    RuntimeError,被外层 except Exception 捕获后输出 warning 日志,造成刷屏。
    本助手捕获连接类异常返回 False,上层循环据此退出走 finally 清理。
    """
    try:
        await websocket.send_text(data)
        return True
    except (RuntimeError, WebSocketDisconnect, ConnectionError) as exc:
        logger.debug("持仓 WS send 失败(客户端已断开) tenant err=%s", exc)
        return False


async def _ws_safe_send_json(websocket: WebSocket, payload: Any) -> bool:
    """安全发送 WS JSON 帧;客户端已断开返回 False。"""
    try:
        await websocket.send_json(payload)
        return True
    except (RuntimeError, WebSocketDisconnect, ConnectionError) as exc:
        logger.debug("持仓 WS send_json 失败(客户端已断开) err=%s", exc)
        return False


@positions_router.websocket("/{tenant_id}/stream")
async def positions_stream(
    websocket: WebSocket,
    tenant_id: uuid.UUID,
    token: str = Query(..., description="access token(WS 无法用 Authorization header)"),
) -> None:
    """实时持仓 WebSocket:订阅 Redis pub/sub ``positions:{tenant_id}`` 转发客户端。

    鉴权:query 参数 ``token`` 解析后须为有效 access token,且 token 中 tid
    与路径 tenant_id 一致(跨租户仅 tenant_admin)。

    2026-07-25 STAB:send_text/send_json 包 _ws_safe_send_*,客户端断开不再抛
    RuntimeError 刷屏(原 logger.warning 每断一次输出一条,大量客户端刷新时刷屏)。
    """
    # 1) 校验 token
    try:
        payload = decode_token(token)
    except TokenError:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return
    if payload.get("type") != TOKEN_TYPE_ACCESS:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    token_tid = payload.get("tid")
    token_role = payload.get("role")
    try:
        token_tenant = uuid.UUID(str(token_tid)) if token_tid else None
    except ValueError:
        token_tenant = None

    if token_tenant != tenant_id and token_role != Role.tenant_admin.value:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    await websocket.accept()

    # 2) 订阅 Redis pub/sub
    redis = get_redis()
    pubsub = redis.pubsub()
    channel = f"positions:{tenant_id}"
    await pubsub.subscribe(channel)

    try:
        # 连接建立后立即推送一次缓存快照(若存在),降低首屏等待
        aggregator = PositionAggregator()
        cached = await aggregator.get_cached(tenant_id)
        if cached is not None:
            # 客户端可能在 accept 后立即断开;send 失败则直接走 finally 清理
            if not await _ws_safe_send_json(
                websocket,
                {
                    "tenant_id": str(tenant_id),
                    "timestamp": datetime.now(tz=timezone.utc).isoformat(),
                    "positions": [asdict(p) for p in cached],
                    "snapshot": True,
                },
            ):
                logger.info("持仓 WS 客户端在握手后立即断开 tenant=%s", tenant_id)
                return

        # 3) 转发循环:get_message 带 timeout,空闲时发心跳保活,避免代理超时断连
        while True:
            message = await pubsub.get_message(
                ignore_subscribe_messages=True, timeout=30.0
            )
            if message is None:
                # 心跳保活;客户端已断开则退出循环
                if not await _ws_safe_send_json(websocket, {"type": "ping"}):
                    logger.info("持仓 WS 心跳失败退出 tenant=%s", tenant_id)
                    break
                continue
            if message.get("type") != "message":
                continue
            data = message.get("data")
            if isinstance(data, bytes):
                data = data.decode("utf-8", errors="ignore")
            if isinstance(data, str):
                if not await _ws_safe_send_text(websocket, data):
                    logger.info("持仓 WS 转发失败退出 tenant=%s", tenant_id)
                    break
            else:
                if not await _ws_safe_send_text(
                    websocket, json.dumps(data, default=str)
                ):
                    logger.info("持仓 WS 转发失败退出 tenant=%s", tenant_id)
                    break
    except WebSocketDisconnect:
        logger.info("持仓 WS 断开 tenant=%s", tenant_id)
    except Exception as exc:  # noqa: BLE001 - 保护 WS 不向外抛
        logger.warning("持仓 WS 异常 tenant=%s err=%s", tenant_id, exc)
    finally:
        try:
            await pubsub.unsubscribe(channel)
        except Exception:  # noqa: BLE001 - 清理失败不抛
            pass
        try:
            await pubsub.aclose()
        except AttributeError:
            # 兼容旧版 redis-py:aclose 不存在时回退 close
            try:
                await pubsub.close()  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                pass
        except Exception:  # noqa: BLE001
            pass


# ---------------- 幽灵巡检触发 ----------------


@positions_router.post(
    "/ghost-patrol/run",
    response_model=GhostPatrolRunResponse,
)
async def run_ghost_patrol(
    payload: GhostPatrolRunRequest,
    user: User = Depends(require_role(Role.tenant_admin, Role.risk)),
    session: AsyncSession = Depends(get_db),
) -> GhostPatrolRunResponse:
    """手动触发幽灵持仓巡检。

    后台 ``GhostPatrol`` 仍按周期运行,本接口供运维 / 风控按需触发;
    巡检会写本地持仓 + 可能补挂交易所原生条件单,故仅 risk / tenant_admin 可调。
    """
    await set_tenant_id(session, user.tenant_id)
    if user.tenant_id != payload.tenant_id and user.role != Role.tenant_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="无权触发该租户巡检"
        )

    patrol = GhostPatrol.get_instance()
    diffs = await patrol.run_once(payload.tenant_id)
    return GhostPatrolRunResponse(
        tenant_id=str(payload.tenant_id),
        diffs=[GhostDiffItem(**asdict(d)) for d in diffs],
        triggered_at=datetime.now(tz=timezone.utc).isoformat(),
    )


# ---------------- 对账日志查询(solo-019 S-3,2026-07-26)----------------


@positions_router.get(
    "/reconciliation/logs",
    response_model=ReconciliationLogsResponse,
)
async def list_reconciliation_logs(
    limit: int = Query(100, ge=1, le=500, description="每页数量"),
    offset: int = Query(0, ge=0, description="偏移量"),
    kind: str | None = Query(
        None,
        description="按差异类型过滤:phantom_position / missing_position "
        "/ amount_mismatch / side_mismatch",
    ),
    trade_type: str | None = Query(
        None,
        description="按交易类型过滤:futures / spot / options",
    ),
    exchange: str | None = Query(None, description="按交易所过滤"),
    unresolved: bool | None = Query(
        None, description="True=仅未处理;False=仅已处理;None=全部"
    ),
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)
    ),
    session: AsyncSession = Depends(get_db),
) -> ReconciliationLogsResponse:
    """查询当前登录用户租户的对账日志(从 JWT 推断 tenant_id)。

    solo-019 S-3:GhostPatrol 巡检循环发现 phantom / missing / mismatch 时
    持久化到 ReconciliationLog 表,本端点供 S-5 admin 对账中心页查询。

    支持过滤:差异类型 / 交易类型 / 交易所 / 是否已处理。
    支持分页:limit(默认 100,最大 500) + offset。
    按检测时间倒序(detected_at DESC)。
    """
    await set_tenant_id(session, user.tenant_id)
    base_where = [ReconciliationLog.tenant_id == user.tenant_id]
    if kind:
        base_where.append(ReconciliationLog.kind == kind)
    if trade_type:
        base_where.append(ReconciliationLog.trade_type == trade_type)
    if exchange:
        base_where.append(ReconciliationLog.exchange == exchange)
    if unresolved is True:
        base_where.append(ReconciliationLog.resolution.is_(None))
    elif unresolved is False:
        base_where.append(ReconciliationLog.resolution.is_not(None))

    # 总数
    count_stmt = select(func.count(ReconciliationLog.id)).where(*base_where)
    total = (await session.execute(count_stmt)).scalar_one()

    # 分页查询
    stmt = (
        select(ReconciliationLog)
        .where(*base_where)
        .order_by(ReconciliationLog.detected_at.desc())
        .limit(limit)
        .offset(offset)
    )
    result = await session.execute(stmt)
    rows = list(result.scalars().all())

    return ReconciliationLogsResponse(
        items=[
            ReconciliationLogItem(
                id=str(r.id),
                tenant_id=str(r.tenant_id),
                exchange=r.exchange.value if hasattr(r.exchange, "value") else str(r.exchange),
                is_testnet=bool(r.is_testnet),
                trade_type=r.trade_type.value
                if hasattr(r.trade_type, "value")
                else str(r.trade_type),
                kind=r.kind,
                symbol=r.symbol,
                side=r.side,
                local_amount=float(r.local_amount) if r.local_amount is not None else None,
                remote_amount=float(r.remote_amount) if r.remote_amount is not None else None,
                detail=r.detail,
                detected_at=r.detected_at.isoformat() if r.detected_at else "",
                resolved_at=r.resolved_at.isoformat() if r.resolved_at else None,
                resolution=r.resolution,
                position_id=str(r.position_id) if r.position_id else None,
                trader_id=str(r.trader_id) if r.trader_id else None,
            )
            for r in rows
        ],
        total=total,
        limit=limit,
        offset=offset,
    )


@positions_router.get(
    "/reconciliation/summary",
    response_model=ReconciliationSummaryResponse,
)
async def get_reconciliation_summary(
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)
    ),
    session: AsyncSession = Depends(get_db),
) -> ReconciliationSummaryResponse:
    """查询当前登录用户租户的对账日志统计(按 kind 聚合)。

    solo-019 S-3:供 S-5 admin 对账中心页 dashboard 用——快速展示
    各类差异的数量与最后检测时间,无需翻页。
    """
    await set_tenant_id(session, user.tenant_id)
    base_where = [ReconciliationLog.tenant_id == user.tenant_id]

    total_stmt = select(func.count(ReconciliationLog.id)).where(*base_where)
    total = (await session.execute(total_stmt)).scalar_one()

    unresolved_stmt = (
        select(func.count(ReconciliationLog.id))
        .where(*base_where, ReconciliationLog.resolution.is_(None))
    )
    unresolved = (await session.execute(unresolved_stmt)).scalar_one()

    by_kind_stmt = (
        select(
            ReconciliationLog.kind,
            func.count(ReconciliationLog.id),
            func.max(ReconciliationLog.detected_at),
        )
        .where(*base_where)
        .group_by(ReconciliationLog.kind)
        .order_by(func.count(ReconciliationLog.id).desc())
    )
    by_kind_rows = (await session.execute(by_kind_stmt)).all()

    last_stmt = select(func.max(ReconciliationLog.detected_at)).where(*base_where)
    last_detected = (await session.execute(last_stmt)).scalar_one()

    return ReconciliationSummaryResponse(
        total=total,
        unresolved=unresolved,
        by_kind=[
            ReconciliationSummaryItem(
                kind=k or "",
                count=int(c or 0),
                last_detected_at=dt.isoformat() if dt else None,
            )
            for k, c, dt in by_kind_rows
        ],
        last_detected_at=last_detected.isoformat() if last_detected else None,
    )


# ---------------- 持仓保护(止盈止损)在线修改 ----------------


class ProtectionResponse(BaseModel):
    """持仓保护状态响应。"""

    position_id: str
    stop_loss: float | None = None
    take_profit: float | None = None
    protection_mode: str | None = None
    sl_order_id: str | None = None
    tp_order_id: str | None = None


class ProtectionUpdateRequest(BaseModel):
    """修改止盈止损请求体。

    stop_loss / take_profit 任一为空时,沿用当前持仓上的旧值(支持只改一项)。
    """

    stop_loss: float | None = None
    take_profit: float | None = None


async def _load_open_position_or_404(
    session: AsyncSession,
    position_id: uuid.UUID,
    tenant_id: uuid.UUID,
) -> Position:
    """加载开仓中的持仓,RLS 已隔离;不存在 / 已平仓 -> 404。"""
    result = await session.execute(
        select(Position).where(Position.id == position_id)
    )
    pos = result.scalar_one_or_none()
    if pos is None or pos.tenant_id != tenant_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="持仓不存在或无权访问",
        )
    if pos.status != PositionStatus.open:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"持仓已{pos.status.value},无法修改止盈止损",
        )
    return pos


async def _resolve_is_testnet(pos: Position) -> bool:
    """从关联交易员配置推断 is_testnet;无交易员默认 False(实盘)。"""
    if pos.trader_id is None:
        return False
    async with AsyncSessionLocal() as session:
        await set_tenant_id(session, pos.tenant_id)
        result = await session.execute(select(Trader).where(Trader.id == pos.trader_id))
        trader = result.scalar_one_or_none()
        if trader is None:
            return False
        return bool(trader.config.get("is_testnet", False))


@positions_router.get(
    "/{position_id}/protection",
    response_model=ProtectionResponse,
)
async def get_position_protection(
    position_id: uuid.UUID,
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)
    ),
    session: AsyncSession = Depends(get_db),
) -> ProtectionResponse:
    """查询某持仓当前止盈止损保护状态。"""
    await set_tenant_id(session, user.tenant_id)
    pos = await _load_open_position_or_404(session, position_id, user.tenant_id)
    return ProtectionResponse(
        position_id=str(pos.id),
        stop_loss=float(pos.stop_loss_price) if pos.stop_loss_price is not None else None,
        take_profit=(
            float(pos.take_profit_price) if pos.take_profit_price is not None else None
        ),
        protection_mode=pos.protection_mode,
        sl_order_id=pos.sl_order_id,
        tp_order_id=pos.tp_order_id,
    )


@positions_router.put(
    "/{position_id}/protection",
    response_model=ProtectionResponse,
)
async def update_position_protection(
    position_id: uuid.UUID,
    payload: ProtectionUpdateRequest,
    user: User = Depends(require_role(Role.tenant_admin, Role.trader, Role.risk)),
    session: AsyncSession = Depends(get_db),
) -> ProtectionResponse:
    """在线修改某持仓的止盈止损。

    流程:
    1. 撤旧:若有原生条件单订单号(sl_order_id / tp_order_id),调交易所撤单;
    2. 清本地:``detach_protection`` 移除本地监控条目;
    3. 重挂:``attach_protection`` 按新 SL/TP 重挂(原生或降级本地);
    4. 回写:新 SL/TP / mode / order_id 落库到 Position 行。

    SL/TP 任一为空时沿用旧值(支持只改一项);两者皆空返回 400。
    原生撤单失败不阻断(降级日志 + 继续重挂,避免留裸仓)。
    """
    from decimal import Decimal as _Dec

    await set_tenant_id(session, user.tenant_id)
    pos = await _load_open_position_or_404(session, position_id, user.tenant_id)

    new_sl = payload.stop_loss
    new_tp = payload.take_profit
    # 沿用旧值(支持只改一项)
    if new_sl is None and pos.stop_loss_price is not None:
        new_sl = float(pos.stop_loss_price)
    if new_tp is None and pos.take_profit_price is not None:
        new_tp = float(pos.take_profit_price)
    if new_sl is None and new_tp is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="stop_loss 与 take_profit 至少需提供一个",
        )

    amount = float(pos.amount or 0)
    if amount <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="持仓数量为 0,无需止盈止损",
        )
    entry_price = float(pos.entry_price or 0)
    exchange = pos.exchange if isinstance(pos.exchange, Exchange) else Exchange(str(pos.exchange))
    is_testnet = await _resolve_is_testnet(pos)

    # 1. 撤旧原生条件单(失败仅日志,不阻断重挂)
    cm = get_connection_manager()
    for old_id in (pos.sl_order_id, pos.tp_order_id):
        if not old_id:
            continue
        try:
            conn = await cm.get_connection(user.tenant_id, exchange, is_testnet)
            await conn.adapter.cancel_order(exchange.value, pos.symbol, old_id)
        except ExchangeError as exc:
            logger.warning(
                "撤旧条件单失败 position=%s order=%s: %s(继续重挂)",
                position_id, old_id, exc,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "撤旧条件单异常 position=%s order=%s: %s(继续重挂)",
                position_id, old_id, exc,
            )

    # 2. 清本地监控条目
    guard = get_position_guard()
    try:
        await guard.detach_protection(user.tenant_id, exchange, pos.symbol, pos.side)
    except Exception as exc:  # noqa: BLE001
        logger.warning("detach_protection 失败 position=%s: %s", position_id, exc)

    # 3. 重挂(独立事务,先释放 get_db 会话)
    await session.rollback()
    result = await guard.attach_protection(
        tenant_id=user.tenant_id,
        trader_id=pos.trader_id,
        exchange=exchange,
        is_testnet=is_testnet,
        symbol=pos.symbol,
        side=pos.side,
        amount=amount,
        entry_price=entry_price,
        trade_type=pos.trade_type,
        decision_stop_loss=new_sl,
        decision_take_profit=new_tp,
    )

    # 4. 回写 Position 行(独立会话,避免与 get_db 事务冲突)
    async with AsyncSessionLocal() as sess:
        await set_tenant_id(sess, user.tenant_id)
        row = (
            await sess.execute(select(Position).where(Position.id == position_id))
        ).scalar_one_or_none()
        if row is not None and result is not None:
            row.protection_mode = result.mode
            row.stop_loss_price = (
                _Dec(str(result.stop_loss)) if result.stop_loss is not None else None
            )
            row.take_profit_price = (
                _Dec(str(result.take_profit)) if result.take_profit is not None else None
            )
            row.sl_order_id = result.sl_order_id
            row.tp_order_id = result.tp_order_id
            await sess.commit()
            pos = row

    logger.info(
        "修改止盈止损 position=%s symbol=%s side=%s sl=%s tp=%s mode=%s",
        position_id, pos.symbol, pos.side, new_sl, new_tp,
        result.mode if result else None,
    )
    return ProtectionResponse(
        position_id=str(pos.id),
        stop_loss=float(pos.stop_loss_price) if pos.stop_loss_price is not None else None,
        take_profit=(
            float(pos.take_profit_price) if pos.take_profit_price is not None else None
        ),
        protection_mode=pos.protection_mode,
        sl_order_id=pos.sl_order_id,
        tp_order_id=pos.tp_order_id,
    )


__all__ = ["positions_router"]
