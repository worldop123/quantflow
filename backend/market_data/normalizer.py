"""行情数据归一化:定义统一的 Ticker / OrderBook / Trade / Kline 数据结构,
并将各交易所(ccxt)原始数据归一化为上述结构。

约定:
- 所有时间戳统一为毫秒整数(与 ccxt 一致)。
- 价格/数量统一为 float。
- 绝不生成假数据:本模块仅做字段映射与单位换算,不补全、不外推、不合成。
- 每个消息带 `type` 判别字段,便于总线序列化/反序列化与下游分发。
"""

from __future__ import annotations

import json
import math
import re
from typing import Literal, Union

from pydantic import BaseModel, ConfigDict

from common.converters import to_float as _to_float_shared


# ---------------- 归一化数据结构 ----------------


class _FeedBase(BaseModel):
    """所有行情消息的公共基类(含数据来源与交易对)。"""

    model_config = ConfigDict(extra="ignore")

    exchange: str
    symbol: str


class Ticker(_FeedBase):
    """最新报价快照。"""

    type: Literal["ticker"] = "ticker"
    bid: float | None = None
    ask: float | None = None
    last: float | None = None
    volume: float | None = None  # 24h 成交量(基础币种,取不到时回退 quoteVolume)
    timestamp: int  # 毫秒


class OrderBookLevel(BaseModel):
    """订单簿单档价位。"""

    model_config = ConfigDict(extra="ignore")

    price: float
    amount: float


class OrderBook(_FeedBase):
    """订单簿快照。"""

    type: Literal["order_book"] = "order_book"
    bids: list[OrderBookLevel]
    asks: list[OrderBookLevel]
    timestamp: int  # 毫秒


class Trade(_FeedBase):
    """逐笔成交。"""

    type: Literal["trade"] = "trade"
    id: str
    price: float
    amount: float
    side: Literal["buy", "sell", "unknown"] = "unknown"
    timestamp: int  # 毫秒


class Kline(_FeedBase):
    """K 线(OHLCV)。"""

    type: Literal["kline"] = "kline"
    timeframe: str
    open_time: int  # 毫秒
    open: float
    high: float
    low: float
    close: float
    volume: float
    close_time: int  # 毫秒


# 归一化行情消息联合类型(总线传输载体)
NormalizedFeed = Union[Ticker, OrderBook, Trade, Kline]


# ---------------- timeframe 解析 ----------------


_TIMEFRAME_RE = re.compile(r"^(\d+)([smhdwM])$")
_UNIT_TO_MS: dict[str, int] = {
    "s": 1_000,
    "m": 60_000,
    "h": 3_600_000,
    "d": 86_400_000,
    "w": 604_800_000,
    "M": 2_592_000_000,  # 30 天近似
}


def timeframe_to_ms(timeframe: str) -> int:
    """将 ccxt timeframe(如 '1m'/'1h'/'1d')转为毫秒。

    无法识别时返回 0(用于 close_time 计算兜底)。
    """
    match = _TIMEFRAME_RE.match(timeframe)
    if not match:
        return 0
    value, unit = int(match.group(1)), match.group(2)
    return value * _UNIT_TO_MS[unit]


# ---------------- 归一化函数 ----------------


def _to_float(value: object) -> float | None:
    """安全转 float;None 或非数值返回 None。

    2026-07-26 DRY:统一走 common.converters.to_float(语义等价:None/异常/NaN/inf → None)。
    注:共享版额外过滤 NaN/inf(原版未过滤),避免脏数据进入策略决策。
    """
    return _to_float_shared(value, default=None)


def _valid_price(value: object) -> bool:
    """M6(2026-07-26):校验价格为正有限数,拒绝 NaN / inf / 0 / 负数。

    0 价格会触发市价单以 0 成交(资金损失),NaN/inf 会污染下游 PnL 计算。
    """
    try:
        v = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    # 2026-07-26 PERF:math 已移到模块级导入(原在函数内 import,每条行情都执行一次)
    if math.isnan(v) or math.isinf(v) or v <= 0:
        return False
    return True


def _valid_volume(value: object) -> bool:
    """M6:校验成交量为非负有限数,拒绝 NaN / inf / 负数(0 允许)。"""
    try:
        v = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    # 2026-07-26 PERF:math 已移到模块级导入
    if math.isnan(v) or math.isinf(v) or v < 0:
        return False
    return True


