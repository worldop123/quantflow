"""外部数据源统一采集器(2026-07-26 集成)。

**核心思路**:借鉴 TradingAgents 开源项目的多源数据集成模式,周期性从多个免费
数据源拉取市场数据快照(加密 / 股票 / 宏观),归一化为 ``ExternalMarketSnapshot``
统一结构后落库,供前端「外部数据源」页面展示 + AI 决策上下文消费。

**为什么不用付费 API**:
1. CryptoCompare 等付费墙太高,免费层频繁 401;
2. 用户已要求用免费替代方案,或集成开源爬取项目;
3. 本采集器优先用「公开免费 + 无需 Key」端点(CoinGecko / CoinMarketCap Public);
   有 Key 时附带以提升限额,无 Key 时降级到匿名访问 + 限流冷却。

**支持的免费数据源**(2026-07-26 首批 6 个,后续可扩展):
1. CoinGecko(https://api.coingecko.com/api/v3) - 加密价格 + 全球指数 + 恐慌贪婪指数
   公开免费,匿名 ~10-15 RPM,有 Demo Key 提升限额
2. CoinMarketCap Public(https://pro-api.coinmarketcap.com/v1) - 加密市值 + 排行榜
   需 Basic Key(免费层 10K 次/月,匿名不可用)
3. Coinglass(https://open-api-v3.coinglass.com/api) - 期货资金费率 / 持仓量 / 爆仓
   需 API Key(免费层 30 次/分钟)
4. FRED(https://api.stlouisfed.org/fred) - 美联储宏观数据(利率/CPI/失业率)
   需 API Key(免费 120 次/分钟)
5. Alpha Vantage(https://www.alphavantage.co/query) - 美股 / 外汇 / 加密
   需 API Key(免费 25 次/天,适合每日一次)
6. Finnhub(https://finnhub.io/api/v1) - 美股 / 外汇 / 加密 / 新闻情绪
   需 API Key(免费 60 次/分钟)

**职责**:
1. 周期性(每源独立间隔,默认 5min,Alpha Vantage 24h)并发拉取各源;
2. 各源拉取失败 / 限流时进入冷却期,不影响其他源;
3. 归一化为 ``ExternalMarketSnapshot`` 结构,按 ``source + data_type + symbol + snapshot_at``
   去重 upsert;
4. 单源失败不影响其他;网络异常自愈重连。

**LLM 可读性**:payload JSONB 保留原始结构;llm_summary 字段可由 LLM 异步生成
结构化文字摘要,便于直接注入决策上下文。

**不依赖租户 API Key**:公共市场数据,系统级共享(无 tenant_id)。
"""

from __future__ import annotations

import asyncio
import logging
import time
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any

import httpx
from sqlalchemy.dialects.postgresql import insert as pg_insert

from common.config import settings
from common.db import AsyncSessionLocal
from common.models import ExternalMarketSnapshot

logger = logging.getLogger(__name__)

# HTTP 默认超时(秒)
_HTTP_TIMEOUT = httpx.Timeout(20.0, connect=10.0)
# 限流冷却(秒):429 触发后跳过该源一段时间,避免每 5min 刷屏
_RATE_LIMIT_COOLDOWN_SEC: float = 600.0
# 默认 poll 间隔(秒):5 分钟(适合 ticker / global / fear_greed 类高频更新数据)
_DEFAULT_POLL_INTERVAL_SEC: float = 300.0
# Alpha Vantage 免费层仅 25 次/天,默认 24h(每日一次足够)
_ALPHA_VANTAGE_POLL_INTERVAL_SEC: float = 86400.0
# FRED 宏观数据更新慢,默认 6h
_FRED_POLL_INTERVAL_SEC: float = 21600.0
# 全局并发拉取适配器时的最大并发数(防止同时打 6 个外部 API)
_MAX_CONCURRENT_ADAPTERS = 6


# ---------------- 适配器基类 ----------------


