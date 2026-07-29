"""通知事件总线:asyncio.Queue + worker,3 次指数退避重试,多通道并行分发。

流程:
    emit_event(event_type, payload)
      → (有 tenant_id)封装 NotificationEvent 入队
      → worker 出队
      → 解析租户接收者(按 user_id 过滤或全租户扇出)
      → 按每个接收者的语言偏好渲染文本/卡片
      → 按通道偏好分发(预先跳过未配置 / 无地址的通道)
      → 多通道并行分发(asyncio.gather),每通道独立 3 次重试(1s / 2s / 4s)
      → 记录每通道送达状态(success / failed)到 NotificationDeliveryLog

事件总线异常绝不阻断主业务流程(风控 / 持仓 / 幽灵巡检):入队失败仅日志告警,
worker 异常被捕获后继续处理后续事件。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

# 2026-07-27 修复:redis.exceptions.TimeoutError 不继承内建 TimeoutError
# (MRO: TimeoutError → RedisError → Exception),必须显式导入。
# event_bus._dlq_retry_loop 用 except RedisTimeoutError 捕获 brpop 阻塞读
# 超过 socket_timeout 的残余场景(空队列正常表现),原未导入 → NameError
# → DLQ 重试循环崩溃(notification-dlq-retry 异常退出)。
from redis.exceptions import ResponseError, TimeoutError as RedisTimeoutError

from common.background_tasks import spawn_background
from common.db import AsyncSessionLocal
from common.redis_client import get_redis
from common.rls import set_tenant_id
from notifications.notifiers import Notifier, get_notifiers
from notifications.preferences import (
    get_channel_address,
    get_channel_config,
    is_channel_enabled,
    list_recipients,
)
from notifications.templates import (
    category_for_event,
    normalize_type,
    render,
    render_card,
    render_title,
)

logger = logging.getLogger(__name__)

# 重试次数(含首次)与退避基数(秒):1s, 2s, 4s
_MAX_ATTEMPTS = 3
_BACKOFF_BASE_SEC = 1.0

# 2026-07-27(solo-006 W1-2):通知死信队列(DLQ)。
# 背景:DB 连接池耗尽事故复盘中,event_bus._process 解析接收者失败仅 warning 即 return,
# 事件静默丢弃;publish QueueFull 同样直接丢弃。交易关键通知(强平/止损)丢失=用户不知情。
# 设计:Redis list 持久化(重启不丢,容量上限 10000 防爆内存)+ 后台扫描循环
# 60s/300s/900s 指数退避重试 3 次 → 终败入死信清单 + error 告警(可巡检)。
_DLQ_KEY = "notifications:dlq"
_DLQ_PROCESSING_KEY = "notifications:dlq:processing"
_DLQ_DEAD_KEY = "notifications:dlq:dead"
_DLQ_MAX_ATTEMPTS = 3
_DLQ_BACKOFF_SEC: tuple[float, ...] = (60.0, 300.0, 900.0)
# brpop 单次阻塞时长(秒)。必须 < Redis 客户端 socket_timeout(5s),
# 否则空队列时客户端必然先 socket 超时(见 _dlq_scan_once docstring)。
_DLQ_BRPOP_TIMEOUT_SEC = 3
_DLQ_MAX_ENTRIES = 10000

# 需要接收地址的通道(in_app 无需地址,直接按 user_id 落库);其余 13 渠道均需地址
_CHANNELS_NEED_ADDRESS: tuple[str, ...] = (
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
)
# 依赖全局配置的通道(配置缺失时整体跳过,不重试)
# email/feishu/telegram 依赖 SMTP / 飞书凭证 / Telegram bot_token;sms 依赖 SMS 服务商凭证
_CHANNELS_NEED_GLOBAL_CONFIG: tuple[str, ...] = ("email", "feishu", "telegram", "sms")
# 有全局回退的通道:用户偏好地址为空时,notifier.send() 内部回退到全局配置(不跳过)。
# 2026-07-26 修复:原逻辑因 address 为空直接 continue,导致 telegram/feishu 永远无法
# 走全局 chat_id / 群 webhook 回退,即使全局凭证已配置也不发通知。
# - telegram: address 为空时回退 settings.telegram_chat_id(见 notifiers/telegram.py:58)
# - feishu: address 为空时走群 webhook 广播(见 notifiers/feishu.py:64)
_CHANNELS_WITH_GLOBAL_FALLBACK: tuple[str, ...] = ("telegram", "feishu")

# F-4(solo-019):OAuth 占位邮箱后缀,不可收信。
# oauth_service 对无邮箱的 wechat/qq/feishu/dingtalk 用户拼占位邮箱避免唯一约束失败,
# 但这些邮箱不可接收邮件 —— SMTP 发送会硬退信,污染配额 + 触发反垃圾。
# 通知分发时遇到此类地址跳过 email 渠道,仅走 in_app/feishu/telegram 等其他渠道。
_OAUTH_PLACEHOLDER_EMAIL_SUFFIX = "@oauth.local"


@dataclass
class NotificationEvent:
    """通知事件:由 emit_event 封装入队。"""

    event_type: str  # 点分事件类型,如 "risk.circuit_breaker.trip"
    tenant_id: uuid.UUID
    payload: dict[str, Any] = field(default_factory=dict)
    user_id: uuid.UUID | None = None  # None = 扇出到租户全部活跃用户
    timestamp: datetime = field(default_factory=lambda: datetime.now(tz=timezone.utc))


class NotificationBus:
    """通知事件总线(单例)。

    - ``start()``:启动 worker 协程(应用 lifespan 调用)。
    - ``stop()``:取消 worker 并等待退出。
    - ``publish(event)``:非阻塞入队,队列满时丢弃并告警(保护主业务)。
    """

    _instance: NotificationBus | None = None

    def __init__(self) -> None:
        self._queue: asyncio.Queue[NotificationEvent] = asyncio.Queue(maxsize=1000)
        self._task: asyncio.Task[None] | None = None
        self._dlq_task: asyncio.Task[None] | None = None  # DLQ 重试循环任务
        self._notifiers: list[Notifier] | None = None
        self._notifier_map: dict[str, Notifier] = {}

    @classmethod
    def get_instance(cls) -> NotificationBus:
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    # ---------------- 生命周期 ----------------

    async def start(self) -> None:
        """启动 worker 与 DLQ 重试循环(若未启动)。"""
        if self._notifiers is None:
            self._notifiers = get_notifiers()
            self._notifier_map = {n.name: n for n in self._notifiers}
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._worker(), name="notification-bus-worker")
        # 2026-07-27(solo-006 W1-2):启动 DLQ 扫描循环,重启后自动恢复重试积压事件。
        if self._dlq_task is None or self._dlq_task.done():
            self._dlq_task = spawn_background(
                self._dlq_retry_loop(), name="notification-dlq-retry"
            )
        logger.info(
            "NotificationBus worker 已启动,通道: %s",
            [n.name for n in self._notifiers],
        )

    async def stop(self) -> None:
        """取消 worker / DLQ 循环并关闭渠道资源。"""
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        if self._dlq_task is not None and not self._dlq_task.done():
            self._dlq_task.cancel()
            try:
                await self._dlq_task
            except asyncio.CancelledError:
                pass
            self._dlq_task = None
        for notifier in self._notifier_map.values():
            try:
                await notifier.close()
            except Exception as exc:  # noqa: BLE001
                logger.debug("关闭渠道 %s 异常: %s", notifier.name, exc)
        logger.info("NotificationBus worker 已停止")

    # ---------------- 入队 ----------------

    def publish(self, event: NotificationEvent) -> bool:
        """非阻塞入队。队列满时推 DLQ 持久化重试(不再静默丢弃)。"""
        try:
            self._queue.put_nowait(event)
            return True
        except asyncio.QueueFull:
            logger.warning(
                "通知队列已满,事件转 DLQ type=%s tenant=%s",
                event.event_type, event.tenant_id,
            )
            # 2026-07-27(solo-006 W1-2):QueueFull 不再丢弃,持久化到 Redis DLQ 稍后重试。
            spawn_background(
                self._push_to_dlq(event, "queue_full"), name="notification-dlq-push"
            )
            return False

    # ---------------- worker ----------------

    async def _worker(self) -> None:
        """消费循环:出队并处理事件,异常不退出。"""
        while True:
            event = await self._queue.get()
            try:
                await self._process(event)
            except Exception as exc:  # noqa: BLE001
                logger.exception("通知事件处理异常 type=%s: %s", event.event_type, exc)
            finally:
                self._queue.task_done()

    async def _process(self, event: NotificationEvent) -> None:
        """处理单个事件:解析接收者 → 渲染 → 并行分通道分发。"""
        # 解析租户接收者(进入租户 RLS 上下文查询)
        try:
            async with AsyncSessionLocal() as session:
                await set_tenant_id(session, event.tenant_id)
                recipients = await list_recipients(session, event.tenant_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("解析通知接收者失败 tenant=%s: %s", event.tenant_id, exc)
            # 2026-07-27(solo-006 W1-2):解析失败(如 DB 连接池耗尽)不再静默丢弃,
            # 推 DLQ 持久化,待资源恢复后自动重试投递。
            await self._push_to_dlq(event, f"resolve_recipients: {str(exc)[:300]}")
            return

        # 指定 user_id 时仅发给该用户
        if event.user_id is not None:
            recipients = [r for r in recipients if r["user_id"] == event.user_id]
        if not recipients:
            logger.debug(
                "通知事件无接收者 type=%s tenant=%s", event.event_type, event.tenant_id
            )
            return

        norm_type = normalize_type(event.event_type)
        # 2026-07-27(solo-003 S-2):订阅矩阵过滤 —— 用户显式退订该类别的事件不再分发。
        # 未配置(空 dict / 键缺失)= 默认订阅,保证存量用户行为不变、未知事件不漏。
        category = category_for_event(event.event_type)
        before = len(recipients)
        recipients = [
            r for r in recipients
            if r.get("event_types", {}).get(category, True) is not False
        ]
        if before and not recipients:
            logger.debug(
                "通知事件全部接收者已退订该类别 type=%s category=%s tenant=%s",
                event.event_type, category, event.tenant_id,
            )
            return

        # 渲染上下文:合并 payload + 兜底字段
        base_ctx: dict[str, Any] = dict(event.payload)
        base_ctx.setdefault("tenant_id", str(event.tenant_id))
        base_ctx.setdefault(
            "timestamp", event.timestamp.strftime("%Y-%m-%d %H:%M:%S UTC")
        )

        for recipient in recipients:
            await self._dispatch_to_recipient(event, recipient, norm_type, base_ctx)

    async def _dispatch_to_recipient(
        self,
        event: NotificationEvent,
        recipient: dict[str, Any],
        norm_type: str,
        base_ctx: dict[str, Any],
    ) -> None:
        """向单个接收者并行分发所有启用的通道。"""
        user_id: uuid.UUID = recipient["user_id"]
        lang = recipient["language"]
        channels_cfg: dict[str, Any] = recipient["channels_config"]
        ctx = dict(base_ctx)
        ctx.setdefault("user_id", str(user_id))

        title = render_title(event.event_type, lang, ctx)
        text = render(event.event_type, lang, ctx)
        card = render_card(event.event_type, lang, ctx)

        # 收集本接收者所有待发送通道的任务,并行分发(asyncio.gather)
        tasks: list[asyncio.Task[None]] = []
        for channel, notifier in self._notifier_map.items():
            if not is_channel_enabled(channels_cfg, channel):
                continue
            # 依赖全局配置的通道:配置缺失整体跳过(不重试)
            if (
                channel in _CHANNELS_NEED_GLOBAL_CONFIG
                and not notifier.available
            ):
                continue
            address = get_channel_address(channels_cfg, channel)
            channel_config = get_channel_config(channels_cfg, channel)
            # 需地址的通道:无地址跳过(in_app 无需地址)
            # 2026-07-26 修复:有全局回退的通道(telegram/feishu)不跳过,
            # 由 notifier.send() 内部回退到全局 chat_id / 群 webhook
            if (
                channel in _CHANNELS_NEED_ADDRESS
                and not address
                and channel not in _CHANNELS_WITH_GLOBAL_FALLBACK
            ):
                continue
            # F-4(solo-019):OAuth 占位邮箱(@oauth.local)不可收信,跳过 email 渠道。
            # 仅跳过 email,in_app/feishu/telegram 等其他渠道照常发送。
            if (
                channel == "email"
                and address
                and address.lower().endswith(_OAUTH_PLACEHOLDER_EMAIL_SUFFIX)
            ):
                logger.warning(
                    "跳过 OAuth 占位邮箱邮件发送 user=%s address=%s (不可收信,仅发其他渠道)",
                    user_id, address,
                )
                continue
            tasks.append(
                asyncio.create_task(
                    self._dispatch_with_retry(
                        notifier=notifier,
                        event=event,
                        user_id=user_id,
                        lang=lang,
                        norm_type=norm_type,
                        title=title,
                        text=text,
                        card=card,
                        address=address,
                        channel_config=channel_config,
                    )
                )
            )

        if tasks:
            # 并行分发:任一通道失败不影响其他通道(return_exceptions 防止取消传播)
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _dispatch_with_retry(
        self,
        *,
        notifier: Notifier,
        event: NotificationEvent,
        user_id: uuid.UUID,
        lang: str,
        norm_type: str,
        title: str,
        text: str,
        card: dict[str, Any],
        address: str,
        channel_config: dict[str, Any],
    ) -> None:
        """单通道发送,最多 3 次,指数退避(1s / 2s / 4s),并记录投递日志。"""
        attempts = 0
        last_error = ""
        success = False
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            attempts = attempt
            try:
                ok = await notifier.send(
                    tenant_id=event.tenant_id,
                    user_id=user_id,
                    lang=lang,
                    event_type=norm_type,
                    title=title,
                    text=text,
                    card=card,
                    address=address,
                    config=channel_config,
                )
                if ok:
                    success = True
                    break
                # False = 永久性失败(配置/地址问题),不重试
                last_error = f"渠道 {notifier.name} 返回失败(配置或地址问题)"
                break
            except Exception as exc:  # noqa: BLE001
                last_error = str(exc)[:500]
                logger.warning(
                    "通知发送异常 channel=%s attempt=%d/%d event=%s: %s",
                    notifier.name, attempt, _MAX_ATTEMPTS, event.event_type, exc,
                )
            if attempt < _MAX_ATTEMPTS:
                await asyncio.sleep(_BACKOFF_BASE_SEC * (2 ** (attempt - 1)))

        if not success:
            logger.warning(
                "通知发送最终失败 channel=%s event=%s user=%s",
                notifier.name, event.event_type, user_id,
            )

        # 记录投递日志(独立会话,失败不影响主流程)
        await self._log_delivery(
            tenant_id=event.tenant_id,
            user_id=user_id,
            event_type=norm_type,
            channel=notifier.name,
            status="success" if success else "failed",
            attempts=attempts,
            error="" if success else last_error,
        )

    async def _log_delivery(
        self,
        *,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        event_type: str,
        channel: str,
        status: str,
        attempts: int,
        error: str,
    ) -> None:
        """写入投递日志到 NotificationDeliveryLog(独立会话,异常吞掉)。"""
        try:
            from common.models import NotificationDeliveryLog

            async with AsyncSessionLocal() as session:
                await set_tenant_id(session, tenant_id)
                log = NotificationDeliveryLog(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    event_type=event_type,
                    channel=channel,
                    status=status,
                    attempts=attempts,
                    error=error or None,
                )
                session.add(log)
                await session.commit()
        except Exception as exc:  # noqa: BLE001 - 投递日志失败不影响通知主流程
            logger.debug("投递日志写入失败 channel=%s: %s", channel, exc)

    # ---------------- DLQ(死信队列) ----------------

    def _serialize_event(self, event: NotificationEvent) -> dict[str, Any]:
        """事件 → 可 JSON 序列化的 dict。"""
        return {
            "event_type": event.event_type,
            "tenant_id": str(event.tenant_id),
            "payload": event.payload,
            "user_id": str(event.user_id) if event.user_id else None,
            "timestamp": event.timestamp.isoformat(),
        }

    def _deserialize_event(self, data: dict[str, Any]) -> NotificationEvent:
        """dict → NotificationEvent(供 DLQ 重试恢复)。"""
        return NotificationEvent(
            event_type=data["event_type"],
            tenant_id=uuid.UUID(data["tenant_id"]),
            payload=data.get("payload") or {},
            user_id=uuid.UUID(data["user_id"]) if data.get("user_id") else None,
            timestamp=datetime.fromisoformat(data["timestamp"]),
        )

    async def _push_to_dlq(self, event: NotificationEvent, error: str) -> None:
        """将处理失败的事件推入 Redis DLQ(容量上限防爆内存,重启不丢)。"""
        try:
            redis = get_redis()
            current_len = await redis.llen(_DLQ_KEY)
            if current_len >= _DLQ_MAX_ENTRIES:
                # 容量满:入死信清单 + error 告警,绝不静默丢弃
                logger.error(
                    "通知 DLQ 已达容量上限 %d,事件直入死信 type=%s tenant=%s",
                    _DLQ_MAX_ENTRIES, event.event_type, event.tenant_id,
                )
                await redis.lpush(
                    _DLQ_DEAD_KEY,
                    json.dumps({
                        "event": self._serialize_event(event),
                        "error": f"dlq_overflow: {error}",
                        "attempts": _DLQ_MAX_ATTEMPTS,
                        "dead_at": datetime.now(tz=timezone.utc).isoformat(),
                    }),
                )
                return
            entry = {
                "event": self._serialize_event(event),
                "error": error,
                "attempts": 0,
                "next_retry_at": time.time() + _DLQ_BACKOFF_SEC[0],
            }
            await redis.lpush(_DLQ_KEY, json.dumps(entry))
            logger.info(
                "事件已推入通知 DLQ type=%s tenant=%s error=%s",
                event.event_type, event.tenant_id, error,
            )
        except Exception as exc:  # noqa: BLE001 - DLQ 推送失败仅告警,不阻断主流程
            logger.error(
                "推送通知 DLQ 失败 type=%s: %s", event.event_type, exc
            )

    async def _dlq_retry_loop(self) -> None:
        """DLQ 扫描循环:到期事件取出重试,指数退避 3 次,终败入死信清单。

        单轮异常不终止循环;Redis 故障时退避 10s 再扫。
        客户端 socket 超时(brpop 阻塞读超过 socket_timeout 的残余场景)
        视为正常空扫,不记错误、不退避,立即进入下一轮。
        """
        while True:
            try:
                await self._dlq_scan_once()
            except asyncio.CancelledError:
                raise
            except RedisTimeoutError:
                # 2026-07-27 修复:brpop 阻塞读偶发超过客户端 socket_timeout(5s)时,
                # redis-py 抛 redis.exceptions.TimeoutError(注意:它不继承内建
                # TimeoutError,实测 redis-py 8.0.1 MRO 仅 RedisError→Exception,
                # 故必须显式捕获 redis 异常类)。这是空队列的正常表现而非故障,
                # 原实现记 ERROR + 退避 10s,导致日志每 15s 刷屏一次假错误。
                continue
            except ResponseError as exc:
                logger.error("通知 DLQ Redis 操作失败: %s", exc)
                await asyncio.sleep(10)
            except Exception as exc:  # noqa: BLE001
                logger.exception("通知 DLQ 扫描循环异常: %s", exc)
                await asyncio.sleep(10)

    async def _dlq_scan_once(self) -> None:
        """单轮 DLQ 扫描:取一个到期事件重试,无事件则阻塞等待。

        brpop 阻塞时长必须小于客户端 socket_timeout(5s,见 common/redis_client.py),
        否则空队列时客户端必然先触发 socket 超时(2026-07-27 实测每 30s 刷一条
        假错误日志)。取 3s:空扫唤醒 CPU 开销可忽略,且重试时间粒度更细。
        """
        redis = get_redis()
        entry_json = await redis.brpop(_DLQ_KEY, timeout=_DLQ_BRPOP_TIMEOUT_SEC)
        if not entry_json:
            return  # 超时无事件,继续下一轮
        _, raw = entry_json
        try:
            entry = json.loads(raw)
        except (json.JSONDecodeError, TypeError) as exc:
            logger.error("通知 DLQ 条目反序列化失败,入死信: %s", exc)
            await redis.lpush(_DLQ_DEAD_KEY, raw)
            return

        now = time.time()
        next_retry_at = float(entry.get("next_retry_at", 0))
        if next_retry_at > now:
            # 未到重试时间,放回队尾等待
            await redis.lpush(_DLQ_KEY, raw)
            await asyncio.sleep(1)  # 避免空转占 CPU
            return

        # 反序列化事件;失败直接入死信
        try:
            event = self._deserialize_event(entry["event"])
        except Exception as exc:  # noqa: BLE001
            logger.error("通知 DLQ 事件反序列化失败,入死信: %s", exc)
            entry["error"] = f"deserialize: {str(exc)[:300]}"
            entry["dead_at"] = datetime.now(tz=timezone.utc).isoformat()
            await redis.lpush(_DLQ_DEAD_KEY, json.dumps(entry))
            return

        attempts = int(entry.get("attempts", 0)) + 1
        try:
            logger.info(
                "通知 DLQ 重试 attempt=%d/%d type=%s",
                attempts, _DLQ_MAX_ATTEMPTS, event.event_type,
            )
            await self._process(event)
            logger.info("通知 DLQ 事件重试成功 type=%s", event.event_type)
            return
        except Exception as exc:  # noqa: BLE001
            entry["error"] = f"retry: {str(exc)[:500]}"

        if attempts < _DLQ_MAX_ATTEMPTS:
            entry["attempts"] = attempts
            entry["next_retry_at"] = now + _DLQ_BACKOFF_SEC[attempts - 1]
            await redis.lpush(_DLQ_KEY, json.dumps(entry))
            logger.info(
                "通知 DLQ 事件将再次重试 type=%s next_retry_in=%.0fs",
                event.event_type, entry["next_retry_at"] - now,
            )
        else:
            entry["attempts"] = attempts
            entry["dead_at"] = datetime.now(tz=timezone.utc).isoformat()
            await redis.lpush(_DLQ_DEAD_KEY, json.dumps(entry))
            logger.error(
                "通知 DLQ 事件终败入死信 type=%s tenant=%s error=%s",
                event.event_type, event.tenant_id, entry["error"],
            )


__all__ = ["NotificationEvent", "NotificationBus"]
