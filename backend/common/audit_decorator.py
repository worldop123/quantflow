"""审计日志装饰器(ASO-4.5:操作审计增强)。

提供 ``@audited`` 装饰器,在端点成功执行后自动写入审计日志 + 提交事务,
统一审计写入模式,消除 28+ 处 ``_write_admin_audit`` + ``session.commit()`` 样板。

设计要点:
- 装饰器从端点 kwargs 提取 ``admin`` / ``session`` / ``request``(FastAPI 依赖注入);
- 端点只做业务逻辑(修改 ORM 对象),**不再调用** ``session.commit()`` —— 由装饰器统一提交;
- 端点抛异常时装饰器不写审计日志、不提交(事务随 session 生命周期回滚);
- ``resource_id_param`` 指定路径参数名(如 ``tenant_id``),装饰器自动 ``str()`` 提取;
- ``detail_from_result`` 可选回调,从端点返回值 + kwargs 构造 detail dict;
- ``capture_before_after`` 模式:对于 update 操作,可在端点内将 before/after 通过
  ``request.state`` 传递(键 ``audit_before`` / ``audit_after``),装饰器自动读取并
  调用 ``build_audit_detail`` 构造 diff(与 ``_write_admin_audit`` 完全兼容)。

迁移策略:
- 新端点直接用 ``@audited``;
- 旧端点逐步迁移:删除 ``await _write_admin_audit(...)`` + ``await session.commit()``,
  加上 ``@audited(action=..., resource_type=..., resource_id_param=...)``;
- 复杂端点(如 config.update 含多 key 变更 + 自定义 before/after)可继续用
  ``_write_admin_audit`` 手动写,装饰器为可选增强,不强制全量迁移。

与现有 ``_write_admin_audit`` 的关系:
- 装饰器内部调用 ``_write_admin_audit``,保持 detail 结构一致(before/after/summary);
- 装饰器只是「语法糖 + 自动提交」,不改变审计日志的数据模型与查询接口。
"""

from __future__ import annotations

import functools
import logging
from typing import Any, Awaitable, Callable, TypeVar

from sqlalchemy.ext.asyncio import AsyncSession

from common.audit import build_audit_detail
from common.models import AuditLog

logger = logging.getLogger(__name__)

T = TypeVar("T")


