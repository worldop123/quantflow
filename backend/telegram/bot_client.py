"""Telegram Bot API 客户端(对等 feishu/bot_client.py)。

封装 Telegram Bot API 的发送 / 回调 / 长轮询 / Webhook 注册能力,并提供
Markdown 文本构建器(``build_menu_text`` 等,对等飞书卡片构建器)。

降级策略:``telegram_bot_token`` 未配置或 ``telegram_enabled`` 关闭时,所有方法
返回 False / 空,绝不 mock 假发送。日志中 bot_token 始终脱敏(仅显示末 4 位)。

参考:https://core.telegram.org/bots/api
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from common.config import settings

logger = logging.getLogger(__name__)

# Telegram Bot API 基础域名(对等 notifications/notifiers/telegram.py)
_TELEGRAM_API_BASE = "https://api.telegram.org"
# 长轮询默认超时(秒)
_POLL_TIMEOUT_SEC = 30
# HTTP 客户端超时(略大于长轮询 timeout,避免 httpx 先于 Telegram 超时)
_HTTP_TIMEOUT_SEC = 45.0


def _mask_token(token: str) -> str:
    """Bot token 脱敏(仅显示末 4 位)。"""
    if not token:
        return "<empty>"
    if len(token) <= 4:
        return "***"
    return f"***{token[-4:]}"


class TelegramBotClient:
    """Telegram 机器人客户端(单例)。

    配置缺失时降级:所有发送 / 接收方法返回 False / 空,绝不 mock。
    """

    _instance: TelegramBotClient | None = None

    def __init__(self) -> None:
        self._http = httpx.AsyncClient(timeout=httpx.Timeout(_HTTP_TIMEOUT_SEC))
        # 长轮询任务句柄(start_poll / stop_poll 控制)
        self._poll_task: asyncio.Task[None] | None = None
        self._poll_stop = asyncio.Event()

    @classmethod
    def get_instance(cls) -> TelegramBotClient:
        """返回全局单例。"""
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    # ---------------- 配置可用性 ----------------

    @property
    def available(self) -> bool:
        """Bot 是否可用(token 已配置且总开关开启)。"""
        return bool(settings.telegram_enabled and settings.telegram_bot_token)

    def _api_url(self, method: str) -> str:
        """构造 Bot API 调用 URL。"""
        return f"{_TELEGRAM_API_BASE}/bot{settings.telegram_bot_token}/{method}"

    # ---------------- 发送消息 ----------------

    async def send_message(
        self,
        chat_id: str,
        text: str,
        parse_mode: str = "Markdown",
        reply_markup: dict[str, Any] | None = None,
        disable_web_page_preview: bool = True,
    ) -> bool:
        """调用 sendMessage 发送文本消息。

        Args:
            chat_id:目标会话(用户 ID / 群组 chat_id,群组为负数)。
            text:消息文本(MarkdownV1 / Markdown / HTML,默认 Markdown)。
            parse_mode:解析模式;为空表示纯文本。
            reply_markup:InlineKeyboardMarkup / ReplyKeyboardMarkup 等结构。
            disable_web_page_preview:是否禁用链接预览(默认 True,避免刷屏)。

        Returns:
            True 表示成功;token 未配置或发送失败返回 False(不 mock)。
        """
        if not self.available:
            logger.warning(
                "Telegram Bot 不可用(token=%s enabled=%s),跳过 send_message",
                _mask_token(settings.telegram_bot_token), settings.telegram_enabled,
            )
            return False
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
            "disable_web_page_preview": disable_web_page_preview,
        }
        if parse_mode:
            payload["parse_mode"] = parse_mode
        if reply_markup:
            payload["reply_markup"] = reply_markup
        try:
            resp = await self._http.post(self._api_url("sendMessage"), json=payload)
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Telegram sendMessage 异常 chat_id=%s: %s", chat_id, exc)
            return False
        if resp.status_code != 200 or not data.get("ok"):
            logger.warning(
                "Telegram sendMessage 失败 chat_id=%s status=%s body=%s",
                chat_id, resp.status_code, data,
            )
            return False
        return True

    async def send_inline_keyboard(
        self,
        chat_id: str,
        text: str,
        buttons: list[list[dict[str, str]]],
        parse_mode: str = "Markdown",
    ) -> bool:
        """发送带 InlineKeyboard 的消息。

        Args:
            buttons:二维列表(行 × 列),每项 ``{"text": "...", "callback_data": "..."}``。
                ``callback_data`` 长度上限 64 字节(Telegram 限制)。
        """
        reply_markup = {"inline_keyboard": buttons}
        return await self.send_message(chat_id, text, parse_mode=parse_mode,
                                       reply_markup=reply_markup)

    async def answer_callback_query(
        self, callback_query_id: str, text: str | None = None
    ) -> bool:
        """应答回调查询(消除按钮 loading 动画)。

        Args:
            callback_query_id:来自 ``callback_query.id``。
            text:可选提示文本(显示在屏幕顶部,0-200 字符)。
        """
        if not self.available:
            return False
        payload: dict[str, Any] = {"callback_query_id": callback_query_id}
        if text:
            payload["text"] = text
        try:
            resp = await self._http.post(
                self._api_url("answerCallbackQuery"), json=payload
            )
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Telegram answerCallbackQuery 异常: %s", exc)
            return False
        if resp.status_code != 200 or not data.get("ok"):
            logger.warning(
                "Telegram answerCallbackQuery 失败 status=%s body=%s",
                resp.status_code, data,
            )
            return False
        return True

    # ---------------- 长轮询 ----------------

    async def get_updates(
        self, offset: int | None = None, timeout: int = _POLL_TIMEOUT_SEC
    ) -> list[dict[str, Any]]:
        """长轮询拉取 Update 对象列表。

        Args:
            offset:首个 update_id(通常为上次最后一个 + 1);None 表示不偏移。
            timeout:长轮询超时(秒,Telegram 端会保持连接至有 update 或超时)。

        Returns:
            Update 对象列表;token 未配置或调用失败返回空列表(不 mock)。
        """
        if not self.available:
            return []
        payload: dict[str, Any] = {"timeout": timeout}
        if offset is not None:
            payload["offset"] = offset
        try:
            # httpx timeout 必须大于 long-polling timeout,避免客户端先断开
            resp = await self._http.post(
                self._api_url("getUpdates"),
                json=payload,
                timeout=httpx.Timeout(float(timeout) + 10.0),
            )
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Telegram getUpdates 异常: %s", exc)
            return []
        if resp.status_code != 200 or not data.get("ok"):
            logger.warning(
                "Telegram getUpdates 失败 status=%s body=%s",
                resp.status_code, data,
            )
            return []
        return data.get("result", []) or []

    # ---------------- Webhook 注册 ----------------

    async def set_webhook(
        self, url: str, secret_token: str | None = None
    ) -> bool:
        """注册 webhook(切换到 webhook 接收模式)。

        Args:
            url:HTTPS 公网回调地址。
            secret_token:可选,X-Telegram-Bot-Api-Secret-Token 头校验(1-100 字符)。
        """
        if not self.available:
            return False
        payload: dict[str, Any] = {"url": url}
        if secret_token:
            payload["secret_token"] = secret_token
        try:
            resp = await self._http.post(self._api_url("setWebhook"), json=payload)
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Telegram setWebhook 异常: %s", exc)
            return False
        if resp.status_code != 200 or not data.get("ok"):
            logger.warning(
                "Telegram setWebhook 失败 status=%s body=%s",
                resp.status_code, data,
            )
            return False
        logger.info("Telegram webhook 已注册: %s", url)
        return True

    async def delete_webhook(self) -> bool:
        """删除 webhook(切换到长轮询模式)。"""
        if not self.available:
            return False
        try:
            resp = await self._http.post(self._api_url("deleteWebhook"))
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Telegram deleteWebhook 异常: %s", exc)
            return False
        if resp.status_code != 200 or not data.get("ok"):
            logger.warning(
                "Telegram deleteWebhook 失败 status=%s body=%s",
                resp.status_code, data,
            )
            return False
        logger.info("Telegram webhook 已删除(切回长轮询)")
        return True

    async def get_webhook_info(self) -> dict[str, Any] | None:
        """查询当前 webhook 状态(含 last_error_message)。"""
        if not self.available:
            return None
        try:
            resp = await self._http.post(self._api_url("getWebhookInfo"))
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Telegram getWebhookInfo 异常: %s", exc)
            return None
        if resp.status_code != 200 or not data.get("ok"):
            return None
        return data.get("result", {})

    # ---------------- 长轮询后台任务 ----------------

    async def start_poll_loop(self) -> None:
        """启动长轮询后台循环(由 routes /poll/start 触发)。

        循环内逐批拉取 Update 并交由 ``TelegramWebhookHandler`` 处理,``_poll_stop``
        置位后退出。重复启动时若已有任务在跑则忽略。
        """
        from telegram.webhook import TelegramWebhookHandler

        if self._poll_task is not None and not self._poll_task.done():
            logger.warning("Telegram 长轮询任务已在运行,忽略重复启动")
            return
        self._poll_stop.clear()
        handler = TelegramWebhookHandler.get_instance()
        self._poll_task = asyncio.create_task(self._poll_loop(handler))
        logger.info("Telegram 长轮询任务已启动")

    async def _poll_loop(self, handler: TelegramWebhookHandler) -> None:
        """长轮询主循环:拉取 Update → 逐条交给 handler → 推进 offset。"""
        offset: int | None = None
        while not self._poll_stop.is_set():
            try:
                updates = await self.get_updates(offset=offset)
            except Exception as exc:  # noqa: BLE001 - 单次失败不退出循环
                logger.warning("Telegram 长轮询拉取异常(将重试): %s", exc)
                await asyncio.sleep(2.0)
                continue
            for upd in updates:
                try:
                    await handler.handle_update(upd)
                except Exception as exc:  # noqa: BLE001 - 单条异常不影响后续
                    logger.exception("Telegram 处理 update 异常: %s", exc)
                # 推进 offset:已处理 update_id + 1
                uid = upd.get("update_id")
                if isinstance(uid, int):
                    offset = uid + 1

    async def stop_poll_loop(self) -> None:
        """停止长轮询后台循环(由 routes /poll/stop 触发)。"""
        if self._poll_task is None:
            return
        self._poll_stop.set()
        task = self._poll_task
        self._poll_task = None
        try:
            await asyncio.wait_for(task, timeout=5.0)
        except asyncio.TimeoutError:
            task.cancel()
        except Exception as exc:  # noqa: BLE001
            logger.warning("停止 Telegram 长轮询任务异常: %s", exc)
        logger.info("Telegram 长轮询任务已停止")

    @property
    def poll_running(self) -> bool:
        """长轮询任务是否在运行。"""
        return self._poll_task is not None and not self._poll_task.done()

    async def close(self) -> None:
        """关闭底层 httpx 客户端(应用停机时调用)。"""
        if self._poll_task is not None:
            await self.stop_poll_loop()
        await self._http.aclose()


# ---------------- Markdown 构建器(对等飞书卡片构建器)----------------
#
# Telegram MarkdownV1 支持粗体 *text*、斜体 _text_、代码 `code`、预格式化 ```block```、
# 链接 [text](url)。**不支持** Markdown 表格(飞书卡片支持),改用代码块或列表呈现。


def _fmt_amount(value: Any) -> str:
    """数值格式化(去除尾随零)。"""
    if value is None:
        return "-"
    try:
        f = float(value)
    except (TypeError, ValueError):
        return str(value)
    if f == int(f):
        return str(int(f))
    return f"{f:.6f}".rstrip("0").rstrip(".")


def build_menu_text(lang: str = "zh") -> str:
    """构建主菜单 Markdown 文本(对等 build_menu_card)。"""
    if lang == "en":
        lines = [
            "*🤖 QuantFlow Control Menu*",
            "",
            "*👤 Trader Management*",
            "create trader · start/stop <id> · delete <id>",
            "*🧠 Strategy & Model*",
            "update strategy <id> <strategy> · switch model <id> <model>",
            "*📊 Position Query*",
            "positions · pnl",
            "*🛡 Risk Control*",
            "risk · risk <id>",
            "*🧾 Decision Log*",
            "decisions <id>",
            "*💚 System Status*",
            "status",
            "*🌐 Language*",
            "language zh / language en",
            "",
            "_Send any command above, or describe in natural language. Send 'menu' to reopen._",
        ]
    else:
        lines = [
            "*🤖 QuantFlow 控制菜单*",
            "",
            "*👤 交易员管理*",
            "新增交易员 · 启停 <id> · 删除 <id>",
            "*🧠 策略与模型*",
            "修改策略 <id> <策略> · 切换模型 <id> <模型>",
            "*📊 持仓查询*",
            "持仓 · 盈亏",
            "*🛡 风控配置*",
            "风控 · 风控 <id>",
            "*🧾 决策日志*",
            "决策 <id>",
            "*💚 系统状态*",
            "状态",
            "*🌐 语言设置*",
            "语言 zh / language en",
            "",
            "_发送上方任一指令,或用自然语言描述需求。发送「菜单」重新打开。_",
        ]
    return "\n".join(lines)


def build_positions_text(data: dict[str, Any], lang: str = "zh") -> str:
    """构建持仓查询 Markdown 文本(对等 build_positions_card)。

    data 字段:positions(列表,每项含 trader_name/symbol/side/amount/entry_price/
    current_price/unrealized_pnl/leverage/is_ghost)。
    """
    positions = data.get("positions", []) or []
    if lang == "en":
        title = f"*📊 Positions ({len(positions)})*"
        empty = "_No open positions._"
        footer = "_Ghost 👻 = virtual position not filled on exchange._"
    else:
        title = f"*📊 持仓({len(positions)})*"
        empty = "_暂无开仓持仓。_"
        footer = "_幽灵 👻 = 策略逻辑持仓但交易所未实际成交。_"

    if not positions:
        return f"{title}\n\n{empty}"

    lines = [title, ""]
    for p in positions:
        ghost = " 👻" if p.get("is_ghost") else ""
        if lang == "en":
            block = (
                f"*{p.get('trader_name','-')}* · {p.get('symbol','-')}{ghost}\n"
                f"  side: `{p.get('side','-')}` | amount: `{_fmt_amount(p.get('amount'))}`\n"
                f"  entry: `{_fmt_amount(p.get('entry_price'))}` | mark: `{_fmt_amount(p.get('current_price'))}`\n"
                f"  uPnL: `{_fmt_amount(p.get('unrealized_pnl'))}` | lev: `{p.get('leverage',1)}x`"
            )
        else:
            block = (
                f"*{p.get('trader_name','-')}* · {p.get('symbol','-')}{ghost}\n"
                f"  方向: `{p.get('side','-')}` | 数量: `{_fmt_amount(p.get('amount'))}`\n"
                f"  开仓价: `{_fmt_amount(p.get('entry_price'))}` | 标记价: `{_fmt_amount(p.get('current_price'))}`\n"
                f"  未实现盈亏: `{_fmt_amount(p.get('unrealized_pnl'))}` | 杠杆: `{p.get('leverage',1)}x`"
            )
        lines.append(block)
    lines.append("")
    lines.append(footer)
    return "\n".join(lines)


def build_pnl_text(data: dict[str, Any], lang: str = "zh") -> str:
    """构建盈亏汇总 Markdown 文本(对等 build_pnl_card)。"""
    total_u = data.get("total_unrealized", 0)
    total_r = data.get("total_realized", 0)
    by_trader = data.get("by_trader", []) or []
    if lang == "en":
        title = "*💰 PnL Summary*"
        head = f"*Total Unrealized:* `{_fmt_amount(total_u)}` | *Total Realized:* `{_fmt_amount(total_r)}`"
        empty = "_No trader PnL._"
        footer = "_PnL aggregated from local positions._"
    else:
        title = "*💰 盈亏汇总*"
        head = f"*总未实现:* `{_fmt_amount(total_u)}` | *总已实现:* `{_fmt_amount(total_r)}`"
        empty = "_暂无交易员盈亏。_"
        footer = "_盈亏由本地持仓汇总。_"

    if not by_trader:
        return f"{title}\n\n{head}\n\n{empty}"

    lines = [title, "", head, ""]
    for t in by_trader:
        if lang == "en":
            lines.append(
                f"*{t.get('name','-')}* — uPnL: `{_fmt_amount(t.get('unrealized',0))}` "
                f"| realized: `{_fmt_amount(t.get('realized',0))}`"
            )
        else:
            lines.append(
                f"*{t.get('name','-')}* — 未实现: `{_fmt_amount(t.get('unrealized',0))}` "
                f"| 已实现: `{_fmt_amount(t.get('realized',0))}`"
            )
    lines.append("")
    lines.append(footer)
    return "\n".join(lines)


def build_decisions_text(data: dict[str, Any], lang: str = "zh") -> str:
    """构建决策日志 Markdown 文本(对等 build_decision_card)。"""
    decisions = data.get("decisions", []) or []
    trader = data.get("trader_name", "-")
    if lang == "en":
        title = f"*🧾 Decisions · {trader} ({len(decisions)})*"
        empty = "_No decision logs._"
    else:
        title = f"*🧾 决策日志 · {trader}({len(decisions)})*"
        empty = "_暂无决策日志。_"

    if not decisions:
        return f"{title}\n\n{empty}"

    lines = [title, ""]
    for i, d in enumerate(decisions, 1):
        ts = d.get("timestamp", "-")
        if lang == "en":
            block = (
                f"{i}. `[{ts}]` *{d.get('action','-').upper()} {d.get('symbol','-')}*\n"
                f"   side: `{d.get('side','-')}` | amount: `{d.get('amount','-')}` | "
                f"price: `{d.get('price','-')}` | confidence: `{d.get('confidence','-')}`\n"
                f"   model: `{d.get('model','-')}`\n"
                f"   reason: {d.get('reason','-')}"
            )
        else:
            block = (
                f"{i}. `[{ts}]` *{d.get('action','-')} {d.get('symbol','-')}*\n"
                f"   方向: `{d.get('side','-')}` | 数量: `{d.get('amount','-')}` | "
                f"价格: `{d.get('price','-')}` | 置信度: `{d.get('confidence','-')}`\n"
                f"   模型: `{d.get('model','-')}`\n"
                f"   原因:{d.get('reason','-')}"
            )
        lines.append(block)
    return "\n".join(lines)


def build_status_text(data: dict[str, Any], lang: str = "zh") -> str:
    """构建系统状态 Markdown 文本(对等 build_system_status_card)。"""
    traders_total = data.get("traders_total", 0)
    traders_running = data.get("traders_running", 0)
    open_positions = data.get("open_positions", 0)
    llm_calls = data.get("llm_calls_total", 0)
    llm_tokens = data.get("llm_tokens_total", 0)
    feishu_app = data.get("feishu_app_configured", False)
    feishu_hook = data.get("feishu_webhook_configured", False)
    tg_bot = data.get("telegram_bot_configured", False)

    if lang == "en":
        title = "*💚 System Status*"
        lines = [
            f"*Traders:* {traders_running} running / {traders_total} total",
            f"*Open Positions:* {open_positions}",
            f"*LLM Calls:* `{llm_calls}` | *Tokens:* `{llm_tokens}`",
            f"*Feishu App:* {'✅' if feishu_app else '❌'} | *Webhook:* {'✅' if feishu_hook else '❌'}",
            f"*Telegram Bot:* {'✅' if tg_bot else '❌'}",
            "",
            "_Status snapshot from runtime metrics._",
        ]
    else:
        title = "*💚 系统状态*"
        lines = [
            f"*交易员:* 运行中 {traders_running} / 共 {traders_total}",
            f"*开仓持仓:* {open_positions}",
            f"*LLM 调用:* `{llm_calls}` | *Token 用量:* `{llm_tokens}`",
            f"*飞书应用:* {'✅' if feishu_app else '❌'} | *群 Webhook:* {'✅' if feishu_hook else '❌'}",
            f"*Telegram Bot:* {'✅' if tg_bot else '❌'}",
            "",
            "_状态来自运行期指标快照。_",
        ]
    return "\n".join([title, ""] + lines)


def build_risk_text(data: dict[str, Any], lang: str = "zh") -> str:
    """构建风控配置 Markdown 文本(对等 build_risk_card)。"""
    scope = data.get("scope", "tenant")
    trader_name = data.get("trader_name", "-")
    config = data.get("config", {}) or {}
    is_active = data.get("is_active", True)
    if lang == "en":
        title = f"*🛡 Risk Config · {scope}*"
        head = f"*Scope:* {scope}" + (f" ({trader_name})" if scope == "trader" else "")
        status = "✅ active" if is_active else "⛔ inactive"
        empty = "_No risk config set (using defaults)._"
        footer = "_Adjust via: risk <key> <value>_"
    else:
        title = f"*🛡 风控配置 · {scope}*"
        head = f"*范围:* {scope}" + (f"({trader_name})" if scope == "trader" else "")
        status = "✅ 启用" if is_active else "⛔ 停用"
        empty = "_未设置风控配置(使用默认)。_"
        footer = "_修改:风控 <key> <value>_"

    if not config:
        body = f"{head}\n*状态:* {status}\n{empty}"
    else:
        lines = [f"{head}", f"*状态:* {status}", ""]
        for k, v in config.items():
            lines.append(f"- `{k}`: `{v}`")
        body = "\n".join(lines)
    return "\n".join([title, "", body, "", footer])


__all__ = [
    "TelegramBotClient",
    "build_menu_text",
    "build_positions_text",
    "build_pnl_text",
    "build_decisions_text",
    "build_status_text",
    "build_risk_text",
]