class ExternalDataAdapter(ABC):
    """外部数据源适配器抽象基类。

    子类需实现:
    - ``name``:源标识(如 "coingecko"),对应 ExternalMarketSnapshot.source
    - ``poll_interval_sec``:该源的拉取间隔(秒)
    - ``fetch(client)``:实际拉取逻辑,返回归一化后的快照列表

    通用机制(基类提供):
    - 限流冷却(_cooldown_until);429 时调用 ``enter_cooldown`` 跳过该源;
    - 异常隔离(fetch 内部异常返回空列表,不影响其他源);
    - 状态记录(last_run_at / last_count / last_error)供管理端健康检查。
    """

    name: str = "base"
    poll_interval_sec: float = _DEFAULT_POLL_INTERVAL_SEC

    def __init__(self) -> None:
        self._cooldown_until: float = 0.0
        self._last_cooldown_log: float = 0.0
        self._last_run_at: datetime | None = None
        self._last_count: int = 0
        self._last_error: str | None = None
        self._running: bool = True

    def enter_cooldown(self, reason: str = "") -> None:
        """进入限流冷却期(默认 600 秒)。"""
        self._cooldown_until = time.monotonic() + _RATE_LIMIT_COOLDOWN_SEC
        self._last_cooldown_log = time.monotonic()
        logger.warning(
            "[ext-data] %s 进入 %.0fs 冷却期(reason=%s)",
            self.name, _RATE_LIMIT_COOLDOWN_SEC, reason,
        )

    def in_cooldown(self) -> bool:
        """是否在冷却期内(每 5min 输出一次 debug 日志便于排查)。"""
        now = time.monotonic()
        if now < self._cooldown_until:
            if now - self._last_cooldown_log > 300.0:
                self._last_cooldown_log = now
                logger.debug(
                    "[ext-data] %s 冷却期内跳过(剩余 %.0fs)",
                    self.name, self._cooldown_until - now,
                )
            return True
        return False

    def status(self) -> dict[str, Any]:
        """返回适配器运行状态(供管理端健康检查)。"""
        return {
            "name": self.name,
            "running": self._running,
            "poll_interval_sec": self.poll_interval_sec,
            "in_cooldown": self.in_cooldown(),
            "cooldown_remaining_sec": max(0.0, self._cooldown_until - time.monotonic()),
            "last_run_at": self._last_run_at.isoformat() if self._last_run_at else None,
            "last_count": self._last_count,
            "last_error": self._last_error,
        }

    @abstractmethod
    async def fetch(self, client: httpx.AsyncClient) -> list[dict[str, Any]]:
        """拉取数据,返回归一化快照列表。

        每条快照需含:source / data_type / symbol / asset_class / value / payload /
        fetch_status / fetch_error。snapshot_at 由调用方统一注入当前 UTC 时间。

        异常应内部捕获并返回空列表(基类不兜底),确保单源失败不阻塞调度器。
        """


# ---------------- CoinGecko adapter(免费 + Demo Key 可选) ----------------


class CoinGeckoAdapter(ExternalDataAdapter):
    """CoinGecko 适配器(加密价格 + 全球指数 + 恐慌贪婪指数)。

    端点:
    - /ping:健康检查(可选,免费层不消耗额度)
    - /global:全球加密市值 + BTC 占比
    - /search/trending:热门币种(社区热度,情绪指标)
    - /coins/{id}:单币种详细(价格/市值/24h 波动)
    - /simple/price?ids=bitcoin,ethereum&vs_currencies=usd:批量价格

    本期实现:global + simple/price(主流币)+ search/trending
    """

    name = "coingecko"
    poll_interval_sec = _DEFAULT_POLL_INTERVAL_SEC

    _BASE_URL = "https://api.coingecko.com/api/v3"
    # 主流币种 CoinGecko coin_id(免费层足够,无 Key 时 10-15 RPM)
    _COIN_IDS = {
        "BTC": "bitcoin",
        "ETH": "ethereum",
        "BNB": "binancecoin",
        "SOL": "solana",
        "XRP": "ripple",
        "ADA": "cardano",
        "DOGE": "dogecoin",
        "AVAX": "avalanche-2",
        "DOT": "polkadot",
        "LINK": "chainlink",
    }

    def _headers(self) -> dict[str, str]:
        headers = {"accept": "application/json"}
        api_key = (settings.coingecko_api_key or "").strip()
        if api_key:
            # Demo API key header(免费层提升限额)
            headers["x-cg-demo-api-key"] = api_key
        return headers

    async def fetch(self, client: httpx.AsyncClient) -> list[dict[str, Any]]:
        if self.in_cooldown():
            return []
        headers = self._headers()
        snapshots: list[dict[str, Any]] = []
        now = datetime.now(tz=timezone.utc)

        # 1) /global 全球指数
        try:
            resp = await client.get(
                f"{self._BASE_URL}/global", headers=headers, timeout=_HTTP_TIMEOUT
            )
            if resp.status_code == 429:
                self.enter_cooldown("global-429")
                return []
            resp.raise_for_status()
            data = resp.json().get("data") or {}
            if data:
                snapshots.append({
                    "source": self.name,
                    "data_type": "global",
                    "symbol": None,
                    "asset_class": "crypto",
                    "value": float(data.get("market_cap_percentage", {}).get("btc", 0) or 0),
                    "payload": data,
                    "fetch_status": "success",
                    "fetch_error": None,
                    "snapshot_at": now,
                })
        except Exception as exc:  # noqa: BLE001
            logger.warning("[ext-data] coingecko /global 拉取失败: %s", exc)
            snapshots.append({
                "source": self.name,
                "data_type": "global",
                "symbol": None,
                "asset_class": "crypto",
                "value": None,
                "payload": {},
                "fetch_status": "error",
                "fetch_error": str(exc),
                "snapshot_at": now,
            })

        # 2) /simple/price 主流币批量价格
        try:
            ids = ",".join(self._COIN_IDS.values())
            params = {
                "ids": ids,
                "vs_currencies": "usd",
                "include_24hr_vol": "true",
                "include_24hr_change": "true",
                "include_market_cap": "true",
            }
            resp = await client.get(
                f"{self._BASE_URL}/simple/price",
                params=params, headers=headers, timeout=_HTTP_TIMEOUT,
            )
            if resp.status_code == 429:
                self.enter_cooldown("price-429")
                return snapshots
            resp.raise_for_status()
            price_data = resp.json() or {}
            # 反查 symbol -> coin_id -> price
            id_to_symbol = {v: k for k, v in self._COIN_IDS.items()}
            for coin_id, info in price_data.items():
                sym = id_to_symbol.get(coin_id, coin_id.upper())
                if not isinstance(info, dict):
                    continue
                snapshots.append({
                    "source": self.name,
                    "data_type": "ticker",
                    "symbol": sym,
                    "asset_class": "crypto",
                    "value": float(info.get("usd") or 0),
                    "payload": {
                        "price_usd": info.get("usd"),
                        "volume_24h_usd": info.get("usd_24h_vol"),
                        "change_24h_pct": info.get("usd_24h_change"),
                        "market_cap_usd": info.get("usd_market_cap"),
                    },
                    "fetch_status": "success",
                    "fetch_error": None,
                    "snapshot_at": now,
                })
        except Exception as exc:  # noqa: BLE001
            logger.warning("[ext-data] coingecko /simple/price 拉取失败: %s", exc)

        # 3) /search/trending 热门币种(情绪指标)
        try:
            resp = await client.get(
                f"{self._BASE_URL}/search/trending",
                headers=headers, timeout=_HTTP_TIMEOUT,
            )
            if resp.status_code == 429:
                self.enter_cooldown("trending-429")
                return snapshots
            resp.raise_for_status()
            trending_data = resp.json() or {}
            coins = trending_data.get("coins") or []
            # 提取前 7 个热门币种 + score,作为情绪信号
            trending_list = [
                {
                    "coin_id": c.get("item", {}).get("id"),
                    "name": c.get("item", {}).get("name"),
                    "symbol": c.get("item", {}).get("symbol"),
                    "market_cap_rank": c.get("item", {}).get("market_cap_rank"),
                    "score": c.get("item", {}).get("score"),
                }
                for c in coins[:7]
            ]
            if trending_list:
                snapshots.append({
                    "source": self.name,
                    "data_type": "trending",
                    "symbol": None,
                    "asset_class": "crypto",
                    "value": float(trending_list[0].get("score") or 0),
                    "payload": {"trending_coins": trending_list},
                    "fetch_status": "success",
                    "fetch_error": None,
                    "snapshot_at": now,
                })
        except Exception as exc:  # noqa: BLE001
            logger.warning("[ext-data] coingecko /search/trending 拉取失败: %s", exc)

        return snapshots


