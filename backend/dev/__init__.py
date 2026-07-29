"""开发者专属端点(ASO-3.3)。

为 ``/dev/*`` 前端页面提供后端配套,鉴权统一走 ``require_admin_or_developer``:

- super_admin:跨租户视角(bypass RLS)
- developer:仅本租户(RLS 约束)
- 其余角色:403

与现有模块的关系:
- 插件上传/列表/详情:复用 ``plugins/upload.py`` 已开放的 ``require_admin_or_developer``
  端点(`/api/v1/plugins/upload` / `/submissions` / `/submissions/{id}`),
  developer 在该端点已自动按 ``author_id`` 过滤。
- 审计日志:新增 ``GET /api/v1/dev/audit``,复用 ``AuditLog`` ORM,但 developer
  仅可见本租户(RLS 约束),super_admin 跨租户。
- 决策日志:新增 ``GET /api/v1/dev/decisions``,复用 ``DecisionLog`` ORM。
- 回测:复用 ``/api/v1/backtest/*``,无需新增端点。
"""

from dev.routes import dev_router

__all__ = ["dev_router"]
