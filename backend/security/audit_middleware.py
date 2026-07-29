"""操作审计中间件:自动记录写操作审计 + 请求级越权早筛。

作为 FastAPI 中间件挂载,与现有 ``TenantContextMiddleware`` / ``RateLimitMiddleware``
协同,提供:

1. **越权早筛**:对路径中显式携带 ``tenant_id`` 的租户级资源
   (``/api/v1/positions/{tenant_id}`` / ``/api/v1/risk/config/{tenant_id}`` /
   ``/api/v1/risk/circuit-breaker/{tenant_id}``)校验 JWT 租户与路径租户一致,
   不一致直接返回 403 并记录越权告警(经 ``AuthorizationChecker``)。
   这是 RLS 之外的应用层早筛,降低无效请求触达数据层。
2. **写操作审计**:对 POST / PUT / PATCH / DELETE 写操作,在响应返回后统一
   落库一条 AuditLog(含 user_id / tenant_id / action / resource / ip /
   user_agent / status_code / timestamp),实现写操作全量留存。

中间件使用独立 DB 会话(``AsyncSessionLocal``)写入审计日志,不干扰路由事务。
鉴权类读路径(GET)与健康检查(/health)不记录审计,避免噪声。
"""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from typing import Any

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from common.db import AsyncSessionLocal
from common.security import TOKEN_TYPE_ACCESS, TokenError, decode_token
from security.authz_checker import WRITE_METHODS, get_authz_checker

logger = logging.getLogger(__name__)

# 免审计路径(健康检查 / 鉴权 / 飞书 webhook)
_AUDIT_FREE_PATHS: frozenset[str] = frozenset(
    {"/health", "/api/auth/login", "/api/auth/register", "/api/auth/refresh"}
)

# 租户级资源路径:捕获路径中的 tenant_id(越权早筛目标)
# M4(2026-07-26):数据驱动的租户作用域前缀清单,便于扩展。
# 覆盖全部在路径中显式携带 tenant_id 的用户侧端点(经全仓搜索确认):
#   - /api/v1/positions/{tenant_id}            (positions/routes.py)
#   - /api/v1/risk/config/{tenant_id}[/apply-profile]  (risk/routes.py)
#   - /api/v1/risk/circuit-breaker/{tenant_id}[/reset] (risk/routes.py)
# 刻意不覆盖的路径:
#   - /api/v1/admin/tenants/{tenant_id}  —— super_admin 跨租户管理端点,
#     require_admin 鉴权 + 审计日志已覆盖,越权早筛会误拒合法跨租户管理操作。
#   - /api/v1/keys  —— tenant_id 在请求体而非路径(RLS 兜底)。
#   - /api/v1/traders/{trader_id}/...  —— trader 归属需 DB 查询,中间件层无法
#     无副作用判定,H9 已在 trader_engine 层补 tenant 过滤,RLS 是最终防线。
_TENANT_SCOPED_PREFIXES: tuple[str, ...] = (
    "positions",
    "risk/config",
    "risk/circuit-breaker",
)
_TENANT_PATH_RE = re.compile(
    r"^/api/v1/(?:" + "|".join(_TENANT_SCOPED_PREFIXES) + r")/"
    r"(?P<tenant_id>[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
)

# UUID 字符串正则
# 注意:此处用非锚定边界匹配(去掉 ^/$),用于在路径中替换任意位置的 UUID 段为 {id}。
# 原版 ^...$ 锚定只在整串是单个 UUID 时替换,导致带 UUID 的多段路径
# (如 /api/v1/traders/{uuid}/testnet-trade)不被替换,action 超出 VARCHAR(64) 上限。
# 另需 _parse_uuid 仍用全串锚定校验,见下方 _UUID_STRICT_RE。
_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)

_UUID_STRICT_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


def _parse_uuid(value: Any) -> uuid.UUID | None:
    """安全解析 UUID,失败返回 None。"""
    if value is None:
        return None
    try:
        return uuid.UUID(str(value))
    except (ValueError, AttributeError):
        return None


def _extract_jwt_context(request: Request) -> tuple[uuid.UUID | None, uuid.UUID | None, str | None]:
    """从 request.state 或 Authorization 头解析 (tenant_id, user_id, role)。

    优先取 TenantContextMiddleware 注入的 state;缺失时回退解析 JWT。
    """
    tenant_id = _parse_uuid(getattr(request.state, "tenant_id", None))
    user_id = _parse_uuid(getattr(request.state, "user_id", None))
    role = getattr(request.state, "role", None)
    if tenant_id is not None:
        return tenant_id, user_id, role

    auth = request.headers.get("Authorization", "")
    if not auth.lower().startswith("bearer "):
        return None, None, None
    token = auth[7:].strip()
    try:
        payload = decode_token(token)
    except TokenError:
        return None, None, None
    if payload.get("type") != TOKEN_TYPE_ACCESS:
        return None, None, None
    return _parse_uuid(payload.get("tid")), _parse_uuid(payload.get("sub")), payload.get("role")


def _client_ip(request: Request) -> str | None:
    """提取客户端 IP(优先 X-Forwarded-For 首段,回退 client.host)。"""
    xff = request.headers.get("x-forwarded-for")
    if xff:
        return xff.split(",")[0].strip()
    return request.client.host if request.client else None


