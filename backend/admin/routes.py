"""后台管理端路由聚合点。

QF-P3-3c(2026-07-26):原 3510 行 / 56 端点的 ``admin/routes.py`` 已按资源域拆分到
``admin/routers/`` 目录(12 个子模块 + ``_shared.py`` 共享层)。本文件仅做聚合,
保持 ``from admin.routes import admin_router`` 签名不变。

挂载到 ``/api/v1/admin`` 前缀(由 ``main.py`` 的
``app.include_router(admin_router, prefix="/api/v1/admin", ...)`` 完成),
全部接口需系统管理员鉴权(``require_admin``)。

提供:
- 全局看板(租户 / 交易员 / 交易量 / LLM 调用 / 告警)
- 租户 / 用户 / 交易员跨租户 CRUD + 启用 / 禁用 / 强制停止
- 审计日志全量查询(分页 / 筛选 / 搜索)
- 系统配置(模型 / 交易所 / 风控规则 / 通知模板 / 系统参数)读写
- 批量操作(批量启停 / 删除)
- API Key 管理(38 项,8 大类)
- 套餐模板管理(PlanTemplate)

所有列表接口支持 ``?page=&page_size=&search=&sort=&order=&filter=`` 查询参数,
返回 ``{ items, total, page, page_size }`` 信封。危险操作(删除 / 禁用)需
``?confirm=true`` 二次确认。全部管理操作落库审计日志。
"""

from __future__ import annotations

from fastapi import APIRouter

from admin.routers import (
    audit_logs,
    batch,
    config,
    dashboard,
    keys,
    maintenance,
    notifications,
    plans,
    reconciliation,
    risk_rules,
    service_states,
    strategies_plugins,
    tenants,
    traders,
    users,
)

admin_router = APIRouter()

# 按 14 资源域聚合(无 prefix,原端点路径保持不变)
admin_router.include_router(dashboard.router)
admin_router.include_router(tenants.router)
admin_router.include_router(users.router)
admin_router.include_router(traders.router)
admin_router.include_router(strategies_plugins.router)
admin_router.include_router(notifications.router)
admin_router.include_router(risk_rules.router)
admin_router.include_router(config.router)
admin_router.include_router(keys.router)
admin_router.include_router(audit_logs.router)
admin_router.include_router(batch.router)
admin_router.include_router(plans.router)
# QF-S8-2026:维护清理路由(/api/v1/admin/maintenance/*)
admin_router.include_router(maintenance.router)
# solo-019 S-5(2026-07-26):admin 对账中心路由(/api/v1/admin/reconciliation/*)
admin_router.include_router(reconciliation.router)
# solo-005 S-1(2026-07-27):admin 服务状态机路由(/api/v1/admin/service-states/*)
# 20 个后台服务(飞书/TG IM + 18 其他)的统一状态查询与控制
admin_router.include_router(service_states.router)


__all__ = ["admin_router", "router"]

# 别名:便于 `from admin.routes import router` 形式导入
router = admin_router
