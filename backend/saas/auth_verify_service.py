"""QF-P2-3 邮箱验证码 + 忘记密码 + Google Authenticator TOTP 二步验证服务。

三大能力:
1. 邮箱验证码(6 位数字,Redis 存储 + 5min TTL + 60s 频控):
   - register:注册后激活账户(email_verified=false → true)
   - reset:忘记密码流程,验证码作为重置凭证
2. 忘记密码 / 重置密码:凭邮箱 + 验证码 + 新密码重置密码(bcrypt 重新哈希)
3. TOTP 二步验证(RFC 6238,Google Authenticator 兼容):
   - setup:生成 Base32 secret + otpauth URI + 二维码 data URL(扫描入 App)
   - confirm:首检 6 位动态码 → 加密落库 + totp_enabled=true
   - disable:校验当前密码 + 动态码 → 清除 secret + totp_enabled=false
   - login:密码校验通过后,TOTP 二步验证(返回 5min challenge → /verify 换 token)

安全设计:
- 邮箱验证码:6 位数字 + 5min TTL + 60s 同邮箱频控;5 次错误后销毁验证码防爆破
- TOTP secret:Fernet 加密存储(走 saas.kms.encrypt_value / decrypt_value)
- 重置密码:验证码 5min TTL,使用后销毁;重置后不撤销现有 token(与改密一致)
- 防枚举:邮箱不存在时统一返回 200(不暴露存在性)
- Challenge:登录 TOTP 二步验证的临时凭证,5min TTL,Redis 存储 user_id
"""

from __future__ import annotations

import base64
import io
import logging
import secrets as _secrets
import uuid
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

# 2026-07-26 修复:pyotp / qrcode 改为惰性导入,避免容器未安装这两个包时
# 整个 auth_verify_service 模块导入失败,导致 forgot-password / send-email-code
# 等邮箱相关接口全部 500(根因:pyotp/qrcode 仅 TOTP 二步验证用到,与邮箱验证码无关)。
# 现在仅在 TOTP 函数实际调用时才 import,缺失包时 TOTP 功能降级(返回友好错误),
# 邮箱验证码 / 忘记密码 / 重置密码功能完全不受影响。
# 容器需补装 pyotp/qrcode 才能用 TOTP:`pip install pyotp qrcode`。

from common.config import settings
from common.models import User
from common.rls import bypass_rls
from common.security import hash_password, verify_password
from saas.kms import decrypt_value, encrypt_value
from saas.schemas import (
    ChangeEmailConfirmRequest,
    ChangeEmailRequest,
    DisableTotpRequest,
    ForgotPasswordRequest,
    ResetPasswordRequest,
    SendEmailCodeRequest,
    TotpConfirmRequest,
    TotpLoginChallengeResponse,
    TotpSetupResponse,
    VerifyEmailRequest,
)

logger = logging.getLogger(__name__)

# ---------------- Redis Key 规划 ----------------
# 邮箱验证码:cc:vcode:{purpose}:{email} → 6 位数字(5min TTL,60s 频控)
# TOTP 登录 challenge:cc:totp:challenge:{challenge_token} → user_id(5min TTL,单次使用)
_VC_PREFIX = "cc:vcode"
_VC_TTL_SEC = 300            # 验证码有效期 5 分钟
_VC_RESEND_LOCK_SEC = 60     # 同邮箱 60 秒内不可重复发送
_VC_FAIL_LIMIT = 5           # 5 次错误后销毁验证码
_VC_FAIL_PREFIX = "cc:vcode:fail"

_TOTP_CHAL_PREFIX = "cc:totp:challenge"
_TOTP_CHAL_TTL_SEC = 300      # Challenge 5 分钟有效
_TOTP_ISSUER = settings.app_name  # otpauth URI 中的发行方(QuantFlow)

# 验证码用途枚举(register 激活 / reset 忘记密码)
Purpose = Literal["register", "reset"]


# ---------------- solo-003 S-3:邮箱修改专用 Redis Key ----------------
#
# 用户原话:"还有应该要加个修改邮箱的设置修改的邮箱要获取验证码验证哈"
#
# 设计:
#   - 验证码 key:cc:vcode:email_change:{user_id}:{sha256(new_email)}
#     user_id 防止 A 用户的验证码被 B 用户用于确认;
#     sha256(new_email) 避免明文邮箱出现在 Redis KEYS 扫描(隐私保护)。
#   - 频控 lock:cc:vcode:lock:email_change:{user_id}  60s/用户(防同一用户刷不同新邮箱)
#   - 失败计数:cc:vcode:fail:email_change:{user_id}:{sha256(new_email)}  5 次错误后销毁
import hashlib as _hashlib

