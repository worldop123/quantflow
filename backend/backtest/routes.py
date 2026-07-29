"""回测路由:多策略回测 / 策略元信息 / 参数寻优 / 前推验证 / 历史 / 报告。

路由前缀由 ``main.py`` 挂载到 ``/api/v1/backtest``:
- POST /run            执行回测(加载 K 线 -> 策略注册表路由 -> BacktestEngine 仿真 -> 绩效指标)
- GET  /strategies     列出所有已注册策略元信息(供前端动态渲染参数表单)
- POST /sweep          参数寻优(参数网格 -> 逐组合回测 -> 按 sort_by 排序返回 Top N)
- POST /walk-forward   前推验证(滚动窗口 -> 逐窗口回测 -> 聚合指标,验证策略稳健性)
- GET  /history        回测历史列表(分页 + 倒序;无 ``backtest_records`` 表时返回空)
- POST /report         生成 quantstats HTML 报告(基于净值曲线)

GI-2.2 重构(2026-07-24):
- 移除硬编码 ``_run_rsi_backtest`` / ``_compute_rsi_series`` / ``_equity_to_returns`` /
  ``_safe_float`` / ``_trade_based_metrics``(逻辑已下沉到 ``backtest/engine.py``)。
- ``/run`` 改用 ``BacktestEngine.run_backtest`` + ``BacktestStrategyRegistry`` 路由多策略。
- 新增 ``/strategies`` / ``/sweep`` / ``/walk-forward`` 三端点,扩展回测能力。
- 零硬编码:所有参数从 ``config.py`` 注入,策略参数从注册表 ``config_schema`` 动态获取。

依据:
- 参考文档库/vectorbt.md 第 1.3 节(from_signals 消费布尔 entries/exits)
- .trae/documents/github-oss-integration-and-alignment.md 阶段 2.3
"""

from __future__ import annotations

import itertools
import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import DateTime, select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from backtest.engine import BacktestEngine, BacktestResult
from backtest.strategies import get_registry  # 导入即注册 3 个内置策略
from backtest.strategies.registry import BacktestStrategyRegistry
from common.config import settings
from common.db import AsyncSessionLocal, get_db
from common.models import Base, KlineRecord, Role, User, _gen_uuid
from common.performance import generate_report
from common.rls import set_tenant_id
from common.timeframes import is_supported_timeframe
from saas.dependencies import require_role

logger = logging.getLogger(__name__)

# 模块级单例引擎(无状态,可复用)
_engine = BacktestEngine()

backtest_router = APIRouter()


# ---------------- 回测历史持久化模型 ----------------


class BacktestRecord(Base):
    """回测历史记录(租户隔离)。

    每次回测落库一条:含查询条件、绩效指标摘要与完整结果(供前端"重新查看")。
    需后续 Alembic 迁移建表;表不存在时本模块所有 DB 操作降级(不报错)。
    """

    __tablename__ = "backtest_records"

    id: Mapped[uuid.UUID] = mapped_column(
        "id",
        primary_key=True,
        default=_gen_uuid,
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(index=True, nullable=False)
    user_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True, index=True)
    exchange: Mapped[str] = mapped_column(nullable=False)
    symbol: Mapped[str] = mapped_column(nullable=False)
    timeframe: Mapped[str] = mapped_column(nullable=False)
    strategy_id: Mapped[str | None] = mapped_column(nullable=True)
    trader_id: Mapped[str | None] = mapped_column(nullable=True)
    initial_balance: Mapped[float] = mapped_column(nullable=False)
    # 绩效指标摘要 {total_return, sharpe, max_drawdown, win_rate, ...}
    metrics: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    # 完整回测结果(equity_curve / trades / metrics / klines_count),供重新查看
    result: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    # 与 common/models.py / strategy_market/models.py 保持一致:
    # TIMESTAMPTZ 列 + DB 端 server_default,避免 Python 端 tz-aware datetime
    # 与 TIMESTAMP WITHOUT TIME ZONE 列不匹配(asyncpg DataError)。
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )


# ---------------- schemas ----------------


class BacktestRequest(BaseModel):
    """回测请求体。

    默认值由 ``config.py`` 集中注入(零硬编码),前端不传时用 config 默认值。
    ``strategy_id`` 未传时用 ``settings.backtest_default_strategy_id``(向后兼容)。
    ``params`` 为策略特定参数(与策略 ``config_schema`` 对应),覆盖默认值。
    """

    exchange: str
    symbol: str
    timeframe: str
    start_time: str
    end_time: str
    strategy_id: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    trader_id: str | None = None
    # GI-1:默认值从 config 注入,支持 .env 覆盖
    initial_balance: float = Field(
        default_factory=lambda: settings.backtest_default_initial_balance
    )
    fee_rate: float = Field(
        default_factory=lambda: settings.backtest_default_fee_rate
    )
    slippage: float = Field(
        default_factory=lambda: settings.backtest_default_slippage
    )
    position_size_pct: float = Field(
        default_factory=lambda: settings.backtest_default_position_size_pct
    )