# ---------------- CoinMarketCap adapter(需 Key) ----------------


class CoinMarketCapAdapter(ExternalDataAdapter):
    """CoinMarketCap 适配器(加密市值 + 排行榜)。

    端点(全部需 X-CMC_PRO_API_KEY 头):
    - /v1/cryptocurrency/listings/latest:Top N 加密货币(价格/市值/24h 波动)
    - /v1/global-metrics/quotes/latest:全球总市值 / BTC 占比

    免费 Basic Key(10K 次/月):https://pro.coinmarketcap.com/signup
    """

    name = "coinmarketcap"
    poll_interval_sec = _DEFAULT_POLL_INTERVAL_SEC

    _BASE_URL = "https://pro-api.coinmarketcap.com/v1"

    def _headers(self) -> dict[str, str]:
        headers = {"accept": "application/json"}
        api_key = (settings.coinmarketcap_api_key or "").strip()
        if api_key:
            headers["X-CMC_PRO_API_KEY"] = api_key
        return headers

    async def fetch(self, client: httpx.AsyncClient) -> list[dict[str, Any]]:
        api_key = (settings.coinmarketcap_api_key or "").strip()
        if not api_key:
            # 无 Key 时跳过(本端点不支持匿名)
            return []
        if self.in_cooldown():
            return []
        headers = self._headers()
        snapshots: list[dict[str, Any]] = []
        now = datetime.now(tz=timezone.utc)

        # /v1/cryptocurrency/listings/latest?limit=20&convert=USD
        try:
            params = {"start": 1, "limit": 20, "convert": "USD"}
            resp = await client.get(
                f"{self._BASE_URL}/cryptocurrency/listings/latest",
                params=params, headers=headers, timeout=_HTTP_TIMEOUT,
            )
            if resp.status_code == 429:
                self.enter_cooldown("listings-429")
                return []
            resp.raise_for_status()
            data = resp.json() or {}
            for item in (data.get("data") or [])[:20]:
                symbol = (item.get("symbol") or "").upper()
                quote = (item.get("quote") or {}).get("USD") or {}
                snapshots.append({
                    "source": self.name,
                    "data_type": "ticker",
                    "symbol": symbol,
                    "asset_class": "crypto",
                    "value": float(quote.get("price") or 0),
                    "payload": {
                        "price_usd": quote.get("price"),
                        "volume_24h_usd": quote.get("volume_24h"),
                        "change_24h_pct": quote.get("percent_change_24h"),
                        "market_cap_usd": quote.get("market_cap"),
                        "cmc_rank": item.get("cmc_rank"),
                        "circulating_supply": item.get("circulating_supply"),
                        "total_supply": item.get("total_supply"),
                    },
                    "fetch_status": "success",
                    "fetch_error": None,
                    "snapshot_at": now,
                })
        except Exception as exc:  # noqa: BLE001
            logger.warning("[ext-data] coinmarketcap listings 拉取失败: %s", exc)

        # /v1/global-metrics/quotes/latest
        try:
            resp = await client.get(
                f"{self._BASE_URL}/global-metrics/quotes/latest",
                headers=headers, timeout=_HTTP_TIMEOUT,
            )
            if resp.status_code == 429:
                self.enter_cooldown("global-429")
                return snapshots
            resp.raise_for_status()
            data = resp.json() or {}
            g = (data.get("data") or {}).get("quote") or {}
            usd = g.get("USD") or {}
            if usd:
                snapshots.append({
                    "source": self.name,
                    "data_type": "global",
                    "symbol": None,
                    "asset_class": "crypto",
                    "value": float(usd.get("total_market_cap") or 0),
                    "payload": {
                        "total_market_cap_usd": usd.get("total_market_cap"),
                        "total_volume_24h_usd": usd.get("total_volume_24h"),
                        "btc_dominance_pct": (data.get("data") or {}).get("btc_dominance"),
                    },
                    "fetch_status": "success",
                    "fetch_error": None,
                    "snapshot_at": now,
                })
        except Exception as exc:  # noqa: BLE001
            logger.warning("[ext-data] coinmarketcap global 拉取失败: %s", exc)

        return snapshots