def audited(
    action: str,
    resource_type: str | None = None,
    resource_id_param: str | None = None,
    detail_from_result: Callable[[Any, dict[str, Any]], dict[str, Any]] | None = None,
    capture_before_after: bool = False,
) -> Callable[[Callable[..., Awaitable[T]]], Callable[..., Awaitable[T]]]:
    """装饰器:端点成功后自动写审计日志 + 提交事务。

    Args:
        action: 审计动作名(如 ``"tenant.enable"`` / ``"user.update"``)。
        resource_type: 资源类型(如 ``"tenant"`` / ``"user"``),可为 None。
        resource_id_param: 路径参数名(如 ``"tenant_id"``),装饰器从 kwargs 提取并 ``str()``。
            为 None 时不记录 resource_id(适用于批量 / 列表操作)。
        detail_from_result: 可选回调 ``(result, kwargs) -> dict``。
            用于从端点返回值构造 detail(如 ``lambda r, kw: {"name": r["name"]}``)。
            未提供时 detail 为空 dict。
        capture_before_after: 若 True,装饰器从 ``request.state.audit_before`` /
            ``request.state.audit_after`` 读取快照,调用 ``build_audit_detail`` 构造
            含 before/after/summary 的 detail(适用于 update 操作)。
            端点需在执行过程中设置这两个 state(见 ``set_audit_snapshot`` 辅助函数)。

    用法示例::

        @admin_router.post("/tenants/{tenant_id}/enable")
        @audited(action="tenant.enable", resource_type="tenant", resource_id_param="tenant_id")
        async def enable_tenant(tenant_id, request, admin, session):
            # 业务逻辑(修改 ORM 对象)
            sub.is_active = True
            # 不调用 session.commit() —— 装饰器统一提交
            return {"id": str(tenant_id), "status": "active"}

    失败处理:
    - 端点抛 ``HTTPException`` / 任意异常 → 装饰器不写审计、不提交,异常向上抛;
    - 审计日志写入失败 → 记录 ERROR 日志,但仍提交业务事务(审计失败不应阻塞业务)。
    """

    def decorator(func: Callable[..., Awaitable[T]]) -> Callable[..., Awaitable[T]]:
        @functools.wraps(func)
        async def wrapper(*args: Any, **kwargs: Any) -> T:
            # 从 kwargs 提取依赖注入的 admin / session / request
            # FastAPI 依赖注入的参数名固定(与端点签名一致)
            admin = kwargs.get("admin")
            session: AsyncSession | None = kwargs.get("session")
            request = kwargs.get("request")

            # 1) 执行端点业务逻辑(可能抛异常,此时不写审计、不提交)
            result = await func(*args, **kwargs)

            # 2) 端点成功后写审计日志 + 提交
            if admin is not None and session is not None:
                # 提取 resource_id
                resource_id: str | None = None
                if resource_id_param and resource_id_param in kwargs:
                    resource_id = str(kwargs[resource_id_param])

                # 构造 detail
                detail: dict[str, Any] = {}
                if detail_from_result is not None:
                    try:
                        detail = detail_from_result(result, kwargs) or {}
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "audit_decorator: detail_from_result 抛异常,降级为空 detail: %s",
                            exc,
                        )
                        detail = {}

                # 可选:从 request.state 读取端点内设置的额外 detail 字段
                # (适用于 delete 等需要在端点内捕获动态字段的场景,见 set_audit_detail)
                if request is not None:
                    extra_detail = getattr(request.state, "audit_detail", None)
                    if extra_detail and isinstance(extra_detail, dict):
                        detail = {**detail, **extra_detail}

                # 可选:从 request.state 读取 before/after 快照
                if capture_before_after and request is not None:
                    before = getattr(request.state, "audit_before", None)
                    after = getattr(request.state, "audit_after", None)
                    detail = build_audit_detail(
                        before=before, after=after, extra=detail,
                    )

                # ASO-4.5:注入 trace_id 到 detail,便于跨日志/审计/告警串联同一请求链路。
                # trace_id 由 main.py 的 trace_id_middleware 注入到 request.state.trace_id
                # (优先读取客户端 X-Request-ID header,缺失则生成 uuid4 短 ID)。
                if request is not None:
                    trace_id = getattr(request.state, "trace_id", None)
                    if trace_id:
                        detail = {**detail, "trace_id": trace_id}

                # 提取 IP(与 _write_admin_audit 一致)
                ip = None
                if request is not None and getattr(request, "client", None) is not None:
                    ip = request.client.host

                # 写审计日志(同 session,同事务)
                try:
                    session.add(
                        AuditLog(
                            tenant_id=admin.tenant_id,
                            user_id=admin.id,
                            action=f"admin.{action}",
                            resource_type=resource_type,
                            resource_id=resource_id,
                            detail=detail,
                            ip=ip,
                        )
                    )
                except Exception as exc:  # noqa: BLE001
                    # 审计写入失败不阻塞业务提交,仅记录错误
                    logger.error(
                        "audit_decorator: 写入 AuditLog 失败(action=%s, resource_id=%s): %s",
                        action, resource_id, exc,
                    )

                # 提交事务(业务变更 + 审计日志一起提交)
                try:
                    await session.commit()
                except Exception as exc:  # noqa: BLE001
                    logger.error(
                        "audit_decorator: session.commit 失败(action=%s): %s",
                        action, exc,
                    )
                    raise

            return result

        return wrapper

    return decorator


def set_audit_snapshot(
    request: Any,
    *,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
) -> None:
    """辅助函数:在端点内设置 before/after 快照供装饰器读取。

    配合 ``@audited(capture_before_after=True)`` 使用。端点在执行 update 操作时,
    先获取旧数据快照,执行更新后获取新数据快照,然后调用本函数设置到 request.state,
    装饰器会在端点返回后自动读取并构造 diff。

    用法::

        @admin_router.put("/tenants/{tenant_id}")
        @audited(
            action="tenant.update",
            resource_type="tenant",
            resource_id_param="tenant_id",
            capture_before_after=True,
        )
        async def update_tenant(tenant_id, request, admin, session, payload):
            before = await _snapshot_tenant(session, tenant_id)
            # ... 执行更新 ...
            after = await _snapshot_tenant(session, tenant_id)
            set_audit_snapshot(request, before=before, after=after)
            return after

    Args:
        request: FastAPI Request 对象。
        before: 变更前快照 dict。
        after: 变更后快照 dict。
    """
    if before is not None:
        request.state.audit_before = before
    if after is not None:
        request.state.audit_after = after


def set_audit_detail(request: Any, detail: dict[str, Any]) -> None:
    """辅助函数:在端点内设置额外 detail 字段供装饰器读取。

    适用于 delete 等需要在端点内捕获动态字段(如资源名称)的场景。
    端点在删除前捕获字段,调用本函数设置到 request.state,装饰器自动合并到 detail。

    用法::

        @admin_router.delete("/tenants/{tenant_id}")
        @audited(action="tenant.delete", resource_type="tenant", resource_id_param="tenant_id")
        async def delete_tenant(tenant_id, request, admin, session):
            tenant = await session.get(Tenant, tenant_id)
            set_audit_detail(request, {"name": tenant.name})
            await session.delete(tenant)
            return {"id": str(tenant_id), "deleted": True}

    Args:
        request: FastAPI Request 对象。
        detail: 额外 detail 字段 dict(将与 detail_from_result 结果合并)。
    """
    request.state.audit_detail = detail


__all__ = ["audited", "set_audit_snapshot", "set_audit_detail"]
