"""SaaS 路由:认证 / 计费 / API Key 托管 / 用户自定义配置。

四个子路由器(不带前缀),由 gateway.router 挂载到各自前缀:
- auth_router         -> /api/auth/*
- billing_router      -> /api/billing/*
- keys_router         -> /api/keys/*
- user_config_router  -> /api/user/*
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from admin.dependencies import is_system_admin
from common.config import settings
from common.db import get_db
from common.errors import sanitize_error_detail
from common.models import ApiKey, Role, Tenant, User
from common.security import (
    TokenError,
    create_access_token,
    create_refresh_token,
    hash_password,
    verify_password,
)
from saas import apikey_service, auth_service, auth_verify_service, billing_service, captcha_service, user_config_service
from saas.dependencies import get_current_tenant, get_current_user, require_role
from saas.kms import decrypt_api_key
from saas.schemas import (
    ApiKeyCreate,
    ApiKeyRead,
    ApiKeyVerifyRequest,
    AvatarUpdate,
    CaptchaConfigRead,
    CaptchaRead,
    ChangeEmailConfirmRequest,
    ChangeEmailRequest,
    DisableTotpRequest,
    ForgotPasswordRequest,
    PasswordChange,
    ProfileRead,
    ProfileUpdate,
    RefreshRequest,
    ResetPasswordRequest,
    SendEmailCodeRequest,
    TenantCreate,
    TenantRead,
    Token,
    TotpConfirmRequest,
    TotpLoginVerifyRequest,
    UsageStats,
    UserConfigUpdateRequest,
    UserLogin,
    UserModelKeySetRequest,
    UserRead,
    VerifyEmailRequest,
)

auth_router = APIRouter()
billing_router = APIRouter()
keys_router = APIRouter()
user_config_router = APIRouter()


# ---------------- 认证 ----------------


@auth_router.post("/register", response_model=TenantRead, status_code=status.HTTP_201_CREATED)
async def register(
    payload: TenantCreate,
    session: AsyncSession = Depends(get_db),
) -> TenantRead:
    """注册租户:创建 tenant + admin + 默认订阅。返回租户信息。

    注意:为保持响应简洁,token 在响应体中省略,注册后请调用 /login 获取。

    QF-P2-5b(solo-018):若 settings.register_email_verification_enabled=True,
    先校验 email_code(通过 /api/auth/send-code?purpose=register 发送),
    失败返回 422(验证码错误或已过期);校验通过后新用户自动标记 email_verified=True。
    register_email_verification_enabled=False 时降级放行(不标记已验证,保留旧行为)。

    F-1(solo-019):若 settings.captcha_enabled=True,叠加图形/算术验证码校验
    (与 email_code 并存),失败返回 400 "验证码错误或已过期"。防脚本批量注册账号。
    """
    # F-1:注册图形/算术验证码校验(与 email_code 并存,防脚本批量注册)
    if settings.captcha_enabled:
        ok = await captcha_service.verify_captcha(payload.captcha_id, payload.captcha_answer)
        if not ok:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="验证码错误或已过期",
            )

    # 注册邮箱验证码校验(开关控制,默认开启)
    email_verified = False
    if settings.register_email_verification_enabled:
        if not payload.email_code:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="请输入邮箱验证码",
            )
        ok, reason = await auth_verify_service.verify_code_purpose(
            payload.admin_email, payload.email_code, "register"
        )
        if not ok:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=reason or "验证码错误或已过期,请重新获取",
            )
        email_verified = True

    try:
        tenant, admin_user, _token = await auth_service.register_tenant(session, payload)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=sanitize_error_detail(exc, context="auth.register"),
        ) from exc

    # 邮箱验证码通过:标记 admin 用户邮箱已验证
    if email_verified and admin_user is not None:
        admin_user.email_verified = True
        await session.commit()

    return TenantRead.model_validate(tenant)


# ---------------- 验证码(QF-P2-5 solo-018)----------------


@auth_router.get("/captcha/config", response_model=CaptchaConfigRead)
async def get_captcha_config() -> CaptchaConfigRead:
    """返回验证码配置(登录/注册页首屏调用,决定渲染哪些校验控件)。

    - login_captcha_enabled:登录是否展示图形/算术验证码(CaptchaWidget)。
    - register_email_verification_enabled:注册是否展示邮箱验证码输入+发送按钮。
    """
    return CaptchaConfigRead(
        enabled=settings.captcha_enabled,
        captcha_type=settings.captcha_type,
        login_captcha_enabled=settings.captcha_enabled,
        register_email_verification_enabled=settings.register_email_verification_enabled,
    )


@auth_router.get("/captcha", response_model=CaptchaRead)
async def get_captcha() -> CaptchaRead:
    """生成验证码(注册页点击刷新或首次加载时调用)。

    返回 captcha_id + svg_base64,前端拼 ``data:image/svg+xml;base64,{svg_base64}``
    直接渲染到 ``<img>``;提交注册时把 captcha_id + answer 一起 POST 回来。

    captcha_enabled=False 时返回 enabled=False 占位,前端据此隐藏控件。
    """
    result = await captcha_service.generate_captcha()
    if result is None:
        # captcha 关闭或 Redis 不可用:返回 enabled=False,前端降级不渲染
        return CaptchaRead(
            captcha_id="", captcha_type=settings.captcha_type, svg_base64="", enabled=False,
        )
    return CaptchaRead(
        captcha_id=result.captcha_id,
        captcha_type=result.captcha_type,
        svg_base64=result.svg_base64,
        enabled=True,
    )


@auth_router.post("/login")
async def login(
    payload: UserLogin,
    response: Response,
    session: AsyncSession = Depends(get_db),
) -> Token | dict:
    """邮箱 + 密码登录,签发 access + refresh token。

    登录成功后双写:响应体返回 JSON token(前端存 localStorage 供 API 调用)+
    Set-Cookie 下发 httpOnly access_token 镜像(供前端 middleware 服务端验签 /admin/*)。
    cookie 与 localStorage 同值同生命周期;登出时双清(见 /logout)。

    QF-P2-5b(solo-018):若 settings.captcha_enabled=True(默认开启),登录需提交
    captcha_id + captcha_answer(图形/算术验证码,通过 /api/auth/captcha 获取)。
    校验失败返回 422;开关关闭时降级放行(适合内网/测试环境)。

    QF-P2-3(2026-07-26):若用户已启用 TOTP 二步验证,密码校验通过后返回
    ``{"require_totp": true, "challenge": ..., "expires_in": 300, "email_masked": ...}``,
    前端跳转 /login/totp 收集 6 位动态码,再调用 /totp/verify 换取正式 token。
    """
    # 登录图形/算术验证码校验(开关控制,默认开启)
    if settings.captcha_enabled:
        ok = await captcha_service.verify_captcha(payload.captcha_id, payload.captcha_answer)
        if not ok:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="验证码错误或已过期,请刷新后重试",
            )

    # H15:已移除调试日志(原 debug.login 泄露 email / 密码长度)
    user = await auth_service.authenticate(session, payload.email, payload.password)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="邮箱或密码错误",
        )
    # QF-P2-3:启用 TOTP 的用户返回 challenge,需二步验证
    challenge_resp = await auth_verify_service.totp_login_challenge(
        session, payload.email
    )
    if challenge_resp is not None:
        return challenge_resp.model_dump()

    token = Token(
        access_token=create_access_token(user.id, user.tenant_id, user.role.value),
        refresh_token=create_refresh_token(user.id, user.tenant_id),
    )
    response.set_cookie(
        key=settings.auth_cookie_name,
        value=token.access_token,
        httponly=True,
        secure=settings.auth_cookie_secure,
        samesite=settings.auth_cookie_samesite,
        max_age=settings.auth_cookie_max_age_sec,
        path="/",
    )
    return token


@auth_router.post("/refresh", response_model=Token)
async def refresh(
    payload: RefreshRequest,
    response: Response,
    session: AsyncSession = Depends(get_db),
) -> Token:
    """用 refresh token 换取新的 access + refresh token。

    刷新成功后同步更新 httpOnly cookie(与 login 双写策略一致),避免 cookie 过期但
    localStorage 仍有效导致 middleware 误拦截(用户 refresh_token 有效却访问不了 /admin)。
    """
    try:
        token = await auth_service.refresh_access_token(session, payload.refresh_token)
    except TokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="refresh token 无效",
        ) from exc
    response.set_cookie(
        key=settings.auth_cookie_name,
        value=token.access_token,
        httponly=True,
        secure=settings.auth_cookie_secure,
        samesite=settings.auth_cookie_samesite,
        max_age=settings.auth_cookie_max_age_sec,
        path="/",
    )
    return token


@auth_router.post("/logout", response_model=dict)
async def logout(
    response: Response,
    request: Request,
) -> dict:
    """登出:撤销当前 token + 清除 httpOnly 鉴权 cookie。

    H7(2026-07-26):从 Authorization 头提取 access token,将其 jti 加入 Redis 黑名单,
    使该 token 立即失效(即使 cookie/localStorage 未清,后续请求也会被 401 拒绝)。
    token 解码失败(过期/无效)时静默跳过撤销,仅清 cookie。

    前端 localStorage 的 access_token / refresh_token 由前端 ``clearTokens()`` 清除;
    本端点负责清服务端 cookie + 撤销当前 token。双清保证:cookie 清后 middleware 立即
    拦截,token 撤销后即便残留也无法使用。
    """
    # H7:提取并撤销当前 token 的 jti
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        raw_token = auth[7:].strip()
        try:
            from common.security import decode_token

            payload = decode_token(raw_token)
            jti = payload.get("jti")
            exp = payload.get("exp")
            if jti and exp:
                from common.security import revoke_token_jti

                await revoke_token_jti(jti, int(exp))
        except Exception:  # noqa: BLE001 - token 过期/无效时静默跳过撤销
            pass
    response.delete_cookie(
        key=settings.auth_cookie_name,
        path="/",
        samesite=settings.auth_cookie_samesite,
    )
    return {"status": "ok"}


@auth_router.get("/me", response_model=UserRead)
async def me(user: User = Depends(get_current_tenant)) -> UserRead:
    """获取当前登录用户。"""
    data = UserRead.model_validate(user)
    # 系统管理员:Role.super_admin 或遗留 admin_emails 白名单(迁移期兼容)
    data.is_system_admin = is_system_admin(user)
    return data


# ---------------- QF-P2-3:邮箱验证码 + 忘记密码 + TOTP 二步验证 ----------------


@auth_router.post("/send-code")
async def send_email_code(
    payload: SendEmailCodeRequest,
    request: Request,
    session: AsyncSession = Depends(get_db),
) -> dict:
    """发送邮箱验证码(register 激活 / reset 忘记密码 共用)。

    - register:注册后激活账户(email_verified=false → true)
    - reset:忘记密码流程,验证码作为重置凭证(防枚举:用户不存在也返回成功)

    频控:同邮箱 60s 内不可重复发送;验证码 5min TTL;5 次错误后销毁防爆破。

    R-5(solo-019):Redis 双维度限流,超限返回 429:
    - 同一 email 60s 内最多 1 次(复用 auth_verify_service 的 vcode lock key 检查)
    - 同一 IP 60s 内最多 5 次(防脚本切换邮箱批量消耗 SMTP 配额)
    """
    # R-5: 限流(双维度:email + IP)
    from common.redis_client import get_redis

    redis = get_redis()
    email = payload.email.lower().strip()
    # 同邮箱 60s 限流:复用 auth_verify_service 的 lock key(仅检查,不设置;
    # 实际锁由 service 内 set(nx=True) 设置,避免重复发码)
    email_lock_key = f"cc:vcode:lock:{payload.purpose}:{email}"
    if await redis.get(email_lock_key) is not None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="请求过于频繁,请稍后再试",
        )
    # 同 IP 60s 最多 5 次(计数器,首次设置 60s 过期)
    client_ip = request.client.host if request.client else "unknown"
    ip_key = f"cc:ratelimit:sendcode:ip:{client_ip}"
    ip_count = await redis.incr(ip_key)
    if ip_count == 1:
        await redis.expire(ip_key, 60)
    if ip_count > 5:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="请求过于频繁,请稍后再试",
        )

    return await auth_verify_service.send_email_code(session, payload)


@auth_router.post("/verify-email")
async def verify_email(
    payload: VerifyEmailRequest,
    session: AsyncSession = Depends(get_db),
) -> dict:
    """校验邮箱验证码并激活账户。"""
    return await auth_verify_service.verify_email_code(session, payload)


@auth_router.post("/forgot-password")
async def forgot_password(
    payload: ForgotPasswordRequest,
    session: AsyncSession = Depends(get_db),
) -> dict:
    """忘记密码:发送重置验证码到邮箱(防枚举:用户不存在也返回 200)。

    F-2(solo-019):若 settings.captcha_enabled=True,需提交 captcha_id + captcha_answer,
    防止脚本批量触发密码重置邮件污染用户邮箱 + 消耗 SMTP 配额。校验失败返回 400。
    """
    # F-2: 忘记密码图形/算术验证码校验(防脚本批量触发重置邮件)
    if settings.captcha_enabled:
        ok = await captcha_service.verify_captcha(payload.captcha_id, payload.captcha_answer)
        if not ok:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="验证码错误或已过期",
            )
    return await auth_verify_service.forgot_password(session, payload)


@auth_router.post("/reset-password")
async def reset_password(
    payload: ResetPasswordRequest,
    session: AsyncSession = Depends(get_db),
) -> dict:
    """重置密码:凭邮箱 + 验证码 + 新密码重置。"""
    return await auth_verify_service.reset_password(session, payload)


@auth_router.post("/totp/verify")
async def totp_login_verify(
    payload: TotpLoginVerifyRequest,
    response: Response,
    session: AsyncSession = Depends(get_db),
) -> Token:
    """TOTP 二步验证:凭 challenge + 6 位动态码换取正式 token。

    流程:用户 /login 密码校验通过 → 后端检测用户启用 TOTP → 返回 challenge
    → 前端跳转 /login/totp → 用户输入动态码 → 调用本端点提交 challenge + code
    → 后端校验 challenge(查 Redis 取 user_id)+ 校验动态码 → 签发 token。

    challenge 5min TTL,单次使用(成功后销毁,防重放)。
    """
    user, msg = await auth_verify_service.totp_login_verify(
        session, payload.challenge, payload.code
    )
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=msg,
        )

    token = Token(
        access_token=create_access_token(user.id, user.tenant_id, user.role.value),
        refresh_token=create_refresh_token(user.id, user.tenant_id),
    )
    response.set_cookie(
        key=settings.auth_cookie_name,
        value=token.access_token,
        httponly=True,
        secure=settings.auth_cookie_secure,
        samesite=settings.auth_cookie_samesite,
        max_age=settings.auth_cookie_max_age_sec,
        path="/",
    )
    return token


# ---------------- 计费 / 配额 ----------------


@billing_router.get("/usage", response_model=UsageStats)
async def usage(
    user: User = Depends(get_current_tenant),
    session: AsyncSession = Depends(get_db),
) -> UsageStats:
    """返回当前租户的用量与配额快照。"""
    try:
        return await billing_service.get_usage_stats(session, user.tenant_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=sanitize_error_detail(exc, context="billing.usage"),
        ) from exc


# ---------------- API Key 托管 ----------------


@keys_router.post("", response_model=ApiKeyRead, status_code=status.HTTP_201_CREATED)
async def create_key(
    payload: ApiKeyCreate,
    user: User = Depends(require_role(Role.tenant_admin, Role.trader)),
    session: AsyncSession = Depends(get_db),
) -> ApiKeyRead:
    """新增交易所 API Key(加密落库,响应仅含脱敏值)。"""
    return await apikey_service.create_api_key(session, user.id, user.tenant_id, payload)


@keys_router.get("", response_model=list[ApiKeyRead])
async def list_keys(
    # 2026-07-28(3role-e2e S-5):补 Role.risk/developer。
    # 期权页/交易员创建页等用 keysApi.list() 渲染交易所选项,旧清单缺 developer
    # → dev 角色打开 /options 即 403(且触发前端降级→后续持仓请求 400 连锁)。
    # 响应本就脱敏(masked_key),只读放开无安全风险。
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.viewer, Role.risk, Role.developer)
    ),
    session: AsyncSession = Depends(get_db),
) -> list[ApiKeyRead]:
    """列出当前租户的全部 API Key(脱敏)。"""
    return await apikey_service.list_api_keys(session, user.tenant_id)


@keys_router.delete("/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_key(
    key_id: uuid.UUID,
    user: User = Depends(require_role(Role.tenant_admin)),
    session: AsyncSession = Depends(get_db),
) -> None:
    """删除指定 API Key(仅租户管理员)。"""
    deleted = await apikey_service.delete_api_key(session, user.tenant_id, key_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API Key 不存在")


@keys_router.post("/verify")
async def verify_key(
    payload: ApiKeyVerifyRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> dict:
    """验证 API Key 有效性(真实调用交易所 API,返回有效性与余额)。

    支持两种模式(向后兼容):
    1. **key_id 模式**(验证已保存 Key):传 ``{key_id}``,从 DB 解密读取明文后验证。
       用于已保存 Key 的「测试」按钮(前端仅有脱敏值,无法发明文)。
    2. **明文模式**(添加表单预校验):传 ``{exchange,key,secret,passphrase,is_testnet}``。
       用于添加 Key 流程,用户在表单中持有明文,提交前/后验证有效性。

    super_admin 可验证任意租户 Key;其余角色仅限本租户。

    H16:请求体改用 ``ApiKeyVerifyRequest`` Pydantic 模型校验(原 payload:dict 无校验)。
    """
    key_id = payload.key_id
    if key_id:
        try:
            obj = await session.get(ApiKey, uuid.UUID(str(key_id)))
        except (ValueError, TypeError):
            return {"valid": False, "permissions": [], "balance": None, "error": "key_id 格式无效"}
        if obj is None or (user.role != Role.super_admin and obj.tenant_id != user.tenant_id):
            return {
                "valid": False,
                "permissions": [],
                "balance": None,
                "error": "API Key 不存在或无权访问",
            }
        plain_key, plain_secret, plain_passphrase = decrypt_api_key(
            obj.encrypted_key, obj.encrypted_secret, obj.encrypted_passphrase
        )
        exchange_val = obj.exchange.value if hasattr(obj.exchange, "value") else str(obj.exchange)
        return await apikey_service.verify_api_key(
            exchange=exchange_val,
            key=plain_key,
            secret=plain_secret,
            passphrase=plain_passphrase,
            is_testnet=obj.is_testnet,
        )
    return await apikey_service.verify_api_key(
        exchange=payload.exchange or "",
        key=payload.key or "",
        secret=payload.secret or "",
        passphrase=payload.passphrase,
        is_testnet=payload.is_testnet,
    )


# ---------------- 用户自定义配置 ----------------


@user_config_router.get("/config")
async def get_user_config_endpoint(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> dict:
    """获取当前用户自定义配置(模型 Key 脱敏,绝不出明文)。"""
    cfg = await user_config_service.get_user_config(session, user.id)
    return user_config_service.to_public_dict(cfg)


@user_config_router.put("/config")
async def update_user_config_endpoint(
    payload: UserConfigUpdateRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> dict:
    """更新当前用户自定义配置(部分更新,仅接受白名单顶层键)。

    请求体示例::
        {
          "trading_preferences": {"default_leverage": 5},
          "strategy_overrides": {"max_positions": 3},
          "notification_preferences": {"channels": ["in_app", "feishu"]},
          "language": "en"
        }

    H17:请求体改用 ``UserConfigUpdateRequest`` Pydantic 模型校验(原 payload:dict 无校验)。
    ``extra="allow"`` 透传未声明键给 service(其内部有白名单过滤)。
    """
    cfg = await user_config_service.update_user_config(
        session, user.id, payload.model_dump(exclude_none=True)
    )
    await session.commit()
    return user_config_service.to_public_dict(cfg)


@user_config_router.post("/model-keys")
async def set_user_model_key_endpoint(
    payload: UserModelKeySetRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> dict:
    """设置当前用户自定义模型 API Key(Fernet 加密落库,响应仅含脱敏值)。

    请求体:``{"provider": "deepseek", "key": "<明文 key>"}``。

    H17:请求体改用 ``UserModelKeySetRequest`` Pydantic 模型校验(provider/key 必填,
    原 payload:dict 无校验,缺失时仅 400 兜底)。
    """
    provider = payload.provider.strip().lower()
    api_key = payload.key
    if not provider:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="provider 不能为空"
        )
    cfg = await user_config_service.set_user_model_key(
        session, user.id, provider, api_key
    )
    await session.commit()
    return user_config_service.to_public_dict(cfg)


@user_config_router.get("/model-keys")
async def list_user_model_keys_endpoint(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> dict:
    """列出当前用户已设置的模型 Key(脱敏,绝不出现明文)。

    响应:``{"model_keys": {"deepseek": "sk-...***", "openai": "sk-...***"}}``。
    """
    cfg = await user_config_service.get_user_config(session, user.id)
    public = user_config_service.to_public_dict(cfg)
    return {"model_keys": public["model_config"].get("model_keys", {})}


# ---------------- 个人资料 / 安全 ----------------


async def _profile_read(session: AsyncSession, user: User) -> ProfileRead:
    """组装 ProfileRead(含租户名 + 头像)。avatar_data(本地上传)优先于 avatar_url(OAuth 外链)。"""
    tenant_name = ""
    tenant_result = await session.execute(select(Tenant).where(Tenant.id == user.tenant_id))
    tenant = tenant_result.scalar_one_or_none()
    if tenant is not None:
        tenant_name = tenant.name
    return ProfileRead(
        id=user.id,
        email=user.email,
        name=getattr(user, "name", "") or "",
        role=user.role,
        language=getattr(user, "language", "zh") or "zh",
        tenant_id=user.tenant_id,
        tenant_name=tenant_name,
        is_active=user.is_active,
        created_at=user.created_at,
        avatar_url=getattr(user, "avatar_data", None) or getattr(user, "avatar_url", None),
    )


@user_config_router.get("/profile", response_model=ProfileRead)
async def get_profile(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> ProfileRead:
    """获取当前用户个人资料(含租户名 + 头像)。"""
    return await _profile_read(session, user)


@user_config_router.put("/profile", response_model=ProfileRead)
async def update_profile(
    payload: ProfileUpdate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> ProfileRead:
    """更新当前用户个人资料(仅允许改显示名;邮箱 / 角色不可自行修改)。"""
    user.name = (payload.name or "").strip()[:128]
    await session.commit()
    return await _profile_read(session, user)


@user_config_router.put("/avatar", response_model=ProfileRead)
async def update_avatar(
    payload: AvatarUpdate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> ProfileRead:
    """上传头像(base64 data URL,真实落库 users.avatar_data)。

    2026-07-28(3role-e2e S-5):替代前端此前调用的不存在端点 PATCH /api/v1/auth/me(404)。
    格式与大小由 AvatarUpdate schema 校验(png/jpeg/webp,≤~3M 字符)。
    """
    user.avatar_data = payload.avatar_data_url
    await session.commit()
    return await _profile_read(session, user)


@user_config_router.put("/password", response_model=dict)
async def change_password(
    payload: PasswordChange,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> dict:
    """修改当前用户密码:校验当前密码 → 设置新密码(bcrypt 重新哈希)。

    新密码不少于 8 位(由 schema 约束)。

    H7(2026-07-26):改密成功后撤销该用户全部已签发 token(通过 Redis
    ``auth:revoked_before:{user_id}`` 标记),旧 access/refresh token 立即失效,
    强制重新登录。当前请求的 token 也会失效,前端需在收到响应后跳转登录页。
    Redis 不可用时降级跳过(旧 token 仍会在自然过期后失效)。
    """
    if not verify_password(payload.current_password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="当前密码不正确",
        )
    if payload.new_password == payload.current_password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="新密码不能与当前密码相同",
        )
    user.hashed_password = hash_password(payload.new_password)
    await session.commit()
    # H7:撤销该用户全部已签发 token
    from common.security import revoke_all_user_tokens

    await revoke_all_user_tokens(str(user.id))
    return {"status": "ok", "message": "密码已更新,请重新登录"}


# ---------------- solo-003 S-3:邮箱修改(OWASP 双通知流程) ----------------


@user_config_router.post("/change-email/request", response_model=dict)
async def change_email_request(
    payload: ChangeEmailRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> dict:
    """邮箱修改第一步:发起修改请求(需当前密码 + 新邮箱)。

    流程:
    1. 校验 current_password(防止会话被劫后改邮箱逃逸)
    2. 检查新邮箱未被注册 + 与当前邮箱不同
    3. 60s 频控(同一用户)
    4. 生成 6 位验证码,存 Redis(5min TTL,key 含 user_id + sha256(new_email))
    5. 发验证码到新邮箱
    6. OWASP:发「修改请求已发起」通知到旧邮箱

    返回 ``{"status": "ok", "sent": bool, "message": str}``。
    """
    return await auth_verify_service.request_email_change(session, user, payload)


@user_config_router.post("/change-email/confirm", response_model=dict)
async def change_email_confirm(
    payload: ChangeEmailConfirmRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> dict:
    """邮箱修改第二步:提交验证码确认修改。

    流程:
    1. 校验验证码(GETDEL 原子 + 失败计数防爆破)
    2. 复查新邮箱未被注册
    3. 更新 user.email = new_email
    4. 撤销所有已签发 token(强制重新登录)
    5. OWASP:通知新旧邮箱「修改已成功」

    返回 ``{"status": "ok", "changed": bool, "message": str}``。
    """
    return await auth_verify_service.confirm_email_change(session, user, payload)


# ---------------- QF-P2-3:TOTP 二步验证管理(setup/confirm/disable/status) ----------------


@user_config_router.post("/totp/setup")
async def totp_setup(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> dict:
    """启用 TOTP 第一步:生成 secret + otpauth URI + 二维码 data URL。

    返回 ``{secret, otpauth_uri, qr_url}``,前端展示二维码供用户用
    Google Authenticator 扫描。扫描后调 /totp/confirm 提交首检动态码确认绑定。
    """
    response = await auth_verify_service.totp_setup(session, user)
    return response.model_dump()


@user_config_router.post("/totp/confirm")
async def totp_confirm(
    payload: TotpConfirmRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> dict:
    """启用 TOTP 第二步:提交首检 6 位动态码确认绑定。

    校验通过后 ``totp_enabled = True``,后续登录需走二步流程。
    """
    return await auth_verify_service.totp_confirm(session, user, payload)


@user_config_router.post("/totp/disable")
async def totp_disable(
    payload: DisableTotpRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> dict:
    """关闭 TOTP:校验当前密码 + 动态码后清除 secret。

    双重确认防止误关:必须提供当前密码 + 当前有效的 6 位动态码。
    """
    return await auth_verify_service.totp_disable(session, user, payload)


@user_config_router.get("/totp/status")
async def totp_status(
    user: User = Depends(get_current_user),
) -> dict:
    """查询当前用户 TOTP 启用状态(脱敏,不返回 secret)。"""
    return await auth_verify_service.totp_status(user)


# 审计日志辅助(供其他模块写日志用)
async def write_audit_log(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID | None,
    action: str,
    resource_type: str | None = None,
    resource_id: str | None = None,
    detail: dict[str, object] | None = None,
    request: Request | None = None,
) -> None:
    """写入审计日志。可通过 request 提取 IP。"""
    from common.models import AuditLog  # 局部导入避免循环

    ip = None
    if request is not None and request.client is not None:
        ip = request.client.host
    session.add(
        AuditLog(
            tenant_id=tenant_id,
            user_id=user_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            detail=detail or {},
            ip=ip,
        )
    )