class EquityPoint(BaseModel):
    """净值曲线单点。"""

    timestamp: int
    equity: float


class TradeRecord(BaseModel):
    """交易明细(已平仓的一笔)。"""

    entry_time: int
    exit_time: int
    side: str
    entry_price: float
    exit_price: float
    amount: float
    pnl: float
    pnl_pct: float


class BacktestMetrics(BaseModel):
    """绩效指标汇总。"""

    total_return: float
    annual_return: float
    sharpe: float
    max_drawdown: float
    win_rate: float
    total_trades: int
    profit_factor: float


class BacktestRunResponse(BaseModel):
    """回测响应。"""

    equity_curve: list[EquityPoint]
    trades: list[TradeRecord]
    metrics: BacktestMetrics
    klines_count: int
    strategy_id: str
    engine: str = "event_driven"


class StrategyInfo(BaseModel):
    """策略元信息(供前端动态渲染参数表单)。"""

    name: str
    description: str
    category: str
    config_schema: dict[str, Any]
    default_params: dict[str, Any]


class StrategiesResponse(BaseModel):
    """策略列表响应。"""

    strategies: list[StrategyInfo]
    total: int


class BacktestSweepRequest(BaseModel):
    """参数寻优请求体。

    ``param_grid`` 格式:{参数名: [候选值列表]},引擎会做笛卡尔积展开。
    例:{"period": [10, 14, 20], "oversold": [25, 30, 35]} 产生 9 组组合。
    """

    exchange: str
    symbol: str
    timeframe: str
    start_time: str
    end_time: str
    strategy_id: str
    param_grid: dict[str, list[Any]]
    sort_by: str = "sharpe"  # sharpe / total_return / max_drawdown / win_rate / profit_factor
    top_n: int | None = None  # None 时用 config.backtest_sweep_top_n
    initial_balance: float = Field(
        default_factory=lambda: settings.backtest_default_initial_balance
    )
    fee_rate: float = Field(
        default_factory=lambda: settings.backtest_default_fee_rate
    )
    slippage: float = Field(
        default_factory=lambda: settings.backtest_default_slippage
    )
    position_size_pct: float = Field(
        default_factory=lambda: settings.backtest_default_position_size_pct
    )


class SweepResultItem(BaseModel):
    """参数寻优单组结果。"""

    params: dict[str, Any]
    metrics: BacktestMetrics
    klines_count: int
    engine: str


class BacktestSweepResponse(BaseModel):
    """参数寻优响应。"""

    strategy_id: str
    sort_by: str
    total_combinations: int
    returned: int
    results: list[SweepResultItem]


class BacktestWalkForwardRequest(BaseModel):
    """前推验证请求体。

    将 K 线序列按 ``test_window`` 大小滚动切窗,逐窗回测,验证策略跨时段稳健性。
    ``train_window`` 当前为预留(未来接入参数寻优);当前用 ``params`` 固定参数。
    """

    exchange: str
    symbol: str
    timeframe: str
    start_time: str
    end_time: str
    strategy_id: str
    params: dict[str, Any] = Field(default_factory=dict)
    train_window: int | None = None  # None 时用 config 默认
    test_window: int | None = None  # None 时用 config 默认
    initial_balance: float = Field(
        default_factory=lambda: settings.backtest_default_initial_balance
    )
    fee_rate: float = Field(
        default_factory=lambda: settings.backtest_default_fee_rate
    )
    slippage: float = Field(
        default_factory=lambda: settings.backtest_default_slippage
    )
    position_size_pct: float = Field(
        default_factory=lambda: settings.backtest_default_position_size_pct
    )


class WalkForwardWindowResult(BaseModel):
    """前推验证单窗口结果。"""

    window_index: int
    start_time: int
    end_time: int
    klines_count: int
    metrics: BacktestMetrics
    engine: str


class WalkForwardAggregate(BaseModel):
    """前推验证聚合指标(跨窗口统计)。"""

    avg_total_return: float
    avg_sharpe: float
    avg_max_drawdown: float
    avg_win_rate: float
    positive_windows: int  # 总收益为正的窗口数
    total_windows: int
    consistency_ratio: float  # positive_windows / total_windows,策略稳健性指标


class BacktestWalkForwardResponse(BaseModel):
    """前推验证响应。"""

    strategy_id: str
    test_window: int
    total_windows: int
    windows: list[WalkForwardWindowResult]
    aggregate: WalkForwardAggregate


class BacktestHistoryItem(BaseModel):
    """回测历史条目。"""

    id: str
    exchange: str
    symbol: str
    timeframe: str
    strategy_id: str | None = None
    trader_id: str | None = None
    initial_balance: float
    metrics: dict[str, Any] = Field(default_factory=dict)
    result: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime

    model_config = {"from_attributes": True}

    # 2026-07-28 修复:ORM id 是 uuid.UUID,pydantic v2 不自动强转 str
    # → /history 500(ValidationError: id Input should be a valid string)。
    @field_validator("id", mode="before")
    @classmethod
    def _coerce_id(cls, v: Any) -> str:
        return str(v)


