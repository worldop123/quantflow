"""Telegram 指令路由引擎(对等 feishu/command_router.py)。

三层处理(对等飞书):
1. 菜单式:`菜单` / `menu` → 主菜单 Markdown。
2. 指令式:解析 `启停 <id>` / `修改策略 <id> <策略>` 等,复用飞书 CommandRouter
   的业务逻辑(调用其内部 handler 方法),仅输出格式不同(飞书卡片 vs Telegram Markdown)。
3. 自然语言兜底:复用飞书关键词模糊匹配。

**复用策略**(满足"不重构飞书现有代码"约束):
- 文本类指令(启停/删除/改策略/切模型/语言/风控修改):直接调用飞书 CommandRouter
  的内部 handler,从 `{"msg_type":"text","content":{"text":...}}` 提取文本。
- 数据类指令(持仓/盈亏/决策/状态/风控查询):复制飞书的 DB 查询逻辑,用 Telegram
  Markdown 构建器输出(``build_positions_text`` 等),因飞书卡片使用 Markdown 表格
  (Telegram 不渲染表格),需用 Telegram 专属格式。
- i18n 文案 / UUID 解析 / 模糊匹配:复用 feishu/command_router.py 的工具函数。

鉴权:chat_id 必须已绑定租户(``TelegramBindingManager.get_tenant``),未绑定拒绝。
语言:回复语言跟随用户 ``User.language``(zh / en)。
"""

from __future__ import annotations

import logging
import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import desc, func, select

from common.db import AsyncSessionLocal
from common.models import (
    DecisionLog,
    Position,
    PositionStatus,
    RiskConfig,
    Trader,
    TraderStatus,
)
from common.rls import bypass_rls, set_tenant_id
from feishu.command_router import (
    CommandRouter as FeishuCommandRouter,
    _extract_id,
    _parse_uuid,
    _t,
)
from telegram.binding import TelegramBindingManager
from telegram.bot_client import (
    build_decisions_text,
    build_menu_text,
    build_pnl_text,
    build_positions_text,
    build_risk_text,
    build_status_text,
)
from telegram.session import TelegramSessionManager

logger = logging.getLogger(__name__)


