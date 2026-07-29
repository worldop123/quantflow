"""越权检测与操作审计。

``AuthorizationChecker`` 提供两类能力:

1. **越权检测**:校验请求方(JWT 中的 ``tid``)与目标资源所属租户一致;
   不一致即判定为跨租户越权访问,记录 WARNING 级 AuditLog 并拒绝。
   AuditLog 模型无独立 level 字段,级别编码在 ``detail["level"]``。
2. **操作审计**:为写操作(下单 / 改配置 / 删交易员 / 删 Key 等)统一落库
   AuditLog,字段含 user_id / tenant_id / action / resource / ip / user_agent /
   timestamp,满足合规全量留存要求。

设计上与现有 RLS 形成纵深防御:RLS 在数据层兜底(零信任),本检查器在应用层
显式拦截并告警,使越权尝试可观测、可追溯。
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from common.models import AuditLog
from common.rls import set_tenant_id

logger = logging.getLogger(__name__)

# 审计级别(AuditLog 无 level 列,编码在 detail["level"])
LEVEL_INFO = "info"
LEVEL_WARNING = "warning"
LEVEL_CRITICAL = "critical"

# 越权告警 action 前缀
ACTION_CROSS_TENANT = "security.cross_tenant_denied"

# 写操作方法集合(用于判断是否需记录操作审计)
WRITE_METHODS: frozenset[str] = frozenset({"POST", "PUT", "PATCH", "DELETE"})


@dataclass
class AuthzDecision:
    """越权检测结果。"""

    allowed: bool
    reason: str = ""


class AuthorizationChecker:
    """越权检测 + 操作审计记录器。

    所有方法均为异步并接收一个 ``AsyncSession``(由调用方或中间件提供事务作用域)。
    审计日志写入需先 ``set_tenant_id`` 进入租户上下文(RLS 要求 INSERT 通过 USING 检查);
    越权场景下目标租户上下文不可用,改用请求方租户上下文写入告警日志。
    """

    async def check_tenant_access(
        self,
        session: AsyncSession,
        *,
        jwt_tenant_id: uuid.UUID | None,
        resource_tenant_id: uuid.UUID | None,
        user_id: uuid.UUID | None,
        action: str,
        resource_type: str,
        resource_id: str | None = None,
        ip: str | None = None,
        user_agent: str | None = None,
    ) -> AuthzDecision:
        """校验请求方租户与资源租户一致,不一致记录越权告警并拒绝。

        Args:
            session: DB 会话(用于写 AuditLog)。
            jwt_tenant_id: JWT 解析出的请求方租户 id(可信)。
            resource_tenant_id: 目标资源所属租户 id(来自路径 / 请求体)。
            user_id: 请求方用户 id。
            action: 触发该校验的业务动作(如 ``trader.testnet_trade``)。
            resource_type / resource_id: 资源类型与标识,用于审计追溯。
            ip / user_agent: 客户端 IP 与 UA。

        Returns:
            ``AuthzDecision``;``allowed=False`` 表示越权,调用方应返回 403。
        """
        # 资源未携带租户标识(如全局资源)或两者一致 -> 放行
        if resource_tenant_id is None:
            return AuthzDecision(allowed=True, reason="资源无租户归属,放行")
        if jwt_tenant_id is None:
            # 已认证请求(无 token 在依赖层已被拦),此处保守拒绝
            await self._record_cross_tenant(
                session,
                jwt_tenant_id=None,
                resource_tenant_id=resource_tenant_id,
                user_id=user_id,
                action=action,
                resource_type=resource_type,
                resource_id=resource_id,
                ip=ip,
                user_agent=user_agent,
                reason="请求方无可信租户上下文",
            )
            return AuthzDecision(allowed=False, reason="请求方无可信租户上下文")

        if jwt_tenant_id == resource_tenant_id:
            return AuthzDecision(allowed=True, reason="租户一致")

        # 跨租户越权:记录 WARNING 告警 + 拒绝
        await self._record_cross_tenant(
            session,
            jwt_tenant_id=jwt_tenant_id,
            resource_tenant_id=resource_tenant_id,
            user_id=user_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            ip=ip,
            user_agent=user_agent,
            reason=f"请求方租户 {jwt_tenant_id} 试图访问租户 {resource_tenant_id} 的资源",
        )
        logger.warning(
            "越权拦截:jwt_tenant=%s resource_tenant=%s action=%s user=%s ip=%s",
            jwt_tenant_id,
            resource_tenant_id,
            action,
            user_id,
            ip,
        )
        return AuthzDecision(
            allowed=False,
            reason=f"无权访问租户 {resource_tenant_id} 的资源",
        )

    async def record_write(
        self,
        session: AsyncSession,
        *,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID | None,
        action: str,
        resource_type: str | None = None,
        resource_id: str | None = None,
        detail: dict[str, Any] | None = None,
        ip: str | None = None,
        user_agent: str | None = None,
        status_code: int | None = None,
    ) -> None:
        """记录一条写操作审计日志(全量留存)。

        在路由处理完成后调用,``status_code`` 与 ``detail`` 用于区分成功 / 失败。
        写入需进入租户上下文(RLS),由本方法内部 ``set_tenant_id`` 完成。
        """
        await set_tenant_id(session, tenant_id)
        entry_detail: dict[str, Any] = dict(detail or {})
        entry_detail.setdefault("level", LEVEL_INFO)
        if user_agent:
            entry_detail["user_agent"] = user_agent
        if status_code is not None:
            entry_detail["status_code"] = status_code
            # 5xx 视为异常,提升告警级别便于检索
            if status_code >= 500:
                entry_detail["level"] = LEVEL_CRITICAL
            elif status_code >= 400:
                entry_detail["level"] = LEVEL_WARNING
        entry_detail["recorded_at"] = datetime.now(tz=timezone.utc).isoformat()

        session.add(
            AuditLog(
                tenant_id=tenant_id,
                user_id=user_id,
                action=action,
                resource_type=resource_type,
                resource_id=resource_id,
                detail=entry_detail,
                ip=ip,
            )
        )
        await session.flush()

    async def _record_cross_tenant(
        self,
        session: AsyncSession,
        *,
        jwt_tenant_id: uuid.UUID | None,
        resource_tenant_id: uuid.UUID,
        user_id: uuid.UUID | None,
        action: str,
        resource_type: str,
        resource_id: str | None,
        ip: str | None,
        user_agent: str | None,
        reason: str,
    ) -> None:
        """记录越权告警 AuditLog。

        越权场景下使用请求方租户上下文写入(若无则旁路 RLS),确保告警可落库。
        """
        # 优先用请求方租户上下文;无则旁路 RLS 写入告警
        if jwt_tenant_id is not None:
            await set_tenant_id(session, jwt_tenant_id)
            log_tenant = jwt_tenant_id
        else:
            from common.rls import bypass_rls

            await bypass_rls(session)
            # 无可信租户时,告警挂在目标租户下便于该租户运维发现
            log_tenant = resource_tenant_id

        detail: dict[str, Any] = {
            "level": LEVEL_WARNING,
            "kind": "cross_tenant_access",
            "jwt_tenant_id": str(jwt_tenant_id) if jwt_tenant_id else None,
            "resource_tenant_id": str(resource_tenant_id),
            "reason": reason,
            "action": action,
            "recorded_at": datetime.now(tz=timezone.utc).isoformat(),
        }
        if user_agent:
            detail["user_agent"] = user_agent

        session.add(
            AuditLog(
                tenant_id=log_tenant,
                user_id=user_id,
                action=ACTION_CROSS_TENANT,
                resource_type=resource_type,
                resource_id=resource_id,
                detail=detail,
                ip=ip,
            )
        )
        await session.flush()


# 全局单例(中间件与路由复用同一 checker)
_authz_checker: AuthorizationChecker | None = None


def get_authz_checker() -> AuthorizationChecker:
    """返回全局 ``AuthorizationChecker`` 单例。"""
    global _authz_checker
    if _authz_checker is None:
        _authz_checker = AuthorizationChecker()
    return _authz_checker


__all__ = [
    "AuthorizationChecker",
    "AuthzDecision",
    "WRITE_METHODS",
    "get_authz_checker",
]
