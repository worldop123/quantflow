"""飞书 open_id ↔ 租户 / 用户绑定管理。

绑定记录持久化于 ``feishu_bindings`` 表(并冗余写 ``users.feishu_open_id``),
查询走 Redis 缓存(key: ``feishu:binding:{open_id}``,TTL 1h),未命中回查 DB。

绑定建立流程:用户在飞书侧发送 "绑定 <access_token>",webhook 校验 JWT 解出
tenant_id / user_id 后调 ``bind``。未绑定的 open_id 调用指令会被拒绝(越权保护)。
"""

from __future__ import annotations

import json
import logging
import uuid

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from common.db import AsyncSessionLocal
from common.models import FeishuBinding, Role, User
from common.redis_client import get_redis
from common.rls import bypass_rls

logger = logging.getLogger(__name__)

# Redis 绑定缓存 key 前缀与 TTL
_BINDING_KEY_PREFIX = "feishu:binding:"
_BINDING_TTL_SEC = 3600


class FeishuBindingManager:
    """open_id ↔ tenant_id / user_id 绑定管理器(单例)。"""

    _instance: FeishuBindingManager | None = None

    @classmethod
    def get_instance(cls) -> FeishuBindingManager:
        """返回全局单例。"""
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    # ---------------- 查询 ----------------

    async def get_tenant(self, open_id: str) -> tuple[uuid.UUID, uuid.UUID] | None:
        """根据 open_id 查询绑定的 (tenant_id, user_id)。

        未绑定返回 None(调用方应拒绝指令)。先查 Redis 缓存,未命中回查 DB。
        """
        cache = get_redis()
        key = f"{_BINDING_KEY_PREFIX}{open_id}"
        try:
            cached = await cache.get(key)
        except Exception as exc:  # noqa: BLE001 - Redis 故障降级到 DB 直查
            logger.warning("读取飞书绑定缓存失败,回查 DB: %s", exc)
            cached = None
        if cached:
            try:
                obj = json.loads(cached)
                return uuid.UUID(obj["tenant_id"]), uuid.UUID(obj["user_id"])
            except (json.JSONDecodeError, KeyError, ValueError):
                logger.warning("飞书绑定缓存反序列化失败,回查 DB: %s", open_id)

        # 回查 DB(绑定表无 RLS 约束场景,旁路 RLS 直查)
        async with AsyncSessionLocal() as session:
            await bypass_rls(session)
            result = await session.execute(
                select(FeishuBinding).where(FeishuBinding.open_id == open_id)
            )
            binding = result.scalar_one_or_none()
        if binding is None:
            return None
        tenant_id, user_id = binding.tenant_id, binding.user_id
        # 回填缓存
        try:
            await cache.set(
                key,
                json.dumps({"tenant_id": str(tenant_id), "user_id": str(user_id)}),
                ex=_BINDING_TTL_SEC,
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("回填飞书绑定缓存失败: %s", exc)
        return tenant_id, user_id

    # ---------------- 首次自动绑定引导 ----------------

    async def count_bindings(self) -> int:
        """返回当前飞书绑定总记录数(用于首次自动绑定判断)。

        当返回 0 时,``autobind_first_admin`` 会将首个发消息用户绑到 super_admin,
        免去用户手动 "绑定 <token>" 的门槛(一次性引导,安全:仅零绑定时触发)。
        """
        async with AsyncSessionLocal() as session:
            await bypass_rls(session)
            result = await session.execute(select(func.count()).select_from(FeishuBinding))
            return int(result.scalar() or 0)

    async def find_first_super_admin(self) -> tuple[uuid.UUID, uuid.UUID] | None:
        """查找首个 super_admin 的 (tenant_id, user_id),用于首次自动绑定。

        按 created_at 升序取第一个 super_admin(通常是最早创建的主账号)。
        """
        async with AsyncSessionLocal() as session:
            await bypass_rls(session)
            result = await session.execute(
                select(User.tenant_id, User.id)
                .where(User.role == Role.super_admin)
                .order_by(User.created_at)
                .limit(1)
            )
            row = result.first()
            if row is None:
                return None
            return uuid.UUID(str(row[0])), uuid.UUID(str(row[1]))

    # ---------------- 绑定 ----------------

    async def bind(
        self, open_id: str, tenant_id: uuid.UUID, user_id: uuid.UUID
    ) -> FeishuBinding:
        """建立 open_id ↔ tenant_id / user_id 绑定(已存在则更新 user_id)。

        同时将 open_id 写入 ``users.feishu_open_id``(便于从用户侧反查)。
        事务内完成,失败抛出异常。
        """
        async with AsyncSessionLocal() as session:
            await bypass_rls(session)
            # upsert 绑定记录(open_id 唯一)
            stmt = pg_insert(FeishuBinding).values(
                tenant_id=tenant_id,
                user_id=user_id,
                open_id=open_id,
            )
            stmt = stmt.on_conflict_do_update(
                index_elements=[FeishuBinding.open_id],
                set_={"tenant_id": tenant_id, "user_id": user_id},
            )
            await session.execute(stmt)

            # 同步 users.feishu_open_id
            await session.execute(
                User.__table__.update()
                .where(User.id == user_id)
                .values(feishu_open_id=open_id)
            )
            # 2026-07-27(solo-003 S-2):绑定即开通通知路由 —— 飞书渠道 address 写入
            # open_id 并启用,用户无需再到通知设置手填;解绑时对应清空停用。
            from notifications.preferences import sync_binding_channel

            await sync_binding_channel(session, tenant_id, user_id, "feishu", open_id)
            await session.commit()

            # 重新查询返回完整记录
            result = await session.execute(
                select(FeishuBinding).where(FeishuBinding.open_id == open_id)
            )
            binding = result.scalar_one()

        # 失效缓存,下次查询重新加载
        await self._invalidate(open_id)
        logger.info("飞书绑定已建立: open_id=%s tenant=%s user=%s", open_id, tenant_id, user_id)
        return binding

    async def unbind(self, open_id: str) -> bool:
        """解除 open_id 绑定。返回是否实际删除了记录。"""
        async with AsyncSessionLocal() as session:
            await bypass_rls(session)
            result = await session.execute(
                select(FeishuBinding).where(FeishuBinding.open_id == open_id)
            )
            binding = result.scalar_one_or_none()
            if binding is None:
                return False
            user_id = binding.user_id
            tenant_id = binding.tenant_id
            await session.delete(binding)
            # 清空 users.feishu_open_id
            await session.execute(
                User.__table__.update()
                .where(User.id == user_id)
                .values(feishu_open_id=None)
            )
            # 2026-07-27(solo-003 S-2):解绑同步停用飞书通知渠道并清空地址
            from notifications.preferences import sync_binding_channel

            await sync_binding_channel(session, tenant_id, user_id, "feishu", None)
            await session.commit()
        await self._invalidate(open_id)
        logger.info("飞书绑定已解除: open_id=%s", open_id)
        return True

    # ---------------- 缓存 ----------------

    async def _invalidate(self, open_id: str) -> None:
        """失效指定 open_id 的绑定缓存。"""
        cache = get_redis()
        try:
            await cache.delete(f"{_BINDING_KEY_PREFIX}{open_id}")
        except Exception as exc:  # noqa: BLE001
            logger.debug("失效飞书绑定缓存失败: %s", exc)


def get_binding_manager() -> FeishuBindingManager:
    """返回全局 FeishuBindingManager 单例。"""
    return FeishuBindingManager.get_instance()


__all__ = ["FeishuBindingManager", "get_binding_manager"]