class TelegramCommandRouter:
    """Telegram 指令路由引擎(单例)。

    复用飞书 CommandRouter 的业务逻辑,仅输出格式不同。
    """

    _instance: TelegramCommandRouter | None = None

    @classmethod
    def get_instance(cls) -> TelegramCommandRouter:
        """返回全局单例。"""
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def __init__(self) -> None:
        self._binding = TelegramBindingManager.get_instance()
        self._session = TelegramSessionManager.get_instance()
        # 复用飞书 CommandRouter 内部 handler(文本类指令直接调用,提取文本)
        self._feishu_router = FeishuCommandRouter.get_instance()

    # ---------------- 主入口 ----------------

    async def handle(self, chat_id: str, text: str) -> dict[str, Any]:
        """处理用户消息,返回回复体(Markdown 文本 + 可选 inline_keyboard)。

        流程:鉴权 → 会话内输入优先 → 菜单 → 指令 → 自然语言兜底。

        Returns:
            ``{"text": "...", "inline_keyboard": [[...], ...]}``(inline_keyboard 可省)。
        """
        # 1) 鉴权:chat_id 必须已绑定租户
        bound = await self._binding.get_tenant(chat_id)
        if bound is None:
            return _reply(_t("zh", "not_bound"))
        tenant_id, user_id = bound
        lang = await self._get_user_lang(user_id)

        # 2) 绑定指令本身不在此处理(绑定在 webhook 层完成),其余先走会话状态机
        session_reply = await self._session.handle(chat_id, tenant_id, user_id, text)
        if session_reply is not None:
            return session_reply

        raw = text.strip()
        low = raw.lower()
        # Telegram 群组命令带 @botname 后缀(如 /menu@autoaAI_bot),统一剥离
        if low.startswith("/"):
            low = low.split("@", 1)[0]

        # 3) 菜单(Telegram 原生斜杠命令 /menu /start /help 也归入菜单)
        if low in ("菜单", "menu", "帮助", "help", "?", "/",
                   "/menu", "/start", "/help"):
            return _reply(build_menu_text(lang))

        # 4) 指令式解析
        reply = await self._dispatch_command(chat_id, tenant_id, user_id, lang, raw, low)
        if reply is not None:
            return reply

        # 5) 自然语言兜底(复用飞书模糊匹配,转为 Telegram 文本回复)
        feishu_fuzzy = self._feishu_router._fuzzy_match(chat_id, lang, raw)
        if feishu_fuzzy is not None:
            return _reply(_extract_feishu_text(feishu_fuzzy))

        # 6) 未识别
        return _reply(_t(lang, "unrecognized"))

    # ---------------- 指令分发 ----------------

    async def _dispatch_command(
        self,
        chat_id: str,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        lang: str,
        raw: str,
        low: str,
    ) -> dict[str, Any] | None:
        """解析并执行结构化指令;未命中返回 None。"""
        # 新增交易员(进入多步引导,返回 InlineKeyboard)
        if low in ("新增交易员", "create trader", "新建交易员", "添加交易员", "/create", "/new"):
            return await self._session.start_create_trader(chat_id, lang)

        # 启停 <id> / start <id> / stop <id> —— 复用飞书 handler
        # 兼容 Telegram 斜杠命令:/start <id> /stop <id> /pause <id> /resume <id>
        if low.startswith(("启停", "start ", "stop ", "启动", "停止", "暂停", "恢复",
                           "/start ", "/stop ", "/pause ", "/resume ")):
            # 将斜杠命令归一化为飞书 handler 识别的形式(/start→start,/pause→暂停,/resume→恢复)
            feishu_low = _normalize_lifecycle(low)
            feishu_reply = await self._feishu_router._handle_lifecycle(feishu_low, tenant_id, lang)
            return _reply(_extract_feishu_text(feishu_reply))

        # 删除 <id> / delete <id> —— 复用飞书 handler
        if low.startswith(("删除", "delete ", "remove ", "/delete ", "/remove ")):
            tid = _extract_id(raw)
            feishu_reply = await self._feishu_router._handle_delete(tid, tenant_id, lang)
            return _reply(_extract_feishu_text(feishu_reply))

        # 修改策略 <id> <策略> —— 复用飞书 handler
        if low.startswith(("修改策略", "update strategy", "改策略", "/strategy ")):
            feishu_reply = await self._feishu_router._handle_update_strategy(raw, tenant_id, lang)
            return _reply(_extract_feishu_text(feishu_reply))

        # 切换模型 <id> <模型> —— 复用飞书 handler
        if low.startswith(("切换模型", "switch model", "换模型", "/model ")):
            feishu_reply = await self._feishu_router._handle_switch_model(raw, tenant_id, lang)
            return _reply(_extract_feishu_text(feishu_reply))

        # 持仓 / positions —— Telegram 专属 Markdown(飞书卡片用表格,Telegram 不渲染)
        if low in ("持仓", "positions", "position", "仓位", "/positions", "/position"):
            return await self._handle_positions(tenant_id, lang)

        # 盈亏 / pnl
        if low in ("盈亏", "pnl", "利润", "profit", "/pnl", "/profit"):
            return await self._handle_pnl(tenant_id, lang)

        # 决策 <id> / decisions <id>
        if low.startswith(("决策", "decisions ", "decision ", "日志",
                           "/decisions ", "/decision ")):
            tid = _extract_id(raw)
            return await self._handle_decisions(tid, tenant_id, lang)

        # 状态 / status
        if low in ("状态", "status", "系统状态", "system", "/status", "/system"):
            return await self._handle_status(lang)

        # 风控 / risk [id] / 风控 <key> <value> —— 查询用 Telegram 格式,修改复用飞书
        if low.startswith(("风控", "risk", "/risk")):
            return await self._handle_risk(raw, tenant_id, lang)

        # 语言 zh / en / language —— 复用飞书 handler
        if low.startswith(("语言", "language", "lang", "/language", "/lang")):
            feishu_reply = await self._feishu_router._handle_language(raw, user_id, lang)
            return _reply(_extract_feishu_text(feishu_reply))

        return None

    # ---------------- 数据类指令:持仓 / 盈亏 / 决策 / 状态 / 风控查询 ----------------
    # 复制飞书 DB 查询逻辑,用 Telegram Markdown 构建器输出(飞书卡片用表格,Telegram 不渲染)。

    async def _handle_positions(
        self, tenant_id: uuid.UUID, lang: str
    ) -> dict[str, Any]:
        """查询当前租户全部开仓持仓(查询逻辑对等 feishu,输出 Telegram Markdown)。"""
        async with AsyncSessionLocal() as session:
            await set_tenant_id(session, tenant_id)
            result = await session.execute(
                select(Position, Trader.name)
                .outerjoin(Trader, Position.trader_id == Trader.id)
                .where(Position.status == PositionStatus.open)
                .order_by(Position.opened_at.desc())
            )
            rows = result.all()
        positions = [_position_to_dict(p, name) for p, name in rows]
        data = {"positions": positions}
        return _reply(build_positions_text(data, lang))

    async def _handle_pnl(
        self, tenant_id: uuid.UUID, lang: str
    ) -> dict[str, Any]:
        """盈亏汇总(查询逻辑对等 feishu,输出 Telegram Markdown)。"""
        async with AsyncSessionLocal() as session:
            await set_tenant_id(session, tenant_id)
            result = await session.execute(
                select(
                    Trader.id,
                    Trader.name,
                    func.coalesce(func.sum(Position.unrealized_pnl), 0).label("unrealized"),
                    func.coalesce(func.sum(Position.realized_pnl), 0).label("realized"),
                )
                .outerjoin(Position, Position.trader_id == Trader.id)
                .group_by(Trader.id, Trader.name)
                .order_by(Trader.name)
            )
            rows = result.all()
        by_trader = [
            {"id": str(r[0]), "name": r[1], "unrealized": _fmt_decimal(r[2]),
             "realized": _fmt_decimal(r[3])}
            for r in rows
        ]
        total_u = sum(float(r["unrealized"]) for r in by_trader) if by_trader else 0
        total_r = sum(float(r["realized"]) for r in by_trader) if by_trader else 0
        data = {
            "by_trader": by_trader,
            "total_unrealized": round(total_u, 4),
            "total_realized": round(total_r, 4),
        }
        return _reply(build_pnl_text(data, lang))

    async def _handle_decisions(
        self, trader_id: uuid.UUID | None, tenant_id: uuid.UUID, lang: str
    ) -> dict[str, Any]:
        """查询交易员最近 10 条决策日志(查询逻辑对等 feishu,输出 Telegram Markdown)。"""
        if trader_id is None:
            return _reply(_t(lang, "need_trader_id"))
        async with AsyncSessionLocal() as session:
            await set_tenant_id(session, tenant_id)
            trader_result = await session.execute(
                select(Trader.name).where(Trader.id == trader_id)
            )
            trader_name = trader_result.scalar_one_or_none() or "-"
            result = await session.execute(
                select(DecisionLog)
                .where(DecisionLog.trader_id == trader_id)
                .order_by(desc(DecisionLog.timestamp))
                .limit(10)
            )
            logs = result.scalars().all()
        decisions = [_decision_to_dict(log) for log in logs]
        data = {"trader_name": trader_name, "decisions": decisions}
        return _reply(build_decisions_text(data, lang))

    async def _handle_status(self, lang: str) -> dict[str, Any]:
        """系统状态(查询逻辑对等 feishu,附加 Telegram Bot 可用性,输出 Telegram Markdown)。"""
        from ai.agents.metrics import get_metrics_snapshot
        from feishu.bot_client import FeishuBotClient
        from telegram.bot_client import TelegramBotClient

        snapshot = get_metrics_snapshot()
        llm_calls = int(sum(
            v for k, v in snapshot.items() if k.startswith("llm_calls_total{")
        ))
        llm_tokens = int(sum(
            v for k, v in snapshot.items() if k.startswith("llm_tokens_total{")
        ))

        # 交易员 / 持仓统计(跨租户聚合,旁路 RLS)—— 对等 feishu
        async with AsyncSessionLocal() as session:
            await bypass_rls(session)
            traders_total = (await session.execute(
                select(func.count(Trader.id))
            )).scalar_one()
            traders_running = (await session.execute(
                select(func.count(Trader.id)).where(
                    Trader.status.in_([TraderStatus.running, TraderStatus.starting])
                )
            )).scalar_one()
            open_positions = (await session.execute(
                select(func.count(Position.id)).where(Position.status == PositionStatus.open)
            )).scalar_one()

        feishu_bot = FeishuBotClient.get_instance()
        tg_bot = TelegramBotClient.get_instance()
        data = {
            "traders_total": traders_total,
            "traders_running": traders_running,
            "open_positions": open_positions,
            "llm_calls_total": llm_calls,
            "llm_tokens_total": llm_tokens,
            "feishu_app_configured": feishu_bot.app_configured,
            "feishu_webhook_configured": feishu_bot.webhook_configured,
            "telegram_bot_configured": tg_bot.available,
        }
        return _reply(build_status_text(data, lang))

    async def _handle_risk(
        self, raw: str, tenant_id: uuid.UUID, lang: str
    ) -> dict[str, Any]:
        """风控查询 / 修改。

        - 查询(`风控` / `风控 <id>` / `风控 tenant`):用 Telegram Markdown 输出。
        - 修改(`风控 <id> <key> <value>` / `风控 tenant <key> <value>`):复用飞书 handler。
        """
        parts = raw.split()
        # 修改:风控 <scope-or-id> <key> <value> —— 复用飞书 handler(返回文本)
        if len(parts) >= 4:
            feishu_reply = await self._feishu_router._handle_risk(raw, tenant_id, lang)
            return _reply(_extract_feishu_text(feishu_reply))

        # 展示:风控 / 风控 <id> / 风控 tenant —— Telegram Markdown
        scope_id = parts[1] if len(parts) >= 2 else None
        return await self._risk_show(tenant_id, scope_id, lang)

    async def _risk_show(
        self, tenant_id: uuid.UUID, scope_id: str | None, lang: str
    ) -> dict[str, Any]:
        """展示风控配置(查询逻辑对等 feishu,输出 Telegram Markdown)。"""
        async with AsyncSessionLocal() as session:
            await set_tenant_id(session, tenant_id)
            if scope_id is None or scope_id.lower() == "tenant":
                result = await session.execute(
                    select(RiskConfig).where(
                        RiskConfig.tenant_id == tenant_id,
                        RiskConfig.trader_id.is_(None),
                    )
                )
                cfg = result.scalar_one_or_none()
                data = {"scope": "tenant", "config": cfg.config if cfg else {},
                        "is_active": cfg.is_active if cfg else True, "trader_name": "-"}
            else:
                tid = _parse_uuid(scope_id)
                if tid is None:
                    return _reply(_t(lang, "invalid_id"))
                trader_name = (await session.execute(
                    select(Trader.name).where(Trader.id == tid)
                )).scalar_one_or_none() or "-"
                result = await session.execute(
                    select(RiskConfig).where(
                        RiskConfig.tenant_id == tenant_id,
                        RiskConfig.trader_id == tid,
                    )
                )
                cfg = result.scalar_one_or_none()
                data = {"scope": "trader", "trader_name": trader_name,
                        "config": cfg.config if cfg else {},
                        "is_active": cfg.is_active if cfg else True}
        return _reply(build_risk_text(data, lang))

    # ---------------- 辅助 ----------------

    async def _get_user_lang(self, user_id: uuid.UUID) -> str:
        """读取用户通知语言(默认 zh)。复用飞书实现。"""
        return await self._feishu_router._get_user_lang(user_id)


