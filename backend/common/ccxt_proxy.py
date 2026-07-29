"""ccxt 交易所代理配置统一注入器(2026-07-25 CLEAN-2 抽取;2026-07-26 STAB 加可达性探活回退)。

消除 ``connection_manager._create_ccxt_instance`` 与
``rest_fallback.RestFallbackPoller.start`` 中重复的代理配置逻辑(原 DRY 违反,
未来 solo-011 VPN/MiMo 共存将再次复用本 helper)。

设计原则:
- ``aiohttp_trust_env=True`` 让 ccxt 自动读取 ``HTTPS_PROXY`` 环境变量;
- 显式 ``settings.exchange_https_proxy`` 优先级更高,留空则降级到环境变量自动读取;
- 不修改调用方已有的其他字段(如 ``enableRateLimit`` / ``apiKey`` / ``timeout``),
  仅注入代理相关字段。

2026-07-26 STAB(代理可达性探活 + 自动回退):
- 此前若 ``settings.exchange_https_proxy`` 非空(如 ``http://host.docker.internal:7890``),
  ``apply_proxy`` 无脑注入 ``aiohttp_proxy``。当宿主机 VPN 未启动 / 代理端口未监听时,
  所有交易所请求都会以 ``ExchangeNetworkError`` 失败(PositionAggregator / GhostPatrol /
  LocalStopMonitor 全军覆没),持仓拉取失败 → 风控链路断裂。
- 现在首次调用 ``apply_proxy`` 时同步做一次 TCP 探活(缓存结果 TTL=120s):
  - 可达:正常注入代理;
  - 不可达:记一条 WARNING 后跳过代理注入(回退直连),并刷新探活窗口;
  - 探活窗口内后续调用直接复用结果,避免每笔请求都 connect 探活。
- 探活用 ``socket.create_connection`` 设 1s 超时,失败立即返回,不阻塞事件循环(放线程池)。
"""

from __future__ import annotations

import asyncio
import logging
import socket
import time
from typing import Any
from urllib.parse import urlparse

from common.config import settings

logger = logging.getLogger(__name__)

# 探活结果缓存:(is_reachable, expire_at)
# None=未探活;True=可达;False=不可达。
# TTL 较短(120s):VPN 状态可能随时变化(用户开关 VPN),过期的探活结果不应长期影响连接。
_PROXY_PROBE_CACHE: tuple[bool, float] | None = None
_PROXY_PROBE_TTL_SEC: float = 120.0
# 探活超时(秒),避免阻塞事件循环太久
_PROXY_PROBE_TIMEOUT_SEC: float = 1.5


def _probe_proxy_reachable(proxy_url: str) -> bool:
    """TCP 探活代理端口是否监听。

    Args:
        proxy_url: 形如 ``http://host.docker.internal:7890`` 的代理 URL。

    Returns:
        True=端口可连(代理可用);False=连接失败(代理未启动)。
    """
    try:
        parsed = urlparse(proxy_url)
        host = parsed.hostname
        port = parsed.port
        if not host or not port:
            logger.warning(
                "代理 URL 解析失败,跳过代理 url=%r (host=%r port=%r)",
                proxy_url, host, port,
            )
            return False
        with socket.create_connection(
            (host, port), timeout=_PROXY_PROBE_TIMEOUT_SEC
        ) as _sock:
            # 只要能建立 TCP 连接就认为代理在监听
            return True
    except OSError as exc:
        logger.warning(
            "交易所代理探活失败 url=%r (%s):%s。回退直连(不注入代理);"
            "若需使用 VPN 请先启动宿主机 VPN(clash/v2ray 等监听 %s)。",
            proxy_url, type(exc).__name__, exc, proxy_url,
        )
        return False


async def _probe_proxy_reachable_async(proxy_url: str) -> bool:
    """异步包装:在线程池里跑 TCP 探活,避免阻塞事件循环。"""
    return await asyncio.to_thread(_probe_proxy_reachable, proxy_url)


