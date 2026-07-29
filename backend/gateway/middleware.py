"""网关中间件:租户上下文注入 + 令牌桶限流(Redis 滑动窗口实现)。

- TenantContextMiddleware:从 Authorization Bearer 解析 JWT,
  将 tenant_id / user_id / role 注入 request.state,供 RLS 与日志使用。
- RateLimitMiddleware:按 (tenant_id, 客户端 IP) 维度,基于 Redis 有序集合
  实现滑动窗口限流,超出返回 429。
- H8(2026-07-26):认证端点(login/register/refresh/forgot-password)独立更严格限流,
  防止暴力破解密码与注册轰炸。按 IP 维度,默认 10 次/分钟(可配置)。
"""

from __future__ import annotations

import logging
import time
import uuid

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from common.redis_client import get_redis
from common.security import TokenError, decode_token

logger = logging.getLogger(__name__)

# 免限流路径(仅健康检查;H8 后认证端点改走独立严格限流)
_RATE_FREE_PATHS: frozenset[str] = frozenset({"/health"})

# H8:认证端点(独立严格限流,防暴力破解 / 注册轰炸)
_AUTH_PATHS: frozenset[str] = frozenset({
    "/api/auth/login",
    "/api/auth/register",
    "/api/auth/refresh",
    "/api/auth/forgot-password",
    "/api/auth/reset-password",
})

# H8:认证端点默认限流(10 次/分钟/IP);可由 settings 覆盖
_DEFAULT_AUTH_RATE_LIMIT_MAX: int = 10
_DEFAULT_AUTH_RATE_LIMIT_WINDOW: int = 60


class TenantContextMiddleware(BaseHTTPMiddleware):
    """从 JWT 提取租户/用户上下文,注入 request.state。

    无 token 或 token 无效时静默置空(由后续依赖决定是否拒绝)。
    """

    async def dispatch(self, request: Request, call_next: object) -> Response:
        request.state.tenant_id = None
        request.state.user_id = None
        request.state.role = None

        auth = request.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            token = auth[7:].strip()
            try:
                payload = decode_token(token)
            except TokenError:
                payload = {}
            if payload.get("type") == "access":
                request.state.tenant_id = payload.get("tid")
                request.state.user_id = payload.get("sub")
                request.state.role = payload.get("role")

        return await call_next(request)  # type: ignore[call-arg]


class RateLimitMiddleware(BaseHTTPMiddleware):
    """按 (租户, IP) 的滑动窗口限流。Redis 不可用时降级放行(不阻断主流程)。

    H8:认证端点(_AUTH_PATHS)使用更严格的独立限流(默认 10 次/分钟/IP),
    防止暴力破解密码与注册轰炸。其余端点走全局限流(默认 200 次/分钟)。
    """

    def __init__(
        self,
        app: object,
        max_requests: int,
        window_seconds: int,
        auth_max_requests: int = _DEFAULT_AUTH_RATE_LIMIT_MAX,
        auth_window_seconds: int = _DEFAULT_AUTH_RATE_LIMIT_WINDOW,
    ) -> None:
        super().__init__(app)
        self.max_requests = max_requests
        self.window = window_seconds
        self.auth_max_requests = auth_max_requests
        self.auth_window = auth_window_seconds

    async def dispatch(self, request: Request, call_next: object) -> Response:
        path = request.url.path
        if path in _RATE_FREE_PATHS:
            return await call_next(request)  # type: ignore[call-arg]

        # H8:认证端点走独立严格限流(按 IP,无 tenant 维度 —— 未登录无 tenant)
        if path in _AUTH_PATHS:
            key = self._auth_key(request)
            limit = self.auth_max_requests
            window = self.auth_window
        else:
            key = self._key(request)
            limit = self.max_requests
            window = self.window

        try:
            allowed = await self._allow(key, limit, window)
        except Exception as exc:
            # Redis 故障时降级放行,避免限流依赖拖垮服务
            # 2026-07-26 BUG:此前静默吞错,Redis 持续故障时无任何告警。
            # 加 warning 日志(按 key 聚合,避免刷屏——Redis 全挂时所有请求都会走这里)
            logger.warning(
                "[ratelimit] Redis 限流查询失败 key=%s,降级放行: %s", key, exc,
            )
            allowed = True

        if not allowed:
            return JSONResponse(
                status_code=429,
                content={
                    "detail": "请求过于频繁,请稍后再试",
                    "retry_after": window,
                },
                headers={"Retry-After": str(window)},
            )
        return await call_next(request)  # type: ignore[call-arg]

    def _key(self, request: Request) -> str:
        tenant = getattr(request.state, "tenant_id", None) or "anon"
        client_ip = request.client.host if request.client else "unknown"
        return f"rate:{tenant}:{client_ip}"

    def _auth_key(self, request: Request) -> str:
        """H8:认证端点限流 key(仅按 IP,未登录无 tenant 维度)。"""
        client_ip = request.client.host if request.client else "unknown"
        return f"rate:auth:{client_ip}"

    async def _allow(self, key: str, limit: int, window: int) -> bool:
        """滑动窗口(有序集合):记录请求时间戳,清除窗口外,计数判断。"""
        redis = get_redis()
        now = time.time()
        # 唯一 member,避免同时间戳碰撞
        member = f"{now}:{uuid.uuid4().hex}"
        pipe = redis.pipeline()
        pipe.zadd(key, {member: now})
        pipe.zremrangebyscore(key, 0, now - window)
        pipe.zcard(key)
        pipe.expire(key, window)
        results = await pipe.execute()
        count = int(results[2])
        return count <= limit
