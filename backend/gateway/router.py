"""API Gateway:聚合各子服务路由并挂载到统一前缀。

- /api/auth/*         认证(注册/登录/刷新/me)
- /api/auth/oauth/*   OAuth 第三方登录(QF-P2-4:providers/{provider}/login/{provider}/callback)
- /api/billing/*      计费与配额
- /api/keys/*         API Key 托管
- /api/user/*         用户自定义配置(模型 Key / 交易偏好 / 策略参数 / 通知偏好)
- /api/v1/traders/*   执行层(testnet 下单 / 订单 / 持仓 / 对账 / 交易员状态)
- /api/v1/orders      顶层订单聚合(跨交易员,租户级,供概览页)
"""

from __future__ import annotations

from fastapi import APIRouter

from execution.execution_routes import execution_router, orders_router
from saas.oauth_routes import oauth_router
from saas.routes import auth_router, billing_router, keys_router, user_config_router

api_router = APIRouter()
api_router.include_router(auth_router, prefix="/api/auth", tags=["auth"])
# QF-P2-4:OAuth 第三方登录路由(providers / {provider}/login / {provider}/callback)
# 挂在 /api/auth/oauth 前缀,与 auth_router 同源(登录相关端点集中)
api_router.include_router(oauth_router, prefix="/api/auth/oauth", tags=["auth-oauth"])
api_router.include_router(billing_router, prefix="/api/billing", tags=["billing"])
api_router.include_router(keys_router, prefix="/api/keys", tags=["api-keys"])
api_router.include_router(user_config_router, prefix="/api/user", tags=["user-config"])
# execution_router 自带 prefix="/api/v1/traders",此处无需重复前缀
api_router.include_router(execution_router)
# orders_router 自带 prefix="/api/v1",提供顶层 /api/v1/orders 跨交易员订单聚合
api_router.include_router(orders_router)