class BacktestHistoryResponse(BaseModel):
    """回测历史列表响应(分页)。"""

    items: list[BacktestHistoryItem]
    total: int
    page: int
    page_size: int


class ReportRequest(BaseModel):
    """报告生成请求体。"""

    equity_curve: list[dict[str, Any]] = Field(default_factory=list)
    title: str = "Backtest Performance"


class ReportResponse(BaseModel):
    """报告生成响应。"""

    html: str


# ---------------- 辅助:K 线加载 ----------------


async def _load_klines(
    session: AsyncSession,
    exchange: str,
    symbol: str,
    timeframe: str,
    start_ms: int,
    end_ms: int,
) -> list[dict[str, Any]]:
    """从 TimescaleDB 加载指定范围的 K 线(按 open_time 正序)。

    Solo-016 S-4 修复:DB 无数据或数据不足时自动回退到 CCXT 直连交易所拉取历史 K 线,
    并把拉到的数据 upsert 回 kline_records 缓存(后续回测直接命中 DB)。
    彻底解决"DB 无数据 → klines_count=0 → 回测不可用"的开箱即用问题。

    数据不足判定:DB 实际根数 < 预期根数的 50%(预期 = 时间跨度 / 周期)。
    此阈值兼顾"DB 有完整数据直接用"与"DB 仅有零星缓存时回退 CCXT"两种场景。
    """
    rows = await _load_klines_from_db(session, exchange, symbol, timeframe, start_ms, end_ms)

    if rows and not settings.backtest_ccxt_fallback_enabled:
        return rows

    # 估算预期 K 线根数,判断 DB 数据是否充足
    from common.timeframes import timeframe_to_seconds

    tf_ms = timeframe_to_seconds(timeframe) * 1000
    expected = (end_ms - start_ms) // tf_ms if tf_ms > 0 else 0
    # DB 数据充足(>= 50% 预期)直接返回;否则触发 CCXT 兜底补全
    if rows and expected > 0 and len(rows) >= expected * 0.5:
        return rows

    if not settings.backtest_ccxt_fallback_enabled:
        return rows

    # DB 无数据 / 数据不足 → CCXT 兜底拉取完整范围
    klines = await _fetch_klines_from_ccxt(exchange, symbol, timeframe, start_ms, end_ms)
    if not klines:
        return rows  # CCXT 也失败时,返回 DB 已有的(哪怕是部分)

    # 合并 DB 已有 + CCXT 新拉(DB 优先,去重)
    if rows:
        db_ts = {k["open_time"] for k in rows}
        merged = list(rows)
        for k in klines:
            if k["open_time"] not in db_ts:
                merged.append(k)
        merged.sort(key=lambda x: x["open_time"])
        klines = merged

    # 异步缓存到 DB(失败不影响回测,仅记日志)
    await _persist_klines_to_db(session, exchange, symbol, timeframe, klines)
    return klines


async def _load_klines_from_db(
    session: AsyncSession,
    exchange: str,
    symbol: str,
    timeframe: str,
    start_ms: int,
    end_ms: int,
) -> list[dict[str, Any]]:
    """仅从 TimescaleDB 加载 K 线(DB 不可用或无数据返回空列表,不抛错)。"""
    try:
        result = await session.execute(
            select(KlineRecord)
            .where(
                KlineRecord.exchange == exchange,
                KlineRecord.symbol == symbol,
                KlineRecord.timeframe == timeframe,
                KlineRecord.open_time >= start_ms,
                KlineRecord.open_time <= end_ms,
            )
            .order_by(KlineRecord.open_time.asc())
        )
        rows = list(result.scalars().all())
    except Exception as exc:  # noqa: BLE001 - K 线查询失败降级为空
        logger.warning("[backtest] 读取 K 线失败 %s %s %s: %s", exchange, symbol, timeframe, exc)
        return []
    return [
        {
            "open_time": int(r.open_time),
            "open": float(r.open),
            "high": float(r.high),
            "low": float(r.low),
            "close": float(r.close),
            "volume": float(r.volume),
        }
        for r in rows
    ]


