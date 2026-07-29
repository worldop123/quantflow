"""Pydantic v2 请求/响应模型。

注意:ApiKeyRead 等响应模型绝不返回密钥明文,仅返回脱敏值。
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from common.models import Exchange, Plan, Role


# ---------------- M1:密码复杂度校验 ----------------


# M1(2026-07-26):密码必须同时包含 4 类字符中的至少 3 类:
# 小写字母 / 大写字母 / 数字 / 特殊字符,且长度 ≥ 8。
# 原 schema 仅校验 min_length=8,"aaaaaaaa" 即可通过,无法抵御字典爆破。
_PASSWORD_CATEGORIES_REQUIRED: int = 3  # 4 类中至少命中 3 类
_PASSWORD_SPECIAL_CHARS: str = r"!@#$%^&*()_+\-=\[\]{};:'\",.<>/?\\|`~"


def _validate_password_complexity(password: str) -> str:
    """M1:校验密码复杂度(4 类字符至少命中 3 类),不达标抛 ValueError。

    Pydantic field_validator 捕获 ValueError 并转为 ValidationError,
    返回 422 给客户端。长度由 Field(min_length=8) 兜底,本函数仅校验字符类别。
    """
    if not password:
        raise ValueError("密码不能为空")
    categories = 0
    if re.search(r"[a-z]", password):
        categories += 1
    if re.search(r"[A-Z]", password):
        categories += 1
    if re.search(r"\d", password):
        categories += 1
    if re.search(rf"[{re.escape(_PASSWORD_SPECIAL_CHARS)}]", password):
        categories += 1
    if categories < _PASSWORD_CATEGORIES_REQUIRED:
        raise ValueError(
            f"密码复杂度不足:需同时包含小写字母 / 大写字母 / 数字 / 特殊字符"
            f"中的至少 {_PASSWORD_CATEGORIES_REQUIRED} 类(当前仅命中 {categories} 类)。"
            "不允许纯字母或纯数字等弱口令。"
        )
    # 拒绝常见弱口令(连续 / 重复字符)
    _WEAK_PATTERNS: tuple[str, ...] = (
        r"(0123456789|12345678|abcdefgh|qwertyui|password)",
    )
    lowered = password.lower()
    for pat in _WEAK_PATTERNS:
        if re.search(pat, lowered):
            raise ValueError("密码包含常见弱口令序列(如 12345678 / abcdefgh / password),请更换")
    # 拒绝单一字符重复(如 aaaaaaaa)
    if len(set(password)) == 1:
        raise ValueError("密码不能由单一字符重复组成")
    return password


# ---------------- 租户 ----------------


class TenantCreate(BaseModel):
    """注册租户请求(含首个管理员账号)。

    ``plan_code`` 与 ``plan`` 二选一(优先 ``plan_code``):
    - 新流程:传 ``plan_code``(如 "free"/"pro"/"enterprise"/"team")→ 查 PlanTemplate 取配额;
    - 老流程:仅传 ``plan``(Plan 枚举,默认 free)→ 回退到内置 _DEFAULT_QUOTAS;
    - 两者皆传:以 ``plan_code`` 为准,``plan`` 字段被忽略。
    - 两者皆不传:默认 ``plan=Plan.free``,尝试按 "free" 查 PlanTemplate 取配额。
    """

    name: str = Field(min_length=1, max_length=128)
    slug: str = Field(min_length=2, max_length=64, pattern=r"^[a-z0-9][a-z0-9-]*$")
    plan: Plan = Plan.free
    plan_code: str | None = Field(default=None, max_length=64)
    admin_email: EmailStr
    admin_password: str = Field(min_length=8, max_length=128)
    # QF-P2-5b(solo-018):注册邮箱验证码(register_email_verification_enabled=True 时必填)
    # 流程:前端先调 /api/auth/send-code purpose=register 发送验证码,
    # 然后在注册提交时把 6 位码填入本字段;校验正确后新用户自动标记 email_verified=True。
    email_code: str = Field(default="", max_length=8)
    # F-1(solo-019):注册图形/算术验证码(captcha_enabled=True 时必填,与 email_code 并存)
    # 防止脚本批量注册账号;前端通过 /api/auth/captcha 拿 captcha_id + svg,提交时回传答案。
    captcha_id: str = Field(default="", max_length=64)
    captcha_answer: str = Field(default="", max_length=32)

    @field_validator("admin_password")
    @classmethod
    def _validate_admin_password(cls, v: str) -> str:
        """M1:注册管理员密码复杂度校验。"""
        return _validate_password_complexity(v)


class TenantRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    slug: str
    plan: Plan
    created_at: datetime


# ---------------- 验证码(QF-P2-5 solo-018)----------------


class CaptchaRead(BaseModel):
    """验证码生成响应(注册页调 /api/auth/captcha 拿到后渲染)。"""

    captcha_id: str
    captcha_type: str  # "arithmetic" | "image"
    svg_base64: str  # 前端拼 `data:image/svg+xml;base64,{svg_base64}` 直接渲染
    enabled: bool = True  # False 时前端不渲染验证码控件(降级放行)


class CaptchaConfigRead(BaseModel):
    """验证码/校验方式配置(前端读取决定渲染哪些控件)。

    QF-P2-5b(solo-018):登录用图形/算术验证码(login_captcha_enabled),
    注册用邮箱验证码(register_email_verification_enabled),两者均由后台开关控制。
    """

    enabled: bool  # 兼容旧字段:等同于 login_captcha_enabled
    captcha_type: str  # "arithmetic" | "image"
    login_captcha_enabled: bool = True
    register_email_verification_enabled: bool = True


# ---------------- 用户 ----------------


class UserCreate(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    role: Role = Role.trader

    @field_validator("password")
    @classmethod
    def _validate_user_password(cls, v: str) -> str:
        """M1:创建用户密码复杂度校验。"""
        return _validate_password_complexity(v)


class UserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    email: EmailStr
    role: Role
    is_active: bool
    created_at: datetime
    # 是否为系统管理员(后台管理端鉴权依据,由 admin_emails 白名单推导)
    is_system_admin: bool = False
    # 显示名称(空串时前端回退到 email)
    name: str = ""
    # 通知语言偏好(zh / en)
    language: str = "zh"


class ProfileUpdate(BaseModel):
    """个人资料更新(仅允许改显示名;邮箱 / 角色不可自行修改)。"""

    name: str = Field(default="", max_length=128)


class AvatarUpdate(BaseModel):
    """头像上传:base64 data URL(data:image/{png|jpeg|webp};base64,...)。

    2026-07-28(3role-e2e S-5):前端 /profile 头像上传真实落库。
    上限 2MB(base64 编码后 ~2.8M 字符),与前端 AVATAR_MAX_BYTES=1MB 留有双倍余量。
    """

    avatar_data_url: str = Field(min_length=32, max_length=3_000_000)

    @field_validator("avatar_data_url")
    @classmethod
    def _validate_data_url(cls, v: str) -> str:
        if not v.startswith("data:image/"):
            raise ValueError("仅支持 data:image/* base64 data URL")
        mime = v.split(";")[0].removeprefix("data:image/")
        if mime not in ("png", "jpeg", "webp"):
            raise ValueError("仅支持 png / jpeg / webp 格式")
        if ";base64," not in v[:64]:
            raise ValueError("必须是 base64 编码的 data URL")
        return v


class PasswordChange(BaseModel):
    """修改密码:校验当前密码后设置新密码。"""

    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)

    @field_validator("new_password")
    @classmethod
    def _validate_new_password(cls, v: str) -> str:
        """M1:修改密码复杂度校验。"""
        return _validate_password_complexity(v)


class ProfileRead(BaseModel):
    """个人资料响应(含租户名,供前端展示)。"""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: EmailStr
    name: str = ""
    role: Role
    language: str = "zh"
    tenant_id: uuid.UUID
    tenant_name: str = ""
    is_active: bool
    created_at: datetime
    # 头像(2026-07-28):本地上传的 base64 data URL 优先,其次 OAuth 外链;均无则 None
    avatar_url: str | None = None


class UserLogin(BaseModel):
    email: EmailStr
    password: str
    # QF-P2-5b(solo-018):登录图形/算术验证码(captcha_enabled=True 时必填)
    captcha_id: str = Field(default="", max_length=64)
    captcha_answer: str = Field(default="", max_length=32)


class Token(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


class RefreshRequest(BaseModel):
    refresh_token: str


# ---------------- 订阅 ----------------


class SubscriptionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    plan: Plan
    plan_code: str | None = None
    max_traders: int
    max_llm_calls_month: int
    max_position_usd: int
    period_start: datetime
    period_end: datetime
    is_active: bool


# ---------------- API Key ----------------


class ApiKeyCreate(BaseModel):
    exchange: Exchange
    label: str = Field(min_length=1, max_length=64)
    key: str = Field(min_length=1, max_length=512)
    secret: str = Field(min_length=1, max_length=512)
    passphrase: str | None = Field(default=None, max_length=512)
    permissions: dict[str, bool] = Field(
        default_factory=lambda: {"spot": True, "futures": False, "options": False, "withdraw": False}
    )
    is_testnet: bool = False


class ApiKeyRead(BaseModel):
    """响应模型:仅含脱敏 key,绝不包含明文。"""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    user_id: uuid.UUID
    exchange: Exchange
    label: str
    masked_key: str
    permissions: dict[str, Any]
    is_testnet: bool
    created_at: datetime


# ---------------- 审计日志 ----------------


class AuditLogRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    user_id: uuid.UUID | None
    action: str
    resource_type: str | None
    resource_id: str | None
    detail: dict[str, Any]
    ip: str | None
    created_at: datetime


# ---------------- 用量统计 ----------------


class UsageStats(BaseModel):
    """当前计费周期用量与配额。"""

    tenant_id: uuid.UUID
    period: str  # YYYYMM
    llm_calls: int
    max_llm_calls_month: int
    active_traders: int
    max_traders: int
    position_usd: int
    max_position_usd: int


# ---------------- H16/H17:请求体 Pydantic 校验 ----------------


class ApiKeyVerifyRequest(BaseModel):
    """H16:verify_key 请求体(替代原 payload:dict)。

    支持两种模式:
    - key_id 模式:仅传 key_id,从 DB 解密读取明文后验证;
    - 明文模式:传 exchange/key/secret/passphrase/is_testnet 直接验证。

    所有字段可选以兼容两种模式;服务端按 key_id 是否存在分流。
    """

    key_id: str | None = None
    exchange: str | None = None
    key: str | None = None
    secret: str | None = None
    passphrase: str | None = None
    is_testnet: bool = False


class UserConfigUpdateRequest(BaseModel):
    """H17:update_user_config 请求体(替代原 payload:dict)。

    仅声明已知顶层键(类型校验),``extra="allow"`` 透传未声明键给
    user_config_service(其内部有白名单过滤),保证向后兼容。
    """

    model_config = ConfigDict(extra="allow")

    trading_preferences: dict[str, Any] | None = None
    strategy_overrides: dict[str, Any] | None = None
    notification_preferences: dict[str, Any] | None = None
    language: str | None = None


class UserModelKeySetRequest(BaseModel):
    """H17:set_user_model_key 请求体(替代原 payload:dict)。"""

    provider: str
    key: str


# ---------------- QF-P2-3:邮箱验证码 + 忘记密码 + TOTP 二步验证 ----------------


class SendEmailCodeRequest(BaseModel):
    """发送邮箱验证码(注册激活 / 改密 / 忘记密码 共用)。

    ``purpose`` 决定验证码用途,服务端按用途设置不同 TTL 与频控:
    - register:注册后激活邮箱(用户已存在但 email_verified=false)
    - reset:忘记密码流程重置密码
    """

    email: EmailStr
    purpose: Literal["register", "reset"] = "register"


class VerifyEmailRequest(BaseModel):
    """校验邮箱验证码并激活账户。"""

    email: EmailStr
    code: str = Field(min_length=4, max_length=8)


class ForgotPasswordRequest(BaseModel):
    """忘记密码:发送重置链接 / 验证码到邮箱。

    若邮箱不存在,服务端返回 200 不暴露存在性(防枚举)。

    F-2(solo-019):captcha_enabled=True 时需提交 captcha_id + captcha_answer,
    防止脚本批量触发密码重置邮件污染用户邮箱 + 消耗 SMTP 配额。
    """

    email: EmailStr
    captcha_id: str = Field(default="", max_length=64)
    captcha_answer: str = Field(default="", max_length=32)


class ResetPasswordRequest(BaseModel):
    """重置密码(凭邮箱 + 验证码 + 新密码)。

    与忘记密码流程配套:用户先调 /forgot-password 触发邮件,
    拿到 6 位验证码后,带新密码调用本端点重置。
    """

    email: EmailStr
    code: str = Field(min_length=4, max_length=8)
    new_password: str = Field(min_length=8, max_length=128)

    @field_validator("new_password")
    @classmethod
    def _validate_reset_password(cls, v: str) -> str:
        """M1:重置密码复杂度校验。"""
        return _validate_password_complexity(v)


# ---------------- solo-003 S-3:邮箱修改(OWASP 双通知流程) ----------------
#
# 用户原话:"还有应该要加个修改邮箱的设置修改的邮箱要获取验证码验证哈"
#
# 流程:
#   1. POST /api/user/change-email/request  body={new_email, current_password}
#      → 校验当前密码 → 检查新邮箱未被注册 → 发验证码到新邮箱 + 通知旧邮箱
#   2. POST /api/user/change-email/confirm  body={new_email, code}
#      → 校验验证码(GETDEL 原子) → 更新 user.email → 撤销所有 token → 通知新旧邮箱
#
# 安全设计:
#   - Redis key 用 SHA256(new_email) 避免明文邮箱出现在 KEYS 扫描
#   - 验证码 5min TTL,5 次错误后销毁(防爆破)
#   - 60s 频控防滥用
#   - OWASP:旧邮箱收到「修改请求已发起」通知,新邮箱收到验证码;修改成功后两边都收到通知
#   - 修改成功后撤销所有 token,强制重新登录(与改密一致)


class ChangeEmailRequest(BaseModel):
    """邮箱修改第一步:发起修改请求(校验当前密码 + 发验证码到新邮箱)。

    新邮箱必须与当前邮箱不同,且未被其他用户注册。
    current_password 用于二次确认用户身份(防止会话被劫后改邮箱逃逸)。
    """

    new_email: EmailStr
    current_password: str = Field(min_length=1, max_length=128)


class ChangeEmailConfirmRequest(BaseModel):
    """邮箱修改第二步:提交验证码确认修改。

    验证码由第一步发送到新邮箱,5 分钟内有效。校验通过后 user.email 更新为新邮箱,
    所有已签发 token 撤销(强制重新登录)。
    """

    new_email: EmailStr
    code: str = Field(min_length=4, max_length=8)


class TotpSetupResponse(BaseModel):
    """TOTP 启用第一步:返回 otpauth URI 与 secret 供前端二维码渲染。

    注意:secret 已加密落库但响应中以明文返回(仅此一次,用户需扫描入 Google Authenticator);
    启用完成后再次调用 /totp/confirm 提交首检 6 位动态码确认绑定成功。
    """

    secret: str
    otpauth_uri: str
    # 2026-07-26:qr_url 允许 None(qrcode 依赖缺失时降级,前端用 otpauth_uri/secret 手动录入)
    qr_url: str | None = None  # 可直接 <img src> 渲染的二维码(后端用 qrcode 库渲染 data URL)


class TotpConfirmRequest(BaseModel):
    """TOTP 启用第二步:提交首检动态码确认绑定。"""

    code: str = Field(min_length=6, max_length=8)


class TotpLoginVerifyRequest(BaseModel):
    """登录二步验证:已启用 TOTP 的用户密码校验通过后,
    提交 challenge + 6 位动态码换取 token。

    流程:
    1. 用户 /login(email+password) → 后端校验密码通过 → 检测到用户已启用 TOTP
       → 返回 ``{"require_totp": true, "challenge": "...", "expires_in": 300, "email_masked": "a***@..."}``
    2. 前端跳转 /login/totp,用户输入 6 位动态码
    3. 前端调 /totp/verify 提交 ``{challenge, code}`` → 后端校验 challenge + 动态码
       → 签发正式 access/refresh token

    challenge 5min TTL,单次使用(成功后销毁,防重放)。
    """

    challenge: str = Field(min_length=8, max_length=128)
    code: str = Field(min_length=6, max_length=8)
    remember_device: bool = False  # 预留:可信设备 30 天免 TOTP(本期暂未实现)


class TotpLoginChallengeResponse(BaseModel):
    """登录响应:需 TOTP 二步验证时返回 challenge,前端跳转 /login/totp 页面。"""

    challenge: str  # 临时 challenge token(5min TTL,用于 /auth/totp/verify 换 token)
    expires_in: int = 300
    email_masked: str  # 脱敏邮箱(前端展示用,如 a***@example.com)


class DisableTotpRequest(BaseModel):
    """关闭 TOTP 二步验证(需当前密码 + 动态码确认)。"""

    current_password: str = Field(min_length=1, max_length=128)
    code: str = Field(min_length=6, max_length=8)
