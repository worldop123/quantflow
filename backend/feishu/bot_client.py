"""飞书开放平台 API 客户端。

封装两类发送能力:
1. 群机器人 incoming webhook(``feishu_bot_webhook``):无需 app 凭证,向绑定群推送
   文本 / 交互卡片。用户已提供该 webhook,通知场景默认走此通道。
2. 自建应用消息 API(``send_message`` / ``send_card`` / ``reply_message``):需
   ``app_id`` / ``app_secret`` 换取 ``tenant_access_token``,可向任意 receive_id
   (open_id / chat_id)发送消息。凭证缺失时这些方法跳过并日志告警,不 mock。

``tenant_access_token`` 缓存于进程内存,过期前 60 秒自动刷新。

卡片构建器(``build_menu_card`` 等)产出飞书交互卡片 v2 schema(``template: "blue"`` +
``elements``),供指令路由与通知模板复用。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

import httpx

from common.config import settings

logger = logging.getLogger(__name__)

# 飞书开放平台基础域名
FEISHU_OPEN_BASE = "https://open.feishu.cn/open-apis"
# tenant_access_token 接口
TOKEN_URL = f"{FEISHU_OPEN_BASE}/auth/v3/tenant_access_token/internal"
# 发消息 / 回复消息接口
SEND_MESSAGE_URL = f"{FEISHU_OPEN_BASE}/im/v1/messages"
REPLY_MESSAGE_URL = f"{FEISHU_OPEN_BASE}/im/v1/messages/{{message_id}}/reply"
# tenant_access_token 提前刷新余量(秒)
_TOKEN_REFRESH_MARGIN_SEC = 60


class FeishuBotClient:
    """飞书机器人客户端(单例)。

    配置缺失时降级:
    - 无 ``feishu_bot_webhook``:群推送不可用(``send_via_webhook`` 返回 False)。
    - 无 ``app_id`` / ``app_secret``:消息 API 不可用(``send_message`` /
      ``send_card`` / ``reply_message`` 返回 False),仅记录告警日志。
    任何情况都不 mock 假发送。
    """

    _instance: FeishuBotClient | None = None

    def __init__(self) -> None:
        self._app_id = settings.feishu_app_id
        self._app_secret = settings.feishu_app_secret
        self._webhook = settings.feishu_bot_webhook
        # tenant_access_token 缓存:token 字符串 + 过期时间戳
        self._token: str = ""
        self._token_expire_at: float = 0.0
        self._token_lock = asyncio.Lock()
        # 共享 httpx 异步客户端(连接池复用)
        self._http = httpx.AsyncClient(timeout=httpx.Timeout(10.0))

    @classmethod
    def get_instance(cls) -> FeishuBotClient:
        """返回全局单例。"""
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    # ---------------- 配置可用性 ----------------

    @property
    def webhook_configured(self) -> bool:
        """群机器人 webhook 是否已配置。"""
        return bool(self._webhook)

    @property
    def app_configured(self) -> bool:
        """自建应用凭证是否已配置(可调用消息 API)。"""
        return bool(self._app_id and self._app_secret)

    # ---------------- tenant_access_token ----------------

    async def _get_tenant_access_token(self) -> str:
        """获取(必要时刷新)tenant_access_token。

        凭证缺失时抛出 RuntimeError,调用方应先检查 ``app_configured``。
        """
        if not self.app_configured:
            raise RuntimeError("飞书自建应用凭证未配置(app_id/app_secret)")

        async with self._token_lock:
            if self._token and time.time() < self._token_expire_at - _TOKEN_REFRESH_MARGIN_SEC:
                return self._token
            # 刷新
            payload = {"app_id": self._app_id, "app_secret": self._app_secret}
            resp = await self._http.post(TOKEN_URL, json=payload)
            data = resp.json()
            if resp.status_code != 200 or data.get("code") != 0:
                logger.error(
                    "获取飞书 tenant_access_token 失败: status=%s body=%s",
                    resp.status_code, data,
                )
                raise RuntimeError(f"获取 tenant_access_token 失败: {data}")
            self._token = data["tenant_access_token"]
            # expire 单位为秒
            self._token_expire_at = time.time() + int(data.get("expire", 7200))
            logger.debug("飞书 tenant_access_token 已刷新,有效期 %ss", data.get("expire"))
            return self._token

    # ---------------- 群机器人 webhook 推送 ----------------

    async def send_via_webhook(self, content: Any) -> bool:
        """通过群机器人 incoming webhook 推送消息(向绑定群)。

        Args:
            content:文本字符串或交互卡片 dict。卡片用 ``{"msg_type": "interactive",
                "card": {...}}``;文本用 ``{"msg_type": "text", "content": {"text": "..."}}``。

        Returns:
            True 表示推送成功;webhook 未配置或推送失败返回 False。
        """
        if not self.webhook_configured:
            logger.warning("飞书群 webhook 未配置,跳过推送")
            return False

        if isinstance(content, str):
            body: dict[str, Any] = {"msg_type": "text", "content": {"text": content}}
        elif isinstance(content, dict):
            body = content
        else:
            logger.warning("send_via_webhook 不支持的 content 类型: %s", type(content))
            return False

        try:
            resp = await self._http.post(self._webhook, json=body)
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            logger.exception("飞书 webhook 推送异常: %s", exc)
            return False
        if resp.status_code != 200 or data.get("code") != 0:
            logger.warning(
                "飞书 webhook 推送失败: status=%s body=%s", resp.status_code, data
            )
            return False
        return True

    # ---------------- 消息 API(需 app 凭证) ----------------

    async def send_message(
        self, receive_id: str, msg_type: str, content: Any
    ) -> bool:
        """向指定 receive_id 发送消息(需自建应用凭证)。

        Args:
            receive_id:接收者 id(open_id / chat_id / user_id)。
            msg_type:消息类型(text / interactive / post / image 等)。
            content:消息内容。text 类型传 ``{"text": "..."}``;interactive 传卡片 dict。

        Returns:
            True 表示成功;凭证缺失或发送失败返回 False(不 mock)。
        """
        if not self.app_configured:
            logger.warning("飞书自建应用凭证未配置,跳过 send_message(不 mock)")
            return False
        try:
            token = await self._get_tenant_access_token()
        except RuntimeError as exc:
            logger.warning("send_message 取 token 失败: %s", exc)
            return False

        # content 需 JSON 字符串化(飞书消息 API 要求 content 为字符串)
        body = {
            "receive_id": receive_id,
            "msg_type": msg_type,
            "content": content if isinstance(content, str) else json.dumps(content, ensure_ascii=False),
        }
        headers = {"Authorization": f"Bearer {token}"}
        params = {"receive_id_type": _detect_receive_id_type(receive_id)}
        try:
            resp = await self._http.post(
                SEND_MESSAGE_URL, headers=headers, params=params, json=body
            )
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            logger.exception("飞书 send_message 异常: %s", exc)
            return False
        if resp.status_code != 200 or data.get("code") != 0:
            logger.warning("飞书 send_message 失败: status=%s body=%s", resp.status_code, data)
            return False
        return True

    async def send_card(self, receive_id: str, card: dict[str, Any]) -> bool:
        """向指定 receive_id 发送交互卡片(需自建应用凭证)。"""
        return await self.send_message(receive_id, "interactive", card)

    async def reply_message(self, message_id: str, content: Any) -> bool:
        """回复指定消息(需自建应用凭证)。

        Args:
            message_id:被回复的消息 id。
            content:文本 ``{"text": "..."}`` 或卡片 dict,以 msg_type=text / interactive 发送。
        """
        if not self.app_configured:
            logger.warning("飞书自建应用凭证未配置,跳过 reply_message(不 mock)")
            return False
        try:
            token = await self._get_tenant_access_token()
        except RuntimeError as exc:
            logger.warning("reply_message 取 token 失败: %s", exc)
            return False

        if isinstance(content, dict) and "msg_type" in content:
            msg_type = content["msg_type"]
            raw = content.get("content", content)
        elif isinstance(content, dict) and "elements" in content:
            msg_type = "interactive"
            raw = content
        else:
            msg_type = "text"
            raw = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)

        body = {
            "msg_type": msg_type,
            "content": raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False),
        }
        headers = {"Authorization": f"Bearer {token}"}
        url = REPLY_MESSAGE_URL.format(message_id=message_id)
        try:
            resp = await self._http.post(url, headers=headers, json=body)
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            logger.exception("飞书 reply_message 异常: %s", exc)
            return False
        if resp.status_code != 200 or data.get("code") != 0:
            logger.warning("飞书 reply_message 失败: status=%s body=%s", resp.status_code, data)
            return False
        return True

    async def close(self) -> None:
        """关闭底层 httpx 客户端(应用停机时调用)。"""
        await self._http.aclose()


def _detect_receive_id_type(receive_id: str) -> str:
    """根据 receive_id 前缀推断 id 类型(open_id / chat_id / user_id)。"""
    if receive_id.startswith("ou_"):
        return "open_id"
    if receive_id.startswith("oc_"):
        return "chat_id"
    if receive_id.startswith("on_"):
        return "union_id"
    return "open_id"


# ---------------- 卡片构建器 ----------------


def _md(text: str) -> dict[str, Any]:
    """构造 markdown 元素。"""
    return {"tag": "markdown", "content": text}


def _hr() -> dict[str, Any]:
    """构造分割线元素。"""
    return {"tag": "hr"}


def _note(text: str) -> dict[str, Any]:
    """构造备注元素(小字)。"""
    return {"tag": "note", "elements": [{"tag": "plain_text", "content": text}]}


def build_menu_card(lang: str = "zh") -> dict[str, Any]:
    """构建主菜单交互卡片。

    Args:
        lang: "zh" 中文 / "en" 英文。
    """
    if lang == "en":
        title = "🤖 QuantFlow Control Menu"
        sections = [
            ("👤 Trader Management", "create trader · start/stop <id> · delete <id>"),
            ("🧠 Strategy & Model", "update strategy <id> <strategy> · switch model <id> <model>"),
            ("📊 Position Query", "positions · pnl"),
            ("🛡 Risk Control", "risk · risk <id>"),
            ("🧾 Decision Log", "decisions <id>"),
            ("💚 System Status", "status"),
            ("🌐 Language", "language zh / language en"),
        ]
        footer = "Send any command above, or describe in natural language. Send 'menu' to reopen."
    else:
        title = "🤖 QuantFlow 控制菜单"
        sections = [
            ("👤 交易员管理", "新增交易员 · 启停 <id> · 删除 <id>"),
            ("🧠 策略与模型", "修改策略 <id> <策略> · 切换模型 <id> <模型>"),
            ("📊 持仓查询", "持仓 · 盈亏"),
            ("🛡 风控配置", "风控 · 风控 <id>"),
            ("🧾 决策日志", "决策 <id>"),
            ("💚 系统状态", "状态"),
            ("🌐 语言设置", "语言 zh / language en"),
        ]
        footer = "发送上方任一指令,或用自然语言描述需求。发送「菜单」重新打开。"

    elements: list[dict[str, Any]] = [_md(f"**{title}**\n")]
    for head, body in sections:
        elements.append(_md(f"**{head}**\n{body}"))
    elements.append(_hr())
    elements.append(_note(footer))
    return _wrap_card(title, elements, lang)


def build_positions_card(data: dict[str, Any], lang: str = "zh") -> dict[str, Any]:
    """构建持仓查询卡片。

    data 字段:positions(列表,每项含 trader_name/symbol/side/amount/entry_price/
    current_price/unrealized_pnl/leverage/is_ghost)。
    """
    positions = data.get("positions", []) or []
    if lang == "en":
        title = f"📊 Positions ({len(positions)})"
        empty = "_No open positions._"
        lines = [
            "| Trader | Symbol | Side | Amount | Entry | Mark | uPnL | Lev |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for p in positions:
            ghost = " 👻" if p.get("is_ghost") else ""
            lines.append(
                f"| {p.get('trader_name','-')} | {p.get('symbol','-')}{ghost} | "
                f"{p.get('side','-')} | {p.get('amount','-')} | "
                f"{p.get('entry_price','-')} | {p.get('current_price','-')} | "
                f"{p.get('unrealized_pnl','-')} | {p.get('leverage',1)}x |"
            )
        footer = "Ghost 👻 = virtual position not filled on exchange."
    else:
        title = f"📊 持仓({len(positions)})"
        empty = "_暂无开仓持仓。_"
        lines = [
            "| 交易员 | 币种 | 方向 | 数量 | 开仓价 | 标记价 | 未实现盈亏 | 杠杆 |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for p in positions:
            ghost = " 👻" if p.get("is_ghost") else ""
            lines.append(
                f"| {p.get('trader_name','-')} | {p.get('symbol','-')}{ghost} | "
                f"{p.get('side','-')} | {p.get('amount','-')} | "
                f"{p.get('entry_price','-')} | {p.get('current_price','-')} | "
                f"{p.get('unrealized_pnl','-')} | {p.get('leverage',1)}x |"
            )
        footer = "幽灵 👻 = 策略逻辑持仓但交易所未实际成交。"

    md_content = empty if not positions else "\n".join(lines)
    elements = [_md(md_content), _hr(), _note(footer)]
    return _wrap_card(title, elements, lang)


def build_decision_card(data: dict[str, Any], lang: str = "zh") -> dict[str, Any]:
    """构建决策日志卡片。

    data 字段:trader_name / decisions(列表,含 timestamp/model/action/symbol/side/
    amount/price/confidence/reason)。
    """
    decisions = data.get("decisions", []) or []
    trader = data.get("trader_name", "-")
    if lang == "en":
        title = f"🧾 Decisions · {trader} ({len(decisions)})"
        empty = "_No decision logs._"
    else:
        title = f"🧾 决策日志 · {trader}({len(decisions)})"
        empty = "_暂无决策日志。_"

    if not decisions:
        return _wrap_card(title, [_md(empty)], lang)

    blocks: list[dict[str, Any]] = [_md(f"**{title}**\n")]
    for i, d in enumerate(decisions, 1):
        ts = d.get("timestamp", "-")
        if lang == "en":
            head = f"**{i}. [{ts}] {d.get('action','-').upper()} {d.get('symbol','-')}**"
            detail = (
                f"side={d.get('side','-')} amount={d.get('amount','-')} "
                f"price={d.get('price','-')} confidence={d.get('confidence','-')}\n"
                f"model={d.get('model','-')}\n"
                f"reason: {d.get('reason','-')}"
            )
        else:
            head = f"**{i}. [{ts}] {d.get('action','-')} {d.get('symbol','-')}**"
            detail = (
                f"方向={d.get('side','-')} 数量={d.get('amount','-')} "
                f"价格={d.get('price','-')} 置信度={d.get('confidence','-')}\n"
                f"模型={d.get('model','-')}\n"
                f"原因:{d.get('reason','-')}"
            )
        blocks.append(_md(head))
        blocks.append(_md(detail))
        if i < len(decisions):
            blocks.append(_hr())
    return _wrap_card(title, blocks, lang)


def build_system_status_card(data: dict[str, Any], lang: str = "zh") -> dict[str, Any]:
    """构建系统状态卡片。

    data 字段:traders(总数 / 运行中)、positions(开仓数)、llm(token 用量快照)、
    feishu(app_configured / webhook_configured)、notifiers(各通道可用性)。
    """
    traders_total = data.get("traders_total", 0)
    traders_running = data.get("traders_running", 0)
    open_positions = data.get("open_positions", 0)
    llm_calls = data.get("llm_calls_total", 0)
    llm_tokens = data.get("llm_tokens_total", 0)
    feishu_app = data.get("feishu_app_configured", False)
    feishu_hook = data.get("feishu_webhook_configured", False)

    if lang == "en":
        title = "💚 System Status"
        lines = [
            f"**Traders:** {traders_running} running / {traders_total} total",
            f"**Open Positions:** {open_positions}",
            f"**LLM Calls:** {llm_calls} · **Tokens:** {llm_tokens}",
            f"**Feishu App:** {'✅' if feishu_app else '❌'} · "
            f"**Webhook:** {'✅' if feishu_hook else '❌'}",
        ]
        footer = "Status snapshot from runtime metrics."
    else:
        title = "💚 系统状态"
        lines = [
            f"**交易员:** 运行中 {traders_running} / 共 {traders_total}",
            f"**开仓持仓:** {open_positions}",
            f"**LLM 调用:** {llm_calls} · **Token 用量:** {llm_tokens}",
            f"**飞书应用:** {'✅' if feishu_app else '❌'} · "
            f"**群 Webhook:** {'✅' if feishu_hook else '❌'}",
        ]
        footer = "状态来自运行期指标快照。"

    elements = [_md(f"**{title}**\n"), _md("\n".join(lines)), _hr(), _note(footer)]
    return _wrap_card(title, elements, lang)


def build_pnl_card(data: dict[str, Any], lang: str = "zh") -> dict[str, Any]:
    """构建盈亏汇总卡片。

    data 字段:total_unrealized / total_realized / by_trader(列表,含 name/unrealized/
    realized)。
    """
    total_u = data.get("total_unrealized", 0)
    total_r = data.get("total_realized", 0)
    by_trader = data.get("by_trader", []) or []
    if lang == "en":
        title = "💰 PnL Summary"
        head = f"**Total Unrealized:** {total_u} · **Total Realized:** {total_r}\n"
        empty = "_No trader PnL._"
        lines = ["| Trader | Unrealized | Realized |", "|---|---|---|"]
        for t in by_trader:
            lines.append(
                f"| {t.get('name','-')} | {t.get('unrealized',0)} | {t.get('realized',0)} |"
            )
        footer = "PnL aggregated from local positions."
    else:
        title = "💰 盈亏汇总"
        head = f"**总未实现:** {total_u} · **总已实现:** {total_r}\n"
        empty = "_暂无交易员盈亏。_"
        lines = ["| 交易员 | 未实现 | 已实现 |", "|---|---|---|"]
        for t in by_trader:
            lines.append(
                f"| {t.get('name','-')} | {t.get('unrealized',0)} | {t.get('realized',0)} |"
            )
        footer = "盈亏由本地持仓汇总。"

    md_content = head + (empty if not by_trader else "\n".join(lines))
    elements = [_md(md_content), _hr(), _note(footer)]
    return _wrap_card(title, elements, lang)


def build_risk_card(data: dict[str, Any], lang: str = "zh") -> dict[str, Any]:
    """构建风控配置卡片。

    data 字段:scope(tenant/trader)/ trader_name / config(dict)/ is_active。
    """
    scope = data.get("scope", "tenant")
    trader_name = data.get("trader_name", "-")
    config = data.get("config", {}) or {}
    is_active = data.get("is_active", True)
    if lang == "en":
        title = f"🛡 Risk Config · {scope}"
        head = f"**Scope:** {scope}" + (f" ({trader_name})" if scope == "trader" else "")
        status = "✅ active" if is_active else "⛔ inactive"
        empty = "_No risk config set (using defaults)._"
        footer = "Adjust via: risk <key> <value>"
    else:
        title = f"🛡 风控配置 · {scope}"
        head = f"**范围:** {scope}" + (f"({trader_name})" if scope == "trader" else "")
        status = "✅ 启用" if is_active else "⛔ 停用"
        empty = "_未设置风控配置(使用默认)。_"
        footer = "修改:风控 <key> <value>"

    if not config:
        md_content = f"{head}\n**状态:** {status}\n{empty}"
    else:
        lines = [f"{head}\n**状态:** {status}\n"]
        for k, v in config.items():
            lines.append(f"- `{k}`: {v}")
        md_content = "\n".join(lines)
    elements = [_md(md_content), _hr(), _note(footer)]
    return _wrap_card(title, elements, lang)


def _wrap_card(title: str, elements: list[dict[str, Any]], lang: str = "zh") -> dict[str, Any]:
    """将标题与元素列表包装为飞书交互卡片 schema。

    返回的 dict 既可作为消息 API 的 content(interactive),也可作为群 webhook 的
    card 体。header 标题语言随 lang 切换。
    """
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": title},
            "template": "blue",
        },
        "elements": elements,
    }


def card_to_webhook_body(card: dict[str, Any]) -> dict[str, Any]:
    """将交互卡片转换为群机器人 webhook 的请求体格式。"""
    return {"msg_type": "interactive", "card": card}


__all__ = [
    "FeishuBotClient",
    "build_menu_card",
    "build_positions_card",
    "build_decision_card",
    "build_system_status_card",
    "build_pnl_card",
    "build_risk_card",
    "card_to_webhook_body",
]