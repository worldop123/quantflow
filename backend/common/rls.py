"""PostgreSQL Row-Level Security 策略管理。

为所有含 `tenant_id` 的表启用 RLS,策略:
    USING (tenant_id = current_setting('app.tenant_id', true)::uuid)

`current_setting('app.tenant_id', true)` 在未设置时返回 NULL,
`NULL::uuid` 为 NULL,`tenant_id = NULL` 永不为真 → 默认拒绝(零信任)。
"""

from __future__ import annotations

import logging
import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from common.models import TENANT_TABLES

logger = logging.getLogger(__name__)


async def enable_rls(conn: AsyncConnection) -> None:
    """对所有租户表启用并强制 RLS,附加 tenant_isolation 策略。

    幂等:已存在的同名策略先 DROP 再 CREATE。
    容错:单表失败(如表尚未创建)仅告警跳过,不中断其余表对账。
    """
    for table in TENANT_TABLES:
        try:
            # 启用 RLS,并强制(即使表 owner 也受策略约束)
            await conn.execute(text(f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY;'))
            await conn.execute(text(f'ALTER TABLE "{table}" FORCE ROW LEVEL SECURITY;'))
            # 重建租户隔离策略
            await conn.execute(text(f'DROP POLICY IF EXISTS tenant_isolation ON "{table}";'))
            await conn.execute(
                text(
                    f'CREATE POLICY tenant_isolation ON "{table}" '
                    f"USING (tenant_id = current_setting('app.tenant_id', true)::uuid);"
                )
            )
        except Exception as exc:  # noqa: BLE001 - 单表失败跳过,不影响其余表
            logger.warning("RLS 策略下发失败 table=%s(跳过,下次启动重试): %s", table, exc)


async def set_tenant_id(session: AsyncSession, tenant_id: uuid.UUID) -> None:
    """在当前事务设置 app.tenant_id,供 RLS 策略读取。

    使用 SET LOCAL,仅在当前事务生效,事务结束后自动复位。
    """
    await session.execute(
        text("SELECT set_config('app.tenant_id', :tid, true)"),
        {"tid": str(tenant_id)},
    )


async def reset_tenant_id(session: AsyncSession) -> None:
    """清除当前事务的 app.tenant_id(回到零信任默认)。"""
    await session.execute(text("RESET app.tenant_id;"))


async def bypass_rls(session: AsyncSession) -> None:
    """在当前事务关闭行级安全,仅用于鉴权引导(登录按 email 查询等)。

    使用 SET LOCAL,事务结束自动复位。注意:这要求应用 DB 角色具备
    BYPASSRLS 属性或为超级用户(部署期配置);正常业务事务不应调用本函数,
    而应通过 set_tenant_id 在 RLS 约束下访问数据。
    """
    await session.execute(text("SET LOCAL row_security = off;"))
