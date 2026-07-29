"""TradingAgents AI 决策引擎插件(AIEnginePlugin 实现)。

将多智能体编排引擎(``MultiAgentOrchestrator``)接入插件总线,作为加密货币
全自动 AI 交易 SaaS 的"AI 大脑"。``TraderEngine`` 在决策循环中调用
``make_decision`` 获取标准化 ``Decision``。

职责:
- 接收决策上下文(``DecisionContext`` 或 ``TraderEngine`` 传入的 dict),归一化
  为 ``DecisionContext``;
- 创建对应模型的 ``LLMProvider`` 与 ``MultiAgentOrchestrator``,执行多智能体决策;
- 将 ``AgentDecision`` 转为标准 ``Decision``(含止盈止损,供交易所原生条件单使用);
- 落库 ``DecisionLog``(含各角色中间消息),供审计与复盘。

**绝不 mock LLM**:无 API Key 时 provider 会抛 ``RuntimeError``,本插件向上传播。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy import select

from ai.agents.crypto_context import (
    DecisionContext,
    Kline,
    _clean_klines,
    build_context,
    compute_technical_indicators,
)
from ai.agents.llm_provider import LLMProvider, get_provider
from ai.agents.orchestrator import AgentDecision, MultiAgentOrchestrator
from common.config import settings
from common.db import AsyncSessionLocal
from common.models import DecisionLog
from plugins.base import (
    AIEnginePlugin,
    Decision,
    PluginMetadata,
    PluginState,
    PluginType,
)

logger = logging.getLogger(__name__)

# 支持的模型清单(可切换主模型)
# 2026-07-24:DeepSeek 旧别名 deepseek-chat / deepseek-reasoner 硬性退役,迁移到 V4 显式模型 ID。
SUPPORTED_MODELS: list[str] = [
    "deepseek-v4-flash",
    "deepseek-v4-pro",
    "qwen-max",
    "glm-4",
    "gpt-4o",
    "claude-3-5-sonnet",
]


def _agent_messages_to_dicts(messages: list[Any]) -> list[dict[str, Any]]:
    """将 ``AgentMessage`` 列表统一转为 ``dict`` 列表。

    ``AgentDecision.agent_messages`` 是 ``list[AgentMessage]``(对象),而
    ``Decision.agent_messages`` 声明为 ``list[dict[str, Any]]``。本函数桥接两者,
    保证 ``Decision`` 的类型契约成立,并让所有按 dict 访问的下游消费者
    (如 ``strategy_generator._build_strategy_prompt`` 的 ``isinstance(msg, dict)``
    分支、JSON 序列化)正常工作。

    容错:已是 dict 的原样保留;缺字段的 AgentMessage 用 getattr 兜底。
    """
    out: list[dict[str, Any]] = []
    for m in messages or []:
        if isinstance(m, dict):
            out.append(m)
            continue
        # AgentMessage 对象 → dict
        role = getattr(m, "role", "")
        out.append(
            {
                "role": getattr(role, "value", str(role)),
                "content": str(getattr(m, "content", ""))[:2000],
                "latency_ms": getattr(m, "latency_ms", 0),
                "tokens": getattr(m, "tokens", 0),
                "timestamp": getattr(getattr(m, "timestamp", None), "isoformat", lambda: "")(),
                "model": getattr(m, "model", ""),
            }
        )
    return out


class TradingAgentsPlugin(AIEnginePlugin):
    """TradingAgents 多智能体 AI 决策引擎插件。

    通过 ``metadata`` 声明为 ``ai_engine`` 类型,注册到插件管理器后由
    ``TraderEngine`` 按 ``ai_engine_plugin`` 名加载。

    配置(initialize 注入或 trader.config 中的 ``ai_engine`` 子配置):
        - ``model``:使用的模型名(默认 ``settings.llm_default_model``);
        - ``temperature``:采样温度(默认 ``settings.llm_temperature``);
        - ``debate_rounds``:多空辩论轮数(默认 ``settings.agent_debate_rounds``);
        - ``enabled_roles``:启用的角色名列表(默认全部);
        - ``max_tokens``:单次调用最大生成 token 数。
    """

    metadata = PluginMetadata(
        name="trading_agents",
        version="0.1.0",
        type=PluginType.ai_engine,
        description="TradingAgents 多智能体 AI 决策引擎(分析师→多空辩论→交易员→风控)",
        author="cc",
        dependencies=[],
        config_schema={
            "type": "object",
            "properties": {
                "model": {"type": "string", "default": "deepseek-v4-flash"},
                "temperature": {"type": "number", "default": 0.3},
                "debate_rounds": {"type": "integer", "minimum": 1, "default": 1},
                "enabled_roles": {
                    "type": "array",
                    "items": {
                        "type": "string",
                        "enum": [
                            "market_analyst",
                            "sentiment_analyst",
                            "fundamental_analyst",
                            "bull_researcher",
                            "bear_researcher",
                            "trader",
                            "risk_manager",
                        ],
                    },
                },
                "max_tokens": {"type": "integer"},
            },
        },
    )

    def __init__(self) -> None:
        super().__init__()
        self._model: str = settings.llm_default_model
        self._temperature: float = settings.llm_temperature
        self._debate_rounds: int = settings.agent_debate_rounds
        self._enabled_roles: list[str] | None = None
        self._max_tokens: int | None = None

    # ---- 生命周期 ----

    async def initialize(self, config: dict[str, Any]) -> None:
        self._config = dict(config)
        self._model = str(config.get("model", settings.llm_default_model))
        self._temperature = float(config.get("temperature", settings.llm_temperature))
        self._debate_rounds = int(config.get("debate_rounds", settings.agent_debate_rounds))
        roles = config.get("enabled_roles")
        self._enabled_roles = list(roles) if roles else None
        self._max_tokens = config.get("max_tokens")

    async def start(self) -> None:
        self._set_state(PluginState.running)

    async def stop(self) -> None:
        self._set_state(PluginState.stopped)

    async def health_check(self) -> bool:
        return self._state == PluginState.running

    # ---- 接口 ----

    def get_supported_models(self) -> list[str]:
        """返回支持的模型列表。"""
        return list(SUPPORTED_MODELS)

    async def make_decision(self, context: Any) -> Decision:
        """基于上下文产出 AI 决策。

        Args:
            context: ``DecisionContext`` 或 ``TraderEngine`` 传入的 dict
                (含 signal / market_data / positions / trader)。

        Returns:
            标准 ``Decision``(含止盈止损位)。
        """
        # 1) 归一化上下文
        ctx = await self._normalize_context(context)

        # 2) 创建 provider 与 orchestrator(每次调用独立,避免共享状态)
        provider: LLMProvider = get_provider(self._model)
        orch_config: dict[str, Any] = {
            "debate_rounds": self._debate_rounds,
            "temperature": self._temperature,
            "max_tokens": self._max_tokens,
        }
        if self._enabled_roles:
            orch_config["enabled_roles"] = self._enabled_roles
        orchestrator = MultiAgentOrchestrator(provider, self._model, orch_config)

        # 3) 执行多智能体决策(真实 LLM 调用)
        agent_decision = await orchestrator.run(ctx)

        # 4) 转为标准 Decision
        decision = self._to_decision(agent_decision)

        # 5) 落库审计(含各角色中间消息)
        await self._record_decision_log(ctx, agent_decision, decision)

        return decision

    # ---------------- 上下文归一化 ----------------

    async def _normalize_context(self, context: Any) -> DecisionContext:
        """将入参归一化为 ``DecisionContext``。

        - 已是 ``DecisionContext``:直接返回;
        - dict(TraderEngine 传入):提取字段并组装,优先用 ``build_context``
          从 DB/Redis 取数据,若 K 线为空则回退到 dict 内的 market_data。
        """
        if isinstance(context, DecisionContext):
            return context
        if not isinstance(context, dict):
            raise TypeError(
                f"make_decision 入参需为 DecisionContext 或 dict,实际为 {type(context).__name__}"
            )
        return await self._context_from_dict(context)

    async def _context_from_dict(self, context: dict[str, Any]) -> DecisionContext:
        """从 TraderEngine 风格的 dict 组装 ``DecisionContext``。"""
        trader = context.get("trader") or {}
        signal = context.get("signal") or {}
        market_data = context.get("market_data") or {}
        positions = context.get("positions") or []

        exchange = str(trader.get("exchange", ""))
        symbol = str(signal.get("symbol") or trader.get("symbol") or "")
        trader_config: dict[str, Any] = {
            "trade_type": trader.get("trade_type", "spot"),
            "risk_level": trader.get("risk_level", "medium"),
            "capital_usd": trader.get("capital_usd", 0),
            "timeframe": trader.get("timeframe", "1h"),
            # 透传多周期组合(供 orchestrator MTF 分析;None=单周期)
            "kline_timeframes": trader.get("kline_timeframes"),
            # 2026-07-28 v5: 透传模拟盘/激进模式标志
            "is_testnet": bool(trader.get("is_testnet", False)),
            "skip_risk_review": bool(trader.get("skip_risk_review", False)),
            "allow_short": bool(trader.get("allow_short", False)),
            "leverage": trader.get("leverage"),
            "leverage_limit": trader.get("leverage_limit") or trader.get("leverage"),
        }
        # 透传租户 / 交易员 ID(若调用方注入),供历史决策查询与日志落库
        for key in ("tenant_id", "trader_id"):
            if key in context:
                trader_config[key] = context[key]
            elif key in trader:
                trader_config[key] = trader[key]

        # 优先用 build_context(从 DB/Redis/外部 API 组装辅助数据:新闻/情绪/链上/历史决策)
        try:
            ctx = await build_context(exchange, symbol, positions, trader_config)
        except Exception as exc:  # noqa: BLE001 - build_context 内部已容错,这里兜底
            logger.warning("[trading_agents] build_context 异常,回退 market_data: %s", exc)
            ctx = DecisionContext(
                exchange=exchange,
                symbol=symbol,
                trade_type=str(trader_config.get("trade_type", "spot")),
                current_price=0.0,
                positions=positions,
                trader_config=trader_config,
            )

        # 2026-07-27 修复:优先使用 TraderEngine 传来的 market_data K 线
        # (已清洗 + 直连交易所回退 300 根),覆盖 build_context 从 DB 读的少量 K 线。
        # 根因:小币种(FLOW/USDC 等)DB 仅 12 根 K 线,build_context 读 DB →
        # cleaner 判低质量 score=0.0 → orchestrator 降级处理 → AI 决策质量下降。
        # 但 TraderEngine 已通过 direct_fetch 拉到 300 根并清洗,放在 market_data 里。
        # 原代码仅在 ctx.klines 为空时才用 market_data 兜底,12 根 > 0 → 不触发 →
        # 300 根白拉了。改为:market_data 有 K 线就优先用,并重算质量分。
        # build_context 仍提供新闻/情绪/链上/历史决策等辅助数据(不受影响)。
        md_klines, md_price = _parse_market_data(market_data, symbol)
        if md_klines:
            ctx.klines = md_klines
            ctx.technical_indicators = compute_technical_indicators(md_klines)
            # 基于充足的直连 K 线重算质量元数据(覆盖 DB 12 根的 score=0.0)
            try:
                re_cleaned = _clean_klines(md_klines)
                ctx.data_quality = re_cleaned.metadata
            except Exception:  # noqa: BLE001
                pass  # 重算失败保留 build_context 的元数据(不影响决策流程)
            if md_price > 0:
                ctx.current_price = md_price

        return ctx

    # ---------------- 决策标准化 ----------------

    @staticmethod
    def _to_decision(ad: AgentDecision) -> Decision:
        """将 ``AgentDecision`` 转为标准 ``Decision``。

        2026-07-28 修复:此前转换时丢弃了 ``risk_approved`` / ``risk_note`` /
        ``leverage`` / ``agent_messages``,导致 ``ExecutionOrchestrator._log_decision``
        读取 ``decision.risk_approved`` 时 AttributeError,所有交易员下单后必崩溃。
        现补齐全部字段透传。

        2026-07-28(S-7)二次修复:``AgentDecision.agent_messages`` 是 ``list[AgentMessage]``
        (对象),而 ``Decision.agent_messages`` 声明为 ``list[dict[str, Any]]``。原代码直接
        透传对象列表,运行时 dataclass 不校验类型故不崩,但下游消费者按 dict 访问会失败:
        - ``strategy_generator._build_strategy_prompt`` 的 ``isinstance(msg, dict)`` 分支不命中
          → 退化为 ``str(msg)`` → 策略生成器拿到的是对象 repr 而非真实分析结论(隐性质量 bug,
          导致自动生成的策略丢失多智能体分析上下文)。
        - 任何 ``json.dumps(decision.agent_messages)`` 序列化都会因 AgentMessage 不可序列化报错。
        现在统一转成 dict,既匹配类型契约,又让所有 dict 风格消费者正常工作。
        """
        return Decision(
            action=ad.action,
            symbol=ad.symbol,
            side=ad.side,
            amount=ad.amount,
            price=ad.price,
            take_profit=ad.take_profit,
            stop_loss=ad.stop_loss,
            confidence=ad.confidence,
            reason=ad.reason,
            model=ad.model,
            latency_ms=ad.latency_ms,
            token_usage=ad.token_usage,
            risk_approved=getattr(ad, "risk_approved", True),
            risk_note=getattr(ad, "risk_note", ""),
            leverage=getattr(ad, "leverage", None),
            agent_messages=_agent_messages_to_dicts(getattr(ad, "agent_messages", []) or []),
        )

    # ---------------- 决策日志落库 ----------------

    async def _record_decision_log(
        self,
        ctx: DecisionContext,
        agent_decision: AgentDecision,
        decision: Decision,
    ) -> None:
        """落库 ``DecisionLog``,含各角色中间消息(审计与复盘)。

        需要 trader_config 中提供 ``tenant_id`` 与 ``trader_id``;缺失时跳过
        落库(由上层 ``TraderEngine`` 自行审计)并记录警告。
        """
        tenant_id_raw = ctx.trader_config.get("tenant_id")
        trader_id_raw = ctx.trader_config.get("trader_id")
        if not tenant_id_raw or not trader_id_raw:
            logger.debug(
                "[trading_agents] 缺少 tenant_id/trader_id,跳过插件侧 DecisionLog 落库"
            )
            return

        try:
            tenant_id = uuid.UUID(str(tenant_id_raw))
            trader_id = uuid.UUID(str(trader_id_raw))
        except (ValueError, TypeError):
            logger.warning("[trading_agents] tenant_id/trader_id 非合法 UUID,跳过落库")
            return

        # 各角色中间消息(留存审计)
        agent_messages_payload = [
            {
                "role": m.role.value,
                "content": m.content[:2000],
                "latency_ms": m.latency_ms,
                "tokens": m.tokens,
                "timestamp": m.timestamp.isoformat(),
            }
            for m in agent_decision.agent_messages
        ]
        decision_json: dict[str, Any] = {
            "action": decision.action,
            "symbol": decision.symbol,
            "side": decision.side,
            "amount": decision.amount,
            "price": decision.price,
            "take_profit": decision.take_profit,
            "stop_loss": decision.stop_loss,
            "leverage": getattr(agent_decision, "leverage", None),
            "confidence": decision.confidence,
            "reason": decision.reason,
            "risk_approved": agent_decision.risk_approved,
            "risk_note": agent_decision.risk_note,
            "agent_messages": agent_messages_payload,
        }
        roles_run = ",".join(m.role.value for m in agent_decision.agent_messages) or "none"
        prompt_summary = (
            f"model={decision.model} symbol={decision.symbol} action={decision.action} "
            f"side={decision.side} confidence={decision.confidence:.2f} roles={roles_run}"
        )[:2048]

        try:
            async with AsyncSessionLocal() as session:
                log = DecisionLog(
                    tenant_id=tenant_id,
                    trader_id=trader_id,
                    model=decision.model,
                    prompt_summary=prompt_summary,
                    decision_json=decision_json,
                    latency_ms=decision.latency_ms,
                    token_usage=decision.token_usage,
                )
                session.add(log)
                await session.commit()
        except Exception as exc:  # noqa: BLE001 - 日志落库失败不应阻断决策
            logger.warning("[trading_agents] DecisionLog 落库失败: %s", exc)

    # ---------------- 兼容类型查询 ----------------

    async def fetch_recent_decision_logs(
        self, trader_id: uuid.UUID, symbol: str, limit: int = 5
    ) -> list[DecisionLog]:
        """查询最近决策日志(供外部复盘界面使用)。"""
        try:
            async with AsyncSessionLocal() as session:
                result = await session.execute(
                    select(DecisionLog)
                    .where(
                        DecisionLog.trader_id == trader_id,
                        DecisionLog.decision_json["symbol"].astext == symbol,
                    )
                    .order_by(DecisionLog.timestamp.desc())
                    .limit(limit)
                )
                return list(result.scalars().all())
        except Exception as exc:  # noqa: BLE001
            logger.warning("[trading_agents] 查询历史决策失败: %s", exc)
            return []


# ---------------- 辅助:从 market_data 解析 K 线 ----------------


def _parse_market_data(
    market_data: dict[str, Any], symbol: str
) -> tuple[list[Kline], float]:
    """从 TraderEngine 的 market_data dict 解析 K 线与最新价(兜底用)。

    market_data 约定结构::
        {"tickers": {symbol: {Ticker dump}}, "klines": {symbol: {tf: [[ts,o,h,l,c,v], ...]}}}

    Returns:
        (klines, current_price):K 线列表与最新价(无则 0.0)。
    """
    klines: list[Kline] = []
    klines_map = market_data.get("klines") or {}
    per_symbol = klines_map.get(symbol) or {}
    # 取首个 timeframe 的 K 线序列
    for _tf, candles in per_symbol.items():
        for c in candles or []:
            try:
                # c = [open_time, o, h, l, c, v]
                klines.append(
                    Kline(
                        open_time=int(c[0]),
                        open=float(c[1]),
                        high=float(c[2]),
                        low=float(c[3]),
                        close=float(c[4]),
                        volume=float(c[5]) if len(c) > 5 else 0.0,
                    )
                )
            except (IndexError, TypeError, ValueError):
                continue
        break  # 仅取一个 timeframe

    # 按时间正序
    klines.sort(key=lambda k: k.open_time)

    current_price = 0.0
    tickers = market_data.get("tickers") or {}
    ticker = tickers.get(symbol) or {}
    last = ticker.get("last")
    if last is not None:
        try:
            current_price = float(last)
        except (TypeError, ValueError):
            current_price = 0.0
    if current_price <= 0 and klines:
        current_price = klines[-1].close

    return klines, current_price


__all__ = ["TradingAgentsPlugin", "SUPPORTED_MODELS"]