# ---------------- Coinglass adapter(需 Key;期货资金费率/持仓) ----------------


class CoinglassAdapter(ExternalDataAdapter):
    """Coinglass 适配器(期货资金费率 / 持仓量 / 爆仓数据)。

    端点(需 API Key,免费层 30 次/分钟):
    - /api/futures/fundingRate/current:资金费率
    - /api/futures/openInterest/ohlc-history:持仓量历史
    - /api/futures/liquidation/v2:爆仓数据

    申请:https://www.coinglass.app/DeveloperCenter
    """

    name = "coinglass"
    poll_interval_sec = _DEFAULT_POLL_INTERVAL_SEC

    _BASE_URL = "https://open-api-v3.coinglass.com/api"

    def _headers(self) -> dict[str, str]:
        # Coinglass v3 用 accept + query 参数 api_key
        return {"accept": "application/json"}

    async def fetch(self, client: httpx.AsyncClient) -> list[dict[str, Any]]:
        api_key = (settings.coinglass_api_key or "").strip()
        if not api_key:
            return []
        if self.in_cooldown():
            return []
        headers = self._headers()
        snapshots: list[dict[str, Any]] = []
        now = datetime.now(tz=timezone.utc)

        # /futures/fundingRate/current?symbol=BTC
        # Coinglass v3 改为 POST + body,此处保守用 GET + query 参数(向后兼容 v2)
        try:
            for sym in ("BTC", "ETH", "SOL"):
                params = {"symbol": sym}
                resp = await client.get(
                    f"{self._BASE_URL}/futures/fundingRate/current",
                    params={**params, "api_key": api_key},
                    headers=headers, timeout=_HTTP_TIMEOUT,
                )
                if resp.status_code == 429:
                    self.enter_cooldown("funding-429")
                    return snapshots
                if resp.status_code >= 500:
                    # 2026-07-26 STAB(solo-017):服务端 5xx 时进入冷却(_RATE_LIMIT_COOLDOWN_SEC=600s),
                    # 避免对挂掉的 API 重复请求浪费事件循环调度槽。
                    # 此前只记 debug 日志,导致 coinglass 持续 500 时 poller 每秒
                    # 仍重复调用 3 个 symbol(BTC/ETH/SOL),叠加其他 poller 拖垮后端。
                    self.enter_cooldown(f"funding-{resp.status_code}")
                    logger.warning(
                        "[ext-data] coinglass funding %s HTTP %d(进入冷却 %.0fs): %s",
                        sym, resp.status_code, _RATE_LIMIT_COOLDOWN_SEC, resp.text[:200],
                    )
                    return snapshots
                if resp.status_code >= 400:
                    # 4xx(非 429):客户端错误,记日志但不进入冷却(可能是 transient)
                    logger.debug(
                        "[ext-data] coinglass funding %s HTTP %d: %s",
                        sym, resp.status_code, resp.text[:200],
                    )
                    continue
                data = resp.json() or {}
                if str(data.get("code") or data.get("success", 1)) not in ("0", "True", "true", "1"):
                    continue
                items = data.get("data") or []
                if not items:
                    continue
                # 取第一个交易所的资金费率作为代表
                first = items[0] if isinstance(items, list) else items
                rate = float(first.get("rate") or first.get("uMargin") or 0) if isinstance(first, dict) else 0.0
                snapshots.append({
                    "source": self.name,
                    "data_type": "funding_rate",
                    "symbol": sym,
                    "asset_class": "crypto",
                    "value": rate,
                    "payload": {
                        "exchange": first.get("exchangeName") if isinstance(first, dict) else None,
                        "rate": rate,
                        "next_funding_time": first.get("nextFundingTime") if isinstance(first, dict) else None,
                    },
                    "fetch_status": "success",
                    "fetch_error": None,
                    "snapshot_at": now,
                })
        except Exception as exc:  # noqa: BLE001
            logger.warning("[ext-data] coinglass funding 拉取失败: %s", exc)

        return snapshots


