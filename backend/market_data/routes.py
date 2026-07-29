"""行情数据路由:全币种交易对(Instrument)查询。

路由前缀由 ``main.py`` 挂载到 ``/api/v1/instruments``:
- GET /                交易对列表(分页 + 过滤,供前端交易员创建时选择交易对)

Instrument 为系统级共享数据(全交易所自动发现落库,无 tenant_id,不纳入 RLS),
任意已认证角色可读。
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

from common.config import settings
from common.db import get_db
from common.models import (
    AssetClass,
    ExternalMarketSnapshot,
    Instrument,
    Kline,
    NewsArticle,
    OnChainSnapshot,
    Role,
    TickerSnapshot,
    User,
    WhaleTransfer,
)
from saas.dependencies import require_role

instruments_router = APIRouter(prefix="/api/v1/instruments", tags=["instruments"])

# 市场热力图路由:挂在 /api/v1/market
market_router = APIRouter(prefix="/api/v1/market", tags=["market"])


# ---------------- schemas ----------------


class InstrumentItem(BaseModel):
    """交易对摘要。"""

    id: uuid.UUID
    exchange: str
    symbol: str
    base: str
    quote: str
    asset_class: str
    is_active: bool
    is_testnet: bool
    market_type: str
    limits_json: str | None = None
    precision_json: str | None = None
    last_synced_at: datetime

    model_config = {"from_attributes": True}


class InstrumentListResponse(BaseModel):
    """交易对列表响应。"""

    items: list[InstrumentItem]
    total: int
    page: int
    page_size: int


class KlineItem(BaseModel):
    """K线条目。"""

    open_time: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float
    close_time: datetime | None = None

    model_config = {"from_attributes": True}


class KlineListResponse(BaseModel):
    """K线列表响应(按时间升序)。"""

    exchange: str
    symbol: str
    timeframe: str
    items: list[KlineItem]


class MarketHeatmapItem(BaseModel):
    """市场涨跌热力图条目(品种方块)。"""

    symbol: str
    change_pct: float
    volume: float
    price: float


class TickerSnapshotItem(BaseModel):
    """全币种实时行情快照条目(2026-07-25)。"""

    exchange: str
    symbol: str
    last_price: float
    bid: float | None = None
    ask: float | None = None
    high_24h: float | None = None
    low_24h: float | None = None
    change_pct_24h: float | None = None
    volume_24h: float | None = None
    quote_volume_24h: float | None = None
    updated_at: datetime

    model_config = {"from_attributes": True}


class TickerListResponse(BaseModel):
    """全币种行情列表响应(分页)。"""

    items: list[TickerSnapshotItem]
    total: int
    page: int
    page_size: int


# ---------------- 辅助 ----------------


def _to_item(inst: Instrument) -> InstrumentItem:
    """ORM -> 交易对摘要。"""
    return InstrumentItem(
        id=inst.id,
        exchange=inst.exchange,
        symbol=inst.symbol,
        base=inst.base,
        quote=inst.quote,
        asset_class=inst.asset_class.value if hasattr(inst.asset_class, "value") else str(inst.asset_class),
        is_active=inst.is_active,
        is_testnet=inst.is_testnet,
        market_type=inst.market_type,
        limits_json=inst.limits_json,
        precision_json=inst.precision_json,
        last_synced_at=inst.last_synced_at,
    )


# ---------------- 交易对列表 ----------------


@instruments_router.get("", response_model=InstrumentListResponse)
async def list_instruments(
    exchange: str | None = Query(None, description="按交易所筛选(如 okx / binance)"),
    is_testnet: bool | None = Query(None, description="按网络筛选(true=testnet)"),
    asset_class: str | None = Query(None, description="按资产类别筛选(crypto/stock/forex)"),
    is_active: bool | None = Query(None, description="按活跃状态筛选"),
    symbol: str | None = Query(None, description="按交易对模糊筛选"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)
    ),
    session: AsyncSession = Depends(get_db),
) -> InstrumentListResponse:
    """浏览全币种交易对列表(系统级共享,任意已认证角色可读)。

    数据来源于 ``ConnectionManager.discover_all_symbols`` 定期拉取并落库的
    交易所活跃交易对,供前端交易员创建时选择交易对。
    """
    conditions = []
    if exchange:
        conditions.append(Instrument.exchange == exchange)
    if is_testnet is not None:
        conditions.append(Instrument.is_testnet.is_(is_testnet))
    if asset_class:
        try:
            conditions.append(Instrument.asset_class == AssetClass(asset_class))
        except ValueError:
            pass
    if is_active is not None:
        conditions.append(Instrument.is_active.is_(is_active))
    if symbol:
        conditions.append(Instrument.symbol.ilike(f"%{symbol}%"))

    count_stmt = select(func.count()).select_from(Instrument)
    if conditions:
        count_stmt = count_stmt.where(*conditions)
    total = (await session.execute(count_stmt)).scalar_one()

    limit = page_size
    offset = (page - 1) * page_size
    stmt = select(Instrument)
    if conditions:
        stmt = stmt.where(*conditions)
    stmt = stmt.order_by(Instrument.exchange, Instrument.symbol).limit(limit).offset(offset)
    result = await session.execute(stmt)
    items = list(result.scalars().all())
    return InstrumentListResponse(
        items=[_to_item(i) for i in items],
        total=int(total),
        page=page,
        page_size=page_size,
    )


# ---------------- K 线历史 ----------------


def _kline_to_item(k: Kline) -> KlineItem:
    """ORM -> K线条目。"""
    return KlineItem(
        open_time=k.open_time,
        open=k.open,
        high=k.high,
        low=k.low,
        close=k.close,
        volume=k.volume,
        close_time=k.close_time,
    )


@instruments_router.get("/klines", response_model=KlineListResponse)
async def list_klines(
    exchange: str = Query(..., description="交易所(如 binance / okx)"),
    symbol: str = Query(..., description="交易对(如 BTC/USDT)"),
    timeframe: str = Query(settings.default_analysis_timeframe, description="K线周期(如 1m/5m/1h/1d)"),
    limit: int = Query(500, ge=1, le=5000, description="返回条数上限"),
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)
    ),
    session: AsyncSession = Depends(get_db),
) -> KlineListResponse:
    """查询历史K线数据(从 PostgreSQL 持久化数据中读取,按时间升序)。

    数据来源于 ``MarketDataBus._persist_kline`` 落库的行情,系统级共享(无 tenant_id),
    任意已认证角色可读。
    """
    stmt = (
        select(Kline)
        .where(
            Kline.exchange == exchange,
            Kline.symbol == symbol,
            Kline.timeframe == timeframe,
        )
        .order_by(Kline.open_time.desc())
        .limit(limit)
    )
    result = await session.execute(stmt)
    rows = list(result.scalars().all())
    rows.reverse()  # 返回时间升序

    # solo-20260728-001 缺口修复:DB 无该 (exchange, symbol, timeframe) 数据时,
    # 按需从交易所实时拉取 OHLCV 并落库 —— 后台采集仅覆盖
    # market_data_default_timeframes(1m/5m/1h/1d),前端可选 15m/4h 等周期
    # 此前永远返回空(行情看板"等待行情数据")。实时拉取一次后落库,
    # 后续请求走 DB;与 /orderbook 同款 apply_proxy(VPN/海外直连)。
    if not rows:
        live_items = await _fetch_klines_live(exchange, symbol, timeframe, limit, session)
        if live_items:
            return KlineListResponse(
                exchange=exchange,
                symbol=symbol,
                timeframe=timeframe,
                items=live_items,
            )

    return KlineListResponse(
        exchange=exchange,
        symbol=symbol,
        timeframe=timeframe,
        items=[_kline_to_item(r) for r in rows],
    )


async def _fetch_klines_live(
    exchange: str,
    symbol: str,
    timeframe: str,
    limit: int,
    session: AsyncSession,
) -> list[KlineItem]:
    """按需实时拉取 K 线(ccxt fetch_ohlcv)并 upsert 落库。

    失败(交易所不支持该交易对/周期、网络错误等)返回空列表,
    由前端展示"暂无数据"诚实空态,不抛 5xx。
    """
    import ccxt.async_support as ccxt_async  # noqa: PLC0415
    from sqlalchemy.dialects.postgresql import insert as pg_insert  # noqa: PLC0415

    from common.ccxt_proxy import apply_proxy  # noqa: PLC0415
    from market_data.normalizer import timeframe_to_ms  # noqa: PLC0415

    exchange_id = exchange.lower()
    cls = getattr(ccxt_async, exchange_id, None)
    if cls is None:
        return []

    config: dict[str, Any] = {"enableRateLimit": True}
    await apply_proxy(config)
    client = cls(config)
    try:
        raw = await client.fetch_ohlcv(
            symbol, timeframe=timeframe, limit=min(max(limit, 1), 500)
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "[klines-live] %s %s %s 实时拉取失败: %s",
            exchange_id, symbol, timeframe, exc,
        )
        return []
    finally:
        try:
            await client.close()
        except Exception:  # noqa: BLE001
            pass

    if not raw:
        return []

    tf_ms = timeframe_to_ms(timeframe)
    items: list[KlineItem] = []
    values: list[dict[str, Any]] = []
    for candle in raw:
        if len(candle) < 6:
            continue
        ts_ms, o, h, low, c, v = candle[:6]
        if ts_ms is None:
            continue
        open_time = datetime.fromtimestamp(int(ts_ms) / 1000, tz=timezone.utc)
        close_time = (
            datetime.fromtimestamp((int(ts_ms) + tf_ms) / 1000, tz=timezone.utc)
            if tf_ms > 0
            else None
        )
        item = KlineItem(
            open_time=open_time,
            open=float(o),
            high=float(h),
            low=float(low),
            close=float(c),
            volume=float(v),
            close_time=close_time,
        )
        items.append(item)
        values.append(
            {
                "exchange": exchange_id,
                "symbol": symbol,
                "timeframe": timeframe,
                "open_time": open_time,
                "open": item.open,
                "high": item.high,
                "low": item.low,
                "close": item.close,
                "volume": item.volume,
                "close_time": close_time,
            }
        )

    # 落库(失败不阻断返回,下次请求会重试拉取)
    if values:
        try:
            stmt = pg_insert(Kline).values(values)
            stmt = stmt.on_conflict_do_update(
                constraint="uq_kline_exch_sym_tf_time",
                set_={
                    "open": stmt.excluded.open,
                    "high": stmt.excluded.high,
                    "low": stmt.excluded.low,
                    "close": stmt.excluded.close,
                    "volume": stmt.excluded.volume,
                },
            )
            await session.execute(stmt)
            await session.commit()
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[klines-live] %s %s %s 落库失败(仍返回实时数据): %s",
                exchange_id, symbol, timeframe, exc,
            )
            await session.rollback()

    return items


# ---------------- 实时盘口(QF-P1-3 交易终端)----------------


class OrderBookLevelItem(BaseModel):
    """盘口单档价位。"""

    price: float
    amount: float


class OrderBookResponse(BaseModel):
    """实时盘口响应(bids/asks 各取前 N 档,按价格降序/升序)。"""

    exchange: str
    symbol: str
    bids: list[OrderBookLevelItem]  # 买盘:价格降序(最高价在前)
    asks: list[OrderBookLevelItem]  # 卖盘:价格升序(最低价在前)
    timestamp: int
    bid: float | None = None  # best bid
    ask: float | None = None  # best ask
    spread: float | None = None  # ask - bid
    mid: float | None = None  # (bid + ask) / 2


@instruments_router.get("/orderbook", response_model=OrderBookResponse)
async def get_order_book(
    exchange: str = Query(..., description="交易所(如 binance / okx)"),
    symbol: str = Query(..., description="交易对(如 BTC/USDT)"),
    limit: int = Query(20, ge=1, le=100, description="每侧档位数上限"),
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)
    ),
) -> OrderBookResponse:
    """实时盘口(交易终端 QF-P1-3)。

    用公开 ccxt async 实例(无需 API Key,public 端点)调
    ``fetch_order_book(symbol, limit)``,返回 best bid/ask + 价差 + 中间价。
    代理配置走 ``apply_proxy``(与 rest_fallback 一致,国内 VPN / 海外直连)。

    数据为实时拉取(非持久化),供交易终端盘口面板与下单表单价格联动使用。
    """
    # 延迟导入避免启动期循环依赖
    import ccxt.async_support as ccxt_async  # noqa: PLC0415

    from common.ccxt_proxy import apply_proxy  # noqa: PLC0415

    exchange_id = exchange.lower()
    cls = getattr(ccxt_async, exchange_id, None)
    if cls is None:
        from fastapi import HTTPException, status  # noqa: PLC0415

        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"不支持的交易所: {exchange_id}",
        )

    rest_config: dict[str, Any] = {"enableRateLimit": True}
    await apply_proxy(rest_config)
    client = cls(rest_config)
    try:
        raw = await client.fetch_order_book(symbol, limit=limit)
    except Exception as exc:  # noqa: BLE001
        from fastapi import HTTPException, status  # noqa: PLC0415
        from common.errors import safe_http_detail  # H14:脱敏

        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=safe_http_detail(exc, "拉取盘口失败,请稍后重试", context="orderbook.fetch"),
        ) from exc
    finally:
        # 无论成功 / 失败都关闭 ccxt 连接(幂等,二次 close 不会报错)
        try:
            await client.close()
        except Exception:  # noqa: BLE001
            pass

    bids_raw = raw.get("bids") or []
    asks_raw = raw.get("asks") or []
    bids = [
        OrderBookLevelItem(price=float(level[0]), amount=float(level[1]))
        for level in bids_raw
        if len(level) >= 2
    ][:limit]
    asks = [
        OrderBookLevelItem(price=float(level[0]), amount=float(level[1]))
        for level in asks_raw
        if len(level) >= 2
    ][:limit]

    best_bid = bids[0].price if bids else None
    best_ask = asks[0].price if asks else None
    spread = (best_ask - best_bid) if (best_bid and best_ask) else None
    mid = ((best_bid + best_ask) / 2.0) if (best_bid and best_ask) else None

    return OrderBookResponse(
        exchange=exchange_id,
        symbol=symbol,
        bids=bids,
        asks=asks,
        timestamp=int(raw.get("timestamp") or 0),
        bid=best_bid,
        ask=best_ask,
        spread=spread,
        mid=mid,
    )


# ---------------- 市场涨跌热力图----------------


@market_router.get("/heatmap", response_model=list[MarketHeatmapItem])
async def get_market_heatmap(
    days: int = Query(
        7,
        ge=1,
        le=365,
        description="聚合天数(市场热力图取最新日K,参数保留以保持接口一致)",
    ),
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)
    ),
    session: AsyncSession = Depends(get_db),
) -> list[MarketHeatmapItem]:
    """市场涨跌热力图:品种方块网格,每个方块显示实时涨跌幅。

    **2026-07-25 升级**:优先读 ``ticker_snapshots`` 表(全币种实时快照,
    由 AllTickersPoller 每 30s 刷新),回退到 1d Kline(日K 涨跌幅)。
    覆盖所有交易所所有 USDT 交易对,按 24h 成交量降序,跨所去重保留最大者。
    """
    # 优先路径:ticker_snapshots 实时快照(全币种,AllTickersPoller 填充)
    ticker_stmt = (
        select(TickerSnapshot)
        .where(TickerSnapshot.symbol.like("%/USDT"))
        .order_by(TickerSnapshot.quote_volume_24h.desc().nullslast())
        .limit(500)
    )
    ticker_result = await session.execute(ticker_stmt)
    tickers = ticker_result.scalars().all()

    if tickers:
        seen: set[str] = set()
        items: list[MarketHeatmapItem] = []
        for t in tickers:
            if t.symbol in seen:
                continue
            seen.add(t.symbol)
            items.append(
                MarketHeatmapItem(
                    symbol=t.symbol,
                    change_pct=float(t.change_pct_24h or 0.0),
                    # S-2 修复(2026-07-27 solo-004):返回 quote_volume_24h(USDT 计价成交量)
                    # 而非 volume_24h(基础币数量),与排序字段一致,避免前端按 token 数量重排
                    # 导致微价币(SHIB/PEPE 等 token 数巨大但 USD 价值低)挤掉 BTC/ETH。
                    volume=float(t.quote_volume_24h or t.volume_24h or 0.0),
                    price=float(t.last_price or 0.0),
                )
            )
        return items

    # 回退路径:1d Kline(旧逻辑,采集管道未启动时兜底)
    # 子查询:每个 exchange+symbol 的最新 1d K线 open_time
    latest_kline = (
        select(
            Kline.exchange,
            Kline.symbol,
            func.max(Kline.open_time).label("max_time"),
        )
        .where(Kline.timeframe == "1d")
        .group_by(Kline.exchange, Kline.symbol)
        .subquery()
    )

    stmt = (
        select(Instrument, Kline)
        .join(
            latest_kline,
            (latest_kline.c.exchange == Instrument.exchange)
            & (latest_kline.c.symbol == Instrument.symbol),
        )
        .join(
            Kline,
            (Kline.exchange == latest_kline.c.exchange)
            & (Kline.symbol == latest_kline.c.symbol)
            & (Kline.open_time == latest_kline.c.max_time)
            & (Kline.timeframe == "1d"),
        )
        .where(
            Instrument.is_active.is_(True),
            Instrument.asset_class == AssetClass.crypto,
            Instrument.is_testnet.is_(False),
        )
        .order_by(Kline.volume.desc())
        .limit(200)
    )
    result = await session.execute(stmt)
    rows = result.all()

    # 同一 symbol 跨所去重,保留成交量最大者(rows 已按 volume 降序)
    seen: set[str] = set()
    items: list[MarketHeatmapItem] = []
    for inst, k in rows:
        if inst.symbol in seen:
            continue
        open_price = float(k.open or 0)
        close_price = float(k.close or 0)
        if close_price <= 0:
            continue
        change_pct = (
            ((close_price - open_price) / open_price * 100)
            if open_price > 0
            else 0.0
        )
        seen.add(inst.symbol)
        items.append(
            MarketHeatmapItem(
                symbol=inst.symbol,
                change_pct=change_pct,
                volume=float(k.volume or 0),
                price=close_price,
            )
        )
    return items


@market_router.get("/tickers", response_model=TickerListResponse)
async def list_all_tickers(
    exchange: str | None = Query(None, description="按交易所过滤(如 binance/okx)"),
    search: str | None = Query(None, description="按 symbol 模糊搜索(如 BTC)"),
    quote: str | None = Query("USDT", description="计价币过滤(如 USDT/USDC),空串=全部"),
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=500),
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)
    ),
    session: AsyncSession = Depends(get_db),
) -> TickerListResponse:
    """全币种实时行情列表(2026-07-25):所有交易所所有交易对的最新 ticker 快照。

    数据由 ``AllTickersPoller`` 每 30s 调 ``fetch_tickers()``(一次拉全所全币对)
    刷新并 upsert 到 ``ticker_snapshots`` 表。支持按交易所/计价币/搜索过滤,
    按 24h 成交量降序。供热力图/市场页/首页市场总览读取。
    """
    stmt = select(TickerSnapshot)
    count_stmt = select(func.count()).select_from(TickerSnapshot)

    if exchange:
        stmt = stmt.where(TickerSnapshot.exchange == exchange)
        count_stmt = count_stmt.where(TickerSnapshot.exchange == exchange)
    if search:
        pattern = f"%{search.upper()}%"
        stmt = stmt.where(TickerSnapshot.symbol.like(pattern))
        count_stmt = count_stmt.where(TickerSnapshot.symbol.like(pattern))
    if quote:
        stmt = stmt.where(TickerSnapshot.symbol.like(f"%/{quote}"))
        count_stmt = count_stmt.where(TickerSnapshot.symbol.like(f"%/{quote}"))

    total = (await session.execute(count_stmt)).scalar_one()

    stmt = (
        stmt.order_by(TickerSnapshot.quote_volume_24h.desc().nullslast())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    result = await session.execute(stmt)
    items = [TickerSnapshotItem.model_validate(t) for t in result.scalars().all()]

    return TickerListResponse(
        items=items, total=total, page=page, page_size=page_size
    )


# ---------------- 新闻数据(2026-07-25 集成) ----------------


news_router = APIRouter(prefix="/api/v1/news", tags=["news"])


class NewsArticleItem(BaseModel):
    """新闻文章摘要(前端新闻流页面用)。"""

    id: uuid.UUID
    source: str
    url: str
    title: str
    body: str = ""
    symbol: str | None = None
    author: str | None = None
    tags: list[str] = []
    sentiment_score: float | None = None
    sentiment_label: str | None = None
    published_on: datetime
    fetched_at: datetime

    model_config = {"from_attributes": True}


class NewsListResponse(BaseModel):
    items: list[NewsArticleItem]
    total: int
    page: int
    page_size: int


@news_router.get("", response_model=NewsListResponse)
async def list_news(
    symbol: str | None = Query(None, description="按币种过滤(如 BTC)"),
    source: str | None = Query(None, description="按来源过滤(cryptocompare/cryptopanic)"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    user=Depends(require_role(Role.tenant_admin, Role.trader, Role.viewer)),
    session: AsyncSession = Depends(get_db),
) -> NewsListResponse:
    """查询已持久化的新闻文章列表(支持按币种/来源过滤,按发布时间倒序)。

    系统级共享数据(无 tenant_id);NewsPoller 周期拉取 CryptoCompare + CryptoPanic。
    """
    stmt = select(NewsArticle)
    if symbol:
        stmt = stmt.where(NewsArticle.symbol == symbol.upper())
    if source:
        stmt = stmt.where(NewsArticle.source == source)
    # 总数
    count_stmt = select(func.count()).select_from(stmt.subquery())
    total = (await session.execute(count_stmt)).scalar_one()
    # 分页
    stmt = stmt.order_by(NewsArticle.published_on.desc()).offset(
        (page - 1) * page_size
    ).limit(page_size)
    result = await session.execute(stmt)
    items = [NewsArticleItem.model_validate(n) for n in result.scalars().all()]
    return NewsListResponse(
        items=items, total=total, page=page, page_size=page_size
    )


@news_router.get("/status")
async def news_poller_status(
    user=Depends(require_role(Role.tenant_admin, Role.viewer)),
) -> dict[str, Any]:
    """查询 NewsPoller 运行状态(管理端健康检查用)。"""
    from market_data.news_poller import get_news_poller

    return get_news_poller().status()


# ---------------- 链上数据(2026-07-25 集成) ----------------


onchain_router = APIRouter(prefix="/api/v1/onchain", tags=["onchain"])


class OnChainSnapshotItem(BaseModel):
    """链上指标快照(前端链上数据页面用)。"""

    id: uuid.UUID
    chain: str
    symbol: str
    block_number: int | None = None
    gas_price_gwei: float | None = None
    tx_count_estimate: int | None = None
    active_addresses: int | None = None
    whale_transfer_count: int = 0
    whale_net_flow_usd: float | None = None
    raw: dict[str, Any] = {}
    snapshot_at: datetime

    model_config = {"from_attributes": True}


class OnChainListResponse(BaseModel):
    items: list[OnChainSnapshotItem]
    total: int


@onchain_router.get("/snapshots", response_model=OnChainListResponse)
async def list_onchain_snapshots(
    chain: str | None = Query(None, description="按链过滤(ethereum/bsc/polygon/arbitrum)"),
    symbol: str | None = Query(None, description="按币种过滤(如 ETH)"),
    limit: int = Query(50, ge=1, le=200),
    user=Depends(require_role(Role.tenant_admin, Role.trader, Role.viewer)),
    session: AsyncSession = Depends(get_db),
) -> OnChainListResponse:
    """查询链上指标快照(按 snapshot_at 倒序)。"""
    stmt = select(OnChainSnapshot)
    if chain:
        stmt = stmt.where(OnChainSnapshot.chain == chain.lower())
    if symbol:
        stmt = stmt.where(OnChainSnapshot.symbol == symbol.upper())
    count_stmt = select(func.count()).select_from(stmt.subquery())
    total = (await session.execute(count_stmt)).scalar_one()
    stmt = stmt.order_by(OnChainSnapshot.snapshot_at.desc()).limit(limit)
    result = await session.execute(stmt)
    items = [OnChainSnapshotItem.model_validate(s) for s in result.scalars().all()]
    return OnChainListResponse(items=items, total=total)


class WhaleTransferItem(BaseModel):
    """鲸鱼转账记录(前端鲸鱼转账页面用)。"""

    id: uuid.UUID
    chain: str
    symbol: str
    tx_hash: str
    from_addr: str | None = None
    to_addr: str | None = None
    value: float = 0.0
    value_usd: float = 0.0
    block_number: int | None = None
    timestamp: datetime
    fetched_at: datetime

    model_config = {"from_attributes": True}


class WhaleTransferListResponse(BaseModel):
    items: list[WhaleTransferItem]
    total: int


@onchain_router.get("/whales", response_model=WhaleTransferListResponse)
async def list_whale_transfers(
    chain: str | None = Query(None),
    symbol: str | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    user=Depends(require_role(Role.tenant_admin, Role.trader, Role.viewer)),
    session: AsyncSession = Depends(get_db),
) -> WhaleTransferListResponse:
    """查询鲸鱼转账记录(按 timestamp 倒序)。"""
    stmt = select(WhaleTransfer)
    if chain:
        stmt = stmt.where(WhaleTransfer.chain == chain.lower())
    if symbol:
        stmt = stmt.where(WhaleTransfer.symbol == symbol.upper())
    count_stmt = select(func.count()).select_from(stmt.subquery())
    total = (await session.execute(count_stmt)).scalar_one()
    stmt = stmt.order_by(WhaleTransfer.timestamp.desc()).limit(limit)
    result = await session.execute(stmt)
    items = [WhaleTransferItem.model_validate(w) for w in result.scalars().all()]
    return WhaleTransferListResponse(items=items, total=total)


@onchain_router.get("/status")
async def onchain_poller_status(
    user=Depends(require_role(Role.tenant_admin, Role.viewer)),
) -> dict[str, Any]:
    """查询 OnChainPoller 运行状态。"""
    from market_data.onchain_poller import get_onchain_poller

    return get_onchain_poller().status()


# ---------------- 外部数据源(2026-07-26 多源免费数据) ----------------


external_data_router = APIRouter(prefix="/api/v1/external-data", tags=["external-data"])


class ExternalSnapshotItem(BaseModel):
    """外部数据源快照(前端「外部数据源」页面用)。"""

    id: uuid.UUID
    source: str
    data_type: str
    symbol: str | None = None
    asset_class: str = "crypto"
    value: float | None = None
    payload: dict[str, Any] = {}
    llm_summary: str | None = None
    fetch_status: str = "success"
    fetch_error: str | None = None
    snapshot_at: datetime

    model_config = {"from_attributes": True}


class ExternalDataListResponse(BaseModel):
    items: list[ExternalSnapshotItem]
    total: int
    page: int
    page_size: int


@external_data_router.get("", response_model=ExternalDataListResponse)
async def list_external_data(
    source: str | None = Query(None, description="按数据源过滤(coingecko/coinmarketcap/coinglass/fred/alpha_vantage/finnhub)"),
    data_type: str | None = Query(None, description="按数据类型过滤(ticker/global/funding_rate/macro_indicator/ohlcv_daily/news_sentiment/trending)"),
    symbol: str | None = Query(None, description="按币种/资产过滤(如 BTC / SPY / FEDFUNDS)"),
    asset_class: str | None = Query(None, description="按资产类别过滤(crypto/stock/forex/macro)"),
    fetch_status: str | None = Query(None, description="按获取状态过滤(success/rate_limited/error/skipped)"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    user=Depends(require_role(Role.tenant_admin, Role.trader, Role.viewer)),
    session: AsyncSession = Depends(get_db),
) -> ExternalDataListResponse:
    """查询已持久化的外部数据源快照列表(支持按多维度过滤,按 snapshot_at 倒序)。

    系统级共享数据(无 tenant_id);ExternalDataPoller 周期拉取 6 个免费数据源。
    """
    stmt = select(ExternalMarketSnapshot)
    if source:
        stmt = stmt.where(ExternalMarketSnapshot.source == source.lower())
    if data_type:
        stmt = stmt.where(ExternalMarketSnapshot.data_type == data_type.lower())
    if symbol:
        stmt = stmt.where(ExternalMarketSnapshot.symbol == symbol.upper())
    if asset_class:
        stmt = stmt.where(ExternalMarketSnapshot.asset_class == asset_class.lower())
    if fetch_status:
        stmt = stmt.where(ExternalMarketSnapshot.fetch_status == fetch_status.lower())

    count_stmt = select(func.count()).select_from(stmt.subquery())
    total = (await session.execute(count_stmt)).scalar_one()
    stmt = stmt.order_by(ExternalMarketSnapshot.snapshot_at.desc()).offset(
        (page - 1) * page_size
    ).limit(page_size)
    result = await session.execute(stmt)
    items = [ExternalSnapshotItem.model_validate(s) for s in result.scalars().all()]
    return ExternalDataListResponse(
        items=items, total=total, page=page, page_size=page_size
    )


@external_data_router.get("/sources", response_model=list[dict[str, Any]])
async def list_external_sources(
    user=Depends(require_role(Role.tenant_admin, Role.trader, Role.viewer)),
) -> list[dict[str, Any]]:
    """返回所有已注册的外部数据源 adapter 元信息(无需 DB 查询)。

    供前端「外部数据源」页顶部状态卡片渲染:每个源的 name / 启用状态 / 当前是否
    在冷却 / 最近一次运行时间 / 数据计数 / 错误信息。
    """
    from market_data.external_data_poller import get_external_data_poller

    poller_status = get_external_data_poller().status()
    return poller_status.get("adapters", [])


@external_data_router.get("/status")
async def external_data_poller_status(
    user=Depends(require_role(Role.tenant_admin, Role.viewer)),
) -> dict[str, Any]:
    """查询 ExternalDataPoller 运行状态(含所有 adapter 健康指标)。"""
    from market_data.external_data_poller import get_external_data_poller

    return get_external_data_poller().status()


@external_data_router.get("/{source}/latest", response_model=list[ExternalSnapshotItem])
async def get_latest_by_source(
    source: str,
    limit: int = Query(20, ge=1, le=100),
    data_type: str | None = Query(None),
    user=Depends(require_role(Role.tenant_admin, Role.trader, Role.viewer)),
    session: AsyncSession = Depends(get_db),
) -> list[ExternalSnapshotItem]:
    """便捷端点:取指定数据源的最新 N 条快照(按 snapshot_at 倒序)。

    用途:前端「外部数据源」页对每个源单独展示卡片,点击展开看最新数据。
    """
    stmt = select(ExternalMarketSnapshot).where(
        ExternalMarketSnapshot.source == source.lower()
    )
    if data_type:
        stmt = stmt.where(ExternalMarketSnapshot.data_type == data_type.lower())
    stmt = stmt.order_by(ExternalMarketSnapshot.snapshot_at.desc()).limit(limit)
    result = await session.execute(stmt)
    return [ExternalSnapshotItem.model_validate(s) for s in result.scalars().all()]


@external_data_router.post("/{snapshot_id}/generate-llm-summary", response_model=ExternalSnapshotItem)
async def generate_llm_summary(
    snapshot_id: uuid.UUID,
    user=Depends(require_role(Role.tenant_admin, Role.trader, Role.viewer)),
    session: AsyncSession = Depends(get_db),
) -> ExternalSnapshotItem:
    """为指定快照生成 LLM 可读摘要(供 AI 决策注入 + 前端展示)。

    将 payload JSONB 转换为 LLM 友好的结构化文字摘要(中文),写入 llm_summary 字段。
    实际调用 DeepSeek V4-Flash(快速且低成本)。已有摘要时跳过重新生成(返回原值)。
    """
    from common.config import settings as _settings

    row = await session.execute(
        select(ExternalMarketSnapshot).where(ExternalMarketSnapshot.id == snapshot_id)
    )
    snapshot = row.scalar_one_or_none()
    if snapshot is None:
        from fastapi import HTTPException

        raise HTTPException(status_code=404, detail="快照不存在")

    # 已有摘要则直接返回(避免重复消耗 token)
    if snapshot.llm_summary:
        return ExternalSnapshotItem.model_validate(snapshot)

    # 构造 prompt:source / data_type / symbol / value / payload
    prompt = (
        f"你是量化交易数据分析师。请将以下原始数据转换为结构化的中文文字摘要,"
        f"便于 AI 决策系统直接读取理解(150 字以内):\n\n"
        f"数据源: {snapshot.source}\n"
        f"数据类型: {snapshot.data_type}\n"
        f"关联币种/资产: {snapshot.symbol or '(市场整体)'}\n"
        f"资产类别: {snapshot.asset_class}\n"
        f"关键值: {snapshot.value}\n"
        f"原始数据(JSON): {snapshot.payload}\n"
        f"快照时间: {snapshot.snapshot_at.isoformat()}\n\n"
        f"输出格式:简洁中文段落,涵盖数值 + 趋势 + 简短解读(无标题、无 markdown、无 JSON)。"
    )

    summary_text = ""
    # 2026-07-28(3role-e2e S-6):修复 LLM 调用 — 旧代码引用 ai.model_router(实际
    # 路径 ai.agents.model_router)+ ModelRouter.get_instance()(不存在,正确为
    # get_router())+ router.chat(messages=, task_type=, tenant_id=)(API 完全错误,
    # 正确为 router.call(task_type=TaskType.AUX_SUMMARY, messages=))。LLM 失败后
    # fallback 又 import common.logging(不存在)→ 未捕获异常 → HTTP 500。
    # 修正为正确的模块路径 + 调用签名,并用标准 logging 替代不存在的 common.logging。
    try:
        from ai.agents.model_router import TaskType, get_router

        _router = get_router()
        response = await _router.call(
            task_type=TaskType.AUX_SUMMARY,  # 摘要属辅助任务,路由到免费模型
            messages=[{"role": "user", "content": prompt}],
        )
        # AUX 全部不可用时返回 None,调用方本地降级(不抛错)
        if response is not None:
            summary_text = (response.content or "").strip()
    except Exception as exc:  # noqa: BLE001 - LLM 失败降级到本地构造
        logger.warning("生成 LLM 摘要失败(降级到本地构造): %s", exc)
        summary_text = ""

    # 降级 / 兜底:本地构造简洁摘要(不依赖 LLM)
    if not summary_text:
        summary_text = (
            f"[{snapshot.source}] {snapshot.data_type}"
            f"{f' - {snapshot.symbol}' if snapshot.symbol else ''}"
            f": value={snapshot.value}, asset={snapshot.asset_class}"
        )

    snapshot.llm_summary = summary_text[:1000]  # 截断到 1000 字符
    await session.commit()
    await session.refresh(snapshot)
    return ExternalSnapshotItem.model_validate(snapshot)


__all__ = [
    "instruments_router",
    "market_router",
    "news_router",
    "onchain_router",
    "external_data_router",
]
