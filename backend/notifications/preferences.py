"""通知偏好管理:语言偏好 + 通道偏好(14 渠道)。

- 语言偏好存于 ``User.language``(zh / en,默认 zh)。
- 通道偏好存于 ``NotificationPreference.channels_config``(JSONB),每用户一行。
- ``list_recipients`` 供 NotificationBus 扇出:返回租户内所有活跃用户及其语言与通道配置
  (返回已解密的明文配置,供通知器直接使用)。

channels_config 结构(14 渠道):
    {
      "in_app": {"enabled": true},
      "email": {"enabled": false, "address": "user@example.com"},
      "feishu": {"enabled": false, "address": "ou_xxxxx"},
      "telegram": {"enabled": false, "address": "123456789"},
      "webhook": {"enabled": false, "address": "https://example.com/hook"},
      "dingtalk": {"enabled": false, "address": "https://oapi.dingtalk.com/...",
                   "secret": "<加密>"},
      "wechat_work": {"enabled": false, "address": "https://qyapi.weixin.qq.com/..."},
      "discord": {"enabled": false, "address": "https://discord.com/api/webhooks/..."},
      "slack": {"enabled": false, "address": "https://hooks.slack.com/services/..."},
      "sms": {"enabled": false, "address": "+8613800138000"},
      "bark": {"enabled": false, "address": "<device_key>",
               "server_url": "https://api.day.app"},
      "pushover": {"enabled": false, "address": "<user_key>",
                   "app_token": "<加密>"},
      "pushbullet": {"enabled": false, "address": "<api_key>"},
      "gotify": {"enabled": false, "address": "<app_token>",
                 "server_url": "https://gotify.example.com"}
    }

敏感字段(address 中含密钥的 / secret / app_token / api_key)落库前 Fernet 加密,
``list_recipients`` 返回时解密供通知器使用;对外展示时脱敏(见 routes.py)。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from common.models import NotificationPreference, User
from saas.kms import decrypt_value, encrypt_value, mask_value

logger = logging.getLogger(__name__)

# 默认通道配置(站内信默认开启,其余默认关闭)
DEFAULT_CHANNELS_CONFIG: dict[str, dict[str, Any]] = {
    "in_app": {"enabled": True},
    "email": {"enabled": False},
    "feishu": {"enabled": False},
    "telegram": {"enabled": False},
    "webhook": {"enabled": False},
    "dingtalk": {"enabled": False},
    "wechat_work": {"enabled": False},
    "discord": {"enabled": False},
    "slack": {"enabled": False},
    "sms": {"enabled": False},
    "bark": {"enabled": False},
    "pushover": {"enabled": False},
    "pushbullet": {"enabled": False},
    "gotify": {"enabled": False},
    "apprise": {"enabled": False},
}

# 全部支持的通道标识(15 渠道;apprise 为 Apprise 统一网关,支持 100+ 服务)
ALL_CHANNELS: tuple[str, ...] = (
    "in_app",
    "email",
    "feishu",
    "telegram",
    "webhook",
    "dingtalk",
    "wechat_work",
    "discord",
    "slack",
    "sms",
    "bark",
    "pushover",
    "pushbullet",
    "gotify",
    "apprise",
)

# 需要落库加密的敏感字段名(值在 DB 中以 Fernet 密文存储)。
# 注意:address 字段对多数渠道而言就是 webhook URL / 密钥,统一加密;
#      in_app 无 address,跳过。解密在 list_recipients 返回前进行。
_SENSITIVE_KEYS: tuple[str, ...] = (
    "address",
    "secret",
    "app_token",
    "api_key",
    "api_secret",
    "device_key",
    "user_key",
    "access_token",
)

# in_app 通道不含敏感字段(无 address),跳过加密
_NON_SENSITIVE_CHANNELS: tuple[str, ...] = ("in_app",)


async def get_or_create_preference(
    session: AsyncSession, tenant_id: uuid.UUID, user_id: uuid.UUID
) -> NotificationPreference:
    """获取用户通知偏好,不存在则按默认创建(并发安全)。

    调用方需已设置 RLS 租户上下文。

    修复原因:原"先查后插"在并发请求(如同时打开 /notifications 页面)下存在
    TOCTOU 竞态——两个请求同时发现 pref 不存在并各自尝试 INSERT,后插入者触发
    asyncpg.UniqueViolationError(unique constraint
    ``ix_notification_preferences_user_id``),接口返回 500。改用 PostgreSQL
    ``INSERT ... ON CONFLICT (user_id) DO NOTHING`` + 二次 SELECT,无论是否
    发生并发竞争都不会抛 IntegrityError,并返回最终落库的那一行。
    """
    # 快路径:多数情况下偏好已存在,直接命中返回
    stmt = select(NotificationPreference).where(
        NotificationPreference.user_id == user_id
    )
    result = await session.execute(stmt)
    pref = result.scalar_one_or_none()
    if pref is not None:
        return pref

    # 慢路径:偏好不存在,使用 ON CONFLICT DO NOTHING 安全插入。
    # 并发场景下即便多个请求同时 INSERT,数据库层会忽略冲突行,不会抛
    # IntegrityError,从而避免 500。id 列的 Python 端 default(_gen_uuid)
    # 与 updated_at 的 server_default(now())由 SQLAlchemy/数据库自动填充。
    insert_stmt = (
        pg_insert(NotificationPreference)
        .values(
            tenant_id=tenant_id,
            user_id=user_id,
            channels_config=_deep_copy_default(),
        )
        .on_conflict_do_nothing(
            index_elements=[NotificationPreference.user_id]
        )
    )
    await session.execute(insert_stmt)

    # 二次查询拿到落库行(可能是本次 INSERT 的,也可能是并发请求 INSERT 的)
    result = await session.execute(stmt)
    pref = result.scalar_one_or_none()
    if pref is None:
        # 理论上不会走到这里:ON CONFLICT DO NOTHING 后行必然存在。
        # 若真发生(RLS 阻断 / 并发删除等极端情况),给出明确错误便于排查。
        raise RuntimeError(
            f"无法获取或创建通知偏好(user_id={user_id}),请检查 RLS 上下文"
        )
    return pref


async def update_channels(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    channels_config: dict[str, Any],
) -> NotificationPreference:
    """更新用户通道偏好(合并更新,保留未提及通道的既有配置)。

    仅保留 ALL_CHANNELS 内的通道键,未知键忽略。每通道需含 enabled(bool),
    其余字段(address / secret / app_token 等)可选,敏感字段落库前加密。

    敏感字段合并规则(防止前端回传脱敏值导致密钥被覆盖/清空):
    - 提交值为掩码占位 ``"***"`` 或已是 Fernet 密文 → 视为未变更,保留已存储加密值;
    - 提交值为空串 → 视为清空该字段;
    - 提交值为新明文 → 落库前加密。
    未在 payload 中出现的通道保留其既有配置(不丢失已配置的密钥)。
    """
    pref = await get_or_create_preference(session, tenant_id, user_id)
    existing = pref.channels_config if pref.channels_config else _deep_copy_default()
    merged = _deep_copy_default()
    for ch in ALL_CHANNELS:
        if ch in channels_config and isinstance(channels_config[ch], dict):
            submitted = _sanitize_entry(ch, channels_config[ch])
            merged[ch] = _encrypt_entry(
                ch, _merge_entry(ch, submitted, existing.get(ch, {}))
            )
        else:
            # 未提及的通道保留既有配置(不丢失已配置的密钥)
            merged[ch] = existing.get(ch, merged[ch])
    pref.channels_config = merged
    await session.flush()
    return pref


async def get_language(session: AsyncSession, user_id: uuid.UUID) -> str:
    """返回用户语言偏好(zh / en),默认 zh。"""
    stmt = select(User.language).where(User.id == user_id)
    result = await session.execute(stmt)
    lang = result.scalar_one_or_none()
    return lang or "zh"


async def set_language(
    session: AsyncSession, user_id: uuid.UUID, lang: str
) -> User:
    """设置用户语言偏好(zh / en),返回更新后的 User。"""
    if lang not in ("zh", "en"):
        raise ValueError(f"不支持的语言: {lang}(仅支持 zh / en)")
    stmt = select(User).where(User.id == user_id)
    result = await session.execute(stmt)
    user = result.scalar_one_or_none()
    if user is None:
        raise ValueError(f"用户不存在: {user_id}")
    user.language = lang
    await session.flush()
    return user


async def list_recipients(
    session: AsyncSession, tenant_id: uuid.UUID
) -> list[dict[str, Any]]:
    """列出租户内所有活跃用户的通知接收信息(供 NotificationBus 扇出)。

    返回列表,每项含:user_id / language / channels_config(已解密明文,
    供通知器直接使用)/ event_types(订阅类别开关,供 event_bus 过滤)。
    无偏好的用户按默认(站内信开启,全部类别订阅)处理。
    """
    # 用户表查询走 RLS(调用方已 set_tenant_id);偏好表 LEFT JOIN
    stmt = (
        select(User, NotificationPreference)
        .outerjoin(
            NotificationPreference,
            NotificationPreference.user_id == User.id,
        )
        .where(User.is_active.is_(True))
    )
    result = await session.execute(stmt)
    rows = result.all()
    recipients: list[dict[str, Any]] = []
    for user, pref in rows:
        channels = pref.channels_config if pref is not None else _deep_copy_default()
        # 解密敏感字段,供通知器使用明文
        channels = _decrypt_all(channels)
        recipients.append(
            {
                "user_id": user.id,
                "language": user.language or "zh",
                "channels_config": channels,
                # 2026-07-27(solo-003 S-2):订阅类别开关(event_bus 按类别过滤)。
                # None/空 dict = 未配置 = 全部订阅(默认订阅,不漏通知)。
                "event_types": dict(pref.event_types) if pref is not None and pref.event_types else {},
            }
        )
    return recipients


async def sync_binding_channel(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    channel: str,
    address: str | None,
) -> None:
    """IM 绑定状态同步到通知渠道配置(solo-003 S-2)。

    - ``address`` 非空:绑定成功 → 写入渠道 address 并启用该渠道
      (用户原话:"把官方机器人拉进去就可以获取自己账号的通知",绑定期望即收通知);
    - ``address`` 为 None:解绑 → 清空 address 并停用该渠道(防通知发到已解绑目标)。

    复用 ``update_channels``(合并更新 + 敏感字段加密),不触碰其他渠道配置。
    调用方需持有已建 RLS 上下文(或 bypass)的 session;仅 flush,由调用方 commit。
    """
    if channel not in ("feishu", "telegram"):
        raise ValueError(f"不支持的绑定同步渠道: {channel}")
    if address:
        await update_channels(
            session, tenant_id, user_id,
            {channel: {"enabled": True, "address": address}},
        )
    else:
        await update_channels(
            session, tenant_id, user_id,
            {channel: {"enabled": False, "address": ""}},
        )


def is_channel_enabled(channels_config: dict[str, Any], channel: str) -> bool:
    """判断某通道是否启用(默认 in_app 启用,其余关闭)。"""
    entry = channels_config.get(channel)
    if not isinstance(entry, dict):
        return channel == "in_app"
    return bool(entry.get("enabled", False))


def get_channel_address(channels_config: dict[str, Any], channel: str) -> str:
    """获取某通道的接收地址(已解密明文,邮箱 / open_id / chat_id / url / phone)。"""
    entry = channels_config.get(channel)
    if not isinstance(entry, dict):
        return ""
    return str(entry.get("address", "") or "")


def get_channel_config(
    channels_config: dict[str, Any], channel: str
) -> dict[str, Any]:
    """获取某通道的完整配置(已解密明文),供通知器读取 webhook_url / secret 等。"""
    entry = channels_config.get(channel)
    if not isinstance(entry, dict):
        return {}
    return dict(entry)


def mask_channel_config(channels_config: dict[str, Any]) -> dict[str, Any]:
    """脱敏通道配置(用于对外展示):敏感字段替换为掩码,保留 enabled 与非敏感字段。

    输入应为已解密的明文配置(由 routes 层先解密再脱敏),或 DB 中的密文配置
    (此时掩码显示为 *** 亦可,但不暴露真实值)。
    """
    masked: dict[str, dict[str, Any]] = {}
    for ch, entry in channels_config.items():
        if not isinstance(entry, dict):
            continue
        if ch in _NON_SENSITIVE_CHANNELS:
            masked[ch] = dict(entry)
            continue
        new_entry: dict[str, Any] = {}
        for k, v in entry.items():
            if k in _SENSITIVE_KEYS and isinstance(v, str) and v:
                new_entry[k] = mask_value(v) if not _is_encrypted(v) else "***"
            else:
                new_entry[k] = v
        masked[ch] = new_entry
    return masked


# ---------------- 内部辅助 ----------------

# 脱敏回传时敏感字段的占位符(mask_channel_config 对已加密值显示为 "***")
_MASK_PLACEHOLDER = "***"


def _merge_entry(
    channel: str,
    submitted: dict[str, Any],
    existing: dict[str, Any],
) -> dict[str, Any]:
    """合并单通道提交值与已存储值。

    敏感字段若提交值为掩码占位 ``"***"`` 或已是 Fernet 密文,视为未变更,
    保留已存储的加密值(防止脱敏回传覆盖真实密钥);提交值为空串则清空;
    其余(新明文)保持原样,交由 _encrypt_entry 落库前加密。非敏感字段原样采用提交值。
    """
    if channel in _NON_SENSITIVE_CHANNELS:
        return submitted
    merged = dict(submitted)
    existing = existing if isinstance(existing, dict) else {}
    for key in _SENSITIVE_KEYS:
        if key not in merged:
            continue
        val = merged[key]
        if not isinstance(val, str):
            continue
        if val == _MASK_PLACEHOLDER or _is_encrypted(val):
            # 未变更:保留已存储加密值;既无存储值则移除该键
            if existing.get(key):
                merged[key] = existing[key]
            else:
                merged.pop(key, None)
        # val 为空串(清空)或新明文:保持原样,交由 _encrypt_entry 处理
    return merged


def _sanitize_entry(channel: str, raw: dict[str, Any]) -> dict[str, Any]:
    """规范化单通道配置:确保 enabled 为 bool,字符串字段转为 str。"""
    entry: dict[str, Any] = {}
    for k, v in raw.items():
        if k == "enabled":
            entry[k] = bool(v)
        elif isinstance(v, str):
            entry[k] = v
        elif v is None:
            entry[k] = ""
        else:
            entry[k] = str(v)
    entry.setdefault("enabled", False)
    return entry


def _encrypt_entry(channel: str, entry: dict[str, Any]) -> dict[str, Any]:
    """加密单通道配置中的敏感字段(落库前调用)。"""
    if channel in _NON_SENSITIVE_CHANNELS:
        return entry
    encrypted = dict(entry)
    for key in _SENSITIVE_KEYS:
        if key in encrypted and isinstance(encrypted[key], str) and encrypted[key]:
            encrypted[key] = encrypt_value(encrypted[key])
    return encrypted


def _decrypt_entry(channel: str, entry: dict[str, Any]) -> dict[str, Any]:
    """解密单通道配置中的敏感字段(读取后调用)。"""
    if channel in _NON_SENSITIVE_CHANNELS:
        return entry
    decrypted = dict(entry)
    for key in _SENSITIVE_KEYS:
        if key in decrypted and isinstance(decrypted[key], str) and decrypted[key]:
            decrypted[key] = decrypt_value(decrypted[key])
    return decrypted


def _decrypt_all(channels_config: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """解密全部通道配置(返回明文副本)。"""
    result: dict[str, dict[str, Any]] = {}
    for ch, entry in channels_config.items():
        if isinstance(entry, dict):
            result[ch] = _decrypt_entry(ch, entry)
        else:
            result[ch] = {"enabled": False}
    return result


def _is_encrypted(value: str) -> bool:
    """判断字符串是否为 Fernet 密文。"""
    return value.startswith("gAAAAA")


def _deep_copy_default() -> dict[str, dict[str, Any]]:
    """深拷贝默认通道配置(避免共享可变默认值)。"""
    return {ch: dict(cfg) for ch, cfg in DEFAULT_CHANNELS_CONFIG.items()}


__all__ = [
    "DEFAULT_CHANNELS_CONFIG",
    "ALL_CHANNELS",
    "get_or_create_preference",
    "update_channels",
    "get_language",
    "set_language",
    "list_recipients",
    "sync_binding_channel",
    "is_channel_enabled",
    "get_channel_address",
    "get_channel_config",
    "mask_channel_config",
]
