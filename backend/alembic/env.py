"""Alembic 运行环境(QF-P4-1)。

设计要点:
- **async 兼容**:项目数据库驱动是 asyncpg(``postgresql+asyncpg://``),
  alembic 1.13+ 支持 async 迁移:用 ``async_engine_from_config`` 创建 AsyncEngine,
  在 ``connection.run_sync(do_migrations)`` 中执行同步迁移逻辑。
  无需新增 psycopg2/psycopg 依赖(容器内未装)。
- **URL 注入**:alembic.ini 的 sqlalchemy.url 留空,运行时从
  ``common.config.settings.database_url`` 注入,避免明文凭证进仓库。
- **target_metadata**:``common.models.Base.metadata`` —— 所有 ORM 表的元数据,
  支持 ``alembic revision --autogenerate`` 对比模型与 DB 差异生成迁移。
- **离线 / 在线两种模式**:offline 生成 SQL 脚本(不连 DB);online 直接执行迁移。
  项目实际只用 online 模式(docker-compose 启动钩子 + main.py lifespan 调用)。

幂等保证:初始迁移 0001 用 ``Base.metadata.create_all``(只补建缺失表,不触碰已有);
后续增量迁移应保持幂等(已运行的库再 upgrade head 不报错)。
"""

from __future__ import annotations

import asyncio
import logging
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

# prepend_sys_path = . (alembic.ini 配置)已把 /app 加入 sys.path,
# 此处可直接 import common.* (容器内 cwd=/app,本地宿主 cwd=backend/)。
from common.config import settings
from common.models import Base

# alembic.ini 中的日志配置
config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# target_metadata 是 autogenerate 的对比基准
target_metadata = Base.metadata

# 从 settings 注入数据库 URL(覆盖 alembic.ini 中留空的 sqlalchemy.url)
config.set_main_option("sqlalchemy.url", settings.database_url)

logger = logging.getLogger("alembic.env")


def run_migrations_offline() -> None:
    """离线模式:仅生成 SQL 脚本,不连 DB。

    用 ``url`` 配置渲染迁移为 SQL 文本,适用于 CI 生成迁移 SQL 审计 / DBA 手动执行。
    项目当前未使用(均走 online),但保留以支持未来 CI 审计场景。
    """
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        compare_server_default=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def do_migrations(connection: Connection) -> None:
    """同步迁移执行体(在 run_sync 回调中运行)。"""
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        compare_server_default=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    """在线模式(async):用 asyncpg 引擎执行迁移。

    alembic 1.13+ 推荐的 async 模式:
    1. ``async_engine_from_config`` 创建 AsyncEngine;
    2. ``engine.connect()`` 拿到 AsyncConnection;
    3. ``connection.run_sync(do_migrations)`` 在同步上下文执行 alembic 迁移逻辑
       (alembic 内部仍是同步 API,run_sync 把其包装到 async 事件循环中)。
    """
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    async with connectable.connect() as connection:
        await connection.run_sync(do_migrations)

    await connectable.dispose()


def run_migrations_online() -> None:
    """在线模式入口:在事件循环中跑 async 迁移。"""
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
