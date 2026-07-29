"""交易对符号动态管理:从交易所 API 拉取 + 本地缓存 + 校验。

设计目标(GI-1 阶段 1.2):
- **零硬编码**:不在代码内写死"BTC/USDT, ETH/USDT..."等符号列表;符号列表
  始终从交易所 ``load_markets()`` 动态拉取,本地按 TTL 缓存。
- **稳定降级**:ccxt 未安装 / 交易所 API 不可达 / 超时,均降级返回空列表 + 日志告警,
  不抛错(调用方可继续用前端手动输入兜底)。
- **单一数据源**:支持的交易所列表来自 ``config.supported_exchanges``。
- **缓存策略**:进程内 dict + TTL(秒级,来自 ``config.symbols_cache_ttl_sec``);
  不强制依赖 Redis(Redis 可能未启动),避免符号查询因基础设施缺失而失败。

对外接口:
- ``get_supported_exchanges()``:返回 config 配置的交易所列表。
- ``fetch_symbols(exchange, market_type)``:动态拉取并缓存某交易所的符号列表。
- ``validate_symbol(exchange, symbol)``:校验符号是否被该交易所支持。
- ``clear_cache(exchange)``:清除指定交易所的符号缓存(配置变更或手动刷新用)。
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from common.config import settings

logger = logging.getLogger(__name__)

# ccxt 惰性导入:未安装时降级(项目应为加密交易系统,通常已装)
try:
    import ccxt  # type: ignore[import-untyped]

    _HAS_CCXT = True
except ImportError:  # pragma: no cover - 环境降级路径
    ccxt = None  # type: ignore[assignment]
    _HAS_CCXT = False


# ---------------- 进程内缓存(简单 TTL,不依赖 Redis) ----------------


class _SymbolCache:
    """进程内符号缓存:``{exchange: (timestamp, symbols_list)}``。

    简单 dict + TTL,协程安全用 asyncio.Lock 保护写操作。
    不用 Redis 是为了避免符号查询强依赖 Redis(Redis 未启动时仍可工作)。
    """

    def __init__(self) -> None:
        self._store: dict[str, tuple[float, list[str]]] = {}
        self._lock = asyncio.Lock()

    def get(self, exchange: str) -> list[str] | None:
        """读取未过期缓存;过期或不存在返回 None。"""
        entry = self._store.get(exchange.lower())
        if entry is None:
            return None
        ts, symbols = entry
        if time.time() - ts > settings.symbols_cache_ttl_sec:
            return None
        return list(symbols)

    async def set(self, exchange: str, symbols: list[str]) -> None:
        """写入缓存(带当前时间戳)。"""
        async with self._lock:
            self._store[exchange.lower()] = (time.time(), list(symbols))

    async def clear(self, exchange: str | None = None) -> None:
        """清除指定交易所缓存;exchange=None 清除全部。"""
        async with self._lock:
            if exchange is None:
                self._store.clear()
            else:
                self._store.pop(exchange.lower(), None)


_cache = _SymbolCache()


# ---------------- 公开接口 ----------------


def get_supported_exchanges() -> list[str]:
    """返回支持的交易所列表(来自 config,动态可配)。"""
    return list(settings.supported_exchanges)


def is_supported_exchange(exchange: str) -> bool:
    """校验交易所是否在支持列表内(大小写不敏感)。"""
    if not isinstance(exchange, str) or not exchange:
        return False
    return exchange.lower() in {e.lower() for e in settings.supported_exchanges}


async def fetch_symbols(
    exchange: str,
    market_type: str = "spot",
    force_refresh: bool = False,
) -> list[str]:
    """动态拉取某交易所的符号列表(带缓存,降级安全)。

    Args:
        exchange:交易所 id(如 ``binance`` / ``okx``),需在 config.supported_exchanges 内。
        market_type:市场类型 ``spot`` / ``future`` / ``swap`` / ``option``;默认 spot。
        force_refresh:True 时强制刷新缓存(忽略 TTL)。

    Returns:
        符号列表(如 ``["BTC/USDT", "ETH/USDT", ...]``)。

    降级场景(均返回空列表 + 日志告警,不抛错):
        - ccxt 未安装;
        - 交易所 id 不在 ccxt 支持列表;
        - 交易所 API 不可达 / 超时 / 鉴权失败。
    """
    if not is_supported_exchange(exchange):
        logger.warning("[symbols] 交易所 %s 不在支持列表", exchange)
        return []

    # 命中缓存则直接返回(非强制刷新)
    if not force_refresh:
        cached = _cache.get(exchange)
        if cached is not None:
            return cached

    if not _HAS_CCXT:
        logger.warning("[symbols] ccxt 未安装,无法动态拉取 %s 符号列表", exchange)
        return []

    # ccxt 交易所类名:binance -> ccxt.binance;大小写不敏感
    exchange_class = getattr(ccxt, exchange.lower(), None)
    if exchange_class is None:
        logger.warning("[symbols] ccxt 不支持交易所: %s", exchange)
        return []

    try:
        # 实例化并 load_markets(同步调用,放线程池避免阻塞事件循环)
        # 2026-07-26 CLEAN-17:此前 inst = exchange_class(...) 后未 try/finally close,
        # 每次拉取符号都泄漏一个 urllib3 连接池(sync ccxt 用 urllib3 而非 aiohttp),
        # 高频调用(每交易所每小时一次)积累 TCP 句柄 → 最终 EMFILE/连接耗尽。
        inst = exchange_class({"enableRateLimit": True})
        try:
            markets: dict[str, Any] = await asyncio.to_thread(inst.load_markets)
            # 按 market_type 过滤(ccxt 的 type 字段:spot/swap/future/option)
            symbols = [
                symbol
                for symbol, meta in markets.items()
                if isinstance(meta, dict) and meta.get("type", "spot") == market_type
            ]
            symbols.sort()
            await _cache.set(exchange, symbols)
            logger.info("[symbols] %s %s 拉取 %d 个符号", exchange, market_type, len(symbols))
            return symbols
        finally:
            # sync ccxt 的 close() 是同步方法(关闭 urllib3 PoolManager)
            try:
                inst.close()
            except Exception as exc:  # noqa: BLE001
                logger.debug("[symbols] 关闭 ccxt 实例异常 %s: %s", exchange, exc)
    except Exception as exc:  # noqa: BLE001 - 交易所 API 失败降级为空
        logger.warning("[symbols] 拉取 %s 符号失败(返回空): %s", exchange, exc)
        return []


async def validate_symbol(exchange: str, symbol: str) -> bool:
    """校验符号是否被该交易所支持(动态拉取 + 缓存)。

    Args:
        exchange:交易所 id。
        symbol:交易对符号(如 ``BTC/USDT``)。

    Returns:
        True 表示该交易所支持此符号;False 表示不支持或拉取失败。
    """
    if not symbol or not isinstance(symbol, str):
        return False
    symbols = await fetch_symbols(exchange)
    return symbol.upper() in {s.upper() for s in symbols}


async def clear_cache(exchange: str | None = None) -> None:
    """清除符号缓存(exchange=None 清全部;配置变更或手动刷新用)。"""
    await _cache.clear(exchange)


__all__ = [
    "get_supported_exchanges",
    "is_supported_exchange",
    "fetch_symbols",
    "validate_symbol",
    "clear_cache",
]