async def _fetch_klines_from_ccxt(
    exchange: str,
    symbol: str,
    timeframe: str,
    start_ms: int,
    end_ms: int,
) -> list[dict[str, Any]]:
    """CCXT 兜底:按时间范围分页拉取交易所历史 K 线(按 open_time 正序)。

    Solo-016 S-4:DB 无数据时直连交易所(主网,非 testnet)拉取真实历史 OHLCV。
    分页策略:从 start_ms 起,每次拉 ``backtest_ccxt_fetch_limit`` 根,
    用最后一根 K 线的 open_time + 1 作为下次 since,直到超过 end_ms 或达上限。
    """
    from common.timeframes import timeframe_to_seconds

    try:
        import ccxt.async_support as ccxt  # 延迟导入,避免模块加载期强依赖
    except ImportError as exc:
        logger.warning("[backtest] ccxt 未安装,无法兜底拉取 K 线: %s", exc)
        return []

    exchange_cls = getattr(ccxt, exchange, None)
    if exchange_cls is None:
        logger.warning("[backtest] ccxt 不支持交易所 %s,跳过兜底", exchange)
        return []

    tf_sec = timeframe_to_seconds(timeframe)
    tf_ms = tf_sec * 1000
    per_call = settings.backtest_ccxt_fetch_limit
    max_total = settings.backtest_ccxt_max_total_klines
    # 预估根数 = 时间跨度 / 周期;超过 max_total 直接截断(防超大范围)
    expected = (end_ms - start_ms) // tf_ms if tf_ms > 0 else per_call

    ex = exchange_cls({"enableRateLimit": True})
    collected: list[dict[str, Any]] = []
    try:
        since = start_ms
        while since < end_ms and len(collected) < max_total:
            try:
                raw = await ex.fetch_ohlcv(
                    symbol, timeframe=timeframe, since=since, limit=per_call
                )
            except Exception as exc:  # noqa: BLE001 - 交易所错误降级为已拉到的数据
                logger.warning(
                    "[backtest] ccxt fetch_ohlcv 失败 %s %s %s: %s(已拉到 %d 根)",
                    exchange, symbol, timeframe, exc, len(collected),
                )
                break
            if not raw:
                break
            for row in raw:
                # row = [ts, o, h, l, c, v]
                ts = int(row[0])
                if ts < start_ms or ts > end_ms:
                    continue
                collected.append({
                    "open_time": ts,
                    "open": float(row[1]),
                    "high": float(row[2]),
                    "low": float(row[3]),
                    "close": float(row[4]),
                    "volume": float(row[5]),
                })
            # 下一页 since = 最后一根 ts + 1ms
            last_ts = int(raw[-1][0])
            if last_ts <= since:
                # 交易所未返回更新的数据,避免死循环
                break
            since = last_ts + 1
            # 大多数交易所单次最多 500-1500 根,已达预期可提前结束
            if len(raw) < per_call and expected <= per_call:
                break
    finally:
        await ex.close()

    # 去重 + 按时间正序
    seen: set[int] = set()
    unique: list[dict[str, Any]] = []
    for k in collected:
        if k["open_time"] in seen:
            continue
        seen.add(k["open_time"])
        unique.append(k)
    unique.sort(key=lambda x: x["open_time"])
    logger.info(
        "[backtest] ccxt 兜底拉取 %s %s %s: %d 根(范围 %d→%d)",
        exchange, symbol, timeframe, len(unique), start_ms, end_ms,
    )
    return unique


async def _persist_klines_to_db(
    session: AsyncSession,
    exchange: str,
    symbol: str,
    timeframe: str,
    klines: list[dict[str, Any]],
) -> None:
    """把 CCXT 拉到的 K 线 upsert 到 kline_records 缓存(best-effort,失败仅记日志)。

    主键 (exchange, symbol, timeframe, open_time) 兼作唯一约束,
    冲突时覆盖 OHLCV 字段。使用 PostgreSQL ``INSERT ... ON CONFLICT ... DO UPDATE``。
    """
    if not klines:
        return
    from sqlalchemy import text as sa_text

    try:
        # 分批 upsert(每批 500 根,避免单 SQL 过大)
        batch_size = 500
        for i in range(0, len(klines), batch_size):
            batch = klines[i:i + batch_size]
            params: dict[str, Any] = {}
            for j, k in enumerate(batch):
                params[f"ex{j}"] = exchange
                params[f"sy{j}"] = symbol
                params[f"tf{j}"] = timeframe
                params[f"ot{j}"] = k["open_time"]
                params[f"o{j}"] = k["open"]
                params[f"h{j}"] = k["high"]
                params[f"l{j}"] = k["low"]
                params[f"c{j}"] = k["close"]
                params[f"v{j}"] = k["volume"]
            # 构建带索引参数名的 VALUES 子句
            values_sql = ",".join(
                f"(:ex{j},:sy{j},:tf{j},:ot{j},:o{j},:h{j},:l{j},:c{j},:v{j})"
                for j in range(len(batch))
            )
            sql = sa_text(
                f"INSERT INTO kline_records "
                f"(exchange, symbol, timeframe, open_time, open, high, low, close, volume) "
                f"VALUES {values_sql} "
                f"ON CONFLICT (exchange, symbol, timeframe, open_time) DO UPDATE SET "
                f"open=EXCLUDED.open, high=EXCLUDED.high, low=EXCLUDED.low, "
                f"close=EXCLUDED.close, volume=EXCLUDED.volume"
            )
            await session.execute(sql, params)
        await session.commit()
        logger.info(
            "[backtest] 缓存 %d 根 K 线到 DB %s %s %s",
            len(klines), exchange, symbol, timeframe,
        )
    except Exception as exc:  # noqa: BLE001 - 缓存失败不影响回测
        logger.warning("[backtest] 缓存 K 线到 DB 失败(不影响回测): %s", exc)
        try:
            await session.rollback()
        except Exception:  # noqa: BLE001
            pass