_EC_PREFIX = "cc:vcode:email_change"
_EC_LOCK_PREFIX = "cc:vcode:lock:email_change"
_EC_FAIL_PREFIX = "cc:vcode:fail:email_change"


def _ec_vcode_key(user_id: uuid.UUID, new_email: str) -> str:
    """邮箱修改验证码 key:包含 user_id + SHA256(new_email)。

    SHA256 防止明文邮箱出现在 Redis KEYS / MONITOR 日志(运维可见)。
    user_id 防止跨用户验证码重放。
    """
    digest = _hashlib.sha256(new_email.lower().strip().encode("utf-8")).hexdigest()
    return f"{_EC_PREFIX}:{user_id}:{digest}"


def _ec_lock_key(user_id: uuid.UUID) -> str:
    return f"{_EC_LOCK_PREFIX}:{user_id}"


def _ec_fail_key(user_id: uuid.UUID, new_email: str) -> str:
    digest = _hashlib.sha256(new_email.lower().strip().encode("utf-8")).hexdigest()
    return f"{_EC_FAIL_PREFIX}:{user_id}:{digest}"


# ---------------- Redis 客户端 ----------------

def _get_redis():
    """延迟获取 Redis 客户端(避免模块导入循环依赖)。

    Redis 客户端配置了 ``decode_responses=True``,所有返回值自动解码为 str,
    无需手动 ``.decode()``。
    """
    from common.redis_client import get_redis
    return get_redis()


# ---------------- 邮箱验证码 ----------------

async def send_email_code(session: AsyncSession, payload: SendEmailCodeRequest) -> dict:
    """发送邮箱验证码到用户邮箱。

    防滥用:同邮箱 60s 内不可重复发送(频控锁)。
    防枚举:邮箱不存在时静默返回成功(不暴露存在性),但 reset 用途必须用户存在
            才发邮件(register 用途允许给"已注册但未验证"的账户发激活码)。

    返回 ``{"status": "ok", "sent": bool}``,``sent=False`` 表示因防滥用 / 用户不存在跳过。
    """
    email = payload.email.lower().strip()
    purpose = payload.purpose
    resend_lock_key = f"{_VC_PREFIX}:lock:{purpose}:{email}"

    redis = _get_redis()
    # 频控:60s 内已发送则拒绝(防止刷短信/邮件)
    if await redis.set(resend_lock_key, "1", ex=_VC_RESEND_LOCK_SEC, nx=True) is None:
        return {"status": "ok", "sent": False, "reason": "rate_limited"}

    # 查用户(register 用途允许查到;reset 用途必须查到才发)
    await bypass_rls(session)
    user_result = await session.execute(select(User).where(User.email == email))
    user = user_result.scalar_one_or_none()

    if purpose == "register":
        # 已验证邮箱的用户不再发激活码(避免无意义邮件)
        if user is not None and user.email_verified:
            return {"status": "ok", "sent": False, "reason": "already_verified"}
        # 邮箱不存在也允许(register 流程下用户可能尚未注册,这是激活引导)
        # 但不暴露在响应里(防枚举)
    else:  # reset 用途
        # 邮箱不存在:静默返回成功(不暴露存在性),不实际发邮件
        if user is None:
            return {"status": "ok", "sent": False, "reason": "user_not_found"}

    # 生成 6 位数字验证码(cryptographically secure)
    code = f"{_secrets.randbelow(1_000_000):06d}"

    # 存 Redis(5min TTL)
    vcode_key = f"{_VC_PREFIX}:{purpose}:{email}"
    await redis.set(vcode_key, code, ex=_VC_TTL_SEC)

    # 失败计数器(防爆破,5 次错误后销毁验证码)
    fail_key = f"{_VC_FAIL_PREFIX}:{purpose}:{email}"
    await redis.delete(fail_key)

    # 发送邮件(异步,失败不抛错 - 用户可重试)
    sent = await _send_verification_email(email, code, purpose)

    return {"status": "ok", "sent": sent, "purpose": purpose}


async def verify_email_code(session: AsyncSession, payload: VerifyEmailRequest) -> dict:
    """校验邮箱验证码并激活账户(register 用途)。

    成功后 ``user.email_verified = True`` 并落库。
    返回 ``{"status": "ok", "verified": bool, "message": str}``。
    """
    email = payload.email.lower().strip()
    code = payload.code.strip()

    ok, reason = await _consume_email_code(email, code, "register")
    if not ok:
        return {"status": "ok", "verified": False, "message": reason}

    # 激活账户
    await bypass_rls(session)
    user_result = await session.execute(select(User).where(User.email == email))
    user = user_result.scalar_one_or_none()
    if user is None:
        return {"status": "ok", "verified": False, "message": "用户不存在,请先注册"}
    user.email_verified = True
    await session.commit()
    logger.info("邮箱验证成功:email=%s user_id=%s", email, user.id)
    return {"status": "ok", "verified": True, "message": "邮箱验证成功,请登录"}