def _action_from_request(method: str, path: str) -> str:
    """从请求方法与路径构造审计 action(如 ``POST /api/keys``)。

    UUID 段统一替换为 ``{id}`` 防泄露资源 id;最终 action 受 ``audit_logs.action``
    列 ``VARCHAR(64)`` 约束,超长尾部以 ``…`` 截断(安全兜底,避免
    ``StringDataRightTruncationError``)。
    """
    cleaned = _UUID_RE.sub("{id}", path)
    action = f"{method} {cleaned}"
    if len(action) > 64:
        action = action[:63] + "…"
    return action


class AuditMiddleware(BaseHTTPMiddleware):
    """写操作审计 + 越权早筛中间件。

    挂载顺序:应位于 ``TenantContextMiddleware`` 之内(请求链路在其后执行),
    以便复用其注入的租户上下文。``main.py`` 中::

        app.add_middleware(AuditMiddleware)        # 内层(后执行)
        app.add_middleware(RateLimitMiddleware, ...)
        app.add_middleware(TenantContextMiddleware)  # 外层(先执行)
        app.add_middleware(CORSMiddleware, ...)
    """

    async def dispatch(self, request: Request, call_next: object) -> Response:
        path = request.url.path
        method = request.method.upper()

        # 免审计路径直接放行
        if path in _AUDIT_FREE_PATHS:
            return await call_next(request)  # type: ignore[call-arg]

        jwt_tenant, user_id, _role = _extract_jwt_context(request)
        ip = _client_ip(request)
        user_agent = request.headers.get("user-agent")

        # 1) 越权早筛:路径携带 tenant_id 时校验一致性
        resource_tenant = self._path_tenant_id(path)
        if resource_tenant is not None and jwt_tenant is not None and resource_tenant != jwt_tenant:
            return await self._deny_cross_tenant(
                request,
                jwt_tenant=jwt_tenant,
                resource_tenant=resource_tenant,
                user_id=user_id,
                ip=ip,
                user_agent=user_agent,
            )

        # 2) 执行下游
        response = await call_next(request)  # type: ignore[call-arg]

        # 3) 写操作审计(仅认证写请求)
        # QF-P4-4:audit 异步落库(fire-and-forget),不阻塞客户端响应。
        # 原 await 阻塞响应返回 5-50ms(DB insert + commit);现 create_task 后台写入,
        # 审计落库失败仅告警不影响业务响应,延迟从 O(DB) 降到 O(1)。
        # 2026-07-26 CLEAN-16:改用 spawn_background 持强引用,防 GC 导致审计记录
        # 静默丢失(此前裸 create_task 弱引用被回收,审计缺口无任何告警)。
        if method in WRITE_METHODS and jwt_tenant is not None:
            from common.background_tasks import spawn_background

            spawn_background(
                self._record_write_audit(
                    request=request,
                    response=response,
                    tenant_id=jwt_tenant,
                    user_id=user_id,
                    ip=ip,
                    user_agent=user_agent,
                ),
                name=f"audit-{method}-{request.url.path}",
            )

        return response

    @staticmethod
    def _path_tenant_id(path: str) -> uuid.UUID | None:
        """从租户级资源路径提取 tenant_id;非租户级路径返回 None。"""
        match = _TENANT_PATH_RE.match(path)
        if match is None:
            return None
        return _parse_uuid(match.group("tenant_id"))

    async def _deny_cross_tenant(
        self,
        request: Request,
        *,
        jwt_tenant: uuid.UUID,
        resource_tenant: uuid.UUID,
        user_id: uuid.UUID | None,
        ip: str | None,
        user_agent: str | None,
    ) -> Response:
        """记录越权告警并返回 403。"""
        action = _action_from_request(request.method, request.url.path)
        checker = get_authz_checker()
        try:
            async with AsyncSessionLocal() as session:
                await checker.check_tenant_access(
                    session,
                    jwt_tenant_id=jwt_tenant,
                    resource_tenant_id=resource_tenant,
                    user_id=user_id,
                    action=action,
                    resource_type="tenant_resource",
                    resource_id=str(resource_tenant),
                    ip=ip,
                    user_agent=user_agent,
                )
                await session.commit()
        except Exception as exc:  # noqa: BLE001 - 审计写入失败不阻断拒绝
            logger.warning("越权告警落库异常(仍拒绝请求): %s", exc)

        return JSONResponse(
            status_code=403,
            content={"detail": "无权访问该租户资源"},
        )

    async def _record_write_audit(
        self,
        *,
        request: Request,
        response: Response,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID | None,
        ip: str | None,
        user_agent: str | None,
    ) -> None:
        """记录写操作审计日志(独立会话,失败仅告警不阻断响应)。"""
        action = _action_from_request(request.method, request.url.path)
        checker = get_authz_checker()
        try:
            async with AsyncSessionLocal() as session:
                await checker.record_write(
                    session,
                    tenant_id=tenant_id,
                    user_id=user_id,
                    action=action,
                    resource_type="api_request",
                    resource_id=None,
                    detail={"path": request.url.path, "method": request.method},
                    ip=ip,
                    user_agent=user_agent,
                    status_code=response.status_code,
                )
                await session.commit()
        except Exception as exc:  # noqa: BLE001 - 审计落库失败不影响业务响应
            logger.warning("写操作审计落库异常: %s path=%s", exc, request.url.path)


__all__ = ["AuditMiddleware"]