def _parse_time_to_ms(raw: str) -> int:
    """将时间字符串(ISO / datetime-local)解析为毫秒整数。

    无法解析时抛 400(用户输入错误)。
    """
    s = raw.strip()
    if not s:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="时间不能为空")
    # 兼容以 'Z' 结尾的 UTC ISO 串
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"时间格式无效: {raw}",
        ) from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


# ---------------- 辅助:策略解析 / 结果转换 ----------------


def _resolve_strategy(
    registry: BacktestStrategyRegistry,
    strategy_id: str | None,
) -> tuple[str, Any, dict[str, Any]]:
    """解析策略:未传 strategy_id 用 config 默认;从注册表实例化并合并默认参数。

    Returns:
        (resolved_strategy_id, strategy_instance, merged_params)。
    """
    resolved = strategy_id or settings.backtest_default_strategy_id
    created = registry.create(resolved, params=None)
    if created is None:
        available = ", ".join(registry.list_names()) or "(无已注册策略)"
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"未知策略: {resolved};可用策略: {available}",
        )
    strategy, default_params = created
    return resolved, strategy, default_params


def _result_to_response(
    result: BacktestResult, strategy_id: str
) -> BacktestRunResponse:
    """将 BacktestResult 转为 BacktestRunResponse(前后端契约对齐)。"""
    metrics = BacktestMetrics(
        total_return=_safe_float(result.metrics.get("total_return")),
        annual_return=_safe_float(result.metrics.get("annual_return")),
        sharpe=_safe_float(result.metrics.get("sharpe")),
        max_drawdown=_safe_float(result.metrics.get("max_drawdown")),
        win_rate=_safe_float(result.metrics.get("win_rate")),
        total_trades=int(result.metrics.get("total_trades", 0)),
        profit_factor=_safe_float(result.metrics.get("profit_factor")),
    )
    return BacktestRunResponse(
        equity_curve=[EquityPoint(**p) for p in result.equity_curve],
        trades=[TradeRecord(**t) for t in result.trades],
        metrics=metrics,
        klines_count=result.klines_count,
        strategy_id=strategy_id,
        engine=result.engine,
    )


def _safe_float(v: Any) -> float:
    """归一化为有限浮点数(None / NaN / inf -> 0.0)。"""
    try:
        f = float(v) if v is not None else 0.0
    except (TypeError, ValueError):
        return 0.0
    if f != f or f in (float("inf"), float("-inf")):  # NaN / inf
        return 0.0
    return f


def _metrics_from_result(result: BacktestResult) -> BacktestMetrics:
    """从 BacktestResult 提取 BacktestMetrics。"""
    return BacktestMetrics(
        total_return=_safe_float(result.metrics.get("total_return")),
        annual_return=_safe_float(result.metrics.get("annual_return")),
        sharpe=_safe_float(result.metrics.get("sharpe")),
        max_drawdown=_safe_float(result.metrics.get("max_drawdown")),
        win_rate=_safe_float(result.metrics.get("win_rate")),
        total_trades=int(result.metrics.get("total_trades", 0)),
        profit_factor=_safe_float(result.metrics.get("profit_factor")),
    )


# ---------------- 持久化(降级安全) ----------------


async def _persist_record(
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    req: BacktestRequest,
    strategy_id: str,
    metrics: dict[str, Any],
    result: dict[str, Any],
) -> None:
    """落库回测历史(表不存在时静默跳过,不影响回测结果)。"""
    try:
        async with AsyncSessionLocal() as session:
            await set_tenant_id(session, tenant_id)
            session.add(
                BacktestRecord(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    exchange=req.exchange,
                    symbol=req.symbol,
                    timeframe=req.timeframe,
                    strategy_id=strategy_id,
                    trader_id=req.trader_id,
                    initial_balance=req.initial_balance,
                    metrics=metrics,
                    result=result,
                )
            )
            await session.commit()
    except Exception as exc:  # noqa: BLE001 - 表不存在 / DB 不可用不阻断
        logger.debug("[backtest] 持久化历史失败(忽略): %s", exc)


# ---------------- 路由:多策略回测 ----------------


@backtest_router.get("/strategies", response_model=StrategiesResponse)
async def list_strategies(
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)
    ),
) -> StrategiesResponse:
    """列出所有已注册回测策略的元信息。

    前端据此动态渲染策略选择下拉框与参数表单(零硬编码:不在前端写死策略列表)。
    """
    registry = get_registry()
    infos = registry.list_strategies()
    return StrategiesResponse(
        strategies=[StrategyInfo(**info) for info in infos],
        total=len(infos),
    )


class BacktestMetaResponse(BaseModel):
    """回测元信息(供前端动态渲染,零硬编码)。"""

    supported_exchanges: list[str]
    supported_timeframes: list[str]
    default_strategy_id: str
    default_initial_balance: float
    default_fee_rate: float
    default_slippage: float
    default_position_size_pct: float
    sweep_max_combinations: int
    walk_forward_min_windows: int