# ---------------- FRED adapter(美联储宏观数据;需 Key) ----------------


class FredAdapter(ExternalDataAdapter):
    """FRED 适配器(美联储宏观数据:利率 / CPI / 失业率 / GDP 等)。

    端点(需 api_key,免费 120 次/分钟):
    - /series/observations?series_id=FEDFUNDS:联邦基金利率
    - /series/observations?series_id=CPIAUCSL:CPI
    - /series/observations?series_id=UNRATE:失业率
    - /series/observations?series_id=DGS10:10 年期国债收益率

    申请:https://fredaccount.stlouisfed.org/apikeys
    """

    name = "fred"
    poll_interval_sec = _FRED_POLL_INTERVAL_SEC  # 6h(宏观数据更新慢)

    _BASE_URL = "https://api.stlouisfed.org/fred"
    # 2026-07-26 修复:字典 key 必须是 FRED 真实的 series_id(直接用作 API 参数)。
    # 此前用 "DXY" 作为 key 但 FRED 无此 series_id,导致 400 Bad Request;
    # 正确 series_id 为 "DTWEXBGS"(贸易加权美元指数)。
    # "symbol" 字段是入库符号(便于前端展示,可友好命名,如 DXY)。
    _SERIES = {
        "FEDFUNDS": {"symbol": "FEDFUNDS", "desc": "federal_funds_rate", "unit": "%"},
        "CPIAUCSL": {"symbol": "CPIAUCSL", "desc": "cpi", "unit": "index"},
        "UNRATE": {"symbol": "UNRATE", "desc": "unemployment_rate", "unit": "%"},
        "DGS10": {"symbol": "DGS10", "desc": "treasury_10y_yield", "unit": "%"},
        "DTWEXBGS": {"symbol": "DXY", "desc": "trade_weighted_dollar_index", "unit": "index"},
    }

    async def fetch(self, client: httpx.AsyncClient) -> list[dict[str, Any]]:
        api_key = (settings.fred_api_key or "").strip()
        if not api_key:
            return []
        if self.in_cooldown():
            return []
        snapshots: list[dict[str, Any]] = []
        now = datetime.now(tz=timezone.utc)

        for series_id, meta in self._SERIES.items():
            try:
                params = {
                    "series_id": series_id,
                    "api_key": api_key,
                    "file_type": "json",
                    "sort_order": "desc",
                    "limit": 1,  # 仅最新一条
                }
                resp = await client.get(
                    f"{self._BASE_URL}/series/observations",
                    params=params, timeout=_HTTP_TIMEOUT,
                )
                if resp.status_code == 429:
                    self.enter_cooldown(f"{series_id}-429")
                    return snapshots
                resp.raise_for_status()
                data = resp.json() or {}
                observations = data.get("observations") or []
                if not observations:
                    continue
                latest = observations[0]
                # FRED 值可能是 "."(无数据)
                val_str = latest.get("value", ".")
                try:
                    val = float(val_str) if val_str != "." else None
                except (TypeError, ValueError):
                    val = None
                snapshots.append({
                    "source": self.name,
                    "data_type": "macro_indicator",
                    "symbol": meta["symbol"],
                    "asset_class": "macro",
                    "value": val,
                    "payload": {
                        "series_id": series_id,
                        "description": meta["desc"],
                        "unit": meta["unit"],
                        "value": val,
                        "date": latest.get("date"),
                        "realtime_start": latest.get("realtime_start"),
                        "realtime_end": latest.get("realtime_end"),
                    },
                    "fetch_status": "success",
                    "fetch_error": None,
                    "snapshot_at": now,
                })
            except Exception as exc:  # noqa: BLE001
                logger.warning("[ext-data] fred %s 拉取失败: %s", series_id, exc)

        return snapshots


# ---------------- Alpha Vantage adapter(美股/外汇/加密;需 Key) ----------------


