"""多步引导会话状态机(Telegram 指令交互,对等 feishu/session.py)。

复用 feishu/session.py 的 _TRADER_STEPS / 校验逻辑 / 文案,仅会话 key 前缀与
入口签名不同(用 chat_id 替代 open_id)。会话状态持久化于 Redis
(key: ``telegram:session:{chat_id}``,TTL 10 分钟),10 分钟无输入自动回 IDLE。

新增交易员引导首步可选返回 InlineKeyboard(交易所快速选择),其余步骤仍走文本
输入(对等飞书)。
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any

from common.redis_client import get_redis
from feishu.session import (
    _next_step,
    _step_prompt,
    _validate_step,
    user_lang_default,
)

logger = logging.getLogger(__name__)

# Redis 会话 key 前缀与 TTL(对等 feishu,10 分钟)
_SESSION_KEY_PREFIX = "telegram:session:"
_SESSION_TTL_SEC = 600

# 会话状态(对等 feishu/session.py)
STATE_IDLE = "idle"
STATE_CREATING_TRADER = "creating_trader"

# 复用飞书 _TRADER_STEPS(避免重复定义,保持步骤一致)
from feishu.session import _TRADER_STEPS  # noqa: E402

# 新增交易员首步:交易所 InlineKeyboard 选项(对等飞书文本输入,Telegram 提供快捷按钮)
_EXCHANGE_BUTTONS = [
    ["binance", "okx", "bybit"],
    ["gate", "bitget", "deribit"],
]


class TelegramSessionManager:
    """Telegram 会话状态机(单例)。

    每个用户(chat_id)同时只有一个活跃会话;新指令若处于 IDLE 且匹配多步流程入口
    则进入流程,否则由 ``TelegramCommandRouter`` 处理即时指令。流程中任意一步输入
    "取消" / "cancel" 立即回 IDLE。
    """

    _instance: TelegramSessionManager | None = None

    @classmethod
    def get_instance(cls) -> TelegramSessionManager:
        """返回全局单例。"""
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    # ---------------- 状态读写 ----------------

    async def _load(self, chat_id: str) -> dict[str, Any]:
        """从 Redis 加载会话状态;不存在返回 idle 空状态。"""
        cache = get_redis()
        try:
            raw = await cache.get(f"{_SESSION_KEY_PREFIX}{chat_id}")
        except Exception as exc:  # noqa: BLE001
            logger.warning("读取 Telegram 会话状态失败: %s", exc)
            raw = None
        if not raw:
            return {"state": STATE_IDLE, "data": {}, "step": ""}
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return {"state": STATE_IDLE, "data": {}, "step": ""}

    async def _save(self, chat_id: str, state: dict[str, Any]) -> None:
        """保存会话状态到 Redis(刷新 TTL)。"""
        cache = get_redis()
        try:
            await cache.set(
                f"{_SESSION_KEY_PREFIX}{chat_id}",
                json.dumps(state, ensure_ascii=False),
                ex=_SESSION_TTL_SEC,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("保存 Telegram 会话状态失败: %s", exc)

    async def _clear(self, chat_id: str) -> None:
        """清除会话状态(回 IDLE)。"""
        cache = get_redis()
        try:
            await cache.delete(f"{_SESSION_KEY_PREFIX}{chat_id}")
        except Exception as exc:  # noqa: BLE001
            logger.debug("清除 Telegram 会话状态失败: %s", exc)

    # ---------------- 对外入口 ----------------

    async def handle(
        self,
        chat_id: str,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        text: str,
    ) -> dict[str, Any] | None:
        """处理会话内输入。

        返回:
            - dict(text[, inline_keyboard]) 表示已处理并产出回复;
            - None 表示当前不在会话中,交由指令路由处理即时指令。
        """
        state = await self._load(chat_id)
        if state.get("state") != STATE_CREATING_TRADER:
            return None

        # 取消流程
        normalized = text.strip().lower()
        if normalized in ("取消", "cancel", "退出", "exit"):
            await self._clear(chat_id)
            return _reply(_t(user_lang_default(), "flow_cancelled"))

        step = state.get("step", "")
        data: dict[str, Any] = state.get("data", {})
        lang = user_lang_default()

        # 校验当前输入并写入 data(复用 feishu/session.py 校验逻辑)
        ok, err, value = _validate_step(step, text)
        if not ok:
            return _reply(err or _t(lang, "invalid_input_retry"))

        data[step] = value
        next_step = _next_step(step)

        if next_step is None:
            # 全部步骤完成,创建交易员
            await self._clear(chat_id)
            return await self._finalize_trader(chat_id, tenant_id, user_id, data, lang)

        # 推进下一步
        state["step"] = next_step
        state["data"] = data
        await self._save(chat_id, state)
        return _reply(_step_prompt(next_step, lang))

    async def start_create_trader(
        self, chat_id: str, lang: str = "zh"
    ) -> dict[str, Any]:
        """进入新增交易员引导流程,返回首步提示 + 交易所 InlineKeyboard。

        InlineKeyboard 让用户点选交易所(也可手动输入文本);其余步骤仍走文本输入。
        """
        state = {
            "state": STATE_CREATING_TRADER,
            "step": _TRADER_STEPS[0],
            "data": {},
        }
        await self._save(chat_id, state)
        prompt = _step_prompt(_TRADER_STEPS[0], lang)
        intro = _t(lang, "create_trader_intro")
        # 构造交易所 InlineKeyboard(每行 3 个按钮,callback_data 编码步骤 + 值)
        buttons = [
            [
                {"text": ex, "callback_data": f"sess:exchange:{ex}"}
                for ex in row
            ]
            for row in _EXCHANGE_BUTTONS
        ]
        return {
            "text": f"{intro}\n\n{prompt}",
            "inline_keyboard": buttons,
        }

    async def handle_callback(
        self,
        chat_id: str,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        callback_data: str,
    ) -> dict[str, Any] | None:
        """处理 InlineKeyboard 回调(仅 ``sess:<step>:<value>`` 编码)。

        首步交易所点选时触发;其余步骤仍走文本输入。非 sess: 前缀返回 None
        (交由 command_router 处理菜单类按钮)。
        """
        if not callback_data.startswith("sess:"):
            return None
        state = await self._load(chat_id)
        if state.get("state") != STATE_CREATING_TRADER:
            return None
        parts = callback_data.split(":", 2)
        if len(parts) != 3:
            return None
        step, value = parts[1], parts[2]
        if step != state.get("step"):
            return None
        # 复用校验逻辑(确保点选值合法)
        ok, err, validated = _validate_step(step, value)
        if not ok:
            return _reply(err or _t(user_lang_default(), "invalid_input_retry"))
        data: dict[str, Any] = state.get("data", {})
        data[step] = validated
        next_step = _next_step(step)
        if next_step is None:
            await self._clear(chat_id)
            return await self._finalize_trader(chat_id, tenant_id, user_id, data,
                                                user_lang_default())
        state["step"] = next_step
        state["data"] = data
        await self._save(chat_id, state)
        return _reply(_step_prompt(next_step, user_lang_default()))

    async def cancel(self, chat_id: str) -> None:
        """取消当前会话(回 IDLE)。"""
        await self._clear(chat_id)

    # ---------------- 创建交易员 ----------------

    async def _finalize_trader(
        self,
        chat_id: str,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        data: dict[str, Any],
        lang: str,
    ) -> dict[str, Any]:
        """收集完成后调用 TraderEngine.create_trader。"""
        from ai.trader_engine import get_trader_engine

        # 组装策略 / AI 引擎 / 模型:策略名即插件名,模型可空
        strategy = data["strategy"]
        model = data.get("model")
        # model 输入 "skip" / "无" / "none" 表示不绑定 AI 引擎
        ai_engine_plugin = (
            "trading_agents"
            if model and model not in ("skip", "无", "none", "-")
            else None
        )

        config: dict[str, Any] = {
            "user_id": str(user_id),
            "name": f"trader-{data['symbol']}-{data['strategy']}",
            "exchange": data["exchange"],
            "trade_type": data["trade_type"],
            "symbols": [data["symbol"]],
            "strategy_plugin": strategy,
            "ai_engine_plugin": ai_engine_plugin,
            "llm_model": model if ai_engine_plugin else None,
            "risk_level": data["risk_level"],
            "capital_usd": data["capital"],
            "config": {},
        }
        try:
            trader = await get_trader_engine().create_trader(tenant_id, config)
        except ValueError as exc:
            return _reply(_t(lang, "create_failed").format(reason=exc))
        except Exception as exc:  # noqa: BLE001
            logger.exception("Telegram 引导创建交易员异常: %s", exc)
            return _reply(_t(lang, "create_failed").format(reason=exc))

        msg = _t(lang, "create_success").format(
            tid=trader.id, name=trader.name, exchange=trader.exchange.value,
            symbol=data["symbol"], strategy=strategy,
        )
        return _reply(msg)


# ---------------- 文案(对等 feishu/session.py)----------------


def _t(lang: str, key: str) -> str:
    """会话文案 i18n(复用飞书文案表)。"""
    from feishu.session import _t as _feishu_t

    return _feishu_t(lang, key)


def _reply(text: str) -> dict[str, Any]:
    """构造回复体(Markdown 文本,可选 inline_keyboard 由调用方附加)。"""
    return {"text": text}


__all__ = ["TelegramSessionManager", "STATE_IDLE", "STATE_CREATING_TRADER"]