@backtest_router.get("/meta", response_model=BacktestMetaResponse)
async def get_backtest_meta(
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)
    ),
) -> BacktestMetaResponse:
    """返回回测配置元信息(全部从 config.py 注入,前端不硬编码)。

    前端据此动态渲染交易所/周期下拉框与默认值(零硬编码合规)。
    """
    return BacktestMetaResponse(
        supported_exchanges=settings.supported_exchanges,
        supported_timeframes=settings.supported_timeframes,
        default_strategy_id=settings.backtest_default_strategy_id,
        default_initial_balance=settings.backtest_default_initial_balance,
        default_fee_rate=settings.backtest_default_fee_rate,
        default_slippage=settings.backtest_default_slippage,
        default_position_size_pct=settings.backtest_default_position_size_pct,
        sweep_max_combinations=settings.backtest_sweep_max_combinations,
        walk_forward_min_windows=settings.backtest_walk_forward_min_windows,
    )


@backtest_router.post("/run", response_model=BacktestRunResponse)
async def run_backtest(
    payload: BacktestRequest,
    # 2026-07-28(3role-e2e S-5):补 Role.developer — 跑回测是插件开发者核心工作流(/dev/backtest)。
    user: User = Depends(require_role(Role.tenant_admin, Role.trader, Role.risk, Role.developer)),
    session: AsyncSession = Depends(get_db),
) -> BacktestRunResponse:
    """执行多策略回测。

    流程:加载 K 线 -> 策略注册表路由(按 strategy_id)-> BacktestEngine 仿真 ->
    绩效指标 -> 交易明细。无 K 线数据时返回空结果(不报错)。
    """
    # timeframe 校验(支持列表由 config.supported_timeframes 集中管理)
    if not is_supported_timeframe(payload.timeframe):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"不支持的时间周期: {payload.timeframe}",
        )

    start_ms = _parse_time_to_ms(payload.start_time)
    end_ms = _parse_time_to_ms(payload.end_time)
    if end_ms < start_ms:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="结束时间不能早于开始时间")

    # 策略解析(未传 strategy_id 用 config 默认,向后兼容)
    registry = get_registry()
    strategy_id, strategy, default_params = _resolve_strategy(registry, payload.strategy_id)
    # 用户传入的 params 覆盖默认值
    merged_params = {**default_params, **payload.params}

    klines = await _load_klines(
        session, payload.exchange, payload.symbol, payload.timeframe, start_ms, end_ms
    )

    # 无历史数据:返回空结果(不报错)
    if not klines:
        empty_metrics = BacktestMetrics(
            total_return=0.0,
            annual_return=0.0,
            sharpe=0.0,
            max_drawdown=0.0,
            win_rate=0.0,
            total_trades=0,
            profit_factor=0.0,
        )
        return BacktestRunResponse(
            equity_curve=[], trades=[], metrics=empty_metrics, klines_count=0,
            strategy_id=strategy_id, engine="event_driven",
        )

    # 调用统一回测引擎(vectorbt 优先,降级事件驱动)
    result = _engine.run_backtest(
        strategy,
        klines,
        merged_params,
        initial_balance=payload.initial_balance,
        fee_rate=payload.fee_rate,
        slippage=payload.slippage,
        position_size_pct=payload.position_size_pct,
        timeframe=payload.timeframe,
    )

    response = _result_to_response(result, strategy_id)

    # 持久化历史(降级安全,失败不影响响应)
    await _persist_record(
        user.tenant_id,
        user.id,
        payload,
        strategy_id,
        response.metrics.model_dump(),
        response.model_dump(),
    )

    return response


# ---------------- 路由:参数寻优 ----------------


def _expand_param_grid(param_grid: dict[str, list[Any]]) -> list[dict[str, Any]]:
    """展开参数网格为笛卡尔积组合列表。

    例:{"period": [10, 14], "oversold": [25, 30]} ->
        [{"period": 10, "oversold": 25}, {"period": 10, "oversold": 30}, ...]
    """
    if not param_grid:
        return []
    keys = list(param_grid.keys())
    value_lists = [param_grid[k] for k in keys]
    combinations: list[dict[str, Any]] = []
    for values in itertools.product(*value_lists):
        combinations.append(dict(zip(keys, values)))
    return combinations


def _sort_metric_value(metrics: dict[str, Any], sort_by: str) -> float:
    """从指标字典提取排序字段值(max_drawdown 取绝对值,越大越差故取负)。"""
    val = _safe_float(metrics.get(sort_by))
    if sort_by == "max_drawdown":
        # 回撤越小越好(绝对值小),取负使升序排序时小回撤排前
        return -abs(val)
    return val


