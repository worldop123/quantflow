"""多步引导会话状态机(飞书指令交互)。

典型场景:用户发送 "新增交易员" 后进入 ``CREATING_TRADER`` 状态,机器人分步采集
交易所 → 交易类型 → 币种 → 资金 → 策略 → 模型 → 风险等级,每步校验输入,全部
完成后调 ``TraderEngine.create_trader``。

会话状态持久化于 Redis(key: ``feishu:session:{open_id}``,TTL 10 分钟),
10 分钟无输入自动回 ``IDLE``(超时取消)。越权保护:open_id 必须已绑定租户。
"""

from __future__ import annotations

import json
import logging
import uuid
from decimal import Decimal, InvalidOperation
from typing import Any

from common.models import (
    Exchange,
    TraderRiskLevel,
    TraderTradeType,
)
from common.redis_client import get_redis

logger = logging.getLogger(__name__)

# Redis 会话 key 前缀与 TTL(10 分钟)
_SESSION_KEY_PREFIX = "feishu:session:"
_SESSION_TTL_SEC = 600

# 会话状态
STATE_IDLE = "idle"
STATE_CREATING_TRADER = "creating_trader"

# 新增交易员采集步骤顺序
_TRADER_STEPS = [
    "exchange",
    "trade_type",
    "symbol",
    "capital",
    "strategy",
    "model",
    "risk_level",
]


