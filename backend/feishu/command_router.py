"""飞书指令路由引擎。

三层处理:
1. 菜单式:`菜单` / `menu` → 主菜单卡片。
2. 指令式:解析 `启停 <id>` / `修改策略 <id> <策略>` 等结构化指令,调用后端
   service 层(TraderEngine 生命周期 + DB 直查持仓 / 决策 / 风控)。
3. 自然语言兜底:关键词集合模糊匹配(如 "建个交易员" → 新增交易员);未匹配返回帮助。

鉴权:open_id 必须已绑定租户(``FeishuBindingManager.get_tenant``),未绑定拒绝。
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
    User,
)
from common.rls import set_tenant_id
from feishu.binding import FeishuBindingManager
from feishu.bot_client import (
    build_decision_card,
    build_menu_card,
    build_pnl_card,
    build_positions_card,
    build_risk_card,
    build_system_status_card,
    card_to_webhook_body,
)
from feishu.session import SessionManager

logger = logging.getLogger(__name__)


class CommandRouter:
    """飞书指令路由引擎(单例)。"""

    _instance: CommandRouter | None = None

    @classmethod
    def get_instance(cls) -> CommandRouter:
        """返回全局单例。"""
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def __init__(self) -> None:
        self._binding = FeishuBindingManager.get_instance()
        self._session = SessionManager.get_instance()

    # ---------------- 主入口 ----------------

    async def handle(self, open_id: str, text: str) -> dict[str, Any]:
        """处理用户消息,返回回复体(文本或卡片,供 webhook 推送)。

        流程:鉴权 → 会话内输入优先 → 菜单 → 指令 → 自然语言兜底。
        """
        # 1) 鉴权:open_id 必须已绑定租户
        bound = await self._binding.get_tenant(open_id)
        if bound is None:
            return _text(_t("zh", "not_bound"))
        tenant_id, user_id = bound
        lang = await self._get_user_lang(user_id)

        # 2) 绑定指令本身不在此处理(绑定在 webhook 层完成),其余先走会话状态机
        session_reply = await self._session.handle(open_id, tenant_id, user_id, text)
        if session_reply is not None:
            return session_reply

        raw = text.strip()
        low = raw.lower()

        # 3) 菜单
        if low in ("菜单", "menu", "帮助", "help", "?", "?"):
            return _card(card_to_webhook_body(build_menu_card(lang)))

        # 4) 指令式解析
        reply = await self._dispatch_command(open_id, tenant_id, user_id, lang, raw, low)
        if reply is not None:
            return reply

        # 5) 自然语言兜底
        reply = self._fuzzy_match(open_id, lang, raw)
        if reply is not None:
            return reply

        # 6) 未识别
        return _text(_t(lang, "unrecognized"))

    # ---------------- 指令分发 ----------------

    async def _dispatch_command(
        self,
        open_id: str,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        lang: str,
        raw: str,
        low: str,
    ) -> dict[str, Any] | None:
        """解析并执行结构化指令;未命中返回 None。"""
        # 新增交易员(进入多步引导)
        if low in ("新增交易员", "create trader", "新建交易员", "添加交易员"):
            return await self._session.start_create_trader(open_id, lang)

        # 启停 <id> / start <id> / stop <id>
        if low.startswith(("启停", "start ", "stop ", "启动", "停止", "暂停", "恢复")):
            return await self._handle_lifecycle(low, tenant_id, lang)

        # 删除 <id> / delete <id>
        if low.startswith(("删除", "delete ", "remove ")):
            tid = _extract_id(raw)
            return await self._handle_delete(tid, tenant_id, lang)

        # 修改策略 <id> <策略> / update strategy <id> <strategy>
        if low.startswith(("修改策略", "update strategy", "改策略")):
            return await self._handle_update_strategy(raw, tenant_id, lang)

        # 切换模型 <id> <模型> / switch model <id> <model>
        if low.startswith(("切换模型", "switch model", "换模型")):
            return await self._handle_switch_model(raw, tenant_id, lang)

        # 持仓 / positions
        if low in ("持仓", "positions", "position", "仓位"):
            return await self._handle_positions(tenant_id, lang)

        # 盈亏 / pnl
        if low in ("盈亏", "pnl", "利润", "profit"):
            return await self._handle_pnl(tenant_id, lang)

        # 决策 <id> / decisions <id>
        if low.startswith(("决策", "decisions ", "decision ", "日志")):
            tid = _extract_id(raw)
            return await self._handle_decisions(tid, tenant_id, lang)

        # 状态 / status
        if low in ("状态", "status", "系统状态", "system"):
            return await self._handle_status(lang)

        # 风控 / risk [id] / 风控 <key> <value>
        if low.startswith(("风控", "risk")):
            return await self._handle_risk(raw, tenant_id, lang)

        # 语言 zh / en / language
        if low.startswith(("语言", "language", "lang")):
            return await self._handle_language(raw, user_id, lang)

        return None

    # ---------------- 指令实现:生命周期 ----------------

    async def _handle_lifecycle(
        self, low: str, tenant_id: uuid.UUID, lang: str
    ) -> dict[str, Any]:
        """启停 / 启动 / 停止 / 暂停 / 恢复 交易员。"""
        from ai.trader_engine import get_trader_engine

        tid = _extract_id(low)
        if tid is None:
            return _text(_t(lang, "need_trader_id"))

        engine = get_trader_engine()
        try:
            if low.startswith(("启动", "start")):
                await engine.start_trader(tid)
                return _text(_t(lang, "trader_started").format(tid=tid))
            if low.startswith(("停止", "stop")):
                await engine.stop_trader(tid, close_positions=False)
                return _text(_t(lang, "trader_stopped").format(tid=tid))
            if low.startswith("暂停"):
                await engine.pause_trader(tid)
                return _text(_t(lang, "trader_paused").format(tid=tid))
            if low.startswith("恢复"):
                await engine.resume_trader(tid)
                return _text(_t(lang, "trader_resumed").format(tid=tid))
            # "启停" 默认:运行中则停止,否则启动
            running = await self._is_trader_running(tid, tenant_id)
            if running:
                await engine.stop_trader(tid, close_positions=False)
                return _text(_t(lang, "trader_stopped").format(tid=tid))
            await engine.start_trader(tid)
            return _text(_t(lang, "trader_started").format(tid=tid))
        except ValueError as exc:
            return _text(_t(lang, "op_failed").format(reason=exc))
        except Exception as exc:  # noqa: BLE001
            logger.exception("生命周期指令异常: %s", exc)
            return _text(_t(lang, "op_failed").format(reason=exc))

    async def _is_trader_running(
        self, trader_id: uuid.UUID, tenant_id: uuid.UUID
    ) -> bool:
        """查询交易员是否处于运行态。"""
        async with AsyncSessionLocal() as session:
            await set_tenant_id(session, tenant_id)
            result = await session.execute(
                select(Trader.status).where(Trader.id == trader_id)
            )
            status = result.scalar_one_or_none()
        return status in (TraderStatus.running, TraderStatus.starting)

    # ---------------- 指令实现:删除 ----------------

    async def _handle_delete(
        self, trader_id: uuid.UUID | None, tenant_id: uuid.UUID, lang: str
    ) -> dict[str, Any]:
        """删除交易员(须先停止)。"""
        if trader_id is None:
            return _text(_t(lang, "need_trader_id"))
        from ai.trader_engine import get_trader_engine

        try:
            # 先尝试停止运行中的 worker(若存在)
            await get_trader_engine().stop_trader(trader_id, close_positions=False)
        except Exception as exc:  # noqa: BLE001
            logger.debug("删除前停止交易员异常(可忽略): %s", exc)

        async with AsyncSessionLocal() as session:
            await set_tenant_id(session, tenant_id)
            result = await session.execute(
                select(Trader).where(Trader.id == trader_id)
            )
            trader = result.scalar_one_or_none()
            if trader is None:
                return _text(_t(lang, "trader_not_found"))
            await session.delete(trader)
            await session.commit()
        return _text(_t(lang, "trader_deleted").format(tid=trader_id))

    # ---------------- 指令实现:修改策略 / 切换模型 ----------------

    async def _handle_update_strategy(
        self, raw: str, tenant_id: uuid.UUID, lang: str
    ) -> dict[str, Any]:
        """修改策略:<id> <策略>。"""
        tid, value = _extract_id_and_value(raw)
        if tid is None or not value:
            return _text(_t(lang, "usage_update_strategy"))
        async with AsyncSessionLocal() as session:
            await set_tenant_id(session, tenant_id)
            result = await session.execute(
                select(Trader).where(Trader.id == tid)
            )
            trader = result.scalar_one_or_none()
            if trader is None:
                return _text(_t(lang, "trader_not_found"))
            trader.strategy_plugin = value
            await session.commit()
        return _text(_t(lang, "strategy_updated").format(tid=tid, strategy=value))

    async def _handle_switch_model(
        self, raw: str, tenant_id: uuid.UUID, lang: str
    ) -> dict[str, Any]:
        """切换模型:<id> <模型>;输入 none 清空。"""
        tid, value = _extract_id_and_value(raw)
        if tid is None or not value:
            return _text(_t(lang, "usage_switch_model"))
        async with AsyncSessionLocal() as session:
            await set_tenant_id(session, tenant_id)
            result = await session.execute(
                select(Trader).where(Trader.id == tid)
            )
            trader = result.scalar_one_or_none()
            if trader is None:
                return _text(_t(lang, "trader_not_found"))
            model = None if value.lower() in ("none", "无", "clear") else value
            trader.llm_model = model
            # 有模型则默认绑定 trading_agents 引擎,无模型则清空
            trader.ai_engine_plugin = "trading_agents" if model else None
            await session.commit()
        return _text(_t(lang, "model_switched").format(tid=tid, model=model or "none"))

    # ---------------- 指令实现:持仓 / 盈亏 ----------------

    async def _handle_positions(
        self, tenant_id: uuid.UUID, lang: str
    ) -> dict[str, Any]:
        """查询当前租户全部开仓持仓,返回持仓卡片。"""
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
        return _card(card_to_webhook_body(build_positions_card(data, lang)))

    async def _handle_pnl(
        self, tenant_id: uuid.UUID, lang: str
    ) -> dict[str, Any]:
        """盈亏汇总(按交易员聚合未实现 / 已实现)。"""
        async with AsyncSessionLocal() as session:
            await set_tenant_id(session, tenant_id)
            # 当前开仓的未实现盈亏 + 已平仓的已实现盈亏(按交易员聚合)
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
        return _card(card_to_webhook_body(build_pnl_card(data, lang)))

    # ---------------- 指令实现:决策日志 ----------------

    async def _handle_decisions(
        self, trader_id: uuid.UUID | None, tenant_id: uuid.UUID, lang: str
    ) -> dict[str, Any]:
        """查询交易员最近 10 条决策日志。"""
        if trader_id is None:
            return _text(_t(lang, "need_trader_id"))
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
        return _card(card_to_webhook_body(build_decision_card(data, lang)))

    # ---------------- 指令实现:系统状态 ----------------

    async def _handle_status(self, lang: str) -> dict[str, Any]:
        """系统状态卡片:交易员 / 持仓 / LLM 指标 / 飞书配置。"""
        from ai.agents.metrics import get_metrics_snapshot
        from feishu.bot_client import FeishuBotClient

        snapshot = get_metrics_snapshot()
        # 指标键带标签(如 llm_calls_total{model="...",...}),按前缀聚合求和
        llm_calls = int(sum(
            v for k, v in snapshot.items() if k.startswith("llm_calls_total{")
        ))
        llm_tokens = int(sum(
            v for k, v in snapshot.items() if k.startswith("llm_tokens_total{")
        ))

        # 交易员 / 持仓统计(跨租户聚合,旁路 RLS)
        from common.rls import bypass_rls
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

        bot = FeishuBotClient.get_instance()
        data = {
            "traders_total": traders_total,
            "traders_running": traders_running,
            "open_positions": open_positions,
            "llm_calls_total": llm_calls,
            "llm_tokens_total": llm_tokens,
            "feishu_app_configured": bot.app_configured,
            "feishu_webhook_configured": bot.webhook_configured,
        }
        return _card(card_to_webhook_body(build_system_status_card(data, lang)))

    # ---------------- 指令实现:风控 ----------------

    async def _handle_risk(
        self, raw: str, tenant_id: uuid.UUID, lang: str
    ) -> dict[str, Any]:
        """风控查询 / 修改。

        - `风控` / `risk`:返回租户级风控配置卡片。
        - `风控 <id>`:返回交易员级覆盖配置。
        - `风控 <id> <key> <value>`:修改交易员级配置项。
        - `风控 tenant <key> <value>`:修改租户级配置项。
        """
        parts = raw.split()
        # parts[0] = 风控/risk
        if len(parts) == 1:
            return await self._risk_show(tenant_id, None, lang)

        second = parts[1]
        # 修改:风控 <scope-or-id> <key> <value>
        if len(parts) >= 4:
            scope_id = second
            key = parts[2]
            value = parts[3]
            return await self._risk_update(tenant_id, scope_id, key, value, lang)

        # 展示:风控 <id>
        return await self._risk_show(tenant_id, second, lang)

    async def _risk_show(
        self, tenant_id: uuid.UUID, scope_id: str | None, lang: str
    ) -> dict[str, Any]:
        """展示风控配置卡片。"""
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
                    return _text(_t(lang, "invalid_id"))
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
        return _card(card_to_webhook_body(build_risk_card(data, lang)))

    async def _risk_update(
        self, tenant_id: uuid.UUID, scope_id: str, key: str, value: str, lang: str
    ) -> dict[str, Any]:
        """修改风控配置项(数值自动转 float,其余保持字符串)。"""
        tid: uuid.UUID | None = None
        if scope_id.lower() != "tenant":
            tid = _parse_uuid(scope_id)
            if tid is None:
                return _text(_t(lang, "invalid_id"))

        # 尝试数值化
        parsed_value: Any
        try:
            parsed_value = float(value)
            if parsed_value.is_integer():
                parsed_value = int(parsed_value)
        except ValueError:
            parsed_value = value

        async with AsyncSessionLocal() as session:
            await set_tenant_id(session, tenant_id)
            result = await session.execute(
                select(RiskConfig).where(
                    RiskConfig.tenant_id == tenant_id,
                    RiskConfig.trader_id == tid if tid else RiskConfig.trader_id.is_(None),
                )
            )
            cfg = result.scalar_one_or_none()
            if cfg is None:
                cfg = RiskConfig(tenant_id=tenant_id, trader_id=tid, config={}, is_active=True)
                session.add(cfg)
            cfg.config = {**cfg.config, key: parsed_value}
            await session.commit()
        return _text(_t(lang, "risk_updated").format(key=key, value=parsed_value))

    # ---------------- 指令实现:语言 ----------------

    async def _handle_language(
        self, raw: str, user_id: uuid.UUID, lang: str
    ) -> dict[str, Any]:
        """设置通知语言:语言 zh / en。"""
        parts = raw.split()
        if len(parts) < 2:
            return _text(_t(lang, "usage_language"))
        target = parts[1].lower()
        if target not in ("zh", "en", "中文", "英文"):
            return _text(_t(lang, "usage_language"))
        norm = "en" if target in ("en", "英文") else "zh"
        async with AsyncSessionLocal() as session:
            from common.rls import bypass_rls
            await bypass_rls(session)
            await session.execute(
                User.__table__.update().where(User.id == user_id).values(language=norm)
            )
            await session.commit()
        return _text(_t(norm, "language_set").format(lang=norm))

    # ---------------- 自然语言兜底 ----------------

    def _fuzzy_match(
        self, open_id: str, lang: str, raw: str
    ) -> dict[str, Any] | None:
        """关键词集合模糊匹配,命中则返回对应指令的引导回复。

        仅处理入口类意图(打开菜单 / 新增交易员 / 查持仓 等),具体参数类指令
        不做模糊匹配(避免误操作)。
        """
        text = raw.lower()
        # 菜单意图
        if any(k in text for k in ("菜单", "功能", "能做什么", "帮助", "help", "menu")):
            return _card(card_to_webhook_body(build_menu_card(lang)))
        # 新增交易员意图
        if any(k in text for k in ("建个交易员", "创建交易员", "新建", "新增", "加个", "create trader")):
            # 返回引导提示,实际进入流程需用户发送规范入口指令
            tip = _t(lang, "fuzzy_create_trader")
            return _text(tip)
        # 持仓意图
        if any(k in text for k in ("持仓", "仓位", "positions", "持仓情况")):
            return _text(_t(lang, "fuzzy_positions"))
        # 状态意图
        if any(k in text for k in ("状态", "系统", "status", "运行情况")):
            return _text(_t(lang, "fuzzy_status"))
        return None

    # ---------------- 辅助 ----------------

    async def _get_user_lang(self, user_id: uuid.UUID) -> str:
        """读取用户通知语言(默认 zh)。"""
        from common.rls import bypass_rls
        async with AsyncSessionLocal() as session:
            await bypass_rls(session)
            result = await session.execute(
                select(User.language).where(User.id == user_id)
            )
            lang = result.scalar_one_or_none()
        return lang or "zh"


# ---------------- 工具函数 ----------------


def _extract_id(text: str) -> uuid.UUID | None:
    """从文本中提取首个 UUID。"""
    return _parse_uuid(text)


def _parse_uuid(text: str) -> uuid.UUID | None:
    """尝试从文本中解析一个 UUID。"""
    import re

    match = re.search(
        r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
        text,
    )
    if match is None:
        return None
    try:
        return uuid.UUID(match.group(0))
    except ValueError:
        return None


def _extract_id_and_value(text: str) -> tuple[uuid.UUID | None, str]:
    """从 "指令 <id> <value>" 文本中提取 id 与 value。"""
    tid = _parse_uuid(text)
    if tid is None:
        return None, ""
    # 取 UUID 之后的剩余部分作为 value
    rest = text.split(str(tid), 1)[-1].strip()
    return tid, rest


def _position_to_dict(pos: Position, trader_name: str | None) -> dict[str, Any]:
    """将持仓 ORM 对象序列化为卡片所需字典。"""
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
    """将决策日志 ORM 对象序列化为卡片所需字典。"""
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
    """Decimal / float 格式化为字符串(去除尾随零)。"""
    if value is None:
        return "-"
    try:
        d = Decimal(str(value))
    except Exception:  # noqa: BLE001
        return str(value)
    return format(d.normalize(), "f") if d == d.to_integral() else str(d)


def _text(text: str) -> dict[str, Any]:
    """构造文本回复体。"""
    return {"msg_type": "text", "content": {"text": text}}


def _card(body: dict[str, Any]) -> dict[str, Any]:
    """透传卡片回复体。"""
    return body


# ---------------- 文案 i18n ----------------


def _t(lang: str, key: str) -> str:
    """指令文案 i18n。"""
    table: dict[str, dict[str, str]] = {
        "not_bound": {
            "zh": "⚠️ 未绑定账号。请在系统内绑定飞书,或在飞书发送「绑定 <access_token>」。",
            "en": "⚠️ Not bound. Bind Feishu in the system, or send 'bind <access_token>' in Feishu.",
        },
        "unrecognized": {
            "zh": "未识别的指令。发送「菜单」查看可用功能。",
            "en": "Unrecognized command. Send 'menu' to see available features.",
        },
        "need_trader_id": {
            "zh": "请提供交易员 ID,如:启停 <id>",
            "en": "Please provide trader ID, e.g.: start <id>",
        },
        "trader_started": {
            "zh": "✅ 交易员 {tid} 已启动",
            "en": "✅ Trader {tid} started",
        },
        "trader_stopped": {
            "zh": "🛑 交易员 {tid} 已停止",
            "en": "🛑 Trader {tid} stopped",
        },
        "trader_paused": {
            "zh": "⏸ 交易员 {tid} 已暂停",
            "en": "⏸ Trader {tid} paused",
        },
        "trader_resumed": {
            "zh": "▶️ 交易员 {tid} 已恢复",
            "en": "▶️ Trader {tid} resumed",
        },
        "trader_deleted": {
            "zh": "🗑 交易员 {tid} 已删除",
            "en": "🗑 Trader {tid} deleted",
        },
        "trader_not_found": {
            "zh": "❌ 交易员不存在",
            "en": "❌ Trader not found",
        },
        "op_failed": {
            "zh": "❌ 操作失败:{reason}",
            "en": "❌ Operation failed: {reason}",
        },
        "usage_update_strategy": {
            "zh": "用法:修改策略 <id> <策略>",
            "en": "Usage: update strategy <id> <strategy>",
        },
        "strategy_updated": {
            "zh": "✅ 交易员 {tid} 策略已更新为 {strategy}",
            "en": "✅ Trader {tid} strategy updated to {strategy}",
        },
        "usage_switch_model": {
            "zh": "用法:切换模型 <id> <模型>",
            "en": "Usage: switch model <id> <model>",
        },
        "model_switched": {
            "zh": "✅ 交易员 {tid} 模型已切换为 {model}",
            "en": "✅ Trader {tid} model switched to {model}",
        },
        "invalid_id": {
            "zh": "❌ ID 格式无效",
            "en": "❌ Invalid ID format",
        },
        "risk_updated": {
            "zh": "✅ 风控配置已更新:{key} = {value}",
            "en": "✅ Risk config updated: {key} = {value}",
        },
        "usage_language": {
            "zh": "用法:语言 zh / 语言 en",
            "en": "Usage: language zh / language en",
        },
        "language_set": {
            "zh": "✅ 通知语言已设置为 {lang}",
            "en": "✅ Notification language set to {lang}",
        },
        "fuzzy_create_trader": {
            "zh": "检测到你想新增交易员,请发送「新增交易员」进入引导。",
            "en": "Looks like you want to create a trader. Send 'create trader' to start.",
        },
        "fuzzy_positions": {
            "zh": "检测到你想查询持仓,请发送「持仓」。",
            "en": "Looks like you want to check positions. Send 'positions'.",
        },
        "fuzzy_status": {
            "zh": "检测到你想查看系统状态,请发送「状态」。",
            "en": "Looks like you want system status. Send 'status'.",
        },
    }
    return table.get(key, {}).get(lang, key)


def get_command_router() -> CommandRouter:
    """返回全局 CommandRouter 单例。"""
    return CommandRouter.get_instance()


__all__ = ["CommandRouter", "get_command_router"]