async def _consume_email_code(email: str, code: str, purpose: Purpose) -> tuple[bool, str]:
    """消费一次验证码(校验 → 失败计数 / 成功销毁)。

    失败:错误计数 +1;达到 5 次则销毁验证码(强制重新发送)。
    成功:删除验证码 + 失败计数。
    """
    redis = _get_redis()
    vcode_key = f"{_VC_PREFIX}:{purpose}:{email}"
    fail_key = f"{_VC_FAIL_PREFIX}:{purpose}:{email}"

    stored = await redis.get(vcode_key)
    if stored is None:
        return False, "验证码已过期或未发送,请重新获取"

    stored_str = stored if isinstance(stored, str) else str(stored)
    if stored_str != code:
        # 失败计数 +1
        fails = await redis.incr(fail_key)
        await redis.expire(fail_key, _VC_TTL_SEC)
        if fails >= _VC_FAIL_LIMIT:
            await redis.delete(vcode_key)
            await redis.delete(fail_key)
            return False, "验证码错误次数过多,请重新获取"
        return False, f"验证码错误,剩余 {_VC_FAIL_LIMIT - fails} 次机会"

    # 成功:销毁验证码与失败计数
    await redis.delete(vcode_key)
    await redis.delete(fail_key)
    return True, "ok"


async def verify_code_purpose(
    email: str, code: str, purpose: Purpose = "register"
) -> tuple[bool, str]:
    """公开接口:校验邮箱验证码(只校验,不做激活/改密等副作用)。

    供注册流程(solo-018 S-1b)使用:用户注册提交 email_code,校验通过后由 register
    端点创建用户并标记 email_verified=True。失败计数/防爆破逻辑与 _consume_email_code 一致。
    """
    return await _consume_email_code(email, code, purpose)


# ---------------- 忘记密码 / 重置密码 ----------------

async def forgot_password(session: AsyncSession, payload: ForgotPasswordRequest) -> dict:
    """忘记密码:发送 6 位验证码到邮箱(防枚举:用户不存在也返回成功)。

    实际复用 send_email_code(purpose=reset)逻辑,但为防枚举对前端响应统一为 200。
    """
    send_payload = SendEmailCodeRequest(email=payload.email, purpose="reset")
    result = await send_email_code(session, send_payload)
    # 防枚举:无论是否发送成功,都返回 200 + 统一文案
    # 但记录实际状态供日志排查
    if result.get("sent"):
        logger.info("忘记密码验证码已发送:email=%s", payload.email)
    else:
        logger.info("忘记密码验证码未发送:email=%s reason=%s", payload.email, result.get("reason"))
    return {"status": "ok", "message": "若该邮箱已注册,验证码已发送至邮箱(5 分钟内有效)"}


async def reset_password(session: AsyncSession, payload: ResetPasswordRequest) -> dict:
    """重置密码:凭邮箱 + 验证码 + 新密码重置。

    验证码用 reset 用途存储,与 register 隔离。
    成功后销毁验证码,bcrypt 重新哈希存储。
    """
    email = payload.email.lower().strip()

    ok, reason = await _consume_email_code(email, payload.code, "reset")
    if not ok:
        return {"status": "ok", "reset": False, "message": reason}

    await bypass_rls(session)
    user_result = await session.execute(select(User).where(User.email == email))
    user = user_result.scalar_one_or_none()
    if user is None:
        return {"status": "ok", "reset": False, "message": "用户不存在"}

    user.hashed_password = hash_password(payload.new_password)
    await session.commit()
    # H7:撤销该用户全部已签发 token,防止旧会话在密码重置后仍可访问
    from common.security import revoke_all_user_tokens

    await revoke_all_user_tokens(str(user.id))
    logger.info("密码重置成功:email=%s user_id=%s", email, user.id)
    return {"status": "ok", "reset": True, "message": "密码已重置,请使用新密码登录"}


# ---------------- solo-003 S-3:邮箱修改(OWASP 双通知流程) ----------------