class SessionManager:
    """飞书会话状态机(单例)。

    每个用户(open_id)同时只有一个活跃会话;新指令若处于 IDLE 且匹配多步流程入口
    则进入流程,否则由 ``CommandRouter`` 处理即时指令。流程中任意一步输入 "取消"
    / "cancel" 立即回 IDLE。
    """

    _instance: SessionManager | None = None

    @classmethod
    def get_instance(cls) -> SessionManager:
        """返回全局单例。"""
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    # ---------------- 状态读写 ----------------

    async def _load(self, open_id: str) -> dict[str, Any]:
        """从 Redis 加载会话状态;不存在返回 idle 空状态。"""
        cache = get_redis()
        try:
            raw = await cache.get(f"{_SESSION_KEY_PREFIX}{open_id}")
        except Exception as exc:  # noqa: BLE001
            logger.warning("读取飞书会话状态失败: %s", exc)
            raw = None
        if not raw:
            return {"state": STATE_IDLE, "data": {}, "step": ""}
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return {"state": STATE_IDLE, "data": {}, "step": ""}

    async def _save(self, open_id: str, state: dict[str, Any]) -> None:
        """保存会话状态到 Redis(刷新 TTL)。"""
        cache = get_redis()
        try:
            await cache.set(
                f"{_SESSION_KEY_PREFIX}{open_id}",
                json.dumps(state, ensure_ascii=False),
                ex=_SESSION_TTL_SEC,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("保存飞书会话状态失败: %s", exc)

    async def _clear(self, open_id: str) -> None:
        """清除会话状态(回 IDLE)。"""
        cache = get_redis()
        try:
            await cache.delete(f"{_SESSION_KEY_PREFIX}{open_id}")
        except Exception as exc:  # noqa: BLE001
            logger.debug("清除飞书会话状态失败: %s", exc)

    # ---------------- 对外入口 ----------------

    async def handle(
        self, open_id: str, tenant_id: uuid.UUID, user_id: uuid.UUID, text: str
    ) -> dict[str, Any] | None:
        """处理会话内输入。

        返回:
            - dict(卡片 body 或文本回复内容)表示已处理并产出回复;
            - None 表示当前不在会话中,交由 CommandRouter 处理即时指令。

        已在 ``CREATING_TRADER`` 流程中则推进下一步;否则返回 None。
        """
        state = await self._load(open_id)
        if state.get("state") != STATE_CREATING_TRADER:
            return None

        # 取消流程
        normalized = text.strip().lower()
        if normalized in ("取消", "cancel", "退出", "exit"):
            await self._clear(open_id)
            return _text_reply(_t(user_lang_default(), "flow_cancelled"))

        step = state.get("step", "")
        data: dict[str, Any] = state.get("data", {})
        lang = user_lang_default()

        # 校验当前输入并写入 data
        ok, err, value = _validate_step(step, text)
        if not ok:
            return _text_reply(err or _t(lang, "invalid_input_retry"))

        data[step] = value
        next_step = _next_step(step)

        if next_step is None:
            # 全部步骤完成,创建交易员
            await self._clear(open_id)
            return await self._finalize_trader(open_id, tenant_id, user_id, data, lang)

        # 推进下一步
        state["step"] = next_step
        state["data"] = data
        await self._save(open_id, state)
        return _text_reply(_step_prompt(next_step, lang))

    async def start_create_trader(
        self, open_id: str, lang: str = "zh"
    ) -> dict[str, Any]:
        """进入新增交易员引导流程,返回首步提示。"""
        state = {
            "state": STATE_CREATING_TRADER,
            "step": _TRADER_STEPS[0],
            "data": {},
        }
        await self._save(open_id, state)
        prompt = _step_prompt(_TRADER_STEPS[0], lang)
        intro = _t(lang, "create_trader_intro")
        return _text_reply(f"{intro}\n\n{prompt}")

    # ---------------- 创建交易员 ----------------

    async def _finalize_trader(
        self,
        open_id: str,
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
        ai_engine_plugin = "trading_agents" if model and model not in ("skip", "无", "none", "-") else None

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
            return _text_reply(_t(lang, "create_failed").format(reason=exc))
        except Exception as exc:  # noqa: BLE001
            logger.exception("飞书引导创建交易员异常: %s", exc)
            return _text_reply(_t(lang, "create_failed").format(reason=exc))

        msg = _t(lang, "create_success").format(
            tid=trader.id, name=trader.name, exchange=trader.exchange.value,
            symbol=data["symbol"], strategy=strategy,
        )
        return _text_reply(msg)


# ---------------- 步骤校验 / 提示 ----------------


def _next_step(current: str) -> str | None:
    """返回当前步骤的下一步;最后一步返回 None。"""
    try:
        idx = _TRADER_STEPS.index(current)
    except ValueError:
        return None
    if idx + 1 >= len(_TRADER_STEPS):
        return None
    return _TRADER_STEPS[idx + 1]


def _validate_step(step: str, text: str) -> tuple[bool, str | None, Any]:
    """校验单步输入。

    Returns:
        (ok, err_msg, value):校验通过 value 为归一化后的值;失败 err_msg 为提示。
    """
    raw = text.strip()
    low = raw.lower()

    if step == "exchange":
        try:
            return True, None, Exchange(low)
        except ValueError:
            supported = ", ".join(e.value for e in Exchange)
            return False, f"交易所不支持,可选:{supported}", None

    if step == "trade_type":
        mapping = {"spot": "spot", "现货": "spot", "futures": "futures", "合约": "futures",
                   "options": "options", "期权": "options"}
        val = mapping.get(low)
        if val is None:
            return False, "交易类型无效,可选:spot(现货)/ futures(合约)/ options(期权)", None
        return True, None, TraderTradeType(val)

    if step == "symbol":
        # 简单格式校验:含 "/" 的交易对(如 BTC/USDT)
        if "/" not in raw or len(raw) < 3:
            return False, "币种格式无效,请输入如 BTC/USDT 的交易对", None
        return True, None, raw.upper()

    if step == "capital":
        try:
            val = Decimal(raw)
        except InvalidOperation:
            return False, "资金必须为正数,请输入数字(如 1000)", None
        if val <= 0:
            return False, "资金必须为正数,请输入数字(如 1000)", None
        return True, None, float(val)

    if step == "strategy":
        # 策略插件名:非空即可,实际加载由 TraderEngine 校验
        if not raw:
            return False, "策略不能为空,可选:grid_strategy / dca_strategy / trend_strategy / arbitrage_strategy", None
        return True, None, low

    if step == "model":
        # 模型可跳过:输入 skip/无/none/- 表示不绑定 AI 引擎
        if low in ("skip", "无", "none", "-", "跳过"):
            return True, None, None
        # 非空即视为模型名(实际可用性由调用时校验)
        if not raw:
            return False, "模型不能为空,或输入 skip 跳过 AI 引擎", None
        return True, None, low

    if step == "risk_level":
        mapping = {"low": "low", "低": "low", "medium": "medium", "中": "medium",
                   "high": "high", "高": "high", "aggressive": "aggressive", "激进": "aggressive"}
        val = mapping.get(low)
        if val is None:
            return False, "风险等级无效,可选:low / medium / high / aggressive", None
        return True, None, TraderRiskLevel(val)

    return False, "未知步骤,请重新输入", None


def _step_prompt(step: str, lang: str) -> str:
    """返回指定步骤的采集提示。"""
    prompts_zh = {
        "exchange": "请输入交易所(binance / okx / bybit / gate / bitget / deribit):",
        "trade_type": "请输入交易类型(spot 现货 / futures 合约 / options 期权):",
        "symbol": "请输入交易对(如 BTC/USDT):",
        "capital": "请输入分配资金(USD,正数):",
        "strategy": "请输入策略插件(grid_strategy / dca_strategy / trend_strategy / arbitrage_strategy):",
        "model": "请输入 AI 模型(如 deepseek-v4-flash),或输入 skip 跳过 AI 引擎:",
        "risk_level": "请输入风险等级(low / medium / high / aggressive):",
    }
    prompts_en = {
        "exchange": "Enter exchange (binance / okx / bybit / gate / bitget / deribit):",
        "trade_type": "Enter trade type (spot / futures / options):",
        "symbol": "Enter trading pair (e.g. BTC/USDT):",
        "capital": "Enter allocated capital (USD, positive number):",
        "strategy": "Enter strategy plugin (grid_strategy / dca_strategy / trend_strategy / arbitrage_strategy):",
        "model": "Enter AI model (e.g. deepseek-v4-flash), or 'skip' to skip AI engine:",
        "risk_level": "Enter risk level (low / medium / high / aggressive):",
    }
    table = prompts_en if lang == "en" else prompts_zh
    return table.get(step, "")


# ---------------- 文案 ----------------


def user_lang_default() -> str:
    """默认语言(会话内未单独设置时,以应用默认 zh)。"""
    return "zh"


def _t(lang: str, key: str) -> str:
    """会话文案 i18n。"""
    table = {
        "create_trader_intro": {
            "zh": "🆕 进入新增交易员引导,请按提示逐步输入(发送「取消」可随时退出):",
            "en": "🆕 Starting trader creation wizard. Follow the prompts (send 'cancel' to abort):",
        },
        "flow_cancelled": {
            "zh": "已取消当前操作。",
            "en": "Current operation cancelled.",
        },
        "invalid_input_retry": {
            "zh": "输入无效,请重新输入。",
            "en": "Invalid input, please try again.",
        },
        "create_success": {
            "zh": "✅ 交易员已创建:\n名称:{name}\nID:{tid}\n交易所:{exchange}\n币种:{symbol}\n策略:{strategy}",
            "en": "✅ Trader created:\nName: {name}\nID: {tid}\nExchange: {exchange}\nSymbol: {symbol}\nStrategy: {strategy}",
        },
        "create_failed": {
            "zh": "❌ 创建失败:{reason}",
            "en": "❌ Creation failed: {reason}",
        },
    }
    return table.get(key, {}).get(lang, key)


def _text_reply(text: str) -> dict[str, Any]:
    """构造文本回复体(供 webhook 推送)。"""
    return {"msg_type": "text", "content": {"text": text}}


__all__ = ["SessionManager", "STATE_IDLE", "STATE_CREATING_TRADER"]
