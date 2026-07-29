"""QF-P2-4 OAuth 第三方登录路由(挂载在 /api/auth/oauth 前缀)。

端点:
- GET  /api/auth/oauth/providers            — 列出已启用的 provider(登录页渲染按钮)
- GET  /api/auth/oauth/{provider}/login     — 生成 state + 302 跳转到 provider 授权页
- GET  /api/auth/oauth/{provider}/callback  — 处理回调:换 token → 拉 userinfo → 登录/创建 → 跳前端

回调成功后,后端把 access_token + refresh_token 拼到前端 ``/oauth/callback`` 页面的 query 参数,
前端存储 token 后跳转首页(与 /login 流程一致)。

错误处理:
- provider 未配置 / state 校验失败 / token 交换失败 → 302 跳前端 ``/oauth/callback?error=...``
- 前端 ``/oauth/callback`` 页展示错误信息 + 返回登录页按钮
"""
from __future__ import annotations

import logging
import urllib.parse

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from common.config import settings
from common.db import get_db
from saas import oauth_service

logger = logging.getLogger(__name__)

oauth_router = APIRouter()


@oauth_router.get("/providers")
async def list_oauth_providers() -> dict:
    """列出已配置的 OAuth provider(登录页调本端点渲染按钮)。

    返回:``{"providers": [{"provider": "google", "name": "Google", "enabled": true}, ...]}``
    仅返回 client_id + client_secret 均非空的 provider;未配置的 provider 不在列表中。
    """
    return {"providers": oauth_service.list_enabled_providers()}


@oauth_router.get("/{provider}/login")
async def oauth_login(
    provider: str,
    session: AsyncSession = Depends(get_db),
) -> RedirectResponse:
    """生成 state + 重定向到 provider 授权页。

    流程:
    1. 校验 provider 已配置(client_id + secret 非空),否则 400
    2. 生成 state(32 字节 hex + Redis 5min TTL + 单次使用)
    3. 构造授权 URL + 302 跳转
    """
    runtime = oauth_service._get_provider_runtime_config(provider)
    if runtime is None:
        raise HTTPException(
            status_code=400,
            detail=f"OAuth provider 未配置或不存在: {provider}",
        )

    state = await oauth_service._generate_state(session, provider)
    auth_url = oauth_service.build_authorization_url(
        provider, runtime.redirect_uri, state,
    )
    return RedirectResponse(url=auth_url, status_code=302)


@oauth_router.get("/{provider}/callback")
async def oauth_callback(
    provider: str,
    request: Request,
    session: AsyncSession = Depends(get_db),
) -> RedirectResponse:
    """OAuth 回调:换 token → 拉 userinfo → 登录/创建 → 跳前端。

    回调参数(各 provider 一致):
    - code:授权码(成功时)
    - state:CSRF token(必须与 login 时一致)
    - error:provider 拒绝授权时返回(user 点取消)

    成功:302 跳 ``{FRONTEND_URL}/oauth/callback?access_token=...&refresh_token=...``
    失败:302 跳 ``{FRONTEND_URL}/oauth/callback?error=...&provider=...``
    """
    # Apple 用 POST(form_post response_mode),其他 provider 用 GET
    if request.method == "POST":
        params = await request.form()
        code = params.get("code", "")
        state = params.get("state", "")
        error = params.get("error", "")
    else:
        params = request.query_params
        code = params.get("code", "")
        state = params.get("state", "")
        error = params.get("error", "")

    frontend_callback = f"{_frontend_base_url()}/oauth/callback"

    # 1. provider 拒绝授权(user 点取消)
    if error:
        redirect_url = f"{frontend_callback}?error={urllib.parse.quote(error)}&provider={provider}"
        return RedirectResponse(url=redirect_url, status_code=302)

    # 2. 缺 code / state
    if not code or not state:
        redirect_url = f"{frontend_callback}?error=missing_params&provider={provider}"
        return RedirectResponse(url=redirect_url, status_code=302)

    # 3. 校验 state(CSRF + 单次使用)
    verified_provider = await oauth_service._consume_state(session, state)
    if verified_provider is None:
        redirect_url = f"{frontend_callback}?error=invalid_state&provider={provider}"
        return RedirectResponse(url=redirect_url, status_code=302)
    if verified_provider != provider:
        redirect_url = f"{frontend_callback}?error=state_provider_mismatch&provider={provider}"
        return RedirectResponse(url=redirect_url, status_code=302)

    # 4. 拿 runtime 配置(再次校验,防 provider 在 login 后被禁用)
    runtime = oauth_service._get_provider_runtime_config(provider)
    if runtime is None:
        redirect_url = f"{frontend_callback}?error=provider_disabled&provider={provider}"
        return RedirectResponse(url=redirect_url, status_code=302)

    # 5. 换 token
    try:
        token_data = await oauth_service.exchange_code_for_token(
            provider, code, runtime.redirect_uri, runtime,
        )
    except ValueError as exc:
        logger.warning("OAuth %s token 交换失败: %s", provider, exc)
        redirect_url = f"{frontend_callback}?error=token_exchange_failed&provider={provider}&detail={urllib.parse.quote(str(exc))}"
        return RedirectResponse(url=redirect_url, status_code=302)

    # 6. 拉 userinfo
    try:
        userinfo = await oauth_service.fetch_userinfo(provider, token_data, runtime)
    except ValueError as exc:
        logger.warning("OAuth %s userinfo 失败: %s", provider, exc)
        redirect_url = f"{frontend_callback}?error=userinfo_failed&provider={provider}&detail={urllib.parse.quote(str(exc))}"
        return RedirectResponse(url=redirect_url, status_code=302)

    # 7. 查找/创建用户 + 签发 token
    try:
        result = await oauth_service.find_or_create_user_from_oauth(session, provider, userinfo)
    except Exception as exc:  # noqa: BLE001
        logger.exception("OAuth %s 用户创建/登录失败: %s", provider, exc)
        redirect_url = f"{frontend_callback}?error=user_create_failed&provider={provider}&detail={urllib.parse.quote(str(exc)[:200])}"
        return RedirectResponse(url=redirect_url, status_code=302)

    # 8. 跳前端,把 token 拼到 query 参数
    redirect_url = (
        f"{frontend_callback}"
        f"?access_token={urllib.parse.quote(result.access_token)}"
        f"&refresh_token={urllib.parse.quote(result.refresh_token)}"
        f"&provider={provider}"
        f"&is_new_user={'true' if result.is_new_user else 'false'}"
    )
    return RedirectResponse(url=redirect_url, status_code=302)


def _frontend_base_url() -> str:
    """前端基础 URL(用于 OAuth 回调跳转)。

    优先使用 ``settings.oauth_frontend_base_url``(可由 admin 配置);
    否则从 ``settings.oauth_google_redirect_uri`` 推导(取 scheme://host:port);
    最后回退到 ``http://localhost:3000``(本地开发默认)。
    """
    base = getattr(settings, "oauth_frontend_base_url", "") or ""
    if base:
        return base.rstrip("/")
    # 从 google redirect_uri 推导(google 默认 redirect_uri = http://localhost:3000/oauth/callback/google)
    if settings.oauth_google_redirect_uri:
        parsed = urllib.parse.urlparse(settings.oauth_google_redirect_uri)
        if parsed.scheme and parsed.netloc:
            return f"{parsed.scheme}://{parsed.netloc}"
    return "http://localhost:3000"


__all__ = ["oauth_router"]