@backtest_router.post("/sweep", response_model=BacktestSweepResponse)
async def run_param_sweep(
    payload: BacktestSweepRequest,
    user: User = Depends(require_role(Role.tenant_admin, Role.trader, Role.risk, Role.developer)),
    session: AsyncSession = Depends(get_db),
) -> BacktestSweepResponse:
    """参数寻优:对策略参数网格做笛卡尔积,逐组合回测,按指定指标排序返回 Top N。

    安全限制:组合数超过 ``settings.backtest_sweep_max_combinations`` 时拒绝(防组合爆炸)。
    """
    if not is_supported_timeframe(payload.timeframe):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"不支持的时间周期: {payload.timeframe}",
        )

    valid_sort_fields = {"sharpe", "total_return", "max_drawdown", "win_rate", "profit_factor"}
    if payload.sort_by not in valid_sort_fields:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"sort_by 必须为 {valid_sort_fields} 之一",
        )

    # 组合数安全检查(防止组合爆炸拖垮服务)
    combinations = _expand_param_grid(payload.param_grid)
    total_combinations = len(combinations)
    if total_combinations == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="param_grid 为空或无有效组合",
        )
    if total_combinations > settings.backtest_sweep_max_combinations:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"参数组合数 {total_combinations} 超过安全上限 "
                f"{settings.backtest_sweep_max_combinations};请缩小参数网格"
            ),
        )

    # 策略解析
    registry = get_registry()
    strategy_id, strategy, default_params = _resolve_strategy(registry, payload.strategy_id)

    start_ms = _parse_time_to_ms(payload.start_time)
    end_ms = _parse_time_to_ms(payload.end_time)
    if end_ms < start_ms:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="结束时间不能早于开始时间")

    klines = await _load_klines(
        session, payload.exchange, payload.symbol, payload.timeframe, start_ms, end_ms
    )
    if not klines:
        return BacktestSweepResponse(
            strategy_id=strategy_id,
            sort_by=payload.sort_by,
            total_combinations=total_combinations,
            returned=0,
            results=[],
        )

    # 逐组合回测(事件驱动,vectorbt 不可用时仍可工作,仅速度较慢)
    results: list[SweepResultItem] = []
    for combo in combinations:
        merged_params = {**default_params, **combo}
        result = _engine.run_backtest(
            strategy,
            klines,
            merged_params,
            initial_balance=payload.initial_balance,
            fee_rate=payload.fee_rate,
            slippage=payload.slippage,
            position_size_pct=payload.position_size_pct,
            timeframe=payload.timeframe,
        )
        results.append(
            SweepResultItem(
                params=combo,
                metrics=_metrics_from_result(result),
                klines_count=result.klines_count,
                engine=result.engine,
            )
        )

    # 按 sort_by 降序排序(sharpe/return 越大越好;max_drawdown 已在 _sort_metric_value 处理)
    results.sort(key=lambda r: _sort_metric_value(r.metrics.model_dump(), payload.sort_by), reverse=True)

    top_n = payload.top_n if payload.top_n is not None else settings.backtest_sweep_top_n
    top_n = max(1, min(top_n, len(results)))
    top_results = results[:top_n]

    return BacktestSweepResponse(
        strategy_id=strategy_id,
        sort_by=payload.sort_by,
        total_combinations=total_combinations,
        returned=len(top_results),
        results=top_results,
    )


# ---------------- 路由:前推验证 ----------------


@backtest_router.post("/walk-forward", response_model=BacktestWalkForwardResponse)
async def run_walk_forward(
    payload: BacktestWalkForwardRequest,
    user: User = Depends(require_role(Role.tenant_admin, Role.trader, Role.risk, Role.developer)),
    session: AsyncSession = Depends(get_db),
) -> BacktestWalkForwardResponse:
    """前推验证:将 K 线按 test_window 滚动切窗,逐窗回测,验证策略跨时段稳健性。

    返回每窗口指标 + 跨窗口聚合指标(consistency_ratio = 盈利窗口数 / 总窗口数)。
    窗口数不足 ``settings.backtest_walk_forward_min_windows`` 时返回 400。
    """
    if not is_supported_timeframe(payload.timeframe):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"不支持的时间周期: {payload.timeframe}",
        )

    test_window = payload.test_window or settings.backtest_walk_forward_default_test_window
    if test_window < 10:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="test_window 不能小于 10(窗口过小无法产生有效回测)",
        )

    registry = get_registry()
    strategy_id, strategy, default_params = _resolve_strategy(registry, payload.strategy_id)
    merged_params = {**default_params, **payload.params}

    start_ms = _parse_time_to_ms(payload.start_time)
    end_ms = _parse_time_to_ms(payload.end_time)
    if end_ms < start_ms:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="结束时间不能早于开始时间")

    klines = await _load_klines(
        session, payload.exchange, payload.symbol, payload.timeframe, start_ms, end_ms
    )

    # 滚动切窗:每窗口 test_window 根 K 线,步长 = test_window(非重叠)
    total_klines = len(klines)
    window_count = total_klines // test_window
    if window_count < settings.backtest_walk_forward_min_windows:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"K 线数据 {total_klines} 根仅能切 {window_count} 个窗口,"
                f"不足最小要求 {settings.backtest_walk_forward_min_windows};"
                f"请减小 test_window 或扩大时间范围"
            ),
        )

    # 逐窗口回测
    windows: list[WalkForwardWindowResult] = []
    for w_idx in range(window_count):
        start_idx = w_idx * test_window
        end_idx = start_idx + test_window
        window_klines = klines[start_idx:end_idx]
        result = _engine.run_backtest(
            strategy,
            window_klines,
            merged_params,
            initial_balance=payload.initial_balance,
            fee_rate=payload.fee_rate,
            slippage=payload.slippage,
            position_size_pct=payload.position_size_pct,
            timeframe=payload.timeframe,
        )
        windows.append(
            WalkForwardWindowResult(
                window_index=w_idx,
                start_time=window_klines[0]["open_time"],
                end_time=window_klines[-1]["open_time"],
                klines_count=result.klines_count,
                metrics=_metrics_from_result(result),
                engine=result.engine,
            )
        )

    # 跨窗口聚合指标
    aggregate = _compute_walk_forward_aggregate(windows)

    return BacktestWalkForwardResponse(
        strategy_id=strategy_id,
        test_window=test_window,
        total_windows=window_count,
        windows=windows,
        aggregate=aggregate,
    )