async def _is_proxy_reachable(proxy_url: str) -> bool:
    """带 TTL 缓存的代理可达性查询。

    缓存命中直接返回;过期则重新探活(在线程池中执行,1.5s 超时)。
    """
    global _PROXY_PROBE_CACHE
    now = time.monotonic()
    if _PROXY_PROBE_CACHE is not None:
        reachable, expire_at = _PROXY_PROBE_CACHE
        if now < expire_at:
            return reachable
    # 重新探活
    reachable = await _probe_proxy_reachable_async(proxy_url)
    _PROXY_PROBE_CACHE = (reachable, now + _PROXY_PROBE_TTL_SEC)
    return reachable


def reset_proxy_probe_cache() -> None:
    """重置代理探活缓存。

    用于:
    - 测试场景中模拟 VPN 启停;
    - 用户在 admin 后台手动改了代理配置后强制重探。
    """
    global _PROXY_PROBE_CACHE
    _PROXY_PROBE_CACHE = None


async def apply_proxy(config: dict[str, Any]) -> dict[str, Any]:
    """向 ccxt 配置字典注入交易所代理配置(就地修改并返回同一字典)。

    Args:
        config: ccxt 实例的配置字典,调用方已填入 apiKey/secret/timeout 等字段。

    Returns:
        同一字典(注入代理字段后),便于链式调用。

    行为:
        - 始终开启 ``aiohttp_trust_env=True``(让 ccxt 自动读取 HTTPS_PROXY 环境变量);
        - 当 ``settings.exchange_https_proxy`` 非空且**代理可达**时,显式注入
          ``aiohttp_proxy`` + ``proxies``(优先级高于环境变量,用于国内本地开发走 VPN);
        - 代理不可达(VPN 未启动)时跳过注入,回退直连 + 记 WARNING,避免请求全部失败;
        - 海外部署 ``exchange_https_proxy`` 留空,仅依赖 ``aiohttp_trust_env`` 自动读环境变量(也留空)。

    来源:参考文档库/ccxt-proxy.md(如有);依据 ccxt 官方文档
    https://docs.ccxt.com/#/en/manual/manual#aiohttp-asyncio-proxy
    (aiohttp_trust_env=True 让底层 ClientSession 读 env,
    aiohttp_proxy 字段优先级高于 env)。
    """
    config["aiohttp_trust_env"] = True
    https_proxy = settings.exchange_https_proxy or None
    if https_proxy:
        if await _is_proxy_reachable(https_proxy):
            config["aiohttp_proxy"] = https_proxy
            config["proxies"] = {"http": https_proxy, "https": https_proxy}
        # 代理不可达:跳过注入,回退直连(已由 _probe_proxy_reachable 记 WARNING)
    return config


# 兼容旧同步调用方:若调用方未用 await,降级为同步探活(首次可能阻塞事件循环 1.5s,
# 但仅一次,后续命中缓存;权衡:保证旧代码不报错 vs 阻塞一次)。
def apply_proxy_sync(config: dict[str, Any]) -> dict[str, Any]:
    """``apply_proxy`` 的同步版本(供不能 await 的旧调用方使用)。

    注意:首次调用会做一次同步 TCP 探活(最多 1.5s),建议优先使用异步 ``apply_proxy``。
    """
    config["aiohttp_trust_env"] = True
    https_proxy = settings.exchange_https_proxy or None
    if https_proxy:
        global _PROXY_PROBE_CACHE
        now = time.monotonic()
        if _PROXY_PROBE_CACHE is None or now >= _PROXY_PROBE_CACHE[1]:
            reachable = _probe_proxy_reachable(https_proxy)
            _PROXY_PROBE_CACHE = (reachable, now + _PROXY_PROBE_TTL_SEC)
        else:
            reachable = _PROXY_PROBE_CACHE[0]
        if reachable:
            config["aiohttp_proxy"] = https_proxy
            config["proxies"] = {"http": https_proxy, "https": https_proxy}
    return config


__all__ = ["apply_proxy", "apply_proxy_sync", "reset_proxy_probe_cache"]