class AlphaVantageAdapter(ExternalDataAdapter):
    """Alpha Vantage 适配器(美股 / 外汇 / 加密 OHLCV)。

    端点(需 apikey,免费层 25 次/天,适合每日一次):
    - TIME_SERIES_DAILY:美股日线(BTC 股票视角,如 SPY)
    - DIGITAL_CURRENCY_DAILY:加密货币日线(BTC/USD)
    - FX_DAILY:外汇日线(USD/CNY)

    申请:https://www.alphavantage.co/support/#api-key
    """

    name = "alpha_vantage"
    poll_interval_sec = _ALPHA_VANTAGE_POLL_INTERVAL_SEC  # 24h(免费层 25 次/天)

    _BASE_URL = "https://www.alphavantage.co/query"

    # 主流资产 Time Series 端点配置
    # 2026-07-26 修复:FX_DAILY 没有 symbol 字段,但代码多处直接访问 asset["symbol"]
    # 触发 KeyError。统一给每项加 "symbol" 字段(用于日志标识 + 入库 symbol 列);
    # FX_DAILY 的实际 API 参数仍用 from_symbol/to_symbol。
    _ASSETS = [
        # 美股 ETF(宏观市场情绪)
        {"function": "TIME_SERIES_DAILY", "symbol": "SPY", "asset_class": "stock", "desc": "S&P 500 ETF"},
        {"function": "TIME_SERIES_DAILY", "symbol": "QQQ", "asset_class": "stock", "desc": "Nasdaq 100 ETF"},
        # 加密货币
        {"function": "DIGITAL_CURRENCY_DAILY", "symbol": "BTC", "market": "USD", "asset_class": "crypto", "desc": "BTC/USD"},
        {"function": "DIGITAL_CURRENCY_DAILY", "symbol": "ETH", "market": "USD", "asset_class": "crypto", "desc": "ETH/USD"},
        # 外汇(symbol=USD/CNY 用于日志与入库,API 请求参数用 from_symbol/to_symbol)
        {"function": "FX_DAILY", "symbol": "USD/CNY", "from_symbol": "USD", "to_symbol": "CNY", "asset_class": "forex", "desc": "USD/CNY"},
    ]

    async def fetch(self, client: httpx.AsyncClient) -> list[dict[str, Any]]:
        api_key = (settings.alpha_vantage_api_key or "").strip()
        if not api_key:
            return []
        if self.in_cooldown():
            return []
        snapshots: list[dict[str, Any]] = []
        now = datetime.now(tz=timezone.utc)

        for asset in self._ASSETS:
            try:
                params = {
                    "function": asset["function"],
                    "apikey": api_key,
                    "outputsize": "compact",  # 仅最近 100 天
                }
                if asset["function"] == "FX_DAILY":
                    params["from_symbol"] = asset["from_symbol"]
                    params["to_symbol"] = asset["to_symbol"]
                else:
                    params["symbol"] = asset["symbol"]
                    if "market" in asset:
                        params["market"] = asset["market"]

                resp = await client.get(
                    self._BASE_URL, params=params, timeout=_HTTP_TIMEOUT,
                )
                if resp.status_code == 429:
                    self.enter_cooldown(f"{asset['symbol']}-429")
                    return snapshots
                resp.raise_for_status()
                data = resp.json() or {}
                # 不同 function 返回 key 不同:
                # - TIME_SERIES_DAILY: "Time Series (Daily)"
                # - FX_DAILY: "Time Series FX (Daily)"
                # - DIGITAL_CURRENCY_DAILY: "Time Series (Digital Currency Daily)"
                ts_key = None
                for k in data.keys():
                    if "Time Series" in k:
                        ts_key = k
                        break
                if not ts_key:
                    # 可能是 rate limit 信息或错误
                    if "Note" in data or "Information" in data:
                        logger.debug(
                            "[ext-data] alpha_vantage %s 限流或信息: %s",
                            asset["symbol"], (data.get("Note") or data.get("Information") or "")[:200],
                        )
                    continue
                ts_data = data[ts_key] or {}
                if not ts_data:
                    continue
                # 取最新一天(key 按日期降序)
                latest_date = sorted(ts_data.keys(), reverse=True)[0]
                latest = ts_data[latest_date]
                # 不同源字段不同,统一取 close 价格
                close_key = next(
                    (k for k in latest.keys() if "close" in k.lower()),
                    None,
                )
                close_val = float(latest.get(close_key, 0)) if close_key else None
                snapshots.append({
                    "source": self.name,
                    "data_type": "ohlcv_daily",
                    "symbol": asset["symbol"],
                    "asset_class": asset["asset_class"],
                    "value": close_val,
                    "payload": {
                        "description": asset["desc"],
                        "date": latest_date,
                        "open": latest.get("1. open") or latest.get("1a. open (CNY)") or latest.get("1. open (USD)"),
                        "high": latest.get("2. high") or latest.get("2a. high (CNY)") or latest.get("2. high (USD)"),
                        "low": latest.get("3. low") or latest.get("3a. low (CNY)") or latest.get("3. low (USD)"),
                        "close": close_val,
                        "volume": latest.get("5. volume") or latest.get("6. market cap (USD)"),
                    },
                    "fetch_status": "success",
                    "fetch_error": None,
                    "snapshot_at": now,
                })
            except Exception as exc:  # noqa: BLE001
                logger.warning("[ext-data] alpha_vantage %s 拉取失败: %s", asset["symbol"], exc)

        return snapshots


# ---------------- Finnhub adapter(美股/外汇/加密/新闻情绪;需 Key) ----------------