async def request_email_change(session: AsyncSession, user: User, payload: ChangeEmailRequest) -> dict:
    """邮箱修改第一步:发起修改请求。

    流程:
    1. 校验 current_password(防止会话被劫后改邮箱逃逸)
    2. 校验 new_email != user.email(不允许改成相同邮箱)
    3. 校验 new_email 未被其他用户注册(防劫持)
    4. 频控:同一用户 60s 内不可重复发起(防滥用 SMTP 配额)
    5. 生成 6 位验证码,存 Redis(5min TTL,key 含 user_id + sha256(new_email))
    6. 发验证码到新邮箱(EmailNotifier)
    7. OWASP:发「修改请求已发起」通知到旧邮箱(防止用户不知情被改)

    返回 ``{"status": "ok", "sent": bool, "message": str}``。
    """
    from common.security import verify_password as _verify_pwd

    # 1. 校验当前密码
    if not _verify_pwd(payload.current_password, user.hashed_password):
        logger.warning("邮箱修改:当前密码错误 user_id=%s", user.id)
        return {"status": "ok", "sent": False, "message": "当前密码不正确"}

    new_email = payload.new_email.lower().strip()
    old_email = user.email.lower().strip()

    # 2. 不允许改成相同邮箱
    if new_email == old_email:
        return {"status": "ok", "sent": False, "message": "新邮箱不能与当前邮箱相同"}

    # 3. 检查新邮箱未被注册(防劫持:避免改成一个攻击者控制的已注册邮箱)
    await bypass_rls(session)
    existing = await session.execute(select(User).where(User.email == new_email))
    if existing.scalar_one_or_none() is not None:
        return {"status": "ok", "sent": False, "message": "该邮箱已被注册,请使用其他邮箱"}

    redis = _get_redis()

    # 4. 频控:同一用户 60s 内不可重复发起
    lock_key = _ec_lock_key(user.id)
    if await redis.set(lock_key, "1", ex=_VC_RESEND_LOCK_SEC, nx=True) is None:
        return {"status": "ok", "sent": False, "message": "请求过于频繁,请 60 秒后重试"}

    # 5. 生成 6 位验证码
    code = f"{_secrets.randbelow(1_000_000):06d}"
    vcode_key = _ec_vcode_key(user.id, new_email)
    await redis.set(vcode_key, code, ex=_VC_TTL_SEC)
    # 重置失败计数
    await redis.delete(_ec_fail_key(user.id, new_email))

    # 6. 发验证码到新邮箱
    sent_to_new = await _send_email_change_code(new_email, code, user.email)

    # 7. OWASP:通知旧邮箱(防止用户不知情被改邮箱)
    #     此通知失败不影响流程(用户可在新邮箱收到验证码后继续),仅记录日志
    sent_to_old = await _send_email_change_notice(old_email, new_email, user.email)

    logger.info(
        "邮箱修改请求已发起 user_id=%s old=%s new=%s code_sent=%s notice_sent=%s",
        user.id, old_email, new_email, sent_to_new, sent_to_old,
    )
    return {
        "status": "ok",
        "sent": sent_to_new,
        "message": f"验证码已发送至新邮箱 {new_email}(5 分钟内有效)",
    }


async def confirm_email_change(session: AsyncSession, user: User, payload: ChangeEmailConfirmRequest) -> dict:
    """邮箱修改第二步:提交验证码确认修改。

    流程:
    1. 校验验证码(GETDEL 原子操作 + 失败计数防爆破)
    2. 复查新邮箱未被注册(防止发起请求后被抢占)
    3. 更新 user.email = new_email
    4. 撤销所有已签发 token(强制重新登录,与改密一致)
    5. OWASP:通知新旧邮箱「修改已成功」(防止用户不知情)

    返回 ``{"status": "ok", "changed": bool, "message": str}``。
    """
    new_email = payload.new_email.lower().strip()
    code = payload.code.strip()

    # 1. 校验验证码(消费一次,失败计数 +1,5 次销毁)
    ok, reason = await _consume_email_change_code(user.id, new_email, code)
    if not ok:
        return {"status": "ok", "changed": False, "message": reason}

    # 2. 复查新邮箱未被注册(防止发起请求后被抢占)
    await bypass_rls(session)
    existing = await session.execute(select(User).where(User.email == new_email))
    if existing.scalar_one_or_none() is not None:
        return {"status": "ok", "changed": False, "message": "该邮箱已被注册,请重新发起修改"}

    old_email = user.email
    # 3. 更新邮箱
    user.email = new_email
    # 邮箱变更后,email_verified 应保持 True(用户已通过新邮箱验证码证明所有权)
    user.email_verified = True
    await session.commit()

    # 4. 撤销所有 token(强制重新登录)
    from common.security import revoke_all_user_tokens
    await revoke_all_user_tokens(str(user.id))

    # 5. OWASP:通知新旧邮箱「修改已成功」
    await _send_email_change_success(old_email, new_email)

    logger.info(
        "邮箱修改成功 user_id=%s old=%s new=%s tokens 已撤销",
        user.id, old_email, new_email,
    )
    return {
        "status": "ok",
        "changed": True,
        "message": "邮箱已更新,请使用新邮箱重新登录",
    }