def _compute_walk_forward_aggregate(
    windows: list[WalkForwardWindowResult],
) -> WalkForwardAggregate:
    """计算前推验证跨窗口聚合指标(均值 + 盈利窗口占比 = 策略稳健性)。"""
    total = len(windows)
    if total == 0:
        return WalkForwardAggregate(
            avg_total_return=0.0, avg_sharpe=0.0, avg_max_drawdown=0.0,
            avg_win_rate=0.0, positive_windows=0, total_windows=0, consistency_ratio=0.0,
        )
    total_returns = [w.metrics.total_return for w in windows]
    sharpes = [w.metrics.sharpe for w in windows]
    max_dds = [w.metrics.max_drawdown for w in windows]
    win_rates = [w.metrics.win_rate for w in windows]
    positive = sum(1 for r in total_returns if r > 0)
    return WalkForwardAggregate(
        avg_total_return=sum(total_returns) / total,
        avg_sharpe=sum(sharpes) / total,
        avg_max_drawdown=sum(max_dds) / total,
        avg_win_rate=sum(win_rates) / total,
        positive_windows=positive,
        total_windows=total,
        consistency_ratio=positive / total,
    )


# ---------------- 路由:历史 / 报告 ----------------


@backtest_router.get("/history", response_model=BacktestHistoryResponse)
async def get_backtest_history(
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)
    ),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    session: AsyncSession = Depends(get_db),
) -> BacktestHistoryResponse:
    """回测历史列表(分页 + 倒序)。

    无 ``backtest_records`` 表时返回空列表(不报错)。
    """
    try:
        await set_tenant_id(session, user.tenant_id)
        # 仅查当前租户的历史(SEC-2 起 BacktestRecord 已纳入 RLS,显式过滤作双保险)
        total_result = await session.execute(
            select(BacktestRecord).where(BacktestRecord.tenant_id == user.tenant_id)
        )
        all_rows = list(total_result.scalars().all())
    except Exception as exc:  # noqa: BLE001 - 表不存在 / DB 不可用降级为空
        logger.debug("[backtest] 读取历史失败(返回空): %s", exc)
        return BacktestHistoryResponse(items=[], total=0, page=page, page_size=page_size)

    # 按时间倒序
    all_rows.sort(key=lambda r: r.created_at, reverse=True)
    total = len(all_rows)
    start = (page - 1) * page_size
    page_rows = all_rows[start : start + page_size]
    return BacktestHistoryResponse(
        items=[BacktestHistoryItem.model_validate(r) for r in page_rows],
        total=total,
        page=page,
        page_size=page_size,
    )


@backtest_router.post("/report", response_model=ReportResponse)
async def generate_backtest_report(
    payload: ReportRequest,
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)
    ),
) -> ReportResponse:
    """基于净值曲线生成 quantstats HTML 报告。

    quantstats 未安装时降级为本地简易 HTML 报告(见 ``common.performance``)。
    """
    # 从净值曲线推导收益率序列
    equity_curve = payload.equity_curve or []
    returns: list[float] = []
    for i in range(1, len(equity_curve)):
        try:
            prev = float(equity_curve[i - 1].get("equity", 0))
            cur = float(equity_curve[i].get("equity", 0))
        except (AttributeError, TypeError, ValueError):
            continue
        if prev == 0:
            returns.append(0.0)
        else:
            returns.append((cur - prev) / prev)

    try:
        html = generate_report(returns, title=payload.title, output="html")
    except Exception as exc:  # noqa: BLE001 - 报告生成失败返回 500
        logger.warning("[backtest] 生成报告失败: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="生成报告失败,请稍后重试",
        ) from exc

    if isinstance(html, bytes):
        html = html.decode("utf-8", errors="replace")
    return ReportResponse(html=html or "")


__all__ = ["backtest_router", "BacktestRecord"]
