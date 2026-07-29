"""异步 Redis 客户端单例。

供计费配额计数、限流令牌桶、行情总线(MarketDataBus)、双层缓存等共享使用。

2026-07-26 STAB(solo-017 S-9):修复 /heatmap 500 "Too many connections" 根因。
原 ``Redis.from_url`` 未设置 ``max_connections``,redis-py async 默认连接池上限
2^31(实质无限)。``AllTickersPoller`` 一次 publish 4000+ ticker(并发 20)+ WS
pubsub 订阅 + 双层缓存 + 限流令牌桶 各自取连接,瞬时打开上百条 TCP,触发 Redis
服务端 ``maxclients``(默认 10000)与 Docker bridge 端口耗尽,events 阻塞 →
/health 15s 超时 → 前端"加载卡死" + /heatmap 500。

修复:
- ``max_connections=50``:全局连接池硬上限,超出时协程排队等待空闲连接而非无限新建。
  50 = (publish 并发 5 + WS pubsub + 缓存读写 + 限流计数)的合理上限。
- ``health_check_interval=30``:每 30s 自动 PING 探活,闲置连接被服务端断开后自动重连。
- ``retry_on_timeout=True``:socket_timeout 触发时自动重试 3 次,吸收瞬时抖动。
- ``socket_keepalive=True``:启用 TCP keepalive,防止 NAT/防火墙静默断连。
"""

from __future__ import annotations

from redis.asyncio import Redis
from redis.asyncio.connection import ConnectionPool
from redis.retry import Retry
from redis.backoff import ExponentialBackoff

from common.config import settings

_redis: Redis | None = None

# 2026-07-26 STAB:全局连接池上限(见模块 docstring 推导)。
# 单一 Redis 实例 + 单进程 backend,50 连接覆盖所有并发路径(行情 publish / WS
# pubsub / 双层缓存 / 限流令牌桶 / KeyStore / 持仓聚合)。超出时协程排队等待,
# 而非无限新建连接耗尽 Redis maxclients。
#
# 2026-07-26 CLEAN-13:50 在 /evolution 全量回归测试压力下不够用 —— 测试连开 40 页,
# 每页并发触发 traders/positions/ balances 等多端点 + 后台 AllTickersPoller
# publish 风暴 + WS pubsub,瞬时 50 连接被占满,后续 publish 等不到连接(socket_timeout=5s)
# 抛 ConnectionError "Too many connections" → market_data.bus 日志风暴 + 行情缺口。
# 提到 100:Redis 服务端 maxclients=10000,100 完全安全;实测稳定运行 connected_clients
# 仅 ~40,100 给峰值留 2.5× 余量。
REDIS_MAX_CONNECTIONS = 100


def get_redis() -> Redis:
    """惰性创建并返回全局 Redis 客户端(decode_responses=True,返回 str)。

    使用显式 ``ConnectionPool(max_connections=50)`` 替代默认无限池,
    避免高并发 publish 场景下连接数失控。
    """
    global _redis
    if _redis is None:
        pool = ConnectionPool.from_url(
            settings.redis_url,
            decode_responses=True,
            max_connections=REDIS_MAX_CONNECTIONS,
            socket_timeout=5,
            socket_connect_timeout=5,
            socket_keepalive=True,
            health_check_interval=30,
            retry_on_timeout=True,
            retry=Retry(backoff=ExponentialBackoff(), retries=3),
        )
        _redis = Redis(connection_pool=pool)
    return _redis


async def close_redis() -> None:
    """关闭 Redis 连接(应用停机时调用)。"""
    global _redis
    if _redis is not None:
        await _redis.aclose()
        _redis = None