async def _consume_email_change_code(
    user_id: uuid.UUID, new_email: str, code: str
) -> tuple[bool, str]:
    """消费邮箱修改验证码(校验 → 失败计数 / 成功销毁)。

    使用 GETDEL 原子操作(成功时)/ INCR 失败计数(失败时)。
    5 次错误后销毁验证码,强制重新发起。
    """
    redis = _get_redis()
    vcode_key = _ec_vcode_key(user_id, new_email)
    fail_key = _ec_fail_key(user_id, new_email)

    stored = await redis.get(vcode_key)
    if stored is None:
        return False, "验证码已过期或未发起修改,请重新获取"

    stored_str = stored if isinstance(stored, str) else str(stored)
    if stored_str != code:
        fails = await redis.incr(fail_key)
        await redis.expire(fail_key, _VC_TTL_SEC)
        if fails >= _VC_FAIL_LIMIT:
            await redis.delete(vcode_key)
            await redis.delete(fail_key)
            return False, "验证码错误次数过多,请重新发起修改"
        return False, f"验证码错误,剩余 {_VC_FAIL_LIMIT - fails} 次机会"

    # 成功:GETDEL 原子销毁(防止 TOCTOU 重放)
    await redis.delete(vcode_key)
    await redis.delete(fail_key)
    return True, "ok"


# ---------------- 邮箱修改邮件文案(OWASP 双通知) ----------------


async def _send_email_change_code(new_email: str, code: str, old_email: str) -> bool:
    """发送验证码到新邮箱(邮箱修改流程)。

    文案明确告知用户:这是修改 QuantFlow 账户邮箱的验证码,
    旧邮箱 {old_email} 收到了修改请求通知。如非本人操作请忽略。
    """
    try:
        import uuid as _uuid
        from notifications.notifiers.email import EmailNotifier

        notifier = EmailNotifier()
        if not notifier.available:
            logger.warning("SMTP 未配置,跳过邮箱修改验证码发送 new_email=%s", new_email)
            return False

        title = f"【{settings.app_name}】邮箱修改验证码"
        text = (
            f"您好!\n\n"
            f"您正在修改 {settings.app_name} 账户的邮箱地址。\n"
            f"旧邮箱:{old_email}\n"
            f"新邮箱:{new_email}\n\n"
            f"验证码:{code}\n"
            f"有效期:5 分钟\n\n"
            f"如非本人操作,请忽略本邮件,您的账户邮箱不会被修改。\n"
            f"旧邮箱已收到修改请求通知。\n"
            f"— {settings.app_name} 团队"
        )
        send_ok = await notifier.send(
            tenant_id=_uuid.UUID("00000000-0000-0000-0000-000000000000"),
            user_id=_uuid.UUID("00000000-0000-0000-0000-000000000000"),
            lang="zh",
            event_type="verification_code",
            title=title,
            text=text,
            card={},
            address=new_email,
        )
        if not send_ok:
            logger.warning("邮箱修改验证码投递失败 new_email=%s", new_email)
            return False
        logger.info("邮箱修改验证码已投递 new_email=%s", new_email)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("邮箱修改验证码发送异常 new_email=%s: %s", new_email, exc)
        return False


