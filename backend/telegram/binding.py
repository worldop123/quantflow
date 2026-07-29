"""Telegram chat_id ↔ 租户 / 用户绑定管理(对等 feishu/binding.py)。

绑定记录持久化于 ``telegram_bindings`` 表(对等 ``feishu_bindings``),
查询走 Redis 缓存(key: ``telegram:binding:{chat_id}``,TTL 1h),未命中回查 DB。

绑定建立流程:用户在 Telegram 侧向机器人发送 "绑定 <access_token>",webhook
校验 JWT 解出 tenant_id / user_id 后调 ``bind``。未绑定的 chat_id 调用指令会被
拒绝(越权保护)。
"""

from __future__ import annotations

import json
import logging
import uuid

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from common.db import AsyncSessionLocal
from common.models import TelegramBinding
from common.redis_client import get_redis
from common.rls import bypass_rls

logger = logging.getLogger(__name__)

# Redis 绑定缓存 key 前缀与 TTL(对等 feishu,1 小时)
_BINDING_KEY_PREFIX = "telegram:binding:"
_BINDING_TTL_SEC = 3600


class TelegramBindingManager:
    """chat_id ↔ tenant_id / user_id 绑定管理器(单例)。"""

    _instance: TelegramBindingManager | None = None

    @classmethod
    def get_instance(cls) -> TelegramBindingManager:
        """返回全局单例。"""
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    # ---------------- 查询 ----------------

    async def get_tenant(self, chat_id: str) -> tuple[uuid.UUID, uuid.UUID] | None:
        """根据 chat_id 查询绑定的 (tenant_id, user_id)。

        未绑定返回 None(调用方应拒绝指令)。先查 Redis 缓存,未命中回查 DB。
        """
        cache = get_redis()
        key = f"{_BINDING_KEY_PREFIX}{chat_id}"
        try:
            cached = await cache.get(key)
        except Exception as exc:  # noqa: BLE001 - Redis 故障降级到 DB 直查
            logger.warning("读取 Telegram 绑定缓存失败,回查 DB: %s", exc)
            cached = None
        if cached:
            try:
                obj = json.loads(cached)
                return uuid.UUID(obj["tenant_id"]), uuid.UUID(obj["user_id"])
            except (json.JSONDecodeError, KeyError, ValueError):
                logger.warning("Telegram 绑定缓存反序列化失败,回查 DB: %s", chat_id)

        # 回查 DB(绑定表无 RLS 约束场景,旁路 RLS 直查)
        async with AsyncSessionLocal() as session:
            await bypass_rls(session)
            result = await session.execute(
                select(TelegramBinding).where(TelegramBinding.chat_id == chat_id)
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
            logger.debug("回填 Telegram 绑定缓存失败: %s", exc)
        return tenant_id, user_id

    # ---------------- 绑定 ----------------

    async def bind(
        self, chat_id: str, tenant_id: uuid.UUID, user_id: uuid.UUID
    ) -> TelegramBinding:
        """建立 chat_id ↔ tenant_id / user_id 绑定(已存在则更新 user_id)。

        事务内完成,失败抛出异常。
        """
        async with AsyncSessionLocal() as session:
            await bypass_rls(session)
            # upsert 绑定记录(chat_id 唯一)
            stmt = pg_insert(TelegramBinding).values(
                tenant_id=tenant_id,
                user_id=user_id,
                chat_id=chat_id,
            )
            stmt = stmt.on_conflict_do_update(
                index_elements=[TelegramBinding.chat_id],
                set_={"tenant_id": tenant_id, "user_id": user_id},
            )
            await session.execute(stmt)
            # 2026-07-27(solo-003 S-2):绑定即开通通知路由 —— telegram 渠道 address
            # 写入 chat_id 并启用;解绑时对应清空停用(对等 feishu/binding.py)。
            from notifications.preferences import sync_binding_channel

            await sync_binding_channel(session, tenant_id, user_id, "telegram", chat_id)
            await session.commit()

            # 重新查询返回完整记录
            result = await session.execute(
                select(TelegramBinding).where(TelegramBinding.chat_id == chat_id)
            )
            binding = result.scalar_one()

        # 失效缓存,下次查询重新加载
        await self._invalidate(chat_id)
        logger.info(
            "Telegram 绑定已建立: chat_id=%s tenant=%s user=%s",
            chat_id, tenant_id, user_id,
        )
        return binding

    async def unbind(self, chat_id: str) -> bool:
        """解除 chat_id 绑定。返回是否实际删除了记录。"""
        async with AsyncSessionLocal() as session:
            await bypass_rls(session)
            result = await session.execute(
                select(TelegramBinding).where(TelegramBinding.chat_id == chat_id)
            )
            binding = result.scalar_one_or_none()
            if binding is None:
                return False
            user_id = binding.user_id
            tenant_id = binding.tenant_id
            await session.delete(binding)
            # 2026-07-27(solo-003 S-2):解绑同步停用 telegram 通知渠道并清空地址
            from notifications.preferences import sync_binding_channel

            await sync_binding_channel(session, tenant_id, user_id, "telegram", None)
            await session.commit()
        await self._invalidate(chat_id)
        logger.info("Telegram 绑定已解除: chat_id=%s", chat_id)
        return True

    # ---------------- 缓存 ----------------

    async def _invalidate(self, chat_id: str) -> None:
        """失效指定 chat_id 的绑定缓存。"""
        cache = get_redis()
        try:
            await cache.delete(f"{_BINDING_KEY_PREFIX}{chat_id}")
        except Exception as exc:  # noqa: BLE001
            logger.debug("失效 Telegram 绑定缓存失败: %s", exc)


def get_binding_manager() -> TelegramBindingManager:
    """返回全局 TelegramBindingManager 单例。"""
    return TelegramBindingManager.get_instance()


__all__ = ["TelegramBindingManager", "get_binding_manager"]