# ---------------- 工具函数 ----------------


def _extract_feishu_text(feishu_reply: dict[str, Any]) -> str:
    """从飞书回复体提取文本。

    飞书文本回复:``{"msg_type": "text", "content": {"text": "..."}}``
    飞书卡片回复:``{"msg_type": "interactive", "card": {...}}``(提取 markdown 元素)
    """
    if not feishu_reply:
        return ""
    msg_type = feishu_reply.get("msg_type")
    if msg_type == "text":
        return feishu_reply.get("content", {}).get("text", "")
    if msg_type == "interactive":
        return _feishu_card_to_markdown(feishu_reply)
    # 兜底:尝试 content.text
    content = feishu_reply.get("content")
    if isinstance(content, dict):
        return content.get("text", "")
    return str(feishu_reply)


def _feishu_card_to_markdown(body: dict[str, Any]) -> str:
    """将飞书交互卡片转为 Markdown 文本(提取 markdown / note 元素)。

    飞书卡片用 Markdown 表格(``|...|``),Telegram 不渲染表格但会显示原始文本
    (管道符与短横线),功能可用。此转换器仅在文本类指令复用飞书 handler 时被调用
    (实际数据类指令已用 Telegram 专属构建器输出)。
    """
    card = body.get("card", body)
    elements = card.get("elements", []) or []
    parts: list[str] = []
    for el in elements:
        tag = el.get("tag")
        if tag == "markdown":
            parts.append(el.get("content", ""))
        elif tag == "hr":
            parts.append("---")
        elif tag == "note":
            for sub in el.get("elements", []) or []:
                if sub.get("tag") == "plain_text":
                    parts.append(f"_{sub.get('content', '')}_")
    return "\n".join(parts)


