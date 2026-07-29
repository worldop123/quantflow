"""加密货币决策上下文:数据组装与技术指标计算。

定义 ``DecisionContext``(多智能体编排引擎的统一输入)与 ``build_context``
(从行情总线 / 数据库 / 外部 API 组装上下文)。

数据来源:
- 行情:从 Redis 热缓存(``ticker:{exchange}:{symbol}``)读最新价格;
  从 TimescaleDB(``kline_records`` hypertable)读历史 K 线;
- 技术指标:基于 K 线计算 RSI / MACD / MA / BOLL / ATR(纯函数,无外部依赖);
- 情绪:调用恐惧贪婪指数 API(https://api.alternative.me/fng/);
- 链上:预留接口(后续接入 Glassnode / 链上 API),默认空字典;
- 历史决策:从 ``DecisionLog`` 表读最近 N 条同币种决策,供智能体反思。

数据质量门控:在 ``_load_klines`` 后调用 ``DataCleaner.clean()``
清洗 K 线(去重 / 异常检测 / 插值 / 评分),只投喂高质量数据(评分 >= 80)给
DeepSeek;低质量数据标记降级处理(缩减 K 线窗口或转 hold)。

降级原则:行情 / DB / 外部 API 任一不可用时,对应字段置空并继续,而非抛错
(数据缺失不是致命错误;**LLM 调用** 才是必须真实的关键路径,由 provider 保证)。
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import httpx
from sqlalchemy import select

from common.db import AsyncSessionLocal
from common.models import DecisionLog, KlineRecord, NewsArticle, OnChainSnapshot, WhaleTransfer
from common.redis_client import get_redis
from data_quality.cleaner import CleanedData, DataCleaner, LOW_QUALITY_THRESHOLD

logger = logging.getLogger(__name__)

# 默认 K 线周期与回看长度
DEFAULT_TIMEFRAME: str = "1h"
DEFAULT_KLINE_LIMIT: int = 200
# 历史决策回看条数(供智能体反思)
DEFAULT_HISTORY_LIMIT: int = 10
# 恐惧贪婪指数 API
FNG_API_URL = "https://api.alternative.me/fng/"
# 外部 API 超时
_EXT_TIMEOUT = httpx.Timeout(10.0, connect=5.0)

# 数据清洗器单例(惰性创建,降级时无需安装 pandera/PyOD)
_cleaner: DataCleaner | None = None


def _get_cleaner() -> DataCleaner:
    """惰性创建全局 DataCleaner 单例(异常检测器默认 ECOD,降级 IQR)。"""
    global _cleaner
    if _cleaner is None:
        _cleaner = DataCleaner(
            detector="ecod",
            quality_threshold=LOW_QUALITY_THRESHOLD,
            contamination=0.01,
            interpolate=True,
        )
    return _cleaner


# ---------------- 数据结构 ----------------


@dataclass
class Kline:
    """单根 K 线(OHLCV),与归一化 Kline 字段对齐。"""

    open_time: int  # 毫秒
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass
class DecisionContext:
    """多智能体决策上下文(编排引擎的统一输入)。

    Attributes:
        exchange: 交易所标识(如 ``binance``)。
        symbol: 交易对(如 ``BTC/USDT``)。
        trade_type: 交易类型(``spot`` / ``futures`` / ``options``)。
        current_price: 最新价格(无行情时取最近 K 线收盘价)。
        klines: 历史 K 线序列(按时间正序,**已清洗**;低质量时可能为空)。
        positions: 当前持仓列表(Position ORM 记录或字典)。
        technical_indicators: 技术指标字典(RSI/MACD/MA/BOLL/ATR)。
        sentiment_data: 市场情绪数据(恐惧贪婪指数 / 新闻)。
        onchain_data: 链上数据(预留,默认空)。
        news_data: 新闻列表(预留,默认空)。
        trader_config: 交易员配置(含 trader_id/tenant_id/risk_level 等)。
        historical_decisions: 最近同币种决策日志(供反思)。
        data_quality: K 线数据质量元数据(来自 ``CleanedData.to_metadata()``);
            低质量时 ``low_quality=True``,供下游降级。
        mtf_analysis: 多周期 MTF 分析结果(``MTFResult.to_dict()``),含共振评分;
            由 ``orchestrator`` 在决策前注入。
    """

    exchange: str
    symbol: str
    trade_type: str
    current_price: float
    klines: list[Kline] = field(default_factory=list)
    positions: list[Any] = field(default_factory=list)
    technical_indicators: dict[str, Any] = field(default_factory=dict)
    sentiment_data: dict[str, Any] = field(default_factory=dict)
    onchain_data: dict[str, Any] = field(default_factory=dict)
    news_data: list[dict[str, Any]] = field(default_factory=list)
    trader_config: dict[str, Any] = field(default_factory=dict)
    historical_decisions: list[Any] = field(default_factory=list)
    data_quality: dict[str, Any] = field(default_factory=dict)
    mtf_analysis: dict[str, Any] = field(default_factory=dict)

    def klines_as_lists(self) -> list[list[float]]:
        """将 K 线转为 [open_time, o, h, l, c, v] 列表(与策略层约定一致)。"""
        return [
            [k.open_time, k.open, k.high, k.low, k.close, k.volume] for k in self.klines
        ]

    def closes(self) -> list[float]:
        """提取收盘价序列(按时间正序)。"""
        return [k.close for k in self.klines]

    @property
    def is_low_quality(self) -> bool:
        """K 线数据是否为低质量(评分 < 阈值)。"""
        return bool(self.data_quality.get("low_quality", False))


# ---------------- 上下文组装 ----------------


async def build_context(
    exchange: str,
    symbol: str,
    positions: list[Any],
    trader_config: dict[str, Any],
) -> DecisionContext:
    """从行情总线 / 数据库 / 外部 API 组装决策上下文。

    Args:
        exchange: 交易所标识。
        symbol: 交易对。
        positions: 当前持仓列表(由 TraderEngine 注入)。
        trader_config: 交易员配置,可含:
            - ``trader_id`` / ``tenant_id``:用于查询历史决策;
            - ``trade_type``:交易类型;
            - ``timeframe``:K 线周期(默认 ``1h``);
            - ``kline_limit``:K 线回看长度(默认 200);
            - ``history_limit``:历史决策回看条数(默认 10);
            - ``kline_timeframes``:多周期组合(列表或内置预设名,默认 ``["1h"]``)。

    Returns:
        填充好的 ``DecisionContext``;各数据源失败时对应字段降级为空。
        K 线经 ``DataCleaner`` 清洗后填充,质量元数据写入 ``data_quality`` 字段。
    """
    trade_type = str(trader_config.get("trade_type", "spot"))
    timeframe = str(trader_config.get("timeframe", DEFAULT_TIMEFRAME))
    kline_limit = int(trader_config.get("kline_limit", DEFAULT_KLINE_LIMIT))
    history_limit = int(trader_config.get("history_limit", DEFAULT_HISTORY_LIMIT))

    # 1) 历史 K 线(TimescaleDB)
    raw_klines = await _load_klines(exchange, symbol, timeframe, kline_limit)

    # 1.5) 数据清洗:去重 / 异常检测 / 插值 / 质量评分
    cleaned = _clean_klines(raw_klines)
    klines = cleaned.klines
    data_quality_meta = cleaned.metadata

    # 2) 最新价格(Redis 热缓存优先,回退最近 K 线收盘价)
    current_price = await _load_current_price(exchange, symbol)
    if current_price <= 0 and klines:
        current_price = klines[-1].close

    # 3) 技术指标(基于清洗后的 K 线;低质量时仍计算但下游会降级)
    technical_indicators = compute_technical_indicators(klines)

    # 4) 市场情绪(恐惧贪婪指数)
    sentiment_data = await _load_sentiment()

    # 5) 链上数据(从 onchain_snapshots 表读最近快照,替代原空占位)
    onchain_data = await _load_onchain_data(symbol)

    # 6) 新闻(从 news_articles 表读最新 5 条相关新闻,替代原空占位)
    news_data = await _load_news_data(symbol)

    # 7) 历史决策(供反思)
    historical_decisions = await _load_historical_decisions(
        trader_config, symbol, history_limit
    )

    return DecisionContext(
        exchange=exchange,
        symbol=symbol,
        trade_type=trade_type,
        current_price=current_price,
        klines=klines,
        positions=positions,
        technical_indicators=technical_indicators,
        sentiment_data=sentiment_data,
        onchain_data=onchain_data,
        news_data=news_data,
        trader_config=trader_config,
        historical_decisions=historical_decisions,
        data_quality=data_quality_meta,
    )


# ---------------- 数据清洗 ----------------


class _CleanedKlines:
    """清洗后的 K 线与质量元数据(内部用,避免 pandas DataFrame 流入 DecisionContext)。"""

    __slots__ = ("klines", "metadata")

    def __init__(self, klines: list[Kline], metadata: dict[str, Any]) -> None:
        self.klines = klines
        self.metadata = metadata


def _clean_klines(raw_klines: list[Kline]) -> _CleanedKlines:
    """调用 ``DataCleaner`` 清洗 K 线,返回 ``Kline`` 列表与质量元数据。

    流程:
    1. ``DataCleaner.clean()`` 执行去重 / 异常检测 / 插值 / 评分;
    2. 将清洗后的 DataFrame / records 转回 ``Kline`` 列表(保持下游接口一致);
    3. 低质量(``low_quality=True``)时仍返回清洗结果,但元数据标记供下游降级
       (orchestrator / trader_engine 据此缩减窗口或转 hold)。

    任何清洗异常不阻断:失败时返回原始 K 线,元数据标记降级。
    """
    if not raw_klines:
        return _CleanedKlines(
            klines=[],
            metadata={"score": 0.0, "low_quality": True, "note": "输入 K 线为空"},
        )

    try:
        cleaner = _get_cleaner()
        cleaned: CleanedData = cleaner.clean(raw_klines)
    except Exception as exc:  # noqa: BLE001 - 清洗失败不阻断决策
        logger.warning("[context] K 线清洗异常,使用原始数据: %s", exc)
        return _CleanedKlines(
            klines=raw_klines,
            metadata={
                "score": 0.0,
                "low_quality": True,
                "note": f"清洗异常: {exc}"[:200],
                "original_count": len(raw_klines),
            },
        )

    # 将清洗后的数据转回 Kline 列表
    klines = _cleaned_data_to_klines(cleaned, raw_klines)
    return _CleanedKlines(klines=klines, metadata=cleaned.to_metadata())


def _cleaned_data_to_klines(cleaned: CleanedData, fallback: list[Kline]) -> list[Kline]:
    """将 ``CleanedData.df`` 转回 ``Kline`` 列表(兼容 pandas / list 形式)。"""
    df = cleaned.df
    # pandas DataFrame 路径
    try:
        import pandas as pd  # 延迟导入

        if isinstance(df, pd.DataFrame) and not df.empty:
            klines: list[Kline] = []
            for _, row in df.iterrows():
                ts = int(row.get("timestamp", 0) or 0)
                # 若清洗后 timestamp 为 0(原始缺失),回退到 fallback 的时间戳
                klines.append(
                    Kline(
                        open_time=ts,
                        open=float(row["open"]),
                        high=float(row["high"]),
                        low=float(row["low"]),
                        close=float(row["close"]),
                        volume=float(row["volume"]),
                    )
                )
            # 若 timestamp 全为 0(降级路径未提供),用 fallback 的时间戳顺序填充
            if klines and all(k.open_time == 0 for k in klines) and fallback:
                base_ts = fallback[0].open_time if fallback else 0
                # 推断周期:用 fallback 相邻 timestamp 差
                period = 0
                if len(fallback) >= 2:
                    period = fallback[1].open_time - fallback[0].open_time
                for i, k in enumerate(klines):
                    fb = fallback[min(i, len(fallback) - 1)]
                    k.open_time = fb.open_time if period == 0 else base_ts + i * period
            return klines
    except ImportError:  # pragma: no cover - pandas 不可用走 list 路径
        pass
    except Exception as exc:  # noqa: BLE001
        logger.debug("[context] DataFrame 转 Kline 失败,尝试 list 路径: %s", exc)

    # list[dict] 路径(无 pandas 或降级)
    if isinstance(df, list) and df:
        out: list[Kline] = []
        for i, r in enumerate(df):
            ts = int(r.get("timestamp", 0) or 0)
            if ts == 0 and i < len(fallback):
                ts = fallback[i].open_time
            out.append(
                Kline(
                    open_time=ts,
                    open=float(r.get("open", 0) or 0),
                    high=float(r.get("high", 0) or 0),
                    low=float(r.get("low", 0) or 0),
                    close=float(r.get("close", 0) or 0),
                    volume=float(r.get("volume", 0) or 0),
                )
            )
        return out

    # 兜底:返回原始 K 线
    return list(fallback)


# ---------------- 行情加载 ----------------


async def _load_klines(
    exchange: str, symbol: str, timeframe: str, limit: int
) -> list[Kline]:
    """从 TimescaleDB 读取历史 K 线(按 open_time 正序)。"""
    if limit <= 0:
        return []
    try:
        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(KlineRecord)
                .where(
                    KlineRecord.exchange == exchange,
                    KlineRecord.symbol == symbol,
                    KlineRecord.timeframe == timeframe,
                )
                .order_by(KlineRecord.open_time.desc())
                .limit(limit)
            )
            rows = list(result.scalars().all())
    except Exception as exc:  # noqa: BLE001 - DB 不可用时降级为空
        logger.warning("[context] 读取 K 线失败 %s %s: %s", exchange, symbol, exc)
        return []
    # 反转为时间正序
    rows.reverse()
    return [
        Kline(
            open_time=r.open_time,
            open=float(r.open),
            high=float(r.high),
            low=float(r.low),
            close=float(r.close),
            volume=float(r.volume),
        )
        for r in rows
    ]


async def _load_current_price(exchange: str, symbol: str) -> float:
    """从 Redis 热缓存读取最新价格(ticker:{exchange}:{symbol})。"""
    try:
        redis = get_redis()
        raw = await redis.get(f"ticker:{exchange}:{symbol}")
        if not raw:
            return 0.0
        # raw 为 NormalizedFeed(Ticker) 的 model_dump_json
        data = json.loads(raw)
        last = data.get("last")
        if last is not None:
            return float(last)
        bid = data.get("bid")
        ask = data.get("ask")
        if bid is not None and ask is not None:
            return (float(bid) + float(ask)) / 2.0
        if bid is not None:
            return float(bid)
        if ask is not None:
            return float(ask)
    except Exception as exc:  # noqa: BLE001
        logger.debug("[context] 读取 Redis 最新价失败 %s %s: %s", exchange, symbol, exc)
    return 0.0


# ---------------- 技术指标(纯函数) ----------------


def compute_technical_indicators(klines: list[Kline]) -> dict[str, Any]:
    """基于 K 线计算 RSI / MACD / MA / BOLL / ATR 技术指标。

    数据不足时对应指标返回 None,不抛错。复用 ``BaseStrategy`` 中的指标算法
    以保持全系统一致。
    """
    if len(klines) < 2:
        return {"note": "K 线数据不足,无法计算技术指标"}

    closes = [k.close for k in klines]
    highs = [k.high for k in klines]
    lows = [k.low for k in klines]
    volumes = [k.volume for k in klines]

    # 延迟导入避免循环依赖(ai.rules.base_strategy 仅用到静态方法)
    from ai.rules.base_strategy import BaseStrategy

    indicators: dict[str, Any] = {
        "price_last": closes[-1],
        "ma": {
            "ma7": BaseStrategy.sma(closes, 7),
            "ma25": BaseStrategy.sma(closes, 25),
            "ma99": BaseStrategy.sma(closes, 99),
            "ema12": BaseStrategy.ema(closes, 12),
            "ema26": BaseStrategy.ema(closes, 26),
        },
        "rsi14": BaseStrategy.rsi(closes, 14),
        "atr14": BaseStrategy.atr(highs, lows, closes, 14),
        "macd": _compute_macd(closes),
        "boll": _compute_boll(closes, 20),
        "volume_last": volumes[-1] if volumes else None,
        "volume_ma20": BaseStrategy.sma(volumes, 20),
    }
    return indicators


def _compute_macd(
    closes: list[float], fast: int = 12, slow: int = 26, signal: int = 9
) -> dict[str, float | None]:
    """计算 MACD(DIF / DEA / hist)。

    DIF = EMA(fast) - EMA(slow);DEA = EMA(DIF, signal);
    hist = (DIF - DEA) * 2(A 股 / 加密常用倍数)。
    """
    from ai.rules.base_strategy import BaseStrategy

    if len(closes) < slow:
        return {"dif": None, "dea": None, "hist": None}

    # 逐根计算 EMA 序列,得到 DIF 序列
    dif_series: list[float] = []
    for i in range(slow, len(closes) + 1):
        ema_fast = BaseStrategy.ema(closes[:i], fast)
        ema_slow = BaseStrategy.ema(closes[:i], slow)
        if ema_fast is not None and ema_slow is not None:
            dif_series.append(ema_fast - ema_slow)
    if not dif_series:
        return {"dif": None, "dea": None, "hist": None}

    dea = BaseStrategy.ema(dif_series, signal)
    dif = dif_series[-1]
    hist = (dif - dea) * 2.0 if dea is not None else None
    return {"dif": dif, "dea": dea, "hist": hist}


def _compute_boll(
    closes: list[float], period: int = 20
) -> dict[str, float | None]:
    """计算布林带(中轨=MA,上/下轨=中轨 ± 2*标准差)。"""
    if len(closes) < period:
        return {"mid": None, "upper": None, "lower": None}
    window = closes[-period:]
    mid = sum(window) / period
    variance = sum((x - mid) ** 2 for x in window) / period
    std = variance ** 0.5
    return {"mid": mid, "upper": mid + 2.0 * std, "lower": mid - 2.0 * std}


# ---------------- 情绪 / 链上 / 历史 ----------------


async def _load_sentiment() -> dict[str, Any]:
    """调用恐惧贪婪指数 API(https://api.alternative.me/fng/)获取市场情绪。

    API 返回结构:: {"data": [{"value": "45", "value_classification": "Fear", ...}]}
    失败时返回空字典(不阻断决策)。
    """
    try:
        async with httpx.AsyncClient(timeout=_EXT_TIMEOUT) as client:
            resp = await client.get(FNG_API_URL, params={"limit": 1})
        if resp.status_code != 200:
            logger.debug("[context] 恐惧贪婪指数 API 返回 %s", resp.status_code)
            return {}
        data = resp.json().get("data") or []
        if not data:
            return {}
        item = data[0]
        return {
            "fear_greed_value": int(item.get("value", 0)) if str(item.get("value")).isdigit() else None,
            "fear_greed_class": item.get("value_classification", ""),
            "timestamp": item.get("timestamp", ""),
        }
    except Exception as exc:  # noqa: BLE001
        logger.debug("[context] 获取恐惧贪婪指数失败: %s", exc)
        return {}


def _extract_base_symbol(symbol: str) -> str:
    """从交易对提取基础币种(``"BTC/USDT"`` → ``"BTC"``)。

    已是基础币种(无 ``/``)时直接返回大写形式;空输入返回空串。
    """
    if not symbol:
        return ""
    return symbol.split("/")[0].strip().upper()


async def _load_onchain_data(symbol: str) -> dict[str, Any]:
    """链上数据加载:从 ``onchain_snapshots`` + ``whale_transfers`` 表读取最近数据。

    替代原空占位实现(2026-07-25)。返回最新一条快照 + 最近 10 条鲸鱼转账 +
    净流入聚合。失败时返回空字典(不阻断决策)。
    """
    base = _extract_base_symbol(symbol)
    if not base:
        return {}

    try:
        async with AsyncSessionLocal() as session:
            # 1) 最近一条链上快照(跨链取最新,任意 chain)
            snap_result = await session.execute(
                select(OnChainSnapshot)
                .where(OnChainSnapshot.symbol == base)
                .order_by(OnChainSnapshot.snapshot_at.desc())
                .limit(1)
            )
            latest_snap = snap_result.scalars().first()

            # 2) 最近 10 条鲸鱼转账(跨链)
            whale_result = await session.execute(
                select(WhaleTransfer)
                .where(WhaleTransfer.symbol == base)
                .order_by(WhaleTransfer.timestamp.desc())
                .limit(10)
            )
            whales = list(whale_result.scalars().all())
    except Exception as exc:  # noqa: BLE001 - DB 不可用时降级为空
        logger.debug("[context] 读取链上数据失败 %s: %s", base, exc)
        return {}

    if not latest_snap and not whales:
        return {}

    data: dict[str, Any] = {"symbol": base}
    if latest_snap:
        data["latest_snapshot"] = {
            "chain": latest_snap.chain,
            "block_number": latest_snap.block_number,
            "gas_price_gwei": latest_snap.gas_price_gwei,
            "tx_count_estimate": latest_snap.tx_count_estimate,
            "active_addresses": latest_snap.active_addresses,
            "whale_transfer_count": latest_snap.whale_transfer_count,
            "whale_net_flow_usd": latest_snap.whale_net_flow_usd,
            "snapshot_at": latest_snap.snapshot_at.isoformat()
            if latest_snap.snapshot_at
            else None,
        }
    if whales:
        data["recent_whale_transfers"] = [
            {
                "chain": w.chain,
                "tx_hash": w.tx_hash,
                "from_addr": w.from_addr,
                "to_addr": w.to_addr,
                "value": w.value,
                "value_usd": w.value_usd,
                "timestamp": w.timestamp.isoformat() if w.timestamp else None,
            }
            for w in whales
        ]
        # 聚合净流入(正=流入交易所通常视作抛压,负=流出视作囤币)
        total_net_usd = sum(float(w.value_usd or 0.0) for w in whales)
        data["whale_transfers_count"] = len(whales)
        data["whale_net_flow_usd_recent"] = total_net_usd
    return data


async def _load_news_data(symbol: str) -> list[dict[str, Any]]:
    """新闻数据加载:从 ``news_articles`` 表读取最新 5 条相关新闻。

    替代原空占位实现(2026-07-25)。按基础币种过滤,失败时返回空列表(不阻断决策)。
    正文截取前 300 字作为摘要,避免占用过多 LLM token。
    """
    base = _extract_base_symbol(symbol)
    if not base:
        return []

    try:
        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(NewsArticle)
                .where(NewsArticle.symbol == base)
                .order_by(NewsArticle.published_on.desc())
                .limit(5)
            )
            articles = list(result.scalars().all())
    except Exception as exc:  # noqa: BLE001 - DB 不可用时降级为空
        logger.debug("[context] 读取新闻失败 %s: %s", base, exc)
        return []

    return [
        {
            "title": a.title,
            "source": a.source,
            "url": a.url,
            "published_on": a.published_on.isoformat() if a.published_on else None,
            "sentiment_label": a.sentiment_label,
            "sentiment_score": a.sentiment_score,
            "body_excerpt": (a.body or "")[:300],
        }
        for a in articles
    ]


async def _load_historical_decisions(
    trader_config: dict[str, Any], symbol: str, limit: int
) -> list[Any]:
    """从 DecisionLog 表读取该交易员最近 N 条同币种决策(供反思)。

    需要 trader_config 中提供 ``trader_id``;未提供时返回空列表。
    """
    if limit <= 0:
        return []
    trader_id_raw = trader_config.get("trader_id")
    if not trader_id_raw:
        return []
    try:
        trader_id = uuid.UUID(str(trader_id_raw))
    except (ValueError, TypeError):
        return []
    try:
        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(DecisionLog)
                .where(
                    DecisionLog.trader_id == trader_id,
                    DecisionLog.decision_json["symbol"].astext == symbol,
                )
                .order_by(DecisionLog.timestamp.desc())
                .limit(limit)
            )
            return list(result.scalars().all())
    except Exception as exc:  # noqa: BLE001
        logger.debug("[context] 读取历史决策失败: %s", exc)
        return []


def historical_decisions_summary(historical: list[Any], limit: int = 5) -> list[dict[str, Any]]:
    """将历史决策 ORM 记录压缩为智能体可读的摘要列表。"""
    summaries: list[dict[str, Any]] = []
    for log in historical[:limit]:
        dj = getattr(log, "decision_json", {}) or {}
        ts = getattr(log, "timestamp", None)
        ts_str = ts.isoformat() if isinstance(ts, datetime) else str(ts)
        summaries.append(
            {
                "timestamp": ts_str,
                "model": getattr(log, "model", ""),
                "action": dj.get("action"),
                "side": dj.get("side"),
                "amount": dj.get("amount"),
                "price": dj.get("price"),
                "confidence": dj.get("confidence"),
                "reason": (dj.get("reason") or "")[:200],
            }
        )
    return summaries


__all__ = [
    "Kline",
    "DecisionContext",
    "build_context",
    "compute_technical_indicators",
    "historical_decisions_summary",
]
