"""注册验证码服务 (Captcha Service / 註冊驗證碼服務)

QF-P2-5(solo-018 S-1):纯 SVG 算术/图形验证码,零 Pillow 依赖,Redis 存储。
QF-P3-6(2026-07-26):扩展 captcha_provider 支持 hCaptcha / Cloudflare Turnstile。

设计原则 Design Principles
--------------------------
- **零新依赖**: 纯字符串拼接 SVG + base64,不调 PIL/字体文件,Docker 镜像不变重。
- **简单优先**: 用户原话"简单的登录验证码模块不要邮箱验证码"——目标是阻拦
  自动脚本批量注册,不是抗 OCR 高手。算术 + 4 位字母数字足够。
- **TTL + 单次使用**: 答案 SHA256 hash 存 Redis,TTL=300s,校验后立即 delete 防重放,
  与 oauth_service._generate_state 同款机制(参考文档库/oauth-china-providers.md)。
- **管理员可配置**: ``settings.captcha_enabled`` 控制总开关;
  ``settings.captcha_type`` 切换 arithmetic/image;关闭后注册页不显示验证码控件。
- **Provider 切换**(QF-P3-6): ``settings.captcha_provider`` 在 arithmetic / hcaptcha /
  turnstile 之间切换;arithmetic 走本地 SVG + Redis,后两者走对应 siteverify API。
  默认 arithmetic 保持 solo-018 行为不变(向后兼容)。

API
---
- ``generate_captcha()`` -> ``{captcha_id, type, svg_base64}`` (arithmetic/image)
- ``verify_captcha(captcha_id, answer)`` -> bool(单次使用,失败/成功都 delete)
- ``verify_hcaptcha(token, remote_ip=None)`` -> bool(hCaptcha siteverify)
- ``verify_turnstile(token, remote_ip=None)`` -> bool(Turnstile siteverify)

参考文档 Reference
------------------
- 选型决策: ``.trae/knowledge-base/参考文档库/github-captcha.md``
- 实现: 纯 SVG,前端 ``<img src="data:image/svg+xml;base64,...">`` 直接渲染。
- hCaptcha: https://docs.hcaptcha.com/#server-side
- Turnstile: https://developers.cloudflare.com/turnstile/get-started/server-side-validation/
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import random
import secrets
import time
from dataclasses import dataclass

from common.config import settings

logger = logging.getLogger(__name__)

# hCaptcha / Turnstile siteverify 端点(QF-P3-6)
_HCAPTCHA_SITEVERIFY_URL = "https://api.hcaptcha.io/siteverify"
_TURNSTILE_SITEVERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
# 第三方 siteverify 超时(秒)—— 网络调用兜底,避免后端被外部 API 拖死
_EXTERNAL_VERIFY_TIMEOUT_SEC = 10.0

# ---------------- 常量 ----------------

# Redis key 前缀 + TTL(与 oauth_service._OAUTH_STATE_PREFIX 同风格)
_CAPTCHA_REDIS_PREFIX = "cc:captcha"
_CAPTCHA_TTL_SEC = 300  # 5 分钟(用户填表时间)

# 图形验证码字符集:排除易混字符 0/O/1/I/l
_CAPTCHA_CHARSET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
_CAPTCHA_DEFAULT_LENGTH = 4

# SVG 画布尺寸
_SVG_WIDTH = 130
_SVG_HEIGHT = 44


@dataclass
class CaptchaResult:
    """验证码生成结果。

    Attributes:
        captcha_id: Redis key 后缀(secrets.token_hex(16)),前端提交时回传
        captcha_type: "arithmetic" 或 "image",前端据此渲染输入框 placeholder
        svg_base64: SVG 字符串的 base64 编码,前端直接拼到 data URI
    """

    captcha_id: str
    captcha_type: str
    svg_base64: str


# ---------------- 公开 API ----------------


async def generate_captcha() -> CaptchaResult | None:
    """生成一个验证码(根据 settings.captcha_provider + captcha_type 路由)。

    QF-P3-6 扩展:
    - provider=arithmetic(默认):走 solo-018 本地 SVG + Redis hash 流程,
      根据 captcha_type 选 arithmetic/image。
    - provider=hcaptcha / turnstile:第三方 widget 由前端渲染,后端无需生成 SVG。
      返回 None,前端 CaptchaWidget 应在 provider 切换时改渲染第三方 widget
      (本任务不改前端,留作后续任务);若仍走本函数返回 None,调用方降级为不校验。

    Returns:
        CaptchaResult: 验证码信息(captcha_id + svg_base64);若 captcha_enabled=False
        / provider 非 arithmetic / Redis 不可用,返回 None(调用方降级为不校验)。
    """
    if not settings.captcha_enabled:
        logger.debug("captcha 已被管理员关闭,跳过生成")
        return None

    # QF-P3-6:provider 非 arithmetic 时不生成 SVG(第三方 widget 自管 token)
    provider = getattr(settings, "captcha_provider", "arithmetic")
    if provider != "arithmetic":
        logger.debug("captcha_provider=%s,后端不生成 SVG(前端渲染第三方 widget)", provider)
        return None

    captcha_type = settings.captcha_type or "arithmetic"
    if captcha_type == "arithmetic":
        svg, answer = _generate_arithmetic_svg()
    elif captcha_type == "image":
        svg, answer = _generate_image_svg(settings.captcha_length or _CAPTCHA_DEFAULT_LENGTH)
    else:
        logger.warning("未知 captcha_type=%s,回退到 arithmetic", captcha_type)
        svg, answer = _generate_arithmetic_svg()

    captcha_id = secrets.token_hex(16)
    answer_hash = _hash_answer(answer)
    redis_key = f"{_CAPTCHA_REDIS_PREFIX}:{captcha_id}"
    redis_value = json.dumps({"answer_hash": answer_hash, "ts": int(time.time())})

    try:
        from common.redis_client import get_redis
        redis = get_redis()
        await redis.set(redis_key, redis_value, ex=_CAPTCHA_TTL_SEC)
    except Exception as exc:  # noqa: BLE001
        # Redis 不可用:降级放行,不阻断注册流程(与 oauth state 同款降级策略)
        logger.warning("captcha 写 Redis 失败(降级不校验): %s", exc)
        return None

    svg_b64 = base64.b64encode(svg.encode("utf-8")).decode("ascii")
    return CaptchaResult(captcha_id=captcha_id, captcha_type=captcha_type, svg_base64=svg_b64)


async def verify_captcha(captcha_id: str, answer: str) -> bool:
    """校验验证码(单次使用:校验后立即删除防重放)。

    QF-P3-6 扩展:按 ``settings.captcha_provider`` 路由
    ---------------------------------------------------
    - **arithmetic**(默认,solo-018 行为):走本地 Redis hash 校验。
      ``captcha_id`` 是 generate_captcha 返回的 token hex;``answer`` 是用户输入的字符串。
      单次使用:校验后立即删除 Redis key 防重放。
    - **hcaptcha**:走 ``verify_hcaptcha``。
      ``captcha_id`` 被忽略(可为空);``answer`` 是前端 hCaptcha widget 提交的 token
      (hCaptcha token 一次性,服务端 siteverify 后即失效,无需本地 Redis 删除)。
    - **turnstile**:走 ``verify_turnstile``。同 hcaptcha,``answer`` 是 Turnstile token。

    Args:
        captcha_id: arithmetic 模式下是 generate_captcha 返回的 id;
                    hcaptcha/turnstile 模式下被忽略。
        answer: arithmetic 模式下是用户输入的字符串(数字 / 字母数字);
                hcaptcha/turnstile 模式下是前端 widget 提交的 token。

    Returns:
        True=校验通过;False=校验失败/已过期/captcha 关闭但被启用时未配置;
        **captcha_enabled=False 时返回 True**(降级放行,不阻断注册)。
    """
    if not settings.captcha_enabled:
        return True

    provider = getattr(settings, "captcha_provider", "arithmetic")
    if provider == "hcaptcha":
        # answer 即 hCaptcha token;captcha_id 忽略
        return await verify_hcaptcha(answer)
    if provider == "turnstile":
        # answer 即 Turnstile token;captcha_id 忽略
        return await verify_turnstile(answer)

    # ---- 默认 arithmetic / image(solo-018 行为,向后兼容)----
    if not captcha_id or not answer:
        return False

    redis_key = f"{_CAPTCHA_REDIS_PREFIX}:{captcha_id}"
    try:
        from common.redis_client import get_redis
        redis = get_redis()
        stored = await redis.get(redis_key)
        if stored is None:
            return False  # 过期或不存在
        # 单次使用:校验后立即删除(无论成功失败)
        await redis.delete(redis_key)
        if isinstance(stored, bytes):
            stored = stored.decode("utf-8")
        data = json.loads(stored)
        answer_hash = data.get("answer_hash", "")
        if not answer_hash:
            return False
        return _hash_answer(answer.strip()) == answer_hash
    except Exception as exc:  # noqa: BLE001
        logger.warning("captcha 读 Redis 失败(降级放行): %s", exc)
        return True  # Redis 不可用时降级放行,不阻断注册


# ---------------- hCaptcha / Cloudflare Turnstile(QF-P3-6)----------------


async def verify_hcaptcha(token: str, remote_ip: str | None = None) -> bool:
    """校验 hCaptcha token(POST https://api.hcaptcha.io/siteverify)。

    Args:
        token: 前端 hCaptcha widget 提交的 ``hcaptcha_response`` token(一次性,服务端校验即失效)。
        remote_ip: 可选,客户端真实 IP(用于 hCaptcha 风控参考,不强制)。

    Returns:
        True=校验通过(success=True);False=token 为空 / secret_key 未配置 / 网络失败 /
        hCaptcha 返回 success=False。

    降级策略:secret_key 未配置时返回 False(明确拒绝,不静默放行);
              网络异常时返回 False(避免后端被外部 API 拖死时静默放行)。
    """
    secret_key = settings.hcaptcha_secret_key
    if not secret_key:
        logger.warning("captcha_provider=hcaptcha 但 hcaptcha_secret_key 未配置,拒绝校验")
        return False
    if not token:
        return False

    # httpx 在 backend 已是核心依赖(routes.py / penetration_test.py 都用);
    # 延迟 import 避免模块加载时强依赖(与 redis import 同款风格)。
    try:
        import httpx
    except ImportError as exc:  # pragma: no cover - httpx 是核心依赖,不应缺失
        logger.error("httpx 未安装,hCaptcha 校验失败: %s", exc)
        return False

    payload: dict[str, str] = {"secret": secret_key, "response": token}
    if remote_ip:
        payload["remoteip"] = remote_ip

    try:
        async with httpx.AsyncClient(timeout=_EXTERNAL_VERIFY_TIMEOUT_SEC) as client:
            resp = await client.post(_HCAPTCHA_SITEVERIFY_URL, data=payload)
            resp.raise_for_status()
            data = resp.json()
    except Exception as exc:  # noqa: BLE001
        logger.warning("hCaptcha siteverify 网络异常(拒绝校验): %s", exc)
        return False

    ok = bool(data.get("success"))
    if not ok:
        # 失败原因:invalid-input-response / invalid-input-secret / timeout-or-duplicate 等
        logger.info(
            "hCaptcha 校验失败: error_codes=%s",
            data.get("error-codes", []),
        )
    return ok


async def verify_turnstile(token: str, remote_ip: str | None = None) -> bool:
    """校验 Cloudflare Turnstile token(POST https://challenges.cloudflare.com/turnstile/v0/siteverify)。

    Args:
        token: 前端 Turnstile widget 提交的 ``cf-turnstile-response`` token(一次性)。
        remote_ip: 可选,客户端真实 IP。

    Returns:
        True=校验通过(success=True);False=token 为空 / secret_key 未配置 / 网络失败 /
        Turnstile 返回 success=False。

    降级策略:与 verify_hcaptcha 一致 —— 未配置 / 网络失败均返回 False(不静默放行)。
    """
    secret_key = settings.turnstile_secret_key
    if not secret_key:
        logger.warning("captcha_provider=turnstile 但 turnstile_secret_key 未配置,拒绝校验")
        return False
    if not token:
        return False

    try:
        import httpx
    except ImportError as exc:  # pragma: no cover
        logger.error("httpx 未安装,Turnstile 校验失败: %s", exc)
        return False

    payload: dict[str, str] = {"secret": secret_key, "response": token}
    if remote_ip:
        payload["remoteip"] = remote_ip

    try:
        async with httpx.AsyncClient(timeout=_EXTERNAL_VERIFY_TIMEOUT_SEC) as client:
            resp = await client.post(_TURNSTILE_SITEVERIFY_URL, data=payload)
            resp.raise_for_status()
            data = resp.json()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Turnstile siteverify 网络异常(拒绝校验): %s", exc)
        return False

    ok = bool(data.get("success"))
    if not ok:
        logger.info(
            "Turnstile 校验失败: error_codes=%s",
            data.get("error-codes", []),
        )
    return ok


# ---------------- SVG 生成 ----------------


def _generate_arithmetic_svg() -> tuple[str, str]:
    """生成算术验证码 SVG: ``a op b = ?``,答案为数字字符串。

    运算符 + - ×,结果控制在 0-81 之间(避免减出负数/乘出大数)。
    """
    a = random.randint(1, 9)
    b = random.randint(1, 9)
    op = random.choice(["+", "-", "×"])
    if op == "+":
        answer = a + b
    elif op == "-":
        # 保证非负
        if a < b:
            a, b = b, a
        answer = a - b
    else:  # ×
        # 限制乘数范围避免结果过大
        a = random.randint(1, 9)
        b = random.randint(1, 9)
        answer = a * b

    text = f"{a} {op} {b} = ?"
    svg = _render_svg_text(text)
    return svg, str(answer)


def _generate_image_svg(length: int = _CAPTCHA_DEFAULT_LENGTH) -> tuple[str, str]:
    """生成图形验证码 SVG: ``length`` 位字母数字,大小写不敏感校验。

    排除 0/O/1/I 等易混字符;每个字符随机倾斜 ±15°、随机颜色。
    """
    chars = [random.choice(_CAPTCHA_CHARSET) for _ in range(length)]
    answer = "".join(chars)

    # 字符间距 + 起始 x
    char_width = _SVG_WIDTH // (length + 1)
    svg_chars = []
    for i, ch in enumerate(chars):
        x = char_width * (i + 1)
        y = _SVG_HEIGHT // 2 + random.randint(-4, 4)
        rotation = random.randint(-15, 15)
        color = _random_color()
        font_size = random.randint(22, 28)
        svg_chars.append(
            f'<text x="{x}" y="{y}" font-size="{font_size}" '
            f'font-family="Arial,sans-serif" font-weight="bold" '
            f'fill="{color}" text-anchor="middle" '
            f'transform="rotate({rotation} {x} {y})">{ch}</text>'
        )

    # 干扰线(3 条)
    svg_lines = [
        f'<line x1="{random.randint(0,_SVG_WIDTH)}" y1="{random.randint(0,_SVG_HEIGHT)}" '
        f'x2="{random.randint(0,_SVG_WIDTH)}" y2="{random.randint(0,_SVG_HEIGHT)}" '
        f'stroke="{_random_color()}" stroke-width="1" opacity="0.4"/>'
        for _ in range(3)
    ]

    # 噪点(40 个小圆点)
    svg_dots = [
        f'<circle cx="{random.randint(0,_SVG_WIDTH)}" cy="{random.randint(0,_SVG_HEIGHT)}" '
        f'r="1" fill="{_random_color()}" opacity="0.5"/>'
        for _ in range(40)
    ]

    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{_SVG_WIDTH}" height="{_SVG_HEIGHT}" '
        f'viewBox="0 0 {_SVG_WIDTH} {_SVG_HEIGHT}">'
        f'<rect width="100%" height="100%" fill="#f5f5f5"/>'
        f'{"".join(svg_lines)}'
        f'{"".join(svg_dots)}'
        f'{"".join(svg_chars)}'
        f'</svg>'
    )
    # 图形模式答案大小写不敏感(校验时统一 upper)
    return svg, answer.upper()


def _render_svg_text(text: str) -> str:
    """渲染纯文本 SVG(算术模式用,无字符倾斜)。"""
    svg_chars = []
    # 单行居中
    x = _SVG_WIDTH // 2
    y = _SVG_HEIGHT // 2 + 6
    color = _random_color()
    svg_chars.append(
        f'<text x="{x}" y="{y}" font-size="22" font-family="Arial,sans-serif" '
        f'font-weight="bold" fill="{color}" text-anchor="middle">{text}</text>'
    )

    # 干扰线(2 条)+ 噪点(30 个)
    svg_lines = [
        f'<line x1="{random.randint(0,_SVG_WIDTH)}" y1="{random.randint(0,_SVG_HEIGHT)}" '
        f'x2="{random.randint(0,_SVG_WIDTH)}" y2="{random.randint(0,_SVG_HEIGHT)}" '
        f'stroke="{_random_color()}" stroke-width="1" opacity="0.3"/>'
        for _ in range(2)
    ]
    svg_dots = [
        f'<circle cx="{random.randint(0,_SVG_WIDTH)}" cy="{random.randint(0,_SVG_HEIGHT)}" '
        f'r="1" fill="{_random_color()}" opacity="0.4"/>'
        for _ in range(30)
    ]

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{_SVG_WIDTH}" height="{_SVG_HEIGHT}" '
        f'viewBox="0 0 {_SVG_WIDTH} {_SVG_HEIGHT}">'
        f'<rect width="100%" height="100%" fill="#f5f5f5"/>'
        f'{"".join(svg_lines)}'
        f'{"".join(svg_dots)}'
        f'{"".join(svg_chars)}'
        f'</svg>'
    )


def _hash_answer(answer: str) -> str:
    """对答案做 SHA256 hash(大小写不敏感:图形模式 answer.upper();算术模式数字不受影响)。

    hash 而非明文存 Redis,即使 Redis 被读也无法直接拿到答案。
    """
    normalized = answer.strip().upper()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _random_color() -> str:
    """生成随机深色 hex 字符串(浅背景下保证可读性)。"""
    # r/g/b 范围 0-128(深色),避免浅色字符在浅背景下不可见
    r = random.randint(0, 128)
    g = random.randint(0, 128)
    b = random.randint(0, 128)
    return f"#{r:02x}{g:02x}{b:02x}"


__all__ = [
    "CaptchaResult",
    "generate_captcha",
    "verify_captcha",
    "verify_hcaptcha",
    "verify_turnstile",
]
