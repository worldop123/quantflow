"""交易所 + 链上 + 新闻 + 基本面数据适配器(QF-P1-10,2026-07-25 增强)。

封装多源数据(行情 / K线 / 链上指标 / 鲸鱼转账 / 新闻 / 基本面)为分析师 prompt
可用的文本格式。替代 TradingAgents 原版的 @tool 函数,直接复用系统已有的
全量持久化数据流:

- 行情/K线/技术指标:复用 ``ai.agents.crypto_context`` 的 K 线 / 价格 / 技术指标加载
  (从 Redis 热缓存与 TimescaleDB 获取)
- 情绪指标:复用 ``crypto_context._load_sentiment``(恐惧贪婪指数等)
- 新闻:查询 ``NewsArticle`` 表(由 ``market_data.news_poller`` 周期性持久化,
  支持 symbol 过滤,含标题/正文/情绪评分/标签)
- 链上数据:查询 ``OnChainSnapshot`` + ``WhaleTransfer`` 表(由
  ``market_data.onchain_poller`` 周期性持久化,含 gas/活跃地址/鲸鱼转账/净流入)
- 基本面:从行情 ticker 派生基础指标(24h 涨跌幅/成交量/市值代理),供
  fundamentals 分析师使用;后续可接入 CoinGecko / DefiLlama API 丰富

降级原则:任一数据源不可用时对应字段置空并继续,绝不抛错(数据缺失不是致命
错误;LLM 调用才是关键路径)。
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select

from ai.agents.crypto_context import (
    Kline,
    _load_current_price,
    _load_klines,
    _load_sentiment,
    compute_technical_indicators,
)
from ai.agents.knowledge_tool import search_knowledge
from common.db import AsyncSessionLocal
from common.models import NewsArticle, OnChainSnapshot, WhaleTransfer

logger = logging.getLogger(__name__)

# 默认 K 线周期与回看长度(与 crypto_context 默认一致)
DEFAULT_TIMEFRAME: str = "1h"
DEFAULT_KLINE_LIMIT: int = 200
# 分析师 prompt 中保留的最近 K 线根数(避免 prompt 膨胀)
_KLINE_PREVIEW_LIMIT: int = 30
# 新闻/链上数据回看条数(避免 prompt 膨胀 + 控制 DB 查询负载)
_NEWS_LIMIT: int = 15
_ONCHAIN_SNAPSHOT_LIMIT: int = 5
_WHALE_TRANSFER_LIMIT: int = 10
# 鲸鱼转账 USD 阈值(仅展示大于此值的大额转账)
_WHALE_USD_THRESHOLD: float = 100_000.0


@dataclass
class MarketDataBundle:
    """分析师可用的市场数据集合(QF-P1-10 增强:新增链上/基本面)。

    ``*_text`` 字段为直接可注入 prompt 的文本;``*_data`` 保留结构化字段供
    进一步计算或前端展示。所有字段均允许为空(降级容错)。
    """

    exchange: str
    symbol: str
    current_price: float
    indicators: dict[str, Any] = field(default_factory=dict)
    market_text: str = ""
    sentiment_text: str = ""
    news_text: str = ""
    knowledge_context: str = ""
    onchain_text: str = ""
    fundamentals_text: str = ""
    klines: list[Kline] = field(default_factory=list)
    sentiment_data: dict[str, Any] = field(default_factory=dict)
    # QF-P1-10 新增结构化字段(供辩论回放页与前端可视化消费)
    news_data: list[dict[str, Any]] = field(default_factory=list)
    onchain_data: dict[str, Any] = field(default_factory=dict)
    fundamentals_data: dict[str, Any] = field(default_factory=dict)
    whale_transfers: list[dict[str, Any]] = field(default_factory=list)


# ---------------- 行情 / K线 / 指标 ----------------


async def gather_market_data(
    tenant_id: str | None,
    symbol: str,
    exchange: str,
    timeframe: str = DEFAULT_TIMEFRAME,
    kline_limit: int = DEFAULT_KLINE_LIMIT,
) -> MarketDataBundle:
    """从 Redis 缓存 / TimescaleDB 获取最新行情 + K线,格式化为分析师可读文本。

    复用 ``crypto_context._load_klines`` / ``_load_current_price`` /
    ``compute_technical_indicators``,保证与编排引擎数据口径一致。任何异常降级
    为空字段,返回的 ``MarketDataBundle`` 始终可用。
    """
    klines: list[Kline] = []
    try:
        klines = await _load_klines(exchange, symbol, timeframe, kline_limit)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[tool_adapter] 加载 K 线失败 %s %s: %s", exchange, symbol, exc)

    current_price = 0.0
    try:
        current_price = await _load_current_price(exchange, symbol)
    except Exception as exc:  # noqa: BLE001
        logger.debug("[tool_adapter] 读取最新价失败 %s %s: %s", exchange, symbol, exc)
    if current_price <= 0 and klines:
        current_price = klines[-1].close

    indicators: dict[str, Any] = {}
    try:
        indicators = compute_technical_indicators(klines)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[tool_adapter] 计算技术指标失败 %s: %s", symbol, exc)

    market_text = _format_market_text(exchange, symbol, current_price, klines, indicators)
    knowledge_context = gather_knowledge_context(symbol, exchange)
    return MarketDataBundle(
        exchange=exchange,
        symbol=symbol,
        current_price=current_price,
        indicators=indicators,
        market_text=market_text,
        knowledge_context=knowledge_context,
        klines=klines,
    )


async def gather_sentiment_data(symbol: str) -> dict[str, Any]:
    """获取市场情绪数据(恐惧贪婪指数等)。

    复用 ``crypto_context._load_sentiment``。本期不接入付费社媒 API,缺失时返回
    空字典,情绪分析师会如实说明数据缺失。
    """
    try:
        return await _load_sentiment()
    except Exception as exc:  # noqa: BLE001
        logger.debug("[tool_adapter] 获取情绪数据失败 %s: %s", symbol, exc)
        return {}


# ---------------- 新闻(QF-P1-10:真实查询 NewsArticle 表)----------------


async def gather_news_data(symbol: str) -> list[dict[str, Any]]:
    """查询 ``news_articles`` 表中关联该币种的最新新闻(2026-07-25 集成)。

    数据来源:``market_data.news_poller`` 周期性从 CryptoCompare / CryptoPanic /
    CoinGecko 拉取并 upsert 到 ``NewsArticle`` 表。本函数直接查询持久化数据,
    避免 LLM 决策时实时拉取外部 API(降低延迟 + 容错)。

    过滤:``symbol`` 提取基础资产(如 ``BTC/USDT`` → ``BTC``),按
    ``NewsArticle.symbol == base`` 过滤;若 base 为空(如 ``BTC/USDT`` 解析失败)
    则回退查询最近市场综述新闻。

    Args:
        symbol: 交易对(如 ``BTC/USDT``),用于提取基础资产过滤。

    Returns:
        新闻条目列表(每条含 title/body/url/source/published_on/sentiment_score/
        sentiment_label/tags);失败或无数据返回空列表。
    """
    base = _extract_base_asset(symbol)
    if not base:
        return []
    try:
        async with AsyncSessionLocal() as session:
            stmt = (
                select(NewsArticle)
                .where(NewsArticle.symbol == base.upper())
                .order_by(NewsArticle.published_on.desc())
                .limit(_NEWS_LIMIT)
            )
            result = await session.execute(stmt)
            items: list[dict[str, Any]] = []
            for n in result.scalars().all():
                items.append(
                    {
                        "title": n.title,
                        "body": (n.body or "")[:500],  # 截断正文,避免 prompt 膨胀
                        "url": n.url,
                        "source": n.source,
                        "published_on": n.published_on.isoformat() if n.published_on else None,
                        "sentiment_score": n.sentiment_score,
                        "sentiment_label": n.sentiment_label,
                        "tags": list(n.tags or []),
                    }
                )
            return items
    except Exception as exc:  # noqa: BLE001
        logger.debug("[tool_adapter] 查询新闻失败 %s: %s", symbol, exc)
        return []


def gather_knowledge_context(symbol: str, exchange: str) -> str:
    """根据 symbol 聚合知识库上下文,供 Analyst 注入 prompt。

    调用 ``knowledge_tool.search_knowledge`` 检索策略 / 技术指标 / 风险管理参考
    段落,拼装为可读文本。任何异常降级为空串,知识库缺失不阻断决策管线。

    Args:
        symbol: 交易对(如 ``BTC/USDT``),用于提取基础资产并标注上下文。
        exchange: 交易所 id(用于上下文标注)。
    """
    _ = exchange
    base = symbol.split("/")[0] if symbol and "/" in symbol else (symbol or "")
    parts: list[str] = []
    if base:
        parts.append(f"标的: {symbol}")
    # 策略参考(top 2)
    for r in search_knowledge("策略", top_k=2):
        parts.append(r["snippet"])
    # 技术指标参考(top 1)
    for r in search_knowledge("技术指标", top_k=1):
        parts.append(r["snippet"])
    # 风险管理参考(top 1)
    for r in search_knowledge("风险管理", top_k=1):
        parts.append(r["snippet"])
    if len(parts) <= 1:
        return ""
    return "\n\n---\n\n".join(parts)


# ---------------- 链上数据(QF-P1-10 新增)----------------


async def gather_onchain_data(symbol: str) -> dict[str, Any]:
    """查询链上指标 + 鲸鱼转账(2026-07-25 集成的 ``OnChainSnapshot`` 表)。

    数据来源:``market_data.onchain_poller`` 周期性调用 ``common.onchain``
    (web3.py 直连以太坊/BSC/Polygon/Arbitrum)拉取并 upsert。

    返回结构:
    - ``snapshots``: 最近 ``_ONCHAIN_SNAPSHOT_LIMIT`` 条 ``OnChainSnapshot``
      (按 ``snapshot_at`` 倒序,含 chain/block_number/gas_price_gwei/
      active_addresses/whale_transfer_count/whale_net_flow_usd/snapshot_at)
    - ``whale_transfers``: 最近 ``_WHALE_TRANSFER_LIMIT`` 条 ``WhaleTransfer``
      (按 ``timestamp`` 倒序,USD 阈值过滤,含 from/to/value/value_usd/chain)
    - ``summary``: 汇总统计(最新快照 + 鲸鱼净流入趋势)

    Args:
        symbol: 交易对(如 ``BTC/USDT``),用于提取基础资产过滤。

    Returns:
        结构化链上数据字典;失败或无数据返回空字典。
    """
    base = _extract_base_asset(symbol)
    if not base:
        return {}
    try:
        async with AsyncSessionLocal() as session:
            # 1) 链上指标快照
            snap_stmt = (
                select(OnChainSnapshot)
                .where(OnChainSnapshot.symbol == base.upper())
                .order_by(OnChainSnapshot.snapshot_at.desc())
                .limit(_ONCHAIN_SNAPSHOT_LIMIT)
            )
            snap_result = await session.execute(snap_stmt)
            snapshots: list[dict[str, Any]] = []
            for s in snap_result.scalars().all():
                snapshots.append(
                    {
                        "chain": s.chain,
                        "block_number": s.block_number,
                        "gas_price_gwei": s.gas_price_gwei,
                        "tx_count_estimate": s.tx_count_estimate,
                        "active_addresses": s.active_addresses,
                        "whale_transfer_count": s.whale_transfer_count,
                        "whale_net_flow_usd": s.whale_net_flow_usd,
                        "snapshot_at": s.snapshot_at.isoformat() if s.snapshot_at else None,
                    }
                )

            # 2) 鲸鱼转账(USD 阈值过滤)
            whale_stmt = (
                select(WhaleTransfer)
                .where(
                    WhaleTransfer.symbol == base.upper(),
                    WhaleTransfer.value_usd >= _WHALE_USD_THRESHOLD,
                )
                .order_by(WhaleTransfer.timestamp.desc())
                .limit(_WHALE_TRANSFER_LIMIT)
            )
            whale_result = await session.execute(whale_stmt)
            whales: list[dict[str, Any]] = []
            for w in whale_result.scalars().all():
                whales.append(
                    {
                        "chain": w.chain,
                        "tx_hash": w.tx_hash,
                        "from_addr": w.from_addr,
                        "to_addr": w.to_addr,
                        "value": w.value,
                        "value_usd": w.value_usd,
                        "timestamp": w.timestamp.isoformat() if w.timestamp else None,
                    }
                )

            # 3) 汇总统计(供 fundamentals 分析师与 portfolio manager 参考)
            latest = snapshots[0] if snapshots else None
            summary: dict[str, Any] = {
                "has_data": bool(snapshots or whales),
                "latest_snapshot": latest,
                "whale_count_24h": len(whales),
                "whale_total_usd": sum(w["value_usd"] or 0 for w in whales),
            }
            if latest and latest.get("whale_net_flow_usd") is not None:
                # 正数=流入交易所(看跌信号),负数=流出(看涨信号)
                summary["whale_flow_signal"] = (
                    "bearish" if latest["whale_net_flow_usd"] > 0 else "bullish"
                )

            return {
                "snapshots": snapshots,
                "whale_transfers": whales,
                "summary": summary,
            }
    except Exception as exc:  # noqa: BLE001
        logger.debug("[tool_adapter] 查询链上数据失败 %s: %s", symbol, exc)
        return {}


# ---------------- 基本面数据(QF-P1-10 新增)----------------


async def gather_fundamentals_data(
    symbol: str,
    exchange: str,
    current_price: float,
    klines: list[Kline] | None = None,
) -> dict[str, Any]:
    """派生基本面指标(2026-07-25 集成)。

    加密货币的「基本面」与传统股票不同,本项目从已有行情数据派生基础指标:

    - 24h 涨跌幅 / 波动率(从 K 线计算)
    - 24h 成交量(USD 估值,从最近 K 线的 volume × close 汇总)
    - 价格区间(24h high/low)
    - 流通市值代理(需外部 API,本期留空)

    后续可接入 CoinGecko / DefiLlama 获取 TVL / 流通供应量 / 项目信息等更丰富的
    基本面数据。当前派生指标已足够 fundamentals 分析师判断资产规模与流动性。

    Args:
        symbol: 交易对(如 ``BTC/USDT``)。
        exchange: 交易所 id(用于上下文标注)。
        current_price: 当前价格(USD 估值用)。
        klines: 已加载的 K 线列表(避免重复查询);为空则相关字段返回空。

    Returns:
        基本面指标字典;失败返回空字典。
    """
    if not klines:
        return {}
    try:
        # 取最近 24 根 K 线(1h 周期 ≈ 24h)
        recent = klines[-24:] if len(klines) >= 24 else klines
        if not recent:
            return {}
        highs = [k.high for k in recent]
        lows = [k.low for k in recent]
        volumes = [float(k.volume or 0) for k in recent]
        closes = [k.close for k in recent]

        # 24h 涨跌幅
        first_close = closes[0]
        last_close = closes[-1]
        change_pct = (
            ((last_close - first_close) / first_close * 100) if first_close > 0 else 0.0
        )
        # 24h 成交量(以 base 计价 × 当前价 = USD 估值)
        volume_base = sum(volumes)
        volume_usd = volume_base * current_price if current_price > 0 else 0.0
        # 24h 波动率(标准差 / 均值)
        avg_close = sum(closes) / len(closes) if closes else 0
        variance = (
            sum((c - avg_close) ** 2 for c in closes) / len(closes) if closes else 0
        )
        volatility = (variance ** 0.5 / avg_close * 100) if avg_close > 0 else 0.0

        return {
            "symbol": symbol,
            "exchange": exchange,
            "current_price": current_price,
            "high_24h": max(highs),
            "low_24h": min(lows),
            "change_pct_24h": round(change_pct, 2),
            "volatility_pct_24h": round(volatility, 2),
            "volume_base_24h": volume_base,
            "volume_usd_24h": round(volume_usd, 2),
            "note": (
                "加密货币基本面派生自行情数据(24h 窗口)。"
                "TVL / 流通供应量 / 项目信息需后续接入 CoinGecko / DefiLlama。"
            ),
        }
    except Exception as exc:  # noqa: BLE001
        logger.debug("[tool_adapter] 派生基本面数据失败 %s: %s", symbol, exc)
        return {}


# ---------------- 文本格式化 ----------------


def format_sentiment_text(sentiment: dict[str, Any]) -> str:
    """将情绪数据格式化为分析师可读文本。"""
    if not sentiment:
        return "(暂无情绪数据)"
    value = sentiment.get("fear_greed_value")
    cls = sentiment.get("fear_greed_class", "N/A")
    ts = sentiment.get("timestamp", "N/A")
    return (
        f"恐惧贪婪指数: {value if value is not None else 'N/A'} ({cls})\n"
        f"更新时间: {ts}"
    )


def format_news_text(news: list[dict[str, Any]]) -> str:
    """将新闻列表格式化为分析师可读文本(含情绪评分与标签)。"""
    if not news:
        return "(暂无相关新闻)"
    lines: list[str] = []
    for i, item in enumerate(news[:10], start=1):
        title = item.get("title") or item.get("summary") or ""
        url = item.get("url", "")
        source = item.get("source", "")
        score = item.get("sentiment_score")
        label = item.get("sentiment_label")
        tags = item.get("tags") or []
        # 标题行 + 来源 + 情绪
        head = f"{i}. {title}".strip()
        if source:
            head += f"  [{source}]"
        if label:
            head += f"  (情绪: {label}"
            if score is not None:
                head += f" {score:+.2f}"
            head += ")"
        lines.append(head)
        if tags:
            lines.append(f"   标签: {', '.join(tags[:5])}")
        if url:
            lines.append(f"   链接: {url}")
    return "\n".join(lines)


def format_onchain_text(onchain: dict[str, Any]) -> str:
    """将链上数据格式化为分析师可读文本。

    输出三段:① 最新链上指标快照;② 鲸鱼净流入信号;③ 最近大额转账清单。
    数据缺失时返回 ``(暂无链上数据)``,不阻断分析师管线。
    """
    if not onchain or not onchain.get("summary", {}).get("has_data"):
        return "(暂无链上数据)"
    parts: list[str] = []
    summary = onchain.get("summary", {})
    latest = summary.get("latest_snapshot")
    if latest:
        parts.append(
            "=== 最新链上指标 ===\n"
            f"链: {latest.get('chain', 'N/A')}\n"
            f"区块号: {latest.get('block_number', 'N/A')}\n"
            f"Gas 价格: {latest.get('gas_price_gwei', 'N/A')} Gwei\n"
            f"活跃地址数: {latest.get('active_addresses', 'N/A')}\n"
            f"鲸鱼转账数: {latest.get('whale_transfer_count', 0)}\n"
            f"鲸鱼净流入 USD: {latest.get('whale_net_flow_usd', 'N/A')}"
        )
    signal = summary.get("whale_flow_signal")
    if signal:
        signal_text = (
            "鲸鱼资金流入交易所(可能看跌信号)"
            if signal == "bearish"
            else "鲸鱼资金流出交易所(可能看涨信号)"
        )
        parts.append(f"=== 鲸鱼信号 ===\n{signal_text}")
    whales = onchain.get("whale_transfers") or []
    if whales:
        lines = ["=== 最近大额转账 ==="]
        for i, w in enumerate(whales[:5], start=1):
            value_usd = w.get("value_usd", 0)
            chain = w.get("chain", "")
            from_addr = (w.get("from_addr") or "")[:10] + "..." if w.get("from_addr") else "?"
            to_addr = (w.get("to_addr") or "")[:10] + "..." if w.get("to_addr") else "?"
            ts = (w.get("timestamp") or "")[:19]
            lines.append(
                f"{i}. {chain} | ${value_usd:,.0f} | {from_addr} → {to_addr} | {ts}"
            )
        parts.append("\n".join(lines))
    return "\n\n".join(parts)


def format_fundamentals_text(fundamentals: dict[str, Any]) -> str:
    """将基本面指标格式化为分析师可读文本。"""
    if not fundamentals:
        return "(暂无基本面数据)"
    change = fundamentals.get("change_pct_24h", 0)
    vol = fundamentals.get("volatility_pct_24h", 0)
    vol_usd = fundamentals.get("volume_usd_24h", 0)
    high = fundamentals.get("high_24h", 0)
    low = fundamentals.get("low_24h", 0)
    return (
        "=== 24h 行情基本面 ===\n"
        f"当前价格: {fundamentals.get('current_price', 'N/A')}\n"
        f"24h 涨跌幅: {change:+.2f}%\n"
        f"24h 波动率: {vol:.2f}%\n"
        f"24h 最高: {high}\n"
        f"24h 最低: {low}\n"
        f"24h 成交量: ${vol_usd:,.2f}\n"
        f"注: {fundamentals.get('note', '')}"
    )


# ---------------- 内部格式化 ----------------


def _format_market_text(
    exchange: str,
    symbol: str,
    current_price: float,
    klines: list[Kline],
    indicators: dict[str, Any],
) -> str:
    """将行情 / K线 / 指标格式化为技术分析师可读文本。"""
    parts: list[str] = [
        f"交易所: {exchange}",
        f"交易对: {symbol}",
        f"当前价格: {current_price}",
    ]
    if klines:
        recent = klines[-_KLINE_PREVIEW_LIMIT:]
        ohlcv = [
            {
                "open_time": k.open_time,
                "open": k.open,
                "high": k.high,
                "low": k.low,
                "close": k.close,
                "volume": k.volume,
            }
            for k in recent
        ]
        parts.append(f"最近 {len(ohlcv)} 根 K线(OHLCV):\n" + _safe_json(ohlcv))
    else:
        parts.append("K线: (无数据)")
    if indicators:
        parts.append("技术指标:\n" + _safe_json(indicators))
    return "\n".join(parts)


def _safe_json(obj: Any) -> str:
    """安全 JSON 序列化(容忍 Decimal / None,失败时回退 str)。"""
    try:
        return json.dumps(obj, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(obj)


def _extract_base_asset(symbol: str) -> str:
    """从交易对提取基础资产(如 ``BTC/USDT`` → ``BTC``;``ETH`` → ``ETH``)。

    无 ``/`` 分隔符时返回原字符串(已为基础资产)。空串返回空串。
    """
    if not symbol:
        return ""
    if "/" in symbol:
        return symbol.split("/")[0].strip().upper()
    return symbol.strip().upper()


__all__ = [
    "MarketDataBundle",
    "gather_market_data",
    "gather_sentiment_data",
    "gather_news_data",
    "gather_onchain_data",
    "gather_fundamentals_data",
    "gather_knowledge_context",
    "format_sentiment_text",
    "format_news_text",
    "format_onchain_text",
    "format_fundamentals_text",
]
