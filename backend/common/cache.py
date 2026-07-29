"""统一双层缓存:本地 LRU(进程内)+ Redis(跨进程共享)。

设计目标:降低热路径对 DB / 远程的重复查询延迟,减少 Redis 往返。

层级与读写策略:
- **L1 本地 LRU**:进程内 ``OrderedDict``,容量与每条 TTL 可配;单进程内命中即返回,
  避免每次都打 Redis(尤其风控配置 / 热数据 ticker)。
- **L2 Redis**:跨进程共享,``get_redis()`` 单例;TTL 由调用方指定。
- 读: L1 命中 -> 返回;L1 未命中 -> 查 L2,L2 命中回填 L1 再返回;两者都未命中返回
  默认值 / 触发 loader。
- 写: 同时写 L1 + L2(均失败安全,任一失败仅记日志不抛错)。
- 删: 同时删 L1 + L2。

线程 / 协程安全:L1 用 asyncio.Lock 保护(单事件循环内足够);L2 由 redis 客户端保证。
所有 L2 异常被捕获,L1 仍可独立工作——即使 Redis 宕机,本地缓存仍提供降级服务。
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections import OrderedDict
from typing import Any, Awaitable, Callable

from common.redis_client import get_redis

logger = logging.getLogger(__name__)

# 默认本地 LRU 容量(条目数)
DEFAULT_LOCAL_MAXSIZE: int = 1024
# 默认本地条目 TTL(秒);0 表示不过期(仅受容量淘汰)
DEFAULT_LOCAL_TTL_SEC: float = 30.0
# 默认 Redis TTL(秒)
DEFAULT_REDIS_TTL_SEC: int = 60


class _LocalLRU:
    """进程内 TTL + LRU 缓存(基于 OrderedDict)。

    LRU 淘汰:容量超限弹出最久未访问;TTL 淘汰:读取时惰性清理过期项。
    单事件循环内通过 asyncio.Lock 串行化写,保证 OrderedDict 一致性。
    """

    def __init__(self, maxsize: int = DEFAULT_LOCAL_MAXSIZE) -> None:
        self._maxsize = max(1, maxsize)
        self._store: OrderedDict[str, tuple[float, Any]] = OrderedDict()
        self._lock = asyncio.Lock()

    async def get(self, key: str) -> tuple[bool, Any]:
        """返回 (hit, value);过期或不存在时 hit=False。"""
        now = time.monotonic()
        async with self._lock:
            entry = self._store.get(key)
            if entry is None:
                return False, None
            expire_at, value = entry
            if expire_at and now > expire_at:
                # 惰性过期淘汰
                self._store.pop(key, None)
                return False, None
            # 命中:移到末尾(MRU)
            self._store.move_to_end(key)
            return True, value

    async def set(self, key: str, value: Any, ttl_sec: float) -> None:
        """写入并设置 TTL(ttl_sec<=0 表示不过期,仅受容量淘汰)。"""
        now = time.monotonic()
        expire_at = (now + ttl_sec) if ttl_sec and ttl_sec > 0 else 0.0
        async with self._lock:
            self._store[key] = (expire_at, value)
            self._store.move_to_end(key)
            while len(self._store) > self._maxsize:
                # 弹出最久未访问(头部)
                self._store.popitem(last=False)

    async def delete(self, key: str) -> None:
        async with self._lock:
            self._store.pop(key, None)

    async def clear(self) -> None:
        async with self._lock:
            self._store.clear()


class DualLayerCache:
    """Redis + 本地 LRU 双层缓存。

    Args:
        prefix: Redis key 前缀(避免命名冲突,如 "risk:config")。
        local_maxsize: 本地 LRU 容量。
        local_ttl_sec: 本地条目 TTL(默认 30s;短于 Redis TTL 以保证最终一致性)。
        redis_ttl_sec: Redis 条目 TTL(默认 60s)。

    用法::

        cache = DualLayerCache("risk:config", local_ttl_sec=10, redis_ttl_sec=60)
        cfg = await cache.get_or_load("tenant-123", load_fn)
    """

    def __init__(
        self,
        prefix: str,
        local_maxsize: int = DEFAULT_LOCAL_MAXSIZE,
        local_ttl_sec: float = DEFAULT_LOCAL_TTL_SEC,
        redis_ttl_sec: int = DEFAULT_REDIS_TTL_SEC,
    ) -> None:
        self._prefix = prefix or "cache"
        self._local = _LocalLRU(maxsize=local_maxsize)
        self._local_ttl = float(local_ttl_sec)
        self._redis_ttl = int(redis_ttl_sec)
        # Redis 客户端惰性获取(避免构造时连接)
        self._redis = get_redis()

    def _redis_key(self, key: str) -> str:
        return f"{self._prefix}:{key}"

    # ---- 读 ----

    async def get(self, key: str) -> Any:
        """读取:L1 -> L2;未命中返回 None。

        L2 命中时回填 L1。Redis 异常时仅记日志,返回 None(L1 仍可独立服务)。
        """
        hit, value = await self._local.get(key)
        if hit:
            return value
        # L1 未命中,查 L2
        try:
            raw = await self._redis.get(self._redis_key(key))
        except Exception as exc:  # noqa: BLE001 - Redis 故障不阻断
            logger.debug("[cache] Redis 读失败 prefix=%s key=%s: %s", self._prefix, key, exc)
            return None
        if raw is None:
            return None
        # 回填 L1(失败安全)
        try:
            await self._local.set(key, raw, self._local_ttl)
        except Exception:  # noqa: BLE001
            pass
        return raw

    async def get_or_load(
        self,
        key: str,
        loader: Callable[[], Awaitable[Any]],
    ) -> Any:
        """读取缓存;未命中时调用 ``loader`` 加载,并写回 L1+L2。

        适用场景:风控配置 / 行情热数据等"读多写少 + 可承受短时不一致"的数据。
        loader 抛错时不写缓存,异常向上传播(由调用方决定降级)。
        """
        cached = await self.get(key)
        if cached is not None:
            return cached
        value = await loader()
        await self.set(key, value)
        return value

    # ---- 写 ----

    async def set(self, key: str, value: Any, redis_ttl_sec: int | None = None) -> None:
        """双写 L1 + L2。

        - L1 永远写字符串 / 任意可序列化对象(本地内存,直接存);
        - L2 写入需为可序列化字符串(调用方传入 str / JSON);若 value 非 str,
          本地存原值,Redis 仍尝试存(可能被 redis 客户端拒绝,仅记日志)。
        - redis_ttl_sec 可覆盖实例默认 TTL。
        """
        ttl = int(redis_ttl_sec) if redis_ttl_sec is not None else self._redis_ttl
        # L1
        try:
            await self._local.set(key, value, self._local_ttl)
        except Exception:  # noqa: BLE001
            pass
        # L2
        try:
            await self._redis.set(self._redis_key(key), value, ex=ttl)
        except Exception as exc:  # noqa: BLE001 - Redis 故障不阻断 L1
            logger.debug("[cache] Redis 写失败 prefix=%s key=%s: %s", self._prefix, key, exc)

    # ---- 删 ----

    async def delete(self, key: str) -> None:
        """双删 L1 + L2(配置变更时调用,保证一致性)。"""
        try:
            await self._local.delete(key)
        except Exception:  # noqa: BLE001
            pass
        try:
            await self._redis.delete(self._redis_key(key))
        except Exception as exc:  # noqa: BLE001
            logger.debug("[cache] Redis 删失败 prefix=%s key=%s: %s", self._prefix, key, exc)

    async def clear_local(self) -> None:
        """清空本地 L1(不清 L2);用于本地缓存失效场景。"""
        await self._local.clear()


def stable_key(*parts: Any) -> str:
    """构造稳定的缓存 key(对多部分参数做 sha256 摘要,避免过长 / 特殊字符)。

    用法::

        key = stable_key(tenant_id, trader_id, "config")
    """
    raw = "|".join(str(p) for p in parts if p is not None)
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    # 截断到 32 字符,平衡可读性与唯一性
    return digest[:32]


__all__ = [
    "DualLayerCache",
    "stable_key",
    "DEFAULT_LOCAL_MAXSIZE",
    "DEFAULT_LOCAL_TTL_SEC",
    "DEFAULT_REDIS_TTL_SEC",
]
