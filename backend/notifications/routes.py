"""通知偏好与站内信路由。

- ``GET /api/v1/notifications/preferences``:查询当前用户通知偏好(语言 + 通道)。
- ``PUT /api/v1/notifications/preferences``:更新偏好(语言 / 通道配置)。
- ``GET /api/v1/notifications/in-app``:查询站内信列表(支持 only_unread 过滤)。
- ``PUT /api/v1/notifications/in-app/{notif_id}/read``:标记站内信已读。
- ``GET /api/v1/notifications/channels``:列出所有可用通知渠道(15 种)。
- ``GET /api/v1/notifications/config``:获取用户通知渠道配置(敏感字段脱敏)。
- ``PUT /api/v1/notifications/config``:更新用户通知渠道配置(启用渠道 + 各渠道配置)。
- ``GET /api/v1/notifications/history``:通知投递历史(含各通道送达状态)。
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from common.db import get_db
from common.models import Notification, NotificationDeliveryLog, Role, User
from notifications.preferences import (
    _decrypt_all,
    get_channel_address,
    get_channel_config,
    get_or_create_preference,
    is_channel_enabled,
    mask_channel_config,
    set_language,
    update_channels,
)
from saas.dependencies import require_role

logger = logging.getLogger(__name__)

notification_router = APIRouter()


# ---------------- 偏好 ----------------


class ChannelsConfig(BaseModel):
    """通道配置:每通道含 enabled 与可选 address。"""

    in_app: dict[str, Any] = Field(default_factory=lambda: {"enabled": True})
    email: dict[str, Any] = Field(default_factory=lambda: {"enabled": False})
    feishu: dict[str, Any] = Field(default_factory=lambda: {"enabled": False})
    telegram: dict[str, Any] = Field(default_factory=lambda: {"enabled": False})
    webhook: dict[str, Any] = Field(default_factory=lambda: {"enabled": False})


class PreferenceRead(BaseModel):
    """通知偏好响应。"""

    model_config = ConfigDict(from_attributes=True)

    language: str
    channels_config: dict[str, Any]
    event_types: dict[str, bool]


class PreferenceUpdate(BaseModel):
    """通知偏好更新请求(字段均可选,仅传需修改项)。"""

    language: str | None = Field(default=None, pattern=r"^(zh|en)$")
    channels_config: dict[str, Any] | None = None
    event_types: dict[str, bool] | None = None


@notification_router.get("/preferences", response_model=PreferenceRead)
async def get_preferences(
    user: User = Depends(require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)),
    session: AsyncSession = Depends(get_db),
) -> PreferenceRead:
    """查询当前用户通知偏好(语言 + 通道配置)。"""
    pref = await get_or_create_preference(session, user.tenant_id, user.id)
    return PreferenceRead(
        language=user.language or "zh",
        channels_config=pref.channels_config,
        event_types=pref.event_types or {},
    )


@notification_router.put("/preferences", response_model=PreferenceRead)
async def put_preferences(
    payload: PreferenceUpdate,
    user: User = Depends(require_role(Role.tenant_admin, Role.trader, Role.risk)),
    session: AsyncSession = Depends(get_db),
) -> PreferenceRead:
    """更新通知偏好(语言 / 通道配置 / 事件类型订阅)。

    viewer 角色只读,不可修改(403)。
    """
    if payload.language is not None:
        await set_language(session, user.id, payload.language)
    if payload.channels_config is not None:
        await update_channels(session, user.tenant_id, user.id, payload.channels_config)
    if payload.event_types is not None:
        pref = await get_or_create_preference(session, user.tenant_id, user.id)
        pref.event_types = {k: bool(v) for k, v in payload.event_types.items()}
    await session.flush()
    await session.refresh(user)
    pref = await get_or_create_preference(session, user.tenant_id, user.id)
    return PreferenceRead(
        language=user.language or "zh",
        channels_config=pref.channels_config,
        event_types=pref.event_types or {},
    )


# ---------------- 站内信 ----------------


class NotificationRead(BaseModel):
    """站内信响应。"""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    type: str
    title: str
    content: str
    lang: str
    is_read: bool
    created_at: datetime


class NotificationList(BaseModel):
    """站内信列表响应。"""

    items: list[NotificationRead]
    total: int
    unread: int


@notification_router.get("/in-app", response_model=NotificationList)
async def list_in_app(
    only_unread: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)),
    session: AsyncSession = Depends(get_db),
) -> NotificationList:
    """查询当前用户站内信列表(按时间倒序)。"""
    base = (
        select(Notification)
        .where(Notification.user_id == user.id)
        .order_by(Notification.created_at.desc())
    )
    stmt = base
    if only_unread:
        stmt = base.where(Notification.is_read.is_(False))
    stmt = stmt.limit(limit).offset(offset)
    result = await session.execute(stmt)
    items = result.scalars().all()

    # 统计未读数
    unread_stmt = (
        select(Notification)
        .where(
            Notification.user_id == user.id,
            Notification.is_read.is_(False),
        )
    )
    unread_result = await session.execute(unread_stmt)
    unread_count = len(unread_result.scalars().all())

    return NotificationList(
        items=[NotificationRead.model_validate(n) for n in items],
        total=len(items),
        unread=unread_count,
    )


@notification_router.put("/in-app/{notif_id}/read", response_model=NotificationRead)
async def mark_read(
    notif_id: uuid.UUID,
    user: User = Depends(require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)),
    session: AsyncSession = Depends(get_db),
) -> NotificationRead:
    """标记指定站内信为已读(仅本人站内信可操作)。"""
    stmt = select(Notification).where(
        Notification.id == notif_id,
        Notification.user_id == user.id,
    )
    result = await session.execute(stmt)
    notif = result.scalar_one_or_none()
    if notif is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="站内信不存在")
    notif.is_read = True
    await session.flush()
    return NotificationRead.model_validate(notif)


# ---------------- Alertmanager 告警接收(对接飞书)----------------


@notification_router.post("/alerts")
async def receive_alertmanager_alerts(payload: dict[str, Any]) -> dict[str, str]:
    """Alertmanager webhook 接收端点:将告警格式化为文本,通过 FeishuBotClient
    群 webhook 推送到绑定飞书群(对接已有飞书通知系统)。

    无需鉴权(Alertmanager 为集群内部调用);凭证未配置时
    ``send_via_webhook`` 返回 False 并日志告警,不 mock 假发送。
    告警 payload 格式见 Alertmanager webhook_config(v4)。
    """
    from feishu.bot_client import FeishuBotClient

    alerts = payload.get("alerts", []) or []
    if not alerts:
        return {"status": "ignored", "sent": "false"}

    group_status = payload.get("status", "firing")
    lines: list[str] = [f"【告警 {group_status}】共 {len(alerts)} 条"]
    for a in alerts:
        labels = a.get("labels", {}) or {}
        annots = a.get("annotations", {}) or {}
        a_status = a.get("status", "firing")
        name = labels.get("alertname", "未知")
        sev = labels.get("severity", "-")
        tenant = labels.get("tenant_id", "-")
        summary = annots.get("summary", "")
        desc = annots.get("description", "")
        icon = "🔴" if a_status == "firing" else "🟢"
        lines.append(f"{icon} [{sev}] {name} | 租户:{tenant}")
        if summary:
            lines.append(f"  摘要:{summary}")
        if desc:
            lines.append(f"  详情:{desc}")

    client = FeishuBotClient.get_instance()
    sent = await client.send_via_webhook("\n".join(lines))
    return {"status": "ok", "sent": str(sent).lower()}


# ---------------- 通知渠道目录与配置----------------

# 15 渠道目录:渠道标识 → (中文名 / 英文名 / 描述 / 是否依赖全局配置 / 配置字段说明)
_CHANNEL_CATALOG: list[dict[str, Any]] = [
    {
        "channel": "in_app",
        "name_zh": "站内信",
        "name_en": "In-App",
        "needs_global_config": False,
        "needs_address": False,
        "config_fields": [],
        "description": "写入站内信表,前端通知中心展示",
    },
    {
        "channel": "email",
        "name_zh": "邮件",
        "name_en": "Email",
        "needs_global_config": True,
        "needs_address": True,
        "config_fields": ["address(邮箱)"],
        "description": "SMTP 邮件,依赖平台 SMTP 配置",
    },
    {
        "channel": "feishu",
        "name_zh": "飞书",
        "name_en": "Feishu",
        "needs_global_config": True,
        "needs_address": True,
        "config_fields": ["address(open_id,可选)"],
        "description": "飞书交互卡片,依赖平台飞书应用凭证",
    },
    {
        "channel": "telegram",
        "name_zh": "Telegram",
        "name_en": "Telegram",
        "needs_global_config": True,
        "needs_address": True,
        "config_fields": ["address(chat_id)"],
        "description": "Telegram Bot Markdown 消息,依赖平台 bot_token",
    },
    {
        "channel": "webhook",
        "name_zh": "通用 Webhook",
        "name_en": "Webhook",
        "needs_global_config": False,
        "needs_address": True,
        "config_fields": ["address(webhook URL)"],
        "description": "向自定义 URL POST JSON",
    },
    {
        "channel": "dingtalk",
        "name_zh": "钉钉",
        "name_en": "DingTalk",
        "needs_global_config": False,
        "needs_address": True,
        "config_fields": ["address(群机器人 webhook URL)", "secret(加签密钥,可选)"],
        "description": "钉钉群机器人 Markdown 消息,支持加签",
    },
    {
        "channel": "wechat_work",
        "name_zh": "企业微信",
        "name_en": "WeChat Work",
        "needs_global_config": False,
        "needs_address": True,
        "config_fields": ["address(群机器人 webhook URL)"],
        "description": "企业微信群机器人 Markdown 消息",
    },
    {
        "channel": "discord",
        "name_zh": "Discord",
        "name_en": "Discord",
        "needs_global_config": False,
        "needs_address": True,
        "config_fields": ["address(webhook URL)"],
        "description": "Discord Webhook Embed 消息",
    },
    {
        "channel": "slack",
        "name_zh": "Slack",
        "name_en": "Slack",
        "needs_global_config": False,
        "needs_address": True,
        "config_fields": ["address(webhook URL)"],
        "description": "Slack Webhook Block Kit 消息",
    },
    {
        "channel": "sms",
        "name_zh": "短信",
        "name_en": "SMS",
        "needs_global_config": True,
        "needs_address": True,
        "config_fields": ["address(手机号,带国际区号)"],
        "description": "短信(阿里云 / 腾讯云),依赖平台 SMS 服务商配置",
    },
    {
        "channel": "bark",
        "name_zh": "Bark",
        "name_en": "Bark",
        "needs_global_config": False,
        "needs_address": True,
        "config_fields": ["address(device_key)", "server_url(自建服务器,可选)"],
        "description": "Bark iOS 推送",
    },
    {
        "channel": "pushover",
        "name_zh": "Pushover",
        "name_en": "Pushover",
        "needs_global_config": False,
        "needs_address": True,
        "config_fields": ["address(user_key)", "app_token(应用 token)"],
        "description": "Pushover REST API 推送",
    },
    {
        "channel": "pushbullet",
        "name_zh": "Pushbullet",
        "name_en": "Pushbullet",
        "needs_global_config": False,
        "needs_address": True,
        "config_fields": ["address(access token)"],
        "description": "Pushbullet REST API 推送",
    },
    {
        "channel": "gotify",
        "name_zh": "Gotify",
        "name_en": "Gotify",
        "needs_global_config": False,
        "needs_address": True,
        "config_fields": ["address(app_token)", "server_url(自建服务器地址)"],
        "description": "Gotify 自建服务器 REST API 推送",
    },
    {
        "channel": "apprise",
        "name_zh": "Apprise 统一网关",
        "name_en": "Apprise Universal",
        "needs_global_config": False,
        "needs_address": True,
        "config_fields": ["address(Apprise URL 列表,逗号/空格/换行分隔,如 tgram://token/chat,bark://key@host)"],
        "description": "Apprise 统一通知库,一个渠道接入 100+ 服务(Telegram/Slack/Discord/Bark/Pushover/Gotify/邮件/短信等),需 pip install apprise",
    },
]


class ChannelInfo(BaseModel):
    """通知渠道元信息。"""

    channel: str
    name_zh: str
    name_en: str
    needs_global_config: bool
    needs_address: bool
    config_fields: list[str]
    description: str


class ChannelsList(BaseModel):
    """通知渠道列表响应。"""

    channels: list[ChannelInfo]
    total: int


@notification_router.get("/channels", response_model=ChannelsList)
async def list_channels(
    user: User = Depends(require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)),
) -> ChannelsList:
    """列出所有可用通知渠道(14 种)及各渠道配置说明。"""
    return ChannelsList(
        channels=[ChannelInfo(**c) for c in _CHANNEL_CATALOG],
        total=len(_CHANNEL_CATALOG),
    )


class NotificationConfigRead(BaseModel):
    """通知渠道配置响应(敏感字段脱敏)。"""

    language: str
    channels_config: dict[str, Any]


class NotificationConfigUpdate(BaseModel):
    """通知渠道配置更新请求。

    ``channels_config`` 为 14 渠道配置,每渠道含 ``enabled`` 与渠道专属字段
    (address / secret / app_token / server_url 等)。敏感字段落库前加密。
    """

    channels_config: dict[str, Any] = Field(
        ..., description="14 渠道配置,键为渠道标识,值为含 enabled 等字段的 dict"
    )


@notification_router.get("/config", response_model=NotificationConfigRead)
async def get_notification_config(
    user: User = Depends(require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)),
    session: AsyncSession = Depends(get_db),
) -> NotificationConfigRead:
    """获取当前用户通知渠道配置(敏感字段脱敏显示)。"""
    pref = await get_or_create_preference(session, user.tenant_id, user.id)
    # 脱敏:敏感字段(address / secret / app_token 等)替换为掩码
    masked = mask_channel_config(dict(pref.channels_config))
    return NotificationConfigRead(
        language=user.language or "zh",
        channels_config=masked,
    )


@notification_router.put("/config", response_model=NotificationConfigRead)
async def put_notification_config(
    payload: NotificationConfigUpdate,
    user: User = Depends(require_role(Role.tenant_admin, Role.trader, Role.risk)),
    session: AsyncSession = Depends(get_db),
) -> NotificationConfigRead:
    """更新当前用户通知渠道配置(启用渠道 + 各渠道配置)。

    敏感字段(webhook URL / api_key / secret 等)落库前 Fernet 加密。
    viewer 角色只读,不可修改(403)。
    """
    await update_channels(session, user.tenant_id, user.id, payload.channels_config)
    await session.commit()
    pref = await get_or_create_preference(session, user.tenant_id, user.id)
    masked = mask_channel_config(dict(pref.channels_config))
    return NotificationConfigRead(
        language=user.language or "zh",
        channels_config=masked,
    )


class DeliveryLogRead(BaseModel):
    """通知投递日志响应。"""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    event_type: str
    channel: str
    status: str
    attempts: int
    error: str | None
    created_at: datetime


class DeliveryHistoryList(BaseModel):
    """通知投递历史列表响应。"""

    items: list[DeliveryLogRead]
    total: int


@notification_router.get("/history", response_model=DeliveryHistoryList)
async def get_notification_history(
    channel: str | None = Query(default=None, description="按通道过滤"),
    status_filter: str | None = Query(default=None, alias="status", description="按状态过滤(success/failed)"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)),
    session: AsyncSession = Depends(get_db),
) -> DeliveryHistoryList:
    """查询当前用户通知投递历史(含各通道送达状态)。

    支持按通道与状态过滤,按时间倒序返回。
    """
    base = (
        select(NotificationDeliveryLog)
        .where(NotificationDeliveryLog.user_id == user.id)
        .order_by(NotificationDeliveryLog.created_at.desc())
    )
    stmt = base
    if channel:
        stmt = stmt.where(NotificationDeliveryLog.channel == channel)
    if status_filter:
        stmt = stmt.where(NotificationDeliveryLog.status == status_filter)
    stmt = stmt.limit(limit).offset(offset)
    result = await session.execute(stmt)
    items = result.scalars().all()
    return DeliveryHistoryList(
        items=[DeliveryLogRead.model_validate(log) for log in items],
        total=len(items),
    )


__all__ = ["notification_router"]


# ---------------- solo-003 S-2:测试发送 + 官方机器人绑定辅助 ----------------
#
# 用户原话:"飞书或者telegram让用户填写自己相关的群聊或者把官方我创建的机器人
# 拉进去就可以获取自己账号的通知了绑定自己的账号id或者通知那些"
#
# 设计:管理员在 KeyStore(notifier 类,scope=SYSTEM_DEFAULT)配置官方机器人 Token,
# 用户在 NotificationPreference.channels_config.{feishu,telegram}.address 填自己的
# open_id / chat_id 即可。本端点让用户验证绑定是否生效——发送一条测试通知到
# 用户绑定的所有已启用渠道,返回每渠道送达结果。


class TestSendPayload(BaseModel):
    """测试发送请求。

    channel 为空时测试所有已启用渠道;指定时仅测试该渠道(自动启用并使用已存地址,
    便于用户在未勾选「启用」前先验证地址是否正确)。
    """

    channel: str | None = Field(
        default=None,
        description="指定测试渠道(如 feishu/telegram/email/in_app);为空则测试所有已启用渠道",
    )


class TestSendChannelResult(BaseModel):
    """单渠道测试结果。"""

    channel: str
    success: bool
    error: str | None = None
    address_masked: str = Field(
        default="", description="测试发送目标的脱敏地址(供前端展示已发到哪个地址)"
    )


class TestSendResponse(BaseModel):
    """测试发送响应。"""

    sent: list[TestSendChannelResult]
    total: int
    success_count: int
    fail_count: int


@notification_router.post("/test", response_model=TestSendResponse)
async def test_send_notification(
    payload: TestSendPayload,
    user: User = Depends(require_role(Role.tenant_admin, Role.trader, Role.risk)),
    session: AsyncSession = Depends(get_db),
) -> TestSendResponse:
    """发送一条测试通知到当前用户绑定的渠道,验证绑定是否生效。

    流程:
    1. 读取用户 NotificationPreference.channels_config(解密明文);
    2. 构造测试事件(event_type=test.notification);
    3. 遍历目标渠道(feishu/telegram/email/in_app/webhook 等),调用 notifier.send();
    4. 收集每渠道 success/error,返回总览。

    viewer 角色只读,不可调用(403)。地址为空的渠道跳过(返回 success=False +
    error="未配置地址")。依赖全局配置的渠道(Token 未配置)返回 success=False +
    error="管理员未配置官方机器人 Token"。
    """
    from notifications.event_bus import NotificationBus
    from notifications.notifiers import get_notifiers
    from notifications.templates import normalize_type, render, render_card, render_title

    pref = await get_or_create_preference(session, user.tenant_id, user.id)
    # 解密 channels_config 拿明文 address
    channels_cfg = _decrypt_all(dict(pref.channels_config))
    lang = user.language or "zh"

    # 构造测试事件 payload
    norm_type = normalize_type("test.notification")
    ctx: dict[str, Any] = {
        "user_id": str(user.id),
        "tenant_id": str(user.tenant_id),
        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "is_test": True,
    }
    title = render_title("test.notification", lang, ctx)
    text = render("test.notification", lang, ctx)
    card = render_card("test.notification", lang, ctx)

    # 决定测试渠道集合:指定 channel 仅测该渠道;否则测所有已启用渠道
    notifiers = get_notifiers()
    notifier_map = {n.name: n for n in notifiers}
    if payload.channel:
        target_channels = [payload.channel] if payload.channel in notifier_map else []
    else:
        target_channels = [n.name for n in notifiers if is_channel_enabled(channels_cfg, n.name)]

    if not target_channels:
        return TestSendResponse(sent=[], total=0, success_count=0, fail_count=0)

    sent_results: list[TestSendChannelResult] = []
    for ch in target_channels:
        notifier = notifier_map[ch]
        address = get_channel_address(channels_cfg, ch)
        channel_config = get_channel_config(channels_cfg, ch)

        # in_app 无需 address;其余无地址直接返回失败
        if ch != "in_app" and not address:
            sent_results.append(
                TestSendChannelResult(
                    channel=ch,
                    success=False,
                    error="未配置地址(请在下方绑定 chat_id / open_id)",
                    address_masked="",
                )
            )
            continue

        # 依赖全局配置的渠道(feishu/telegram/email/sms),notifier.available=False 时返回失败
        if hasattr(notifier, "available") and not notifier.available and ch != "in_app":
            sent_results.append(
                TestSendChannelResult(
                    channel=ch,
                    success=False,
                    error="管理员未配置官方机器人 Token(SMTP/飞书/Telegram bot_token 缺失)",
                    address_masked=mask_channel_config({ch: {"address": address}}).get(ch, {}).get("address", ""),
                )
            )
            continue

        try:
            ok = await notifier.send(
                tenant_id=user.tenant_id,
                user_id=user.id,
                lang=lang,
                event_type=norm_type,
                title=title,
                text=text,
                card=card,
                address=address,
                config=channel_config,
            )
            sent_results.append(
                TestSendChannelResult(
                    channel=ch,
                    success=bool(ok),
                    error=None if ok else "渠道返回失败(地址错误或权限不足)",
                    address_masked=mask_channel_config({ch: {"address": address}}).get(ch, {}).get("address", ""),
                )
            )
        except Exception as exc:  # noqa: BLE001 - 单渠道失败不影响其他渠道
            sent_results.append(
                TestSendChannelResult(
                    channel=ch,
                    success=False,
                    error=str(exc)[:200],
                    address_masked=mask_channel_config({ch: {"address": address}}).get(ch, {}).get("address", ""),
                )
            )

    success_count = sum(1 for r in sent_results if r.success)
    return TestSendResponse(
        sent=sent_results,
        total=len(sent_results),
        success_count=success_count,
        fail_count=len(sent_results) - success_count,
    )


# ---------------- 通知类别目录(供前端订阅矩阵渲染)----------------
#
# solo-003 S-2:标准化事件类别清单,前端 /settings/notifications 用此渲染勾选矩阵。
# 与 notifications.templates.TEMPLATES 的 event_type 对齐;event_types 字段持久化在
# NotificationPreference.event_types(JSONB dict[str, bool])。

_NOTIFICATION_EVENT_CATALOG: list[dict[str, Any]] = [
    {
        "event_type": "trader.start",
        "category_zh": "交易员启停",
        "category_en": "Trader Lifecycle",
        "description": "交易员启动 / 停止 / 异常退出",
        "default_subscribed": True,
    },
    {
        "event_type": "position.open",
        "category_zh": "开仓平仓",
        "category_en": "Position Updates",
        "description": "开仓 / 平仓 / 加仓 / 减仓",
        "default_subscribed": True,
    },
    {
        "event_type": "risk.alert",
        "category_zh": "风控告警",
        "category_en": "Risk Alerts",
        "description": "止损止盈触发 / 熔断 / 大额敞口",
        "default_subscribed": True,
    },
    {
        "event_type": "report.daily",
        "category_zh": "日报",
        "category_en": "Daily Report",
        "description": "每日交易汇总战报",
        "default_subscribed": False,
    },
    {
        "event_type": "report.weekly",
        "category_zh": "周报",
        "category_en": "Weekly Report",
        "description": "每周交易汇总与策略反思",
        "default_subscribed": False,
    },
    {
        "event_type": "system.error",
        "category_zh": "系统异常",
        "category_en": "System Errors",
        "description": "API 鉴权失败 / 连接异常 / 数据采集失败",
        "default_subscribed": True,
    },
]


class NotificationEventItem(BaseModel):
    """通知事件类别项。"""

    event_type: str
    category_zh: str
    category_en: str
    description: str
    default_subscribed: bool


class NotificationEventCatalog(BaseModel):
    """通知事件类别目录响应。"""

    events: list[NotificationEventItem]
    total: int


@notification_router.get("/events/catalog", response_model=NotificationEventCatalog)
async def list_notification_events(
    user: User = Depends(require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)),
) -> NotificationEventCatalog:
    """列出所有可订阅的通知事件类别(供前端渲染订阅矩阵)。

    solo-003 S-2:与 NotificationPreference.event_types 对齐,
    前端用此渲染勾选矩阵,用户可订阅 / 退订特定类别。
    """
    return NotificationEventCatalog(
        events=[NotificationEventItem(**e) for e in _NOTIFICATION_EVENT_CATALOG],
        total=len(_NOTIFICATION_EVENT_CATALOG),
    )


# ---------------- solo-003 S-2:IM 机器人绑定管理(Web 侧)----------------
#
# 用户原话:"飞书或者telegram让用户填写自己相关的群聊或者把官方我创建的机器人
# 拉进去就可以获取自己账号的通知了绑定自己的账号id或者通知那些"
#
# 三个端点构成完整绑定闭环:
# 1. GET    /bindings        — 当前用户飞书 / Telegram 绑定状态(脱敏 target + 绑定时间);
# 2. DELETE /bindings/{ch}   — 解绑(无需知道 open_id / chat_id,按当前用户定位);
# 3. POST   /bindings/code   — 生成 6 位绑定码(Redis TTL 10min),用户在 IM 侧发送
#    "绑定 123456" 即可完成绑定(替代复制整段 JWT,大幅改善移动端体验)。

_IM_BIND_CODE_PREFIX = "im:bindcode:"
_IM_BIND_CODE_TTL_SEC = 600


class BindingStatusItem(BaseModel):
    """单渠道绑定状态。"""

    bound: bool
    target_masked: str = Field(default="", description="脱敏的 open_id / chat_id")
    bound_at: datetime | None = None


class BindingStatusResponse(BaseModel):
    """绑定状态响应(飞书 + Telegram)。"""

    feishu: BindingStatusItem
    telegram: BindingStatusItem


def _mask_target(target: str) -> str:
    """脱敏 open_id / chat_id:保留前 3 后 2,中间 ***。"""
    if len(target) <= 5:
        return "***"
    return f"{target[:3]}***{target[-2:]}"


@notification_router.get("/bindings", response_model=BindingStatusResponse)
async def get_bindings(
    user: User = Depends(require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)),
    session: AsyncSession = Depends(get_db),
) -> BindingStatusResponse:
    """查询当前用户飞书 / Telegram 机器人绑定状态。"""
    from common.models import FeishuBinding, TelegramBinding

    # 2026-07-28:历史数据可能存在同一 user 多条绑定行(重复绑定缺唯一约束),
    # scalar_one_or_none() 遇多行抛 MultipleResultsFound → /bindings 500。
    # 改为按创建时间倒序取最新一条(scalars().first()),容错旧脏数据。
    feishu_row = (
        await session.execute(
            select(FeishuBinding)
            .where(FeishuBinding.user_id == user.id)
            .order_by(FeishuBinding.created_at.desc())
        )
    ).scalars().first()
    telegram_row = (
        await session.execute(
            select(TelegramBinding)
            .where(TelegramBinding.user_id == user.id)
            .order_by(TelegramBinding.created_at.desc())
        )
    ).scalars().first()
    return BindingStatusResponse(
        feishu=BindingStatusItem(
            bound=feishu_row is not None,
            target_masked=_mask_target(feishu_row.open_id) if feishu_row else "",
            bound_at=feishu_row.created_at if feishu_row else None,
        ),
        telegram=BindingStatusItem(
            bound=telegram_row is not None,
            target_masked=_mask_target(telegram_row.chat_id) if telegram_row else "",
            bound_at=telegram_row.created_at if telegram_row else None,
        ),
    )


@notification_router.delete("/bindings/{channel}", response_model=BindingStatusItem)
async def delete_binding(
    channel: str,
    user: User = Depends(require_role(Role.tenant_admin, Role.trader, Role.risk)),
    session: AsyncSession = Depends(get_db),
) -> BindingStatusItem:
    """解除当前用户的飞书 / Telegram 绑定(同步停用对应通知渠道)。

    viewer 角色只读,不可调用(403)。
    """
    from common.models import FeishuBinding, TelegramBinding
    from notifications.preferences import sync_binding_channel

    if channel not in ("feishu", "telegram"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"不支持的绑定渠道: {channel}(仅 feishu / telegram)",
        )
    model = FeishuBinding if channel == "feishu" else TelegramBinding
    row = (
        await session.execute(select(model).where(model.user_id == user.id))
    ).scalar_one_or_none()
    if row is None:
        return BindingStatusItem(bound=False)
    # 失效 IM 侧绑定缓存(直接删表绕过了 manager.unbind 的缓存失效)
    target = row.open_id if channel == "feishu" else row.chat_id
    await session.delete(row)
    await sync_binding_channel(session, user.tenant_id, user.id, channel, None)
    await session.commit()
    try:
        from common.redis_client import get_redis

        cache_key = f"{channel}:binding:{target}"
        await get_redis().delete(cache_key)
    except Exception as exc:  # noqa: BLE001 - 缓存失效失败不阻断(1h TTL 自然过期)
        logger.debug("失效 %s 绑定缓存失败: %s", channel, exc)
    logger.info("Web 侧解绑成功: channel=%s user=%s", channel, user.id)
    return BindingStatusItem(bound=False)


class BindCodeResponse(BaseModel):
    """绑定码响应。"""

    code: str
    ttl_sec: int
    instructions_zh: str
    instructions_en: str


@notification_router.post("/bindings/code", response_model=BindCodeResponse)
async def create_bind_code(
    user: User = Depends(require_role(Role.tenant_admin, Role.trader, Role.risk)),
) -> BindCodeResponse:
    """生成 6 位 IM 绑定码(10 分钟有效,一次性使用)。

    用户在飞书 / Telegram 向官方机器人发送 ``绑定 123456`` 即完成绑定,
    替代复制整段 JWT access token(移动端体验差)。绑定码存 Redis,
    单次有效(webhook 消费后即删)。
    """
    import json as _json
    import secrets

    from common.redis_client import get_redis

    code = f"{secrets.randbelow(1000000):06d}"
    payload = _json.dumps({"tenant_id": str(user.tenant_id), "user_id": str(user.id)})
    await get_redis().setex(f"{_IM_BIND_CODE_PREFIX}{code}", _IM_BIND_CODE_TTL_SEC, payload)
    logger.info("IM 绑定码已生成: user=%s ttl=%ds", user.id, _IM_BIND_CODE_TTL_SEC)
    return BindCodeResponse(
        code=code,
        ttl_sec=_IM_BIND_CODE_TTL_SEC,
        instructions_zh=(
            f"在飞书或 Telegram 中找到官方机器人,发送「绑定 {code}」即可完成绑定。"
            "绑定后该账号的交易通知将自动推送到此对话。"
        ),
        instructions_en=(
            f"Send 'bind {code}' to the official bot in Feishu or Telegram. "
            "Trade notifications will be delivered to that chat after binding."
        ),
    )


async def consume_bind_code(code: str) -> tuple[uuid.UUID, uuid.UUID] | None:
    """消费 IM 绑定码(feishu / telegram webhook 共用)。

    命中返回 (tenant_id, user_id) 并立即删除(一次性);未命中 / 过期 / 异常返回 None。
    """
    import json as _json

    from common.redis_client import get_redis

    try:
        redis = get_redis()
        key = f"{_IM_BIND_CODE_PREFIX}{code}"
        raw = await redis.get(key)
        if not raw:
            return None
        await redis.delete(key)  # 一次性
        obj = _json.loads(raw)
        return uuid.UUID(obj["tenant_id"]), uuid.UUID(obj["user_id"])
    except Exception as exc:  # noqa: BLE001 - Redis 故障按未命中处理
        logger.warning("消费 IM 绑定码失败: %s", exc)
        return None