class FinnhubAdapter(ExternalDataAdapter):
    """Finnhub 适配器(美股 / 加密 / 新闻情绪)。

    端点(需 API Key,免费 60 次/分钟):
    - /quote?symbol=AAPL:美股报价
    - /crypto/candle?symbol=BINANCE:BTCUSDT&resolution=D:加密 K 线
    - /news?category=crypto:加密新闻

    申请:https://finnhub.io/register
    """

    name = "finnhub"
    poll_interval_sec = _DEFAULT_POLL_INTERVAL_SEC

    _BASE_URL = "https://finnhub.io/api/v1"

    _STOCK_SYMBOLS = ["AAPL", "MSFT", "GOOGL", "TSLA", "NVDA", "AMZN"]
    _CRYPTO_SYMBOLS = ["BINANCE:BTCUSDT", "BINANCE:ETHUSDT", "BINANCE:BNBUSDT"]

    async def fetch(self, client: httpx.AsyncClient) -> list[dict[str, Any]]:
        api_key = (settings.finnhub_api_key or "").strip()
        if not api_key:
            return []
        if self.in_cooldown():
            return []
        snapshots: list[dict[str, Any]] = []
        now = datetime.now(tz=timezone.utc)
        params_common = {"token": api_key}

        # 1) 美股报价
        for sym in self._STOCK_SYMBOLS:
            try:
                resp = await client.get(
                    f"{self._BASE_URL}/quote",
                    params={**params_common, "symbol": sym},
                    timeout=_HTTP_TIMEOUT,
                )
                if resp.status_code == 429:
                    self.enter_cooldown(f"quote-{sym}-429")
                    return snapshots
                resp.raise_for_status()
                data = resp.json() or {}
                if not data or data.get("c") == 0:
                    continue
                snapshots.append({
                    "source": self.name,
                    "data_type": "ticker",
                    "symbol": sym,
                    "asset_class": "stock",
                    "value": float(data.get("c") or 0),
                    "payload": {
                        "current_price": data.get("c"),
                        "change": data.get("d"),
                        "percent_change": data.get("dp"),
                        "high_day": data.get("h"),
                        "low_day": data.get("l"),
                        "open_day": data.get("o"),
                        "prev_close": data.get("pc"),
                    },
                    "fetch_status": "success",
                    "fetch_error": None,
                    "snapshot_at": now,
                })
            except Exception as exc:  # noqa: BLE001
                logger.warning("[ext-data] finnhub quote %s 拉取失败: %s", sym, exc)

        # 2) 加密新闻(前 10 条)
        try:
            resp = await client.get(
                f"{self._BASE_URL}/news",
                params={**params_common, "category": "crypto"},
                timeout=_HTTP_TIMEOUT,
            )
            if resp.status_code == 429:
                self.enter_cooldown("news-429")
                return snapshots
            resp.raise_for_status()
            data = resp.json() or []
            if data:
                snapshots.append({
                    "source": self.name,
                    "data_type": "news_sentiment",
                    "symbol": None,
                    "asset_class": "crypto",
                    "value": float(len(data)),
                    "payload": {
                        "news_count": len(data),
                        "top_news": [
                            {
                                "headline": n.get("headline"),
                                "summary": (n.get("summary") or "")[:200],
                                "url": n.get("url"),
                                "source": n.get("source"),
                                "datetime": n.get("datetime"),
                                "related": n.get("related"),
                            }
                            for n in data[:10]
                        ],
                    },
                    "fetch_status": "success",
                    "fetch_error": None,
                    "snapshot_at": now,
                })
        except Exception as exc:  # noqa: BLE001
            logger.warning("[ext-data] finnhub news 拉取失败: %s", exc)

        return snapshots


# ---------------- 入库 ----------------


async def _persist_snapshots(snapshots: list[dict[str, Any]]) -> int:
    """批量 upsert 外部数据快照到 ``external_market_snapshots`` 表。

    去重策略:``source + data_type + symbol + snapshot_at`` 唯一约束。
    snapshot_at 截到秒(同秒内多次拉取覆盖,不重复入库)。
    """
    if not snapshots:
        return 0
    # 截到秒,避免微秒差异导致重复
    rows: list[dict[str, Any]] = []
    for s in snapshots:
        snap = s.get("snapshot_at")
        if isinstance(snap, datetime):
            snap = snap.replace(microsecond=0)
        else:
            snap = datetime.now(tz=timezone.utc).replace(microsecond=0)
        rows.append({
            "source": s.get("source"),
            "data_type": s.get("data_type"),
            "symbol": s.get("symbol"),
            "asset_class": s.get("asset_class", "crypto"),
            "value": s.get("value"),
            "payload": s.get("payload") or {},
            "llm_summary": None,  # LLM 摘要由独立任务异步生成
            "fetch_status": s.get("fetch_status", "success"),
            "fetch_error": s.get("fetch_error"),
            "snapshot_at": snap,
        })
    async with AsyncSessionLocal() as session:
        try:
            stmt = pg_insert(ExternalMarketSnapshot).values(rows)
            # 2026-07-26 修复:此前用 constraint="uq_external_snapshot_src_type_sym_time"
            # 引用唯一约束名,但 migrations.py 创建的是 UNIQUE INDEX(不是 CONSTRAINT),
            # 导致 asyncpg 报 "constraint ... does not exist"。
            # 改用 index_elements 按列引用,UNIQUE INDEX 和 UNIQUE CONSTRAINT 都能匹配。
            stmt = stmt.on_conflict_do_update(
                index_elements=["source", "data_type", "symbol", "snapshot_at"],
                set_={
                    "value": stmt.excluded.value,
                    "payload": stmt.excluded.payload,
                    "fetch_status": stmt.excluded.fetch_status,
                    "fetch_error": stmt.excluded.fetch_error,
                },
            )
            await session.execute(stmt)
            await session.commit()
            return len(rows)
        except Exception as exc:  # noqa: BLE001
            await session.rollback()
            logger.warning("[ext-data] 批量入库失败: %s", exc)
            return 0


