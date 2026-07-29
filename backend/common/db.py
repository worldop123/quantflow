"""异步 SQLAlchemy 引擎与会话工厂。

从环境变量读取 DATABASE_URL(asyncpg 驱动),提供 FastAPI 依赖 `get_db`。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from common.config import settings

# 异步引擎:pool_pre_ping 避免使用已断开的连接
# SQL echo 由独立配置 db_echo 控制(2026-07-25 CLEAN-3 B1 修复):
# 原值 ``echo=settings.app_debug`` 在 APP_DEBUG=true 时打印每条 SQL 全文,
# 导致后端日志爆量(3.6MB,99% SQL echo)+ market_receive 延迟 704ms 告警。
# 现默认 db_echo=False(生产 / 开发均关),需要 SQL 调试时 .env 设 DB_ECHO=true。
#
# QF-P4-4:DB 连接池调优。交易 + 行情 + AI 并发下默认 5+10=15 连接不足,
# 频发连接池排队等待(pool timeout)。现 pool_size=10 + max_overflow=20 = 30 连接上限,
# 满足交易/持仓/审计/行情/回测并行;pool_recycle=1800s 主动回收防 PG idle 断连。
engine = create_async_engine(
    settings.database_url,
    echo=settings.db_echo,
    pool_pre_ping=True,
    pool_size=settings.db_pool_size,
    max_overflow=settings.db_max_overflow,
    pool_timeout=settings.db_pool_timeout_sec,
    pool_recycle=settings.db_pool_recycle_sec,
)

# 2026-07-27(solo-006 FIX-11):对账/批量任务专用舱壁引擎(bulkhead 池隔离)。
# OrderReconciler 等对账任务的会话生命周期 = 交易所网络耗时(走 VPN 可达数十秒),
# 与交易核心共池会在对账慢时挤兑主池(2026-07-27 QueuePool 耗尽事故:
# 行情持久化 / LiquidationMonitor / 持仓聚合排队 30s 超时失败)。
# 独立小池后:对账慢只占用舱壁连接,交易/监控/行情主池不受影响。
recon_engine = create_async_engine(
    settings.database_url,
    echo=settings.db_echo,
    pool_pre_ping=True,
    pool_size=settings.recon_pool_size,
    max_overflow=settings.recon_max_overflow,
    pool_timeout=settings.recon_pool_timeout_sec,
    pool_recycle=settings.db_pool_recycle_sec,
)

# 会话工厂:expire_on_commit=False,避免提交后访问属性触发二次查询
AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)

# 对账/批量任务专用会话工厂(绑定舱壁引擎)
ReconSessionLocal = async_sessionmaker(
    bind=recon_engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


def pool_status() -> dict[str, dict[str, int]]:
    """返回两池实时状态(2026-07-27 solo-006 FIX-12 可观测性)。

    字段语义(避免 SQLAlchemy 原生 overflow 负值计数的误读):
    - size:当前池内已建立连接数(含 idle);
    - checkedout:已借出未归还连接数(核心压力指标);
    - capacity:池上限(pool_size + max_overflow);
    - available:还可立即借出的额度(capacity - checkedout),
      接近 0 即应告警(监控轮询 /health/pool)。
    """
    def _snap(eng, pool_size: int, max_overflow: int) -> dict[str, int]:  # type: ignore[no-untyped-def]
        pool = eng.sync_engine.pool
        checkedout = pool.checkedout()
        capacity = pool_size + max_overflow
        return {
            "size": pool.size(),
            "checkedout": checkedout,
            "capacity": capacity,
            "available": capacity - checkedout,
        }

    return {
        "main": _snap(engine, settings.db_pool_size, settings.db_max_overflow),
        "recon": _snap(recon_engine, settings.recon_pool_size, settings.recon_max_overflow),
    }


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI 依赖:提供一个事务作用域内的 AsyncSession。

    正常退出时提交,异常时回滚。

    2026-07-28(3role-e2e):捕获 BaseException 而非 Exception。
    客户端断连/超时触发的是 asyncio.CancelledError(py3.8+ 继承 BaseException),
    旧代码漏捕 → 连接在查询途中被取消却不回滚 → 中毒连接回池,
    下次借出即报 asyncpg "another operation is in progress",
    连锁导致健康检查超时、全库端点卡死(2026-07-28 实测事故)。

    2026-07-28(3role-e2e S-7):rollback 自身也可能失败(连接在请求途中被 PG 断开,
    pool_pre_ping 只在借出时检查,中途断连无法预防)。rollback 失败会让异常上抛
    成未捕获的 InterfaceError → 500。现用嵌套 try 包裹 rollback,失败则静默丢弃
    连接(session 退出 async with 时会归还池,pool_pre_ping 会在下次借出时丢弃死连接)。
    """
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except BaseException:
            try:
                await session.rollback()
            except Exception:
                # 连接已断,rollback 无意义;丢弃连接让 pool_pre_ping 下次过滤
                pass
            raise