def _position_to_dict(pos: Position, trader_name: str | None) -> dict[str, Any]:
    """将持仓 ORM 对象序列化为 Telegram 构建器所需字典(对等 feishu)。"""
    return {
        "trader_name": trader_name or "-",
        "symbol": pos.symbol,
        "side": pos.side,
        "amount": _fmt_decimal(pos.amount),
        "entry_price": _fmt_decimal(pos.entry_price),
        "current_price": _fmt_decimal(pos.current_price) if pos.current_price else "-",
        "unrealized_pnl": _fmt_decimal(pos.unrealized_pnl),
        "leverage": pos.leverage,
        "is_ghost": pos.is_ghost,
    }


def _decision_to_dict(log: DecisionLog) -> dict[str, Any]:
    """将决策日志 ORM 对象序列化(对等 feishu)。"""
    dj = log.decision_json or {}
    return {
        "timestamp": log.timestamp.strftime("%Y-%m-%d %H:%M:%S") if log.timestamp else "-",
        "model": log.model,
        "action": dj.get("action", "-"),
        "symbol": dj.get("symbol", "-"),
        "side": dj.get("side", "-"),
        "amount": dj.get("amount", "-"),
        "price": dj.get("price", "-"),
        "confidence": dj.get("confidence", "-"),
        "reason": dj.get("reason", "-"),
    }


def _fmt_decimal(value: Any) -> str:
    """Decimal / float 格式化为字符串(去除尾随零,对等 feishu)。"""
    if value is None:
        return "-"
    try:
        d = Decimal(str(value))
    except Exception:  # noqa: BLE001
        return str(value)
    return format(d.normalize(), "f") if d == d.to_integral() else str(d)


def _reply(text: str, inline_keyboard: list[list[dict[str, str]]] | None = None) -> dict[str, Any]:
    """构造 Telegram 回复体。

    Args:
        text:Markdown 文本。
        inline_keyboard:可选 InlineKeyboard 按钮(二维列表,行 × 列)。
    """
    result: dict[str, Any] = {"text": text}
    if inline_keyboard:
        result["inline_keyboard"] = inline_keyboard
    return result


def get_command_router() -> TelegramCommandRouter:
    """返回全局 TelegramCommandRouter 单例。"""
    return TelegramCommandRouter.get_instance()


__all__ = ["TelegramCommandRouter", "get_command_router"]