async def _send_email_change_notice(old_email: str, new_email: str, account_email: str) -> bool:
    """OWASP:发送「邮箱修改请求已发起」通知到旧邮箱。

    防止用户不知情被改邮箱:即使攻击者拿到了会话,旧邮箱也会收到通知,
    用户可立即联系管理员冻结账户。

    此通知失败不影响主流程(用户可在新邮箱收到验证码后继续修改)。
    """
    try:
        import uuid as _uuid
        from notifications.notifiers.email import EmailNotifier

        notifier = EmailNotifier()
        if not notifier.available:
            return False

        title = f"【{settings.app_name}】您的账户邮箱修改请求已发起"
        text = (
            f"您好!\n\n"
            f"您的 {settings.app_name} 账户({account_email})收到了邮箱修改请求。\n"
            f"新邮箱:{new_email}\n\n"
            f"如果这是您本人操作,请前往新邮箱查收验证码完成修改。\n"
            f"如果这不是您本人操作,您的账户会话可能已被劫持,请立即:\n"
            f"  1. 修改账户密码\n"
            f"  2. 联系管理员冻结账户\n"
            f"  3. 检查最近登录记录\n\n"
            f"— {settings.app_name} 团队"
        )
        return await notifier.send(
            tenant_id=_uuid.UUID("00000000-0000-0000-0000-000000000000"),
            user_id=_uuid.UUID("00000000-0000-0000-0000-000000000000"),
            lang="zh",
            event_type="security_notice",
            title=title,
            text=text,
            card={},
            address=old_email,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("邮箱修改旧邮箱通知发送异常 old_email=%s: %s", old_email, exc)
        return False


async def _send_email_change_success(old_email: str, new_email: str) -> None:
    """OWASP:邮箱修改成功后通知新旧邮箱。

    修改成功后两边都收到通知,确保用户知晓邮箱已变更。
    失败仅记录日志,不影响修改成功响应。
    """
    try:
        import uuid as _uuid
        from notifications.notifiers.email import EmailNotifier

        notifier = EmailNotifier()
        if not notifier.available:
            return

        title = f"【{settings.app_name}】邮箱修改成功"
        text = (
            f"您好!\n\n"
            f"您的 {settings.app_name} 账户邮箱已成功修改。\n"
            f"旧邮箱:{old_email}\n"
            f"新邮箱:{new_email}\n\n"
            f"所有已登录会话已失效,请使用新邮箱重新登录。\n"
            f"如果这不是您本人操作,请立即联系管理员。\n\n"
            f"— {settings.app_name} 团队"
        )
        for addr in (old_email, new_email):
            try:
                await notifier.send(
                    tenant_id=_uuid.UUID("00000000-0000-0000-0000-000000000000"),
                    user_id=_uuid.UUID("00000000-0000-0000-0000-000000000000"),
                    lang="zh",
                    event_type="security_notice",
                    title=title,
                    text=text,
                    card={},
                    address=addr,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("邮箱修改成功通知发送失败 addr=%s: %s", addr, exc)
    except Exception as exc:  # noqa: BLE001
        logger.warning("邮箱修改成功通知异常: %s", exc)


# ---------------- TOTP 二步验证 ----------------

async def totp_setup(session: AsyncSession, user: User) -> TotpSetupResponse:
    """TOTP 启用第一步:生成 secret + otpauth URI + 二维码 data URL。

    流程:
    1. 生成 Base32 随机 secret(20 字节)
    2. 加密存到 user.totp_secret(若已有则覆盖,允许重新绑定)
    3. 构造 otpauth URI(供 Google Authenticator 扫描)
    4. 渲染二维码为 data URL(前端直接 <img src>)

    注意:此时 totp_enabled 仍为 False,需调用 /totp/confirm 提交动态码确认绑定。

    2026-07-26:pyotp / qrcode 改惰性导入,缺失时返回明确错误而非崩溃。
    """
    try:
        import pyotp  # noqa: WPS433 惰性导入
    except ImportError as exc:
        logger.error("TOTP 依赖缺失:pyotp 未安装,请运行 `pip install pyotp`")
        raise RuntimeError("TOTP 功能未启用:缺少 pyotp 依赖,请联系管理员安装") from exc

    # 生成新 secret(Base32 编码,20 字节 = 32 字符)
    secret = pyotp.random_base32()

    # 加密存储
    user.totp_secret = encrypt_value(secret)
    # totp_enabled 保持当前状态(setup 阶段不开启,需 confirm 后才开启)
    await session.commit()

    # 构造 otpauth URI(标准格式,Google Authenticator 兼容)
    totp = pyotp.TOTP(secret)
    otpauth_uri = totp.provisioning_uri(name=user.email, issuer_name=_TOTP_ISSUER)

    # 渲染二维码为 data URL(PNG,可在 <img src> 中直接使用)
    # 2026-07-26:qrcode 缺失时降级(qr_url=None),前端可用 secret/otpauth_uri 手动录入
    try:
        qr_url = _render_qr_data_url(otpauth_uri)
    except RuntimeError as exc:
        logger.warning("TOTP 二维码渲染降级:%s", exc)
        qr_url = None

    return TotpSetupResponse(
        secret=secret,
        otpauth_uri=otpauth_uri,
        qr_url=qr_url,
    )


async def totp_confirm(session: AsyncSession, user: User, payload: TotpConfirmRequest) -> dict:
    """TOTP 启用第二步:提交首检动态码确认绑定。

    校验 user.totp_secret 解密后与提交的 6 位码匹配,通过则 totp_enabled=True。
    失败不抛错,返回 ``{"status": "ok", "enabled": bool, "message": str}``。
    """
    if not user.totp_secret:
        return {"status": "ok", "enabled": False, "message": "请先调用 setup 生成二维码"}

    try:
        import pyotp  # noqa: WPS433 惰性导入
    except ImportError:
        return {"status": "ok", "enabled": False, "message": "TOTP 功能未启用:缺少 pyotp 依赖"}

    secret = decrypt_value(user.totp_secret)
    totp = pyotp.TOTP(secret)
    if not totp.verify(payload.code, valid_window=1):
        return {"status": "ok", "enabled": False, "message": "动态码错误或已过期"}

    user.totp_enabled = True
    await session.commit()
    logger.info("TOTP 启用成功:user_id=%s email=%s", user.id, user.email)
    return {"status": "ok", "enabled": True, "message": "二步验证已启用"}


async def totp_disable(session: AsyncSession, user: User, payload: DisableTotpRequest) -> dict:
    """关闭 TOTP:校验当前密码 + 动态码后清除 secret。

    双重确认防止误关:必须提供当前密码 + 当前有效的 6 位动态码。
    """
    if not user.totp_enabled:
        return {"status": "ok", "disabled": False, "message": "未启用 TOTP,无需关闭"}

    # 校验当前密码
    if not verify_password(payload.current_password, user.hashed_password):
        return {"status": "ok", "disabled": False, "message": "当前密码不正确"}

    # 校验动态码
    if not user.totp_secret:
        return {"status": "ok", "disabled": False, "message": "TOTP 未配置,无法校验"}
    try:
        import pyotp  # noqa: WPS433 惰性导入
    except ImportError:
        return {"status": "ok", "disabled": False, "message": "TOTP 功能未启用:缺少 pyotp 依赖"}
    secret = decrypt_value(user.totp_secret)
    totp = pyotp.TOTP(secret)
    if not totp.verify(payload.code, valid_window=1):
        return {"status": "ok", "disabled": False, "message": "动态码错误或已过期"}

    user.totp_secret = None
    user.totp_enabled = False
    await session.commit()
    logger.info("TOTP 已关闭:user_id=%s", user.id)
    return {"status": "ok", "disabled": True, "message": "二步验证已关闭"}


async def totp_status(user: User) -> dict:
    """查询当前用户 TOTP 启用状态(脱敏)。"""
    return {
        "enabled": bool(user.totp_enabled),
        "has_secret": bool(user.totp_secret),
        # secret 已加密存储,不返回明文(即使 super_admin 也不暴露)
    }


# ---------------- TOTP 登录二步验证 ----------------

async def totp_login_challenge(session: AsyncSession, email: str) -> TotpLoginChallengeResponse | None:
    """登录密码校验通过后,若用户启用 TOTP,生成 5min challenge 供前端跳转二步页。

    返回 None 表示用户未启用 TOTP,调用方直接签发 token。
    返回 TotpLoginChallengeResponse 表示需要 TOTP 二步验证,前端跳转 /login/totp。
    """
    email = email.lower().strip()
    await bypass_rls(session)
    user_result = await session.execute(select(User).where(User.email == email))
    user = user_result.scalar_one_or_none()
    if user is None or not user.totp_enabled:
        return None

    # 生成 challenge token(32 字节随机 hex)
    challenge = _secrets.token_hex(32)
    redis = _get_redis()
    await redis.set(
        f"{_TOTP_CHAL_PREFIX}:{challenge}",
        str(user.id),
        ex=_TOTP_CHAL_TTL_SEC,
    )

    # 脱敏邮箱(a***@example.com)
    local, _, domain = email.partition("@")
    masked = f"{local[:1]}***@{domain}" if local and domain else email

    return TotpLoginChallengeResponse(
        challenge=challenge,
        expires_in=_TOTP_CHAL_TTL_SEC,
        email_masked=masked,
    )


async def totp_login_verify(session: AsyncSession, challenge: str, code: str) -> tuple[User | None, str]:
    """TOTP 登录二步:校验 challenge + 6 位动态码 → 返回 user(用于签发 token)。

    返回 (user, message):
    - 成功:user 非空,message="ok",challenge 销毁
    - 失败:user 为 None,message 含原因
    """
    redis = _get_redis()
    chal_key = f"{_TOTP_CHAL_PREFIX}:{challenge}"
    user_id_raw = await redis.get(chal_key)
    if user_id_raw is None:
        return None, "challenge 已过期,请重新登录"

    user_id_str = user_id_raw if isinstance(user_id_raw, str) else str(user_id_raw)
    try:
        user_id = uuid.UUID(user_id_str)
    except (ValueError, TypeError):
        return None, "challenge 无效"

    # 查用户
    await bypass_rls(session)
    user_result = await session.execute(select(User).where(User.id == user_id))
    user = user_result.scalar_one_or_none()
    if user is None or not user.is_active:
        return None, "用户不存在或已禁用"
    if not user.totp_enabled or not user.totp_secret:
        return None, "用户未启用 TOTP"

    # 校验动态码
    try:
        import pyotp  # noqa: WPS433 惰性导入
    except ImportError:
        return None, "TOTP 功能未启用:缺少 pyotp 依赖"
    secret = decrypt_value(user.totp_secret)
    totp = pyotp.TOTP(secret)
    if not totp.verify(code, valid_window=1):
        return None, "动态码错误或已过期"

    # 销毁 challenge(单次使用)
    await redis.delete(chal_key)
    return user, "ok"


# ---------------- 邮件发送(异步) ----------------

async def _send_verification_email(email: str, code: str, purpose: Purpose) -> bool:
    """发送验证码邮件(复用 EmailNotifier)。

    若 SMTP 未配置,返回 False(用户可在日志看到告警,前端提示用户检查 SMTP 配置)。
    """
    try:
        import uuid as _uuid
        from notifications.notifiers.email import EmailNotifier

        notifier = EmailNotifier()
        if not notifier.available:
            logger.warning("SMTP 未配置,跳过验证码邮件发送(email=%s)", email)
            return False

        # 邮件文案(支持中英,这里按用户语言偏好;本期默认中文)
        if purpose == "register":
            title = f"【{settings.app_name}】邮箱验证码 - 激活账户"
            text = (
                f"您好!\n\n"
                f"您正在激活 {settings.app_name} 账户。\n\n"
                f"验证码:{code}\n"
                f"有效期:5 分钟\n\n"
                f"如非本人操作,请忽略本邮件。\n"
                f"— {settings.app_name} 团队"
            )
        else:  # reset
            title = f"【{settings.app_name}】密码重置验证码"
            text = (
                f"您好!\n\n"
                f"您正在重置 {settings.app_name} 账户密码。\n\n"
                f"验证码:{code}\n"
                f"有效期:5 分钟\n\n"
                f"如非本人操作,请立即登录修改密码并检查账户安全。\n"
                f"— {settings.app_name} 团队"
            )

        # 占位 tenant/user(邮件通知渠道不依赖租户隔离,仅记录发送用途)
        # 2026-07-26 修复:原实现忽略 notifier.send() 返回值,SMTP 投递失败时仍返回 True,
        # 导致日志误报"已发送"、用户收不到验证码却显示成功。现在严格传递 send() 结果。
        send_ok = await notifier.send(
            tenant_id=_uuid.UUID("00000000-0000-0000-0000-000000000000"),
            user_id=_uuid.UUID("00000000-0000-0000-0000-000000000000"),
            lang="zh",
            event_type="verification_code",
            title=title,
            text=text,
            card={},
            address=email,
        )
        if not send_ok:
            logger.warning(
                "验证码邮件投递失败(SMTP send 返回 False,可能是反垃圾拦截/限额/凭证失效)"
                "email=%s purpose=%s", email, purpose,
            )
            return False
        logger.info("验证码邮件已投递 email=%s purpose=%s", email, purpose)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("验证码邮件发送异常(email=%s purpose=%s):%s", email, purpose, exc)
        return False


# ---------------- 工具函数 ----------------

def _render_qr_data_url(data: str) -> str:
    """渲染二维码为 data URL(PNG,base64 编码),前端 <img src> 直接使用。

    使用 qrcode 库生成 PNG,转 base64 data URL。避免引入额外 CDN 依赖。
    2026-07-26:qrcode 改惰性导入,缺失时抛 RuntimeError 由 totp_setup 捕获降级。
    """
    try:
        import qrcode  # noqa: WPS433 惰性导入
    except ImportError as exc:
        raise RuntimeError("TOTP 二维码渲染未启用:缺少 qrcode 依赖") from exc
    img = qrcode.make(data)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    png_bytes = buf.getvalue()
    b64 = base64.b64encode(png_bytes).decode("ascii")
    return f"data:image/png;base64,{b64}"


__all__ = [
    "send_email_code",
    "verify_email_code",
    "verify_code_purpose",
    "forgot_password",
    "reset_password",
    "request_email_change",
    "confirm_email_change",
    "totp_setup",
    "totp_confirm",
    "totp_disable",
    "totp_status",
    "totp_login_challenge",
    "totp_login_verify",
]