def normalize_ticker(exchange: str, symbol: str, raw: dict) -> Ticker:
    """归一化 ccxt ticker 字典为 Ticker。

    M6(2026-07-26):bid/ask/last 经 _valid_price 校验,无效值(0/NaN/负)设为 None,
    避免脏数据进入策略决策触发错误市价单。
    """
    raw_bid = _to_float(raw.get("bid"))
    raw_ask = _to_float(raw.get("ask"))
    raw_last = _to_float(raw.get("last"))
    raw_vol = _to_float(raw.get("baseVolume") or raw.get("quoteVolume"))
    return Ticker(
        exchange=exchange,
        symbol=symbol,
        bid=raw_bid if (raw_bid is not None and _valid_price(raw_bid)) else None,
        ask=raw_ask if (raw_ask is not None and _valid_price(raw_ask)) else None,
        last=raw_last if (raw_last is not None and _valid_price(raw_last)) else None,
        volume=raw_vol if (raw_vol is not None and _valid_volume(raw_vol)) else None,
        timestamp=int(raw.get("timestamp") or 0),
    )


def normalize_order_book(exchange: str, symbol: str, raw: dict) -> OrderBook:
    """归一化 ccxt order book 字典为 OrderBook。

    M6(2026-07-26):过滤掉无效价位(0/NaN/负 price 或负 amount),避免脏档位
    进入策略决策。空 bids/asks 不影响正常流程(交易所偶发返回空盘口)。
    """
    bids = [
        OrderBookLevel(price=float(level[0]), amount=float(level[1]))
        for level in (raw.get("bids") or [])
        if len(level) >= 2 and _valid_price(level[0]) and _valid_volume(level[1])
    ]
    asks = [
        OrderBookLevel(price=float(level[0]), amount=float(level[1]))
        for level in (raw.get("asks") or [])
        if len(level) >= 2 and _valid_price(level[0]) and _valid_volume(level[1])
    ]
    return OrderBook(
        exchange=exchange,
        symbol=symbol,
        bids=bids,
        asks=asks,
        timestamp=int(raw.get("timestamp") or 0),
    )


def normalize_trade(exchange: str, symbol: str, raw: dict) -> Trade | None:
    """归一化 ccxt trade 字典为 Trade。

    M6(2026-07-26):price/amount 经校验,无效(0/NaN/负 price)返回 None,
    调用方应跳过 None 结果。
    """
    side = raw.get("side")
    if side not in ("buy", "sell"):
        side = "unknown"
    raw_price = raw.get("price")
    raw_amount = raw.get("amount")
    if not _valid_price(raw_price) or not _valid_volume(raw_amount):
        return None
    return Trade(
        exchange=exchange,
        symbol=symbol,
        id=str(raw.get("id") or ""),
        price=float(raw_price),  # type: ignore[arg-type]
        amount=float(raw_amount),  # type: ignore[arg-type]
        side=side,  # type: ignore[arg-type]
        timestamp=int(raw.get("timestamp") or 0),
    )


def normalize_kline(
    exchange: str, symbol: str, timeframe: str, raw: list
) -> Kline | None:
    """归一化 ccxt ohlcv 数组 [ts, o, h, l, c, v] 为 Kline。

    M6(2026-07-26):OHLC 经 _valid_price 校验,任一无效(0/NaN/负)返回 None,
    调用方应跳过 None 结果。0 价格的 K 线会触发策略以 0 价计算信号 → 市价单
    以 0 成交,造成资金损失,必须丢弃。
    """
    open_time = int(raw[0]) if len(raw) > 0 else 0
    o = raw[1] if len(raw) > 1 else None
    h = raw[2] if len(raw) > 2 else None
    l = raw[3] if len(raw) > 3 else None
    c = raw[4] if len(raw) > 4 else None
    v = raw[5] if len(raw) > 5 else 0
    # M6:OHLC 任一无效则丢弃整根 K 线(0 价格是致命的)
    if not (_valid_price(o) and _valid_price(h) and _valid_price(l) and _valid_price(c)):
        return None
    return Kline(
        exchange=exchange,
        symbol=symbol,
        timeframe=timeframe,
        open_time=open_time,
        open=float(o),  # type: ignore[arg-type]
        high=float(h),  # type: ignore[arg-type]
        low=float(l),  # type: ignore[arg-type]
        close=float(c),  # type: ignore[arg-type]
        volume=float(v) if _valid_volume(v) else 0.0,
        close_time=open_time + timeframe_to_ms(timeframe),
    )


# ---------------- 序列化 ----------------


def serialize(feed: NormalizedFeed) -> str:
    """序列化行情消息为 JSON 字符串(总线传输用)。"""
    return feed.model_dump_json()


def deserialize(payload: str) -> NormalizedFeed:
    """从 JSON 字符串反序列化为对应的行情消息(依据 type 字段分发)。"""
    data = json.loads(payload)
    feed_type = data.get("type")
    mapping: dict[str, type[BaseModel]] = {
        "ticker": Ticker,
        "order_book": OrderBook,
        "trade": Trade,
        "kline": Kline,
    }
    cls = mapping.get(feed_type)
    if cls is None:
        raise ValueError(f"未知的行情消息类型: {feed_type!r}")
    return cls.model_validate(data)  # type: ignore[return-value]
