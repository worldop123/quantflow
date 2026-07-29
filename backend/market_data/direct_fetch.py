"""交易所直连 K 线拉取(绕过 DB,用于 ALL 通配符小币种即时决策)。

背景:
- ``MarketDataSourcePlugin._fetch_klines`` 只读 TimescaleDB ``klines`` 表;
- 采集管道(REST 轮询 / WS 订阅)对全币种(7000+)覆盖需要时间,小币种
  (如 GRAM/USD / ENS/USDC)DB 中常只有 12~22 根 K 线;
- 策略(如 trend_strategy)需 ``slow_period + 2 = 32`` 根才能算指标,
  数据不足直接返回 HOLD → AI 决策链路断裂 → 全币种扫描交易名存实亡。

本模块提供 ccxt 直连拉 K 线的回退路径:DB K 线不足时,直接调交易所
公开 API(``fetch_ohlcv``,无需 API Key)拉取历史 K 线,供策略即时计算。

设计要点:
- **并发限流**:全局信号量 ``_DIRECT_FETCH_SEM`` 限制同时直连的请求数
  (默认 8),避免扫描器一轮触发 100+ 机会时打爆交易所限频;
- **短时缓存**:(exchange, symbol, timeframe) 60s 内复用结果,避免
  同一币种在 30s 扫描周期内被重复拉取(冷却 15min 仍可能多次触发);
- **代理感知**:复用 ``common.ccxt_proxy.apply_proxy``,与采集管道一致;
- **资源清理**:ccxt async 实例用完即 ``close()``,避免 aiohttp 连接泄漏;
- **失败兜底**:直连失败返回空列表,调用方回退到 DB 数据(不阻断决策)。

不持久化:拉到的 K 线仅用于本轮决策,不写回 DB(写库由采集管道负责,
避免双写冲突 + 采集管道已有自己的写入节流)。
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from common.ccxt_proxy import apply_proxy

logger = logging.getLogger(__name__)

# 全局并发信号量:同时直连交易所的请求数上限
# 8 并发平衡吞吐与限频:扫描器一轮可能触发 50+ 机会,8 并发 + 60s 缓存
# 可在 30s 扫描周期内消化,且单交易所限频(ccxt enableRateLimit)兜底。
_DIRECT_FETCH_SEM: asyncio.Semaphore = asyncio.Semaphore(8)

# 短时缓存:(exchange, symbol, timeframe) -> (candles, expire_at)
# TTL=60s:扫描周期 30s,冷却 15min;同一币种 60s 内最多拉一次。
_DIRECT_FETCH_CACHE: dict[tuple[str, str, str], tuple[list[list], float]] = {}
_DIRECT_FETCH_TTL_SEC: float = 60.0


async def fetch_ohlcv_direct(
    exchange: str,
    symbol: str,
    timeframe: str,
    limit: int = 500,
) -> list[list]:
    """直连交易所拉取 K 线(ccxt 公开 API,无需 API Key)。

    Args:
        exchange: 交易所 id(小写,如 ``"binance"`` / ``"okx"`` / ``"bybit"``)。
        symbol: 交易对(如 ``"BTC/USDT"`` / ``"GRAM/USD"``)。
        timeframe: K 线周期(如 ``"1m"`` / ``"5m"`` / ``"1h"``)。
        limit: 拉取数量上限(默认 500)。

    Returns:
        ``[[open_time_ms, o, h, l, c, v], ...]``(ccxt ohlcv 格式,正序)。
        失败返回空列表(调用方回退 DB 数据,不阻断决策)。

    缓存:
        60s 内同 (exchange, symbol, timeframe) 复用结果,避免扫描周期内重复拉取。
    """
    cache_key = (exchange, symbol, timeframe)
    now = time.monotonic()
    cached = _DIRECT_FETCH_CACHE.get(cache_key)
    if cached is not None:
        candles, expire_at = cached
        if now < expire_at:
            return candles

    # 并发限流:全局信号量,避免一轮扫描 50+ 机会打爆交易所
    async with _DIRECT_FETCH_SEM:
        candles = await _do_fetch(exchange, symbol, timeframe, limit)

    # 写缓存(即使空也缓存,避免 60s 内反复重试失败币种)
    _DIRECT_FETCH_CACHE[cache_key] = (candles, now + _DIRECT_FETCH_TTL_SEC)
    return candles


async def _do_fetch(
    exchange: str,
    symbol: str,
    timeframe: str,
    limit: int,
) -> list[list]:
    """实际执行 ccxt fetch_ohlcv(已限流)。

    单次调用:创建实例 → 拉取 → 关闭。不池化实例(避免长连接管理复杂度,
    直连为低频回退路径,DB 命中时不会触发)。
    """
    # 延迟导入:ccxt 启动较慢,仅在真正需要直连时加载
    try:
        import ccxt.async_support as ccxt_async
    except ImportError as exc:
        logger.warning("[direct_fetch] ccxt 未安装,无法直连拉 K 线: %s", exc)
        return []

    cls = getattr(ccxt_async, exchange, None)
    if cls is None:
        logger.warning("[direct_fetch] 不支持的交易所: %s", exchange)
        return []

    config: dict[str, Any] = {"enableRateLimit": True}
    # 代理配置:与采集管道一致(VPN 不可用时自动回退直连)
    try:
        await apply_proxy(config)
    except Exception as exc:  # noqa: BLE001
        logger.debug("[direct_fetch] apply_proxy 失败(忽略,直连): %s", exc)

    inst = cls(config)
    try:
        # fetch_ohlcv 返回 [[ts_ms, o, h, l, c, v], ...] 正序
        raw = await inst.fetch_ohlcv(symbol, timeframe, limit=limit)
        if not raw:
            return []
        # 归一化:确保 6 元素 + 数值类型(防御 ccxt 异常返回)
        candles: list[list] = []
        for row in raw:
            if not row or len(row) < 6:
                continue
            try:
                candles.append(
                    [
                        int(row[0]) if row[0] is not None else 0,
                        float(row[1]) if row[1] is not None else 0.0,
                        float(row[2]) if row[2] is not None else 0.0,
                        float(row[3]) if row[3] is not None else 0.0,
                        float(row[4]) if row[4] is not None else 0.0,
                        float(row[5]) if row[5] is not None else 0.0,
                    ]
                )
            except (TypeError, ValueError):
                continue
        return candles
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - 直连失败不阻断,回退 DB
        logger.debug(
            "[direct_fetch] fetch_ohlcv(%s %s %s limit=%d) 失败: %s",
            exchange, symbol, timeframe, limit, exc,
        )
        return []
    finally:
        # 必须关闭:ccxt async 实例持有 aiohttp ClientSession,不关会泄漏连接
        try:
            await inst.close()
        except Exception:  # noqa: BLE001
            pass


def clear_direct_fetch_cache() -> None:
    """清空直连缓存(测试 / 强制刷新时调用)。"""
    _DIRECT_FETCH_CACHE.clear()


__all__ = ["fetch_ohlcv_direct", "clear_direct_fetch_cache"]