# ---------------- 调度器 ----------------


class ExternalDataPoller:
    """外部数据源统一调度器。

    周期性并发拉取所有 adapter,各源独立 poll_interval + 独立冷却,
    单源失败不阻塞其他。所有数据 upsert 到 ``external_market_snapshots`` 表。
    """

    def __init__(self, adapters: list[ExternalDataAdapter] | None = None) -> None:
        self._adapters: list[ExternalDataAdapter] = adapters or self._default_adapters()
        self._task: asyncio.Task[None] | None = None
        self._running = False

    def _default_adapters(self) -> list[ExternalDataAdapter]:
        """默认适配器集合(根据 .env 配置动态决定是否启用)。

        禁用策略:对应源 API Key 为空时仍实例化(便于 status 查询),
        但 fetch 内部立即返回空列表(见各 adapter 的 ``if not api_key: return []``)。
        这样前端「外部数据源」页能看到所有候选源的状态(未配置/冷却/正常)。
        """
        return [
            CoinGeckoAdapter(),
            CoinMarketCapAdapter(),
            CoinglassAdapter(),
            FredAdapter(),
            AlphaVantageAdapter(),
            FinnhubAdapter(),
        ]

    async def start(self) -> None:
        """启动后台采集 task(为每个 adapter 单独起一个 loop)。"""
        if self._running:
            return
        self._running = True
        # 为每个 adapter 起独立 task,各自按 poll_interval 调度
        self._task = asyncio.create_task(self._dispatcher_loop(), name="external-data-poller")
        logger.info(
            "[ext-data] ExternalDataPoller 已启动,adapters=%s",
            [a.name for a in self._adapters],
        )

    async def stop(self) -> None:
        """停止采集 task。"""
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None
        for a in self._adapters:
            a._running = False
        logger.info("[ext-data] ExternalDataPoller 已停止")

    async def _dispatcher_loop(self) -> None:
        """调度循环:为每个 adapter 起独立子 task,各自按 poll_interval 调度。"""
        sub_tasks = [
            asyncio.create_task(self._adapter_loop(adapter), name=f"ext-data-{adapter.name}")
            for adapter in self._adapters
        ]
        try:
            # 等待所有子 task(实际上不会结束,除非取消)
            await asyncio.gather(*sub_tasks, return_exceptions=True)
        except asyncio.CancelledError:
            for t in sub_tasks:
                if not t.done():
                    t.cancel()
            raise

    async def _adapter_loop(self, adapter: ExternalDataAdapter) -> None:
        """单适配器调度循环:按 poll_interval 周期拉取 + 入库。"""
        # 各 adapter 启动时错开 5s,避免同时打 6 个外部 API(突发并发)
        try:
            await asyncio.sleep(_adapters_start_delay(adapter.name))
        except asyncio.CancelledError:
            return

        while self._running:
            try:
                async with httpx.AsyncClient(follow_redirects=True) as client:
                    # 2026-07-26 修复:启用 follow_redirects=True,跟随部分 API 的 301/302/308 重定向。
                    snapshots = await adapter.fetch(client)
                inserted = await _persist_snapshots(snapshots)
                adapter._last_run_at = datetime.now(tz=timezone.utc)
                adapter._last_count = inserted
                adapter._last_error = None
                if inserted > 0:
                    logger.info(
                        "[ext-data] %s 采集完成:获取 %d 条,入库 %d 条",
                        adapter.name, len(snapshots), inserted,
                    )
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001
                adapter._last_error = str(exc)
                logger.warning("[ext-data] %s 采集异常(下轮重试): %s", adapter.name, exc)

            try:
                await asyncio.sleep(adapter.poll_interval_sec)
            except asyncio.CancelledError:
                break

    def status(self) -> dict[str, Any]:
        """返回调度器与所有适配器状态(供管理端健康检查)。"""
        return {
            "running": self._running,
            "adapters": [a.status() for a in self._adapters],
        }


def _adapters_start_delay(name: str) -> float:
    """各 adapter 启动时错开延迟(秒),避免同时打外部 API。

    CoinGecko 立即启动(主源);其他按 5s 错开。
    """
    delays = {
        "coingecko": 0.0,
        "coinmarketcap": 5.0,
        "coinglass": 10.0,
        "fred": 15.0,
        "alpha_vantage": 20.0,
        "finnhub": 25.0,
    }
    return delays.get(name, 30.0)


# 单例(供 main.py 启动 / 管理端读取状态)
_external_data_poller: ExternalDataPoller | None = None


def get_external_data_poller() -> ExternalDataPoller:
    """获取 ExternalDataPoller 单例(惰性创建)。"""
    global _external_data_poller
    if _external_data_poller is None:
        _external_data_poller = ExternalDataPoller()
    return _external_data_poller


__all__ = [
    "ExternalDataAdapter",
    "CoinGeckoAdapter",
    "CoinMarketCapAdapter",
    "CoinglassAdapter",
    "FredAdapter",
    "AlphaVantageAdapter",
    "FinnhubAdapter",
    "ExternalDataPoller",
    "get_external_data_poller",
]
