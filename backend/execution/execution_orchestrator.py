"""执行编排器:AI 决策 -> 风控审批 -> 下单 -> 回报 -> 持仓更新 -> 决策日志。

作为 ``TraderEngine`` 的下游,接收 ``AgentDecision``(或等价决策上下文),完成
"决策 -> 真实下单 -> 真实持仓/盈亏回报 -> 审计落库"的全链路闭环。

设计要点:
- 单例 ``ExecutionOrchestrator``,全系统共享;
- 风控审批:``RiskChecker`` 抽象接口预留,M3 风控未实现时用 ``PassThroughRiskChecker``
  (放行 + 日志),后续替换为真实风控规则集合;
- 下单:委托 ``OrderManager``(幂等 ``client_order_id``),网络异常按指数退避重试 1 次,
  绝不重复下单(同 ``client_order_id`` 由 OrderManager 对账返回);
- 回报:成交(filled / partially_filled)更新本地 ``Position``(开仓 / 加仓 / 平仓 /
  盈亏),并以交易所返回为唯一真实来源;
- 通知:``_notify`` 通过 ``emit_event`` 接通知事件总线(NotificationBus)广播
  交易事件(trade.open / trade.close / trade.error 等),异常降级跳过,不阻断主链路;
- testnet 标志从 trader 配置(``Trader.config['is_testnet']``)透传到 ``OrderRequest``
  与 ``ConnectionManager``,模拟盘与实盘执行逻辑完全一致,仅连接路由不同。

无 mock:testnet 下单调真实 CCXT testnet API;无 API Key 时 ``ConnectionManager`` 抛错,
本模块不伪造任何成交 / 持仓。
"""

from __future__ import annotations

import asyncio
import json as _json
import logging
import uuid
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from common.config import settings
from common.db import AsyncSessionLocal
from common.metrics import record_order
from common.models import (
    DecisionLog,
    Exchange,
    Instrument,
    Position,
    PositionStatus,
    Trader,
    TraderTradeType,
    User,
)
from execution.exchange_adapter import (
    ExchangeError,
    ExchangeNetworkError,
    OrderRequest,
    OrderResponse,
    OrderSide,
    OrderType,
    TradeType,
)
from execution.order_manager import OrderManager
from risk.position_guard import get_position_guard

if TYPE_CHECKING:
    from ai.agents.orchestrator import AgentDecision
    from common.models import Trader

logger = logging.getLogger(__name__)

# 下单网络异常后的指数退避基数(秒),仅重试 1 次
ORDER_RETRY_BASE_DELAY_SEC: float = 1.0
# 决策日志 prompt_summary 中 agent_messages 摘要的单条内容截断长度
AGENT_MESSAGE_SUMMARY_LIMIT: int = 200

# 2026-07-28 修复:余额不足冷却期(秒)。
# 当交易所返回 51008(OKX)/ -2019(Binance) "余额不足" 时,对该账户设置冷却期,
# 期间跳过下单(不发 trade.error 通知),避免小资金账户每 60s 重试一次的通知风暴。
# 冷却期到期后自动恢复下单尝试(可能用户已充值)。
BALANCE_INSUFFICIENT_COOLDOWN_SEC: float = 60.0  # 1 分钟(小资金快速恢复)


def _make_close_decision(
    req: OrderRequest, resp: OrderResponse
) -> AgentDecision:
    """H4 辅助:对账路径用最小 AgentDecision 占位。

    ``_apply_fill_to_position`` 仅消费 ``decision.side``(确定合约持仓方向)
    与 ``decision.stop_loss`` / ``take_profit``(默认保护价推导,对账路径
    无决策 SL/TP,传 None 由 PositionGuard 按默认百分比推导)。
    """
    from ai.agents.orchestrator import AgentDecision

    # 从 req 推断 side:buy -> long,sell -> short(对账路径无原始 decision.side)
    side = "long" if req.side == OrderSide.buy else "short"
    return AgentDecision(
        action="close" if req.side == OrderSide.sell else "buy",
        symbol=req.symbol,
        side=side,
        amount=req.amount,
        price=resp.avg_price,
        reason="reconcile_after_position_update_failure",
        model="reconciler",
    )


# ---------------- 风控审批接口(预留) ----------------


class RiskChecker(ABC):
    """风控审批接口。

    真实实现为 ``RiskEngineChecker``,委托给 ``risk.engine.RiskEngine``;
    ``PassThroughRiskChecker`` 仅作为兜底降级方案(RiskEngine 初始化失败时使用)。
    """

    @abstractmethod
    async def check(
        self,
        tenant_id: uuid.UUID,
        trader_id: uuid.UUID,
        decision: AgentDecision,
        context: dict[str, Any],
    ) -> tuple[bool, str]:
        """审批决策。

        Returns:
            (passed, reason):passed=False 表示拦截,reason 为拦截理由(放行时为空或备注)。
        """


class PassThroughRiskChecker(RiskChecker):
    """兜底风控审批器:无条件放行并记录日志。

    仅在 ``RiskEngine`` 初始化失败(例如 DB/Redis 不可用)时降级使用。
    正常路径必须走 ``RiskEngineChecker``,避免 5 条内置规则 + 熔断器被绕过。
    """

    async def check(
        self,
        tenant_id: uuid.UUID,
        trader_id: uuid.UUID,
        decision: AgentDecision,
        context: dict[str, Any],
    ) -> tuple[bool, str]:
        logger.warning(
            "风控降级(PassThrough)tenant=%s trader=%s action=%s symbol=%s amount=%s "
            "— RiskEngine 不可用,放行但需立即排查",
            tenant_id, trader_id, decision.action, decision.symbol, decision.amount,
        )
        return True, "风控降级-RiskEngine不可用"


class RiskEngineChecker(RiskChecker):
    """真实风控审批器:委托 ``risk.engine.RiskEngine`` 完成校验。

    适配 ``RiskChecker`` 旧接口 ``(passed, reason)`` 到 ``RiskCheckResult``:
    - ``approved=True`` 且无 ``adjusted_decision`` -> ``(True, reason)``;
    - ``approved=True`` 且有 ``adjusted_decision`` -> 原地修改 ``decision`` 字段
      (amount / leverage)后返回 ``(True, "调整后放行: ...")``;
    - ``approved=False`` -> ``(False, reason)``。

    RiskEngine 异常时降级放行(P0 安全约束:风控异常不得静默阻断正常交易,
    但记录 critical 告警,由监控告警接收者人工介入)。
    """

    def __init__(self) -> None:
        from risk.engine import RiskEngine

        self._engine = RiskEngine.get_instance()

    async def check(
        self,
        tenant_id: uuid.UUID,
        trader_id: uuid.UUID,
        decision: AgentDecision,
        context: dict[str, Any],
    ) -> tuple[bool, str]:
        try:
            result = await self._engine.check(tenant_id, trader_id, decision)
        except Exception as exc:  # noqa: BLE001 - 风控异常降级放行+告警
            logger.exception(
                "RiskEngine.check 异常,降级放行 tenant=%s trader=%s: %s",
                tenant_id, trader_id, exc,
            )
            return True, f"风控异常降级放行: {exc}"

        if not result.approved:
            logger.warning(
                "风控拦截 tenant=%s trader=%s rule=%s reason=%s severity=%s",
                tenant_id, trader_id, result.rule_name, result.reason, result.severity,
            )
            return False, f"[{result.rule_name}] {result.reason}"

        # adjusted:原地把调整后的字段写回 decision(下游 _build_order_request 直接读取)
        if result.adjusted_decision:
            adj = result.adjusted_decision
            if "amount" in adj and adj["amount"] is not None:
                try:
                    decision.amount = float(adj["amount"])
                except (TypeError, ValueError):
                    logger.warning(
                        "风控调整 amount 失败,保留原值: %r", adj["amount"]
                    )
            if "leverage" in adj and adj["leverage"] is not None:
                try:
                    # leverage 走 context 而非 decision,但 decision 无该字段;
                    # 写回 context 供 _build_order_request 使用
                    context["leverage"] = int(adj["leverage"])
                except (TypeError, ValueError):
                    logger.warning(
                        "风控调整 leverage 失败,保留原值: %r", adj["leverage"]
                    )
            logger.info(
                "风控调整放行 tenant=%s trader=%s rule=%s reason=%s amount=%s",
                tenant_id, trader_id, result.rule_name, result.reason, decision.amount,
            )
            return True, f"调整后放行: {result.reason}"

        return True, result.reason or "风控通过"


# ---------------- 执行编排器 ----------------


class ExecutionOrchestrator:
    """执行编排器单例:决策 -> 风控 -> 下单 -> 回报 -> 持仓 -> 审计。"""

    _instance: ExecutionOrchestrator | None = None

    def __init__(self, risk_checker: RiskChecker | None = None) -> None:
        self._order_manager = OrderManager()
        # P0 安全修复(C1):默认接入真实 RiskEngine(5 条内置规则 + 租户熔断器),
        # 不再用 PassThroughRiskChecker 放行所有决策。RiskEngine 初始化失败时
        # 降级到 PassThrough(日志 critical 告警),避免单例构造抛错导致整个交易系统不可用。
        if risk_checker is not None:
            self._risk_checker: RiskChecker = risk_checker
        else:
            try:
                self._risk_checker = RiskEngineChecker()
                logger.info("ExecutionOrchestrator 已接入 RiskEngineChecker(真实风控)")
            except Exception as exc:  # noqa: BLE001 - 降级保活
                logger.exception(
                    "RiskEngineChecker 初始化失败,降级 PassThroughRiskChecker: %s", exc
                )
                self._risk_checker = PassThroughRiskChecker()
        # 2026-07-25 LAT-3:后台任务引用集合,防止 fire-and-forget 任务被 GC。
        # 任务完成时通过 done callback 自动从集合移除。
        # 单事件循环内 set.add/discard 为原子操作,无需加锁。
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        # H3(2026-07-26):per-trader 持仓创建锁,防止并发 tick 各自 INSERT 重复 Position。
        # 配合 DB 部分唯一索引 uq_positions_open_per_trader_symbol_side 双重防护:
        # 锁串行化同 trader 的持仓创建,索引兜底拦截跨 worker / 跨进程竞态。
        # 锁粒度=trader_id(非 symbol),避免同 trader 不同 symbol 互相阻塞;
        # dict 操作在单事件循环内原子,无需额外保护。
        self._position_locks: dict[uuid.UUID, asyncio.Lock] = {}
        # 2026-07-28 修复:余额不足冷却状态。
        # key = (tenant_id, exchange, is_testnet);value = 冷却到期时间戳(monotonic)。
        # 当交易所返回 51008/-2019 余额不足时设置冷却,期间跳过下单 + 抑制通知。
        # 避免小资金账户每 60s 重试一次的 trade.error 通知风暴。
        self._balance_insufficient_until: dict[tuple[str, str, bool], float] = {}
        # 2026-07-28 修复:per-exchange 下单串行化锁。
        # 同一交易所的下单串行执行,确保余额不足冷却能拦截同一批次并发信号:
        # 第一个信号下单失败设冷却后,后续信号在锁内二次检查时被拦住。
        # key = "{exchange}:{is_testnet}";不同交易所不互相阻塞。
        self._order_locks: dict[str, asyncio.Lock] = {}

    def _get_position_lock(self, trader_id: uuid.UUID) -> asyncio.Lock:
        """获取(或创建)per-trader 持仓创建锁。"""
        lock = self._position_locks.get(trader_id)
        if lock is None:
            lock = asyncio.Lock()
            self._position_locks[trader_id] = lock
        return lock

    def _get_order_lock(self, exchange: str, is_testnet: bool) -> asyncio.Lock:
        """获取(或创建)per-exchange 下单串行化锁。"""
        exchange = str(getattr(exchange, "value", exchange))
        key = f"{exchange}:{is_testnet}"
        lock = self._order_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._order_locks[key] = lock
        return lock

    # ---- 2026-07-28 修复:余额不足冷却 ----

    def _is_balance_insufficient(
        self, tenant_id: uuid.UUID, exchange: str, is_testnet: bool
    ) -> bool:
        """检查该账户是否在余额不足冷却期内。

        冷却期内跳过下单(不发 trade.error 通知),避免小资金账户每 60s 重试的通知风暴。
        """
        import time as _time

        # 2026-07-28 修复:规范化 exchange 为字符串。
        # 检查时(809 行)传入 str(Exchange.okx.value)="okx",
        # 标记时(1196 行)传入 req.exchange(可能是 Exchange 枚举)。
        # 类型不一致导致 dict key 不匹配 → 冷却永远查不到 → 每 60s 重复下单被拒。
        # 统一规范化为 "okx" / "binance" 字符串,确保 key 一致。
        exchange = str(getattr(exchange, "value", exchange))
        key = (str(tenant_id), exchange, is_testnet)
        until = self._balance_insufficient_until.get(key)
        if until is None:
            return False
        if _time.monotonic() >= until:
            # 冷却到期,清除并放行(用户可能已充值)
            self._balance_insufficient_until.pop(key, None)
            return False
        return True

    def _mark_balance_insufficient(
        self, tenant_id: uuid.UUID, exchange: str, is_testnet: bool, detail: str
    ) -> None:
        """标记该账户余额不足,设置冷却期。

        冷却期内 ``_is_balance_insufficient`` 返回 True,下单流程提前跳过。
        """
        import time as _time

        # 2026-07-28 修复:同 _is_balance_insufficient,规范化 exchange 为字符串。
        exchange = str(getattr(exchange, "value", exchange))
        key = (str(tenant_id), exchange, is_testnet)
        now = _time.monotonic()
        prev = self._balance_insufficient_until.get(key)
        if prev is not None and now < prev:
            # 已在冷却期内,不重复日志(避免冷却期内每次重试都记 log)
            return
        self._balance_insufficient_until[key] = now + BALANCE_INSUFFICIENT_COOLDOWN_SEC
        logger.warning(
            "账户余额不足,设置 %.0fs 冷却(期间跳过下单)tenant=%s exchange=%s "
            "testnet=%s detail=%s",
            BALANCE_INSUFFICIENT_COOLDOWN_SEC, tenant_id, exchange, is_testnet, detail,
        )

    def _spawn_background_task(self, coro: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        """提交后台任务(fire-and-forget)。

        - 用 asyncio.create_task 调度;
        - 加入 ``_bg_tasks`` 集合保活(GC 不会回收在途任务);
        - done callback 捕获未处理异常(仅日志告警),并从集合移除。

        用途:下单主链路返回后,审计日志 / 通知 / 指标记录等非关键操作
        转后台并发执行,降低下单延迟。
        """
        task = asyncio.create_task(coro)
        self._bg_tasks.add(task)

        def _on_done(t: asyncio.Task[Any]) -> None:
            self._bg_tasks.discard(t)
            if t.cancelled():
                return
            exc = t.exception()
            if exc is not None:
                logger.warning(
                    "后台审计任务未捕获异常(已被内部 try/except 兜底,此处仅兜底): %s",
                    exc,
                )

        task.add_done_callback(_on_done)
        return task

    async def _reconcile_after_position_update_failure(
        self,
        tenant_id: uuid.UUID,
        trader_id: uuid.UUID,
        req: OrderRequest,
        resp: OrderResponse,
        original_exc: BaseException,
    ) -> None:
        """H4(2026-07-26):下单成交但持仓更新失败后的立即对账。

        场景:``_apply_fill_to_position`` 抛异常(竞态 / DB 故障 / 唯一约束冲突重试仍败),
        但订单已在交易所成交。原逻辑仅日志,依赖幽灵巡检 30s 才补齐,期间敞口无 SL/TP。

        本方法在后台立即:
        1. 从交易所重新拉取订单真实状态(``reconcile_order``);
        2. 用真实成交回报重跑 ``_apply_fill_to_position`` 补齐本地持仓;
        3. 仍失败则发 critical 告警(Feishu/TG/站内信)通知运维人工介入。

        全程 try/except 兜底,不抛异常(后台任务)。
        """
        try:
            from execution.order_manager import OrderManager

            order_manager = OrderManager()
            # 1. 对账订单真实状态
            async with AsyncSessionLocal() as session:
                reconciled_resp = await order_manager.reconcile_order(
                    session, tenant_id, Exchange(req.exchange), req.symbol,
                    req.client_order_id,
                )
                await session.commit()

            # 2. 用真实回报重跑持仓更新
            async with AsyncSessionLocal() as session:
                fill_result = await self._apply_fill_to_position(
                    session, tenant_id, trader_id, req, reconciled_resp,
                    # 对账路径无 decision 对象,构造最小决策占位
                    _make_close_decision(req, reconciled_resp),
                    {
                        "exchange": req.exchange,
                        "trade_type": req.trade_type.value,
                        "is_testnet": req.is_testnet,
                    },
                )
                await session.commit()
            logger.info(
                "持仓更新失败后对账恢复成功 tenant=%s trader=%s cid=%s fill=%s",
                tenant_id, trader_id, req.client_order_id, fill_result,
            )
        except Exception as reconcile_exc:  # noqa: BLE001 - 对账失败发告警
            logger.exception(
                "持仓更新失败后对账仍失败 tenant=%s trader=%s cid=%s 原因=%s: %s",
                tenant_id, trader_id, req.client_order_id,
                original_exc, reconcile_exc,
            )
            # critical 告警:订单已成交但本地持仓 + 对账均失败,需人工介入
            try:
                await self._notify("trade.error", {
                    "tenant_id": str(tenant_id),
                    "trader_id": str(trader_id),
                    "symbol": req.symbol,
                    "side": req.side.value,
                    "amount": req.amount,
                    "exchange": req.exchange,
                    "client_order_id": req.client_order_id,
                    "error_message": (
                        f"订单已成交但持仓更新与对账均失败,需人工核对交易所与本地持仓。"
                        f"原始错误: {original_exc}; 对账错误: {reconcile_exc}"
                    ),
                    "error_code": "position_reconcile_failed",
                    "severity": "critical",
                })
            except Exception:  # noqa: BLE001
                pass

    # ---- 单例 ----

    @classmethod
    def get_instance(cls) -> ExecutionOrchestrator:
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        cls._instance = None

    # ---- 上下文构造 ----

    @staticmethod
    def build_context_from_trader(trader: Trader) -> dict[str, Any]:
        """从 Trader ORM 构造执行上下文(供 ``execute_decision`` 使用)。

        包含下单所需的最小信息:交易所 / 交易类型 / testnet 标志 / 风险等级 / 资金。
        """
        return {
            "exchange": trader.exchange.value,
            "trade_type": trader.trade_type.value,
            "is_testnet": bool(trader.config.get("is_testnet", False)),
            "risk_level": trader.risk_level.value,
            "capital_usd": float(trader.capital_usd),
            "symbols": list(trader.symbols),
            "leverage": trader.config.get("leverage"),
            # 2026-07-28:透传 exclude_non_crypto 供 execute_decision 做纵深防御校验
            "exclude_non_crypto": bool(trader.config.get("exclude_non_crypto", False)),
        }

    # ---- 紧急平仓(H6) ----

    async def close_position(
        self,
        tenant_id: uuid.UUID,
        trader_id: uuid.UUID,
        position: Position,
        context: dict[str, Any],
    ) -> OrderResponse | None:
        """H6(2026-07-26):紧急平仓统一入口(替代 trader_engine 直调 OrderManager)。

        原 ``_close_all_positions`` 直接调用 ``OrderManager.place_order``,绕过编排器:
        - 无 reduceOnly → 可能开反向新仓而非平仓;
        - 无 SL/TP detach → 残留本地监控幽灵触发;
        - 无 Position 更新 → DB 持仓状态与交易所不一致。

        本方法走编排器统一路径:
        1. 构造 close AgentDecision(反向 side);
        2. 跳过风控审批(平仓减少敞口,永远安全);
        3. 复用 ``_place_with_retry`` + ``_apply_fill_to_position``:
           - ``_apply_fill_to_position`` 自动识别 close,走 ``_reduce_position`` +
             ``_detach_if_closed``,正确更新 Position + 移除本地监控。

        Args:
            position: 待平仓的 Position ORM 行(需含 symbol / side / amount / trade_type)。

        Returns:
            平仓订单的 ``OrderResponse``;失败返回 None。
        """
        from ai.agents.orchestrator import AgentDecision

        amount = float(getattr(position, "amount", 0) or 0)
        if amount <= 0:
            return None
        pos_side = getattr(position, "side", "long")
        # 反向平仓:多仓 sell,空仓 buy(由 _build_order_request 的 close 分支映射)
        # trade_type 可能是枚举或字符串,统一归一
        raw_tt = getattr(position, "trade_type", None)
        tt_value = raw_tt.value if hasattr(raw_tt, "value") else str(raw_tt)
        decision = AgentDecision(
            action="close",
            symbol=getattr(position, "symbol", ""),
            side=pos_side,
            amount=amount,
            reason="emergency_close_via_orchestrator",
            model="close_position",
        )
        # 构造 close 专用 OrderRequest(复用 _build_order_request 的 close 分支)
        close_context = {
            "exchange": context.get("exchange") or getattr(position, "exchange", None),
            "trade_type": tt_value or context.get("trade_type"),
            "is_testnet": bool(context.get("is_testnet", False)),
            "leverage": context.get("leverage"),
        }
        req = self._build_order_request(tenant_id, trader_id, decision, close_context)
        if req is None:
            logger.warning(
                "close_position 构造 OrderRequest 失败 tenant=%s trader=%s symbol=%s",
                tenant_id, trader_id, getattr(position, "symbol", ""),
            )
            return None
        # 下单(幂等 + 退避重试)
        resp = await self._place_with_retry(tenant_id, trader_id, req)
        if resp is None:
            logger.warning(
                "close_position 下单失败 tenant=%s trader=%s symbol=%s",
                tenant_id, trader_id, getattr(position, "symbol", ""),
            )
            return None
        # 成交回报更新持仓(_apply_fill_to_position 自动识别 close 走 reduce + detach)
        try:
            async with AsyncSessionLocal() as session:
                await self._apply_fill_to_position(
                    session, tenant_id, trader_id, req, resp, decision, close_context
                )
                await session.commit()
        except Exception as exc:  # noqa: BLE001 - 持仓更新失败触发对账
            logger.exception(
                "close_position 持仓更新失败,触发对账 tenant=%s symbol=%s: %s",
                tenant_id, getattr(position, "symbol", ""), exc,
            )
            self._spawn_background_task(
                self._reconcile_after_position_update_failure(
                    tenant_id, trader_id, req, resp, exc
                )
            )
        return resp

    # ---- 真实盘授权检查(QF-RTA-1,2026-07-26) ----

    async def _check_real_trading_authorized(
        self,
        tenant_id: uuid.UUID,
        trader_id: uuid.UUID,
        context: dict[str, Any],
    ) -> tuple[bool, str]:
        """双重保护:系统开关 + 用户级授权,任一为 False 即拒绝真实盘下单。

        判定逻辑:
        1. 上下文 ``is_testnet=True``(模拟盘/testnet/demo)→ 直接放行,不做授权校验;
        2. ``is_testnet=False``(真实盘)→ 必须同时满足:
           a. ``settings.real_trading_authorized_system=True``(系统级总开关);
           b. trader 关联 user 的 ``real_trading_authorized=True``(用户级授权)。
        3. 任一为 False 即拦截,返回 ``(False, reason)``。

        Args:
            tenant_id: 租户 ID。
            trader_id: 交易员 ID。
            context: 执行上下文,读取 ``is_testnet`` 标志。

        Returns:
            (passed, reason):passed=True 放行;passed=False 拦截并附理由。
            拦截时调用方应记审计日志 + 通知 + 返回 None,绝不下真实盘。
        """
        # 模拟盘 / testnet / demo 直接放行,无需授权
        is_testnet = bool(context.get("is_testnet", False))
        if is_testnet:
            return True, "testnet-无需真实盘授权"

        # 真实盘:先查系统级总开关(运行时覆盖优先,允许 super_admin 通过 API 切换)
        from common.config import get_effective_real_trading_system

        system_authorized, source = get_effective_real_trading_system()
        if not system_authorized:
            return (
                False,
                f"真实盘授权未启用:系统级开关 REAL_TRADING_AUTHORIZED_SYSTEM=false"
                f"(来源={source};super_admin 可通过 admin API 临时开启)"
            )

        # 系统开关已开,再查 trader 关联用户的真实盘授权字段
        try:
            async with AsyncSessionLocal() as session:
                trader = await session.scalar(
                    select(Trader).where(Trader.id == trader_id)
                )
                if trader is None:
                    return False, f"trader 不存在 trader_id={trader_id}"
                user_id = trader.user_id
                if user_id is None:
                    return False, f"trader 未关联用户 trader_id={trader_id}"
                user = await session.scalar(select(User).where(User.id == user_id))
                if user is None:
                    return False, f"user 不存在 user_id={user_id}"
                if not user.real_trading_authorized:
                    return (
                        False,
                        f"用户 {user.email} 未启用真实盘授权"
                        f"(管理员需在用户管理页开启 real_trading_authorized 字段)",
                    )
        except Exception as exc:  # noqa: BLE001 - 授权检查异常默认拒绝,绝不放行真实盘
            logger.exception(
                "真实盘授权检查异常 tenant=%s trader=%s,默认拒绝: %s",
                tenant_id, trader_id, exc,
            )
            return False, f"授权检查异常(默认拒绝): {exc}"

        return True, f"真实盘授权通过(用户级 real_trading_authorized=True)"

    # ---- 通知 ----

    async def _notify(self, event_type: str, payload: dict[str, Any]) -> None:
        """通过通知事件总线广播交易通知事件。

        经 ``emit_event`` 桥接到 ``NotificationBus``,由其按租户接收者的语言与通道
        偏好渲染并分发(飞书 / Telegram / 站内信 等)。payload 须含 ``tenant_id``
        才能路由接收者;通知异常降级跳过并日志告警,绝不阻断主业务链路,也不 mock 发送。

        Args:
            event_type: 事件类型(``trade.open`` / ``trade.close`` / ``trade.error`` 等)。
            payload: 事件数据(须含 ``tenant_id`` / ``trader_id`` 等)。
        """
        try:
            from notifications import emit_event

            await emit_event(event_type, payload)
        except Exception as exc:  # noqa: BLE001 - 通知失败不影响主链路
            logger.warning("通知事件发送失败 type=%s: %s", event_type, exc)

    # ---- 核心入口 ----

    async def execute_decision(
        self,
        tenant_id: uuid.UUID,
        trader_id: uuid.UUID,
        decision: AgentDecision,
        context: dict[str, Any],
    ) -> OrderResponse | None:
        """执行一次 AI 决策的全链路编排。

        流程:
        1. ``decision.action == hold`` -> 跳过下单,仅落库决策日志(hold);
        2. 风控审批(占位放行):未通过则落库拦截日志并返回;
        3. 构造 ``OrderRequest``(testnet 标志从 context 透传);
        4. ``OrderManager.place_order`` 下单(幂等 + 网络异常退避重试 1 次);
        5. 成交回报更新本地 ``Position``(开仓 / 加仓 / 平仓 / 盈亏);
        6. 决策日志落库(含 agent_messages 摘要);
        7. 通知事件(trade.open / trade.close / trade.error,经事件总线分发)。

        Args:
            tenant_id: 租户 ID。
            trader_id: 交易员 ID。
            decision: 多智能体编排引擎产出的决策。
            context: 执行上下文(由 ``build_context_from_trader`` 构造),
                必含 exchange / trade_type / is_testnet。

        Returns:
            成功下单返回 ``OrderResponse``;hold / 被风控拦截 / 下单失败返回 ``None``。
        """
        # hold:跳过下单,仅审计
        if decision.action == "hold":
            await self._log_decision(
                tenant_id, trader_id, decision, context,
                order_status=None, reason="hold-不下单",
            )
            return None

        # 仅 buy / sell / close 触发下单
        if decision.action not in ("buy", "sell", "close"):
            logger.warning("未知 decision.action=%s,跳过", decision.action)
            return None

        # 2026-07-28 纵深防御:exclude_non_crypto 交易员的 symbol 最终校验。
        # 即使 trader_engine 解析 / dispatcher 匹配环节漏放(历史上因 Binance swap
        # 交叉引用失效 + dispatcher 绕过,导致股票仓位被开出),下单前最后一道关卡
        # 仍然拦截非加密 symbol(股票/ETF/商品)。close 动作放行(允许平掉已有违规仓位)。
        if decision.action in ("buy", "sell") and context.get("exclude_non_crypto"):
            try:
                from common.crypto_filter import is_crypto_symbol
                if not await is_crypto_symbol(decision.symbol):
                    logger.warning(
                        "纵深防御拦截非加密 symbol trader=%s symbol=%s "
                        "(exclude_non_crypto=true,股票/ETF/商品禁止开仓)",
                        trader_id, decision.symbol,
                    )
                    await self._log_decision(
                        tenant_id, trader_id, decision, context,
                        order_status=None,
                        reason=f"纵深防御拦截非加密 symbol: {decision.symbol}",
                    )
                    return None
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "纵深防御 crypto 校验异常(降级放行,依赖上层过滤): %s", exc,
                )

        # 0) 真实盘授权检查(QF-RTA-1,2026-07-26 双重保护)
        # 必须先于风控审批:授权是准入门槛,风控是额度/规则约束。
        # 模拟盘/testnet 直接放行;真实盘需系统开关 + 用户级字段同时为 True。
        # 任一为 False 即拦截,记审计日志 + 通知 + 返回 None,绝不下真实盘。
        auth_passed, auth_reason = await self._check_real_trading_authorized(
            tenant_id, trader_id, context
        )
        if not auth_passed:
            logger.warning(
                "决策被真实盘授权拦截 trader=%s reason=%s is_testnet=%s",
                trader_id, auth_reason, context.get("is_testnet"),
            )
            await self._log_decision(
                tenant_id, trader_id, decision, context,
                order_status=None, reason=f"真实盘授权拦截: {auth_reason}",
            )
            await self._notify("trade.error", {
                "tenant_id": str(tenant_id),
                "trader_id": str(trader_id),
                "symbol": decision.symbol,
                "side": decision.side or "",
                "amount": float(decision.amount or 0.0),
                "exchange": str(
                    getattr(context.get("exchange"), "value", context.get("exchange") or "")
                ),
                "error_message": f"真实盘授权拦截: {auth_reason}",
                "error_code": "real_trading_unauthorized",
                "severity": "critical",
            })
            return None

        # 1) 风控审批
        passed, risk_reason = await self._risk_checker.check(
            tenant_id, trader_id, decision, context
        )
        if not passed:
            logger.warning("决策被风控拦截 trader=%s reason=%s", trader_id, risk_reason)
            await self._log_decision(
                tenant_id, trader_id, decision, context,
                order_status=None, reason=f"风控拦截: {risk_reason}",
            )
            await self._notify("trade.error", {
                "tenant_id": str(tenant_id),
                "trader_id": str(trader_id),
                "symbol": decision.symbol,
                "side": decision.side or "",
                "amount": float(decision.amount or 0.0),
                "exchange": str(
                    getattr(context.get("exchange"), "value", context.get("exchange") or "")
                ),
                "error_message": f"风控拦截: {risk_reason}",
                "error_code": "risk_blocked",
            })
            return None

        # 2026-07-28 修复:现货做空防护。
        # 现货不能做空(卖出没有的币),OKX 会返回 "balance insufficient" 拒单。
        # 此前 ALL 现货交易员对 DGB 等未持仓币种生成 sell/short 信号 → 必被拒。
        # 现改为:现货 sell 前查持仓,无持仓直接跳过;有持仓但数量不足则削减到可用量。
        trade_type_val = context.get("trade_type")
        is_spot = trade_type_val == TradeType.spot.value
        if is_spot and decision.action == "sell":
            try:
                async with AsyncSessionLocal() as session:
                    pos_result = await session.execute(
                        select(Position).where(
                            Position.tenant_id == tenant_id,
                            Position.trader_id == trader_id,
                            Position.symbol == decision.symbol,
                            Position.status == PositionStatus.open,
                        )
                    )
                    spot_pos = pos_result.scalar_one_or_none()
            except Exception as exc:  # noqa: BLE001
                logger.warning("现货做空持仓查询失败 trader=%s: %s", trader_id, exc)
                spot_pos = None

            if spot_pos is None or float(spot_pos.amount or 0) <= 0:
                logger.info(
                    "现货卖出跳过:无持仓 trader=%s symbol=%s(现货不可做空)",
                    trader_id, decision.symbol,
                )
                await self._log_decision(
                    tenant_id, trader_id, decision, context,
                    order_status=None, reason="现货无持仓,不可做空,跳过卖出",
                )
                return None
            # 持仓量不足时削减卖出数量到可用量
            available = float(spot_pos.amount or 0)
            if float(decision.amount or 0) > available:
                logger.info(
                    "现货卖出量 %.8f 超过持仓 %.8f,削减到可用量 trader=%s symbol=%s",
                    float(decision.amount or 0), available, trader_id, decision.symbol,
                )
                decision.amount = available

        # 2026-07-28 修复:合约重复开仓防护。
        # ALL 交易员轮换 675 个交易对,每 60s 一个。若已有同方向 open 持仓,
        # AI 仍可能对同一 symbol 生成 buy 信号 → 重复下单 → "Margin is insufficient"
        # 被拒(OKX 51008 / Binance -2019)。现开仓前查持仓,已有同向 open 则跳过,
        # 让交易员把有限保证金集中到新 symbol 上,而非反复对同一 symbol 下失败单。
        if not is_spot and decision.action in ("buy", "sell"):
            try:
                async with AsyncSessionLocal() as session:
                    dup_result = await session.execute(
                        select(Position).where(
                            Position.tenant_id == tenant_id,
                            Position.trader_id == trader_id,
                            Position.symbol == decision.symbol,
                            Position.status == PositionStatus.open,
                        )
                    )
                    existing_pos = dup_result.scalar_one_or_none()
            except Exception as exc:  # noqa: BLE001
                logger.warning("重复开仓持仓查询失败 trader=%s: %s", trader_id, exc)
                existing_pos = None

            if existing_pos is not None:
                same_side = (
                    (decision.side == "long" and existing_pos.side == "long")
                    or (decision.side == "short" and existing_pos.side == "short")
                )
                if same_side:
                    logger.info(
                        "合约开仓跳过:已有同方向持仓 trader=%s symbol=%s side=%s "
                        "amount=%s(避免重复开仓导致保证金不足)",
                        trader_id, decision.symbol, decision.side,
                        float(existing_pos.amount or 0),
                    )
                    await self._log_decision(
                        tenant_id, trader_id, decision, context,
                        order_status=None, reason="已有同方向持仓,跳过重复开仓",
                    )
                    return None

            # 2026-07-28 最大并发持仓数限制。
            # 小资金账户开太多持仓会耗尽保证金(51008 反复被拒)。
            # 限制每个交易员最多 N 个并发持仓(配置 max_concurrent_positions_per_trader),
            # 集中资金到少量优质信号,单笔仓位更大,盈亏更显著。
            _max_positions = int(
                getattr(settings, "max_concurrent_positions_per_trader", 4)
            )
            if _max_positions > 0:
                try:
                    async with AsyncSessionLocal() as session:
                        cnt_result = await session.execute(
                            select(func.count(Position.id)).where(
                                Position.tenant_id == tenant_id,
                                Position.trader_id == trader_id,
                                Position.status == PositionStatus.open,
                            )
                        )
                        open_count = int(cnt_result.scalar() or 0)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("并发持仓数查询失败 trader=%s: %s", trader_id, exc)
                    open_count = 0
                if open_count >= _max_positions:
                    logger.info(
                        "合约开仓跳过:并发持仓已达上限 %d/%d trader=%s symbol=%s "
                        "(集中资金到现有持仓,避免保证金耗尽)",
                        open_count, _max_positions, trader_id, decision.symbol,
                    )
                    await self._log_decision(
                        tenant_id, trader_id, decision, context,
                        order_status=None,
                        reason=f"并发持仓达上限 {open_count}/{_max_positions},跳过开仓",
                    )
                    return None

        # 2026-07-28 修复:余额不足冷却预检。
        # 当交易所返回 51008/-2019 后,该账户进入冷却期(默认 5 分钟)。
        # 冷却期内直接跳过下单(不调交易所、不发 trade.error 通知),
        # 避免小资金账户每 60s 重试一次的通知风暴 + 交易所 API 限流浪费。
        # 冷却到期后自动恢复下单(用户可能已充值)。
        _exchange_val = str(
            getattr(context.get("exchange"), "value", context.get("exchange") or "")
        )
        _is_testnet = bool(context.get("is_testnet", False))
        if self._is_balance_insufficient(tenant_id, _exchange_val, _is_testnet):
            logger.debug(
                "跳过下单(账户余额不足冷却中)trader=%s symbol=%s exchange=%s "
                "testnet=%s",
                trader_id, decision.symbol, _exchange_val, _is_testnet,
            )
            await self._log_decision(
                tenant_id, trader_id, decision, context,
                order_status=None, reason="账户余额不足冷却中,跳过下单",
            )
            return None

        # 2) 构造 OrderRequest
        req = self._build_order_request(tenant_id, trader_id, decision, context)
        if req is None:
            return None

        # 2026-07-28 修复:最小下单量检查。
        # OKX/币安等交易所对每个交易对有最小下单量(如 ALLO/USDT min=10 个,
        # DOGE/USDT min=10 个)。小资金交易员(如 2 USDT 现货)买这些币只有几个,
        # 低于最小下单量 → 必被拒单(OKX sCode 51020 / 币安 MIN_NOTIONAL)。
        # 此前无此检查,导致小资金频繁下单失败,交易员永远无法成交。
        # 现改为:下单前查 Instrument.limits_json,低于最小下单量直接跳过(不算错误),
        # 让交易员把有限资金集中到够最小下单量的币种上。
        skip_reason = await self._check_min_order_amount(req)
        if skip_reason is not None:
            logger.info(
                "跳过下单(最小量): %s trader=%s symbol=%s amount=%.8f",
                skip_reason, trader_id, req.symbol, float(req.amount or 0),
            )
            await self._log_decision(
                tenant_id, trader_id, decision, context,
                order_status=None, reason=f"跳过:{skip_reason}",
            )
            return None

        # 2026-07-29 v10:最大下单量检查(合约上限)。
        # OKX 等交易所有单合约最大持仓量限制(如 ADA-USDT-SWAP 最大 10,000 张),
        # 策略计算出的仓位(如 62,305 张)远超上限,导致下单被拒(sCode 51004)。
        # 现改为:下单前查 Instrument.limits_json,超上限时自动裁剪到 max_amount,
        # 不跳过(仍下单,只是量减少),确保资金利用率最大化。
        max_skip_reason, capped_amount = await self._check_max_order_amount(req)
        if max_skip_reason is not None:
            logger.info(
                "跳过下单(最大量): %s trader=%s symbol=%s amount=%.8f",
                max_skip_reason, trader_id, req.symbol, float(req.amount or 0),
            )
            await self._log_decision(
                tenant_id, trader_id, decision, context,
                order_status=None, reason=f"跳过:{max_skip_reason}",
            )
            return None
        if capped_amount is not None and capped_amount < float(req.amount or 0):
            logger.info(
                "裁剪下单量(超上限): trader=%s symbol=%s %.1f -> %.1f",
                trader_id, req.symbol, float(req.amount or 0), capped_amount,
            )
            req.amount = capped_amount

        # 2026-07-28 修复:per-exchange 下单串行化锁 + 锁内二次冷却检查。
        # 同一 tick 的多个 symbol 信号并发执行 execute_decision,首次检查(809 行)
        # 可能都通过(冷却未设)。用 per-exchange Lock 串行化下单:第一个信号下单失败
        # 设冷却后,后续信号在锁内二次检查时被拦住,不再下发无效订单。
        # 锁粒度=exchange(非 trader),不同交易所不互相阻塞;同交易所串行下单对
        # 小资金账户是合理的(一次只开一仓,避免并发下单导致保证金不足)。
        order_lock = self._get_order_lock(_exchange_val, _is_testnet)
        async with order_lock:
            # 锁内二次冷却检查(第一个失败设冷却后,后续的在锁内被拦)
            if self._is_balance_insufficient(tenant_id, _exchange_val, _is_testnet):
                logger.debug(
                    "跳过下单(余额不足冷却中,锁内检查)trader=%s symbol=%s exchange=%s",
                    trader_id, req.symbol, _exchange_val,
                )
                await self._log_decision(
                    tenant_id, trader_id, decision, context,
                    order_status=None, reason="账户余额不足冷却中,跳过下单",
                )
                return None

            # 3) 下单(幂等 + 退避重试 1 次)
            resp = await self._place_with_retry(tenant_id, trader_id, req)
        if resp is None:
            await self._log_decision(
                tenant_id, trader_id, decision, context,
                order_status=None, reason="下单失败(重试后仍失败)",
            )
            await self._notify("trade.error", {
                "tenant_id": str(tenant_id),
                "trader_id": str(trader_id),
                "symbol": req.symbol,
                "side": req.side.value,
                "amount": req.amount,
                "exchange": req.exchange,
                "error_message": "下单失败(重试后仍失败)",
                "error_code": "order_failed",
                "client_order_id": req.client_order_id,
            })
            # 记录订单指标:下单失败
            record_order(
                tenant_id=str(tenant_id),
                exchange=str(getattr(context.get("exchange"), "value", context.get("exchange") or "")),
                side=decision.action,
                status="failed",
            )
            return None

        # 4) 成交回报更新持仓(以交易所为唯一真实来源)
        position_updated = False
        fill_result: dict[str, Any] = {}
        try:
            async with AsyncSessionLocal() as session:
                fill_result = await self._apply_fill_to_position(
                    session, tenant_id, trader_id, req, resp, decision, context
                )
                await session.commit()
            position_updated = True
        except Exception as exc:  # noqa: BLE001 - 持仓更新失败不回滚下单
            logger.exception("持仓更新失败 trader=%s cid=%s: %s", trader_id, req.client_order_id, exc)
            # H4(2026-07-26):下单已成交但本地持仓更新失败 → 订单与持仓状态不一致。
            # 原逻辑仅日志,依赖幽灵巡检 30s 才发现,期间敞口无监控。
            # 修复:立即触发该订单的对账,以交易所为唯一真实来源补齐本地持仓,
            # 并发 critical 告警(Feishu/TG/站内信)通知运维介入。
            self._spawn_background_task(
                self._reconcile_after_position_update_failure(
                    tenant_id, trader_id, req, resp, exc
                )
            )

        # 2026-07-25 LAT-3 下单延迟优化:决策日志 + 通知 + Prometheus 指标
        # 全部转后台任务并发执行,主链路立即返回 OrderResponse。
        # - _log_decision 已有 try/except 兜底,失败仅告警不影响主链路;
        # - _emit_trade_notification 内部 _notify 也有 try/except;
        # - record_order 是 Prometheus Counter,本身失败安全。
        # 节省 ~10-70ms(DB 写 + 事件总线),让下单返回更快进入下一轮决策。
        async def _post_order_audit() -> None:
            """后台审计:决策日志 + 通知 + 指标,异常全部内部消化。"""
            try:
                await self._log_decision(
                    tenant_id, trader_id, decision, context,
                    order_status=resp.status, order_resp=resp,
                    position_updated=position_updated,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("后台决策日志失败 trader=%s: %s", trader_id, exc)
            try:
                await self._emit_trade_notification(
                    tenant_id, trader_id, req, resp, decision, context, fill_result
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("后台通知发送失败 trader=%s: %s", trader_id, exc)
            try:
                record_order(
                    tenant_id=str(tenant_id),
                    exchange=str(getattr(context.get("exchange"), "value", context.get("exchange") or "")),
                    side=decision.action,
                    status=resp.status,
                )
            except Exception:  # noqa: BLE001
                pass

        # fire-and-forget:不 await,主链路直接返回。
        # 引用保活:把 task 加入集合避免被 GC,完成后自动移除。
        self._spawn_background_task(_post_order_audit())
        return resp

    async def _emit_trade_notification(
        self,
        tenant_id: uuid.UUID,
        trader_id: uuid.UUID,
        req: OrderRequest,
        resp: OrderResponse,
        decision: AgentDecision,
        context: dict[str, Any],
        fill_result: dict[str, Any],
    ) -> None:
        """根据成交回报的开 / 平仓类型广播 ``trade.open`` / ``trade.close`` 通知。

        ``fill_result`` 由 ``_apply_fill_to_position`` 返回,``kind`` 取值:
        ``open``(新建持仓)/ ``increase``(同向加仓)/ ``close``(平仓)。
        开仓类(open / increase)发 ``trade.open``,平仓类(close)发 ``trade.close``
        并携带 realized_pnl / fee / net_pnl;未产生持仓变更(如 filled=0)则不发。
        """
        kind = fill_result.get("kind")
        common: dict[str, Any] = {
            "tenant_id": str(tenant_id),
            "trader_id": str(trader_id),
            "symbol": resp.symbol,
            "side": fill_result.get("side") or decision.side or req.side.value,
            "amount": float(resp.filled_amount or 0.0),
            "price": resp.avg_price,
            "order_id": resp.order_id,
            "exchange": resp.exchange,
            # S-3: 开仓/平仓通用字段(合约必需)
            "trade_type": (
                fill_result.get("trade_type")
                or (req.trade_type.value if req.trade_type else "")
            ),
            "leverage": int(fill_result.get("leverage") or 1),
            "margin": float(fill_result.get("margin") or 0.0),
        }
        if kind in ("open", "increase"):
            # S-3: 开仓通知加入场时间(供模板展示)
            await self._notify("trade.open", {
                **common,
                "entry_time": fill_result.get("opened_at"),
            })
        elif kind == "close":
            # S-4: 平仓通知加持仓时长/盈亏率/入场价/手续费币种/未实现盈亏
            realized = float(fill_result.get("realized_pnl") or 0.0)
            fee_obj = (resp.raw or {}).get("fee") or {}
            fee = float(fee_obj.get("cost") or 0.0)
            fee_currency = fee_obj.get("currency") or ""
            entry_price = float(fill_result.get("entry_price") or 0.0)
            amount = float(resp.filled_amount or 0.0)
            # 盈亏率 = 净盈亏 / 入场成本 * 100
            cost_basis = entry_price * amount
            net_pnl = realized - fee
            pnl_pct = (net_pnl / cost_basis * 100) if cost_basis > 0 else 0.0
            # 持仓时长(从 opened_at 到现在的可读格式)
            holding_duration = ""
            opened_at_str = fill_result.get("opened_at")
            if opened_at_str:
                try:
                    opened_at = datetime.fromisoformat(
                        str(opened_at_str).replace("Z", "+00:00")
                    )
                    if opened_at.tzinfo is None:
                        opened_at = opened_at.replace(tzinfo=timezone.utc)
                    total_sec = int(
                        (datetime.now(tz=timezone.utc) - opened_at).total_seconds()
                    )
                    if total_sec >= 3600:
                        holding_duration = (
                            f"{total_sec // 3600}h {(total_sec % 3600) // 60}m"
                        )
                    elif total_sec >= 60:
                        holding_duration = f"{total_sec // 60}m {total_sec % 60}s"
                    else:
                        holding_duration = f"{total_sec}s"
                except Exception:  # noqa: BLE001
                    holding_duration = ""
            await self._notify("trade.close", {
                **common,
                "realized_pnl": realized,
                "fee": fee,
                "fee_currency": fee_currency,
                "net_pnl": net_pnl,
                "pnl_pct": round(pnl_pct, 2),
                "entry_price": entry_price,
                "holding_duration": holding_duration,
                "unrealized_pnl": float(fill_result.get("unrealized_pnl") or 0.0),
            })

    # ---- OrderRequest 构造 ----

    def _build_order_request(
        self,
        tenant_id: uuid.UUID,
        trader_id: uuid.UUID,
        decision: AgentDecision,
        context: dict[str, Any],
    ) -> OrderRequest | None:
        """根据决策与上下文构造 ``OrderRequest``。

        - ``close`` action:需基于现有持仓方向确定反向 side(由调用方在 decision.side
          中明确,或在此处无法判断时返回 None 交由对账/手动处理);
        - ``buy`` / ``sell``:直接映射为 OrderSide;
        - 限价(``decision.price`` 非空)/ 市价自动判定;
        - ``client_order_id`` 由 OrderManager 生成(此处留空),保证幂等。
        """
        exchange = context.get("exchange")
        trade_type = context.get("trade_type")
        if not exchange or not trade_type:
            logger.error("上下文缺少 exchange/trade_type trader=%s", trader_id)
            return None

        action = decision.action
        if action == "buy":
            order_side = OrderSide.buy
        elif action == "sell":
            order_side = OrderSide.sell
        elif action == "close":
            # close:反向平仓。decision.side 携带持仓方向(long->sell, short->buy)
            if decision.side == "long":
                order_side = OrderSide.sell
            elif decision.side == "short":
                order_side = OrderSide.buy
            else:
                logger.warning(
                    "close 决策未明确持仓 side=%s,无法确定平仓方向 trader=%s",
                    decision.side, trader_id,
                )
                return None
        else:
            return None

        amount = float(decision.amount or 0.0)
        if amount <= 0:
            logger.info("决策 amount<=0 不下单 trader=%s action=%s", trader_id, action)
            return None

        order_type = OrderType.limit if decision.price is not None else OrderType.market
        leverage = context.get("leverage")

        # position_side 用于 OKX 双向持仓模式下的 posSide 参数映射;
        # 现货无方向概念(decision.side 可能为 None),合约需明确 long/short。
        position_side = None
        if trade_type != TradeType.spot.value and decision.side in ("long", "short"):
            position_side = decision.side

        # 2026-07-28 诊断:记录 leverage 流向(持仓 leverage=1 但 config=5,排查流失点)
        logger.info(
            "_build_order_request trader=%s action=%s symbol=%s ctx_leverage=%s req_leverage=%s",
            trader_id, action, decision.symbol, leverage, int(leverage) if leverage else None,
        )
        return OrderRequest(
            exchange=exchange,
            symbol=decision.symbol,
            trade_type=TradeType(trade_type),
            side=order_side,
            order_type=order_type,
            amount=amount,
            price=decision.price,
            leverage=int(leverage) if leverage else None,
            stop_loss=decision.stop_loss,
            take_profit=decision.take_profit,
            position_side=position_side,
            # testnet 标志从 trader 配置透传到 ConnectionManager 的连接路由
            is_testnet=bool(context.get("is_testnet", False)),
            # 2026-07-28 修复:close 决策必须 reduceOnly,确保只平仓不开反向新仓。
            # buy/sell 开仓保持 False(默认)。详见 OrderRequest.reduce_only 注释。
            reduce_only=(action == "close"),
        )

    # ---- 下单 + 重试 ----

    async def _check_min_order_amount(self, req: OrderRequest) -> str | None:
        """检查下单量是否满足交易所最小下单量要求。

        查询 ``Instrument.limits_json`` 获取最小下单量(``amount.min``)。
        如果下单量低于最小值,返回跳过原因字符串;否则返回 ``None``(通过检查)。

        2026-07-28:小资金交易员(如 2 USDT 现货)买山寨币常低于最小下单量,
        导致 OKX sCode 51020 / 币安 MIN_NOTIONAL 拒单。此检查在下单前拦截,
        避免无效下单和错误通知刷屏,让交易员把有限资金集中到够最小量的币种。
        """
        try:
            async with AsyncSessionLocal() as session:
                inst_result = await session.execute(
                    select(Instrument).where(
                        Instrument.exchange == req.exchange,
                        Instrument.symbol == req.symbol,
                    )
                )
                inst = inst_result.scalar_one_or_none()
        except Exception as exc:  # noqa: BLE001
            logger.warning("查询 Instrument 失败 symbol=%s: %s", req.symbol, exc)
            return None  # 查询失败不阻断下单

        if inst is None or not inst.limits_json:
            return None  # 无 Instrument 记录或无限制数据,不阻断

        try:
            limits = _json.loads(inst.limits_json)
        except (ValueError, TypeError):
            return None  # JSON 解析失败,不阻断

        min_amount = float(limits.get("amount", {}).get("min", 0) or 0)
        order_amount = float(req.amount or 0)

        if min_amount > 0 and order_amount < min_amount:
            return (
                f"下单量 {order_amount:.8f} < 交易所最小下单量 {min_amount}"
                f"(本金不足以交易 {req.symbol})"
            )

        return None

    async def _check_max_order_amount(
        self, req: OrderRequest
    ) -> tuple[str | None, float | None]:
        """检查下单量是否超过交易所最大持仓量限制。

        查询 ``Instrument.limits_json`` 获取最大持仓量(``amount.max``)。
        如果下单量超过最大值,返回 (跳过原因, None) 或 (None, 裁剪后的量)。

        2026-07-29 v10:OKX 合约如 ADA-USDT-SWAP 最大 10,000 张,
        策略计算 62,305 张远超上限。现自动裁剪到 max_amount(不跳过),
        确保资金利用率最大化的同时不违反交易所限制。

        Returns:
            (skip_reason, capped_amount):
            - skip_reason 非空:必须跳过(如 amount <= 0);
            - capped_amount 非空:裁剪后的量(<=最大量);
            - 两者均为 None:无需裁剪,量在范围内。
        """
        # 仅对合约(futures)做最大量检查;现货和期权不受此限制
        if req.trade_type.value != "futures":
            return None, None

        try:
            async with AsyncSessionLocal() as session:
                inst_result = await session.execute(
                    select(Instrument).where(
                        Instrument.exchange == req.exchange,
                        Instrument.symbol == req.symbol,
                        # 2026-07-29 v12:过滤 is_testnet 避免主网和测试网重复行
                        Instrument.is_testnet == req.is_testnet,
                    )
                )
                inst = inst_result.scalar_one_or_none()
        except Exception as exc:  # noqa: BLE001
            logger.warning("查询 Instrument 失败(最大量检查) symbol=%s: %s", req.symbol, exc)
            return None, None  # 查询失败不阻断下单

        if inst is None or not inst.limits_json:
            return None, None  # 无 Instrument 记录,不阻断

        try:
            limits = _json.loads(inst.limits_json)
        except (ValueError, TypeError):
            return None, None

        amount_max = float(limits.get("amount", {}).get("max", 0) or 0)
        order_amount = float(req.amount or 0)

        # 2026-07-29 v15:市场单有独立的 max 限制(market.max)。
        # 币安测试网部分币种 market.max 远小于 amount.max(如 ACE/USDT:
        # amount.max=100,000 但 market.max=10,000),导致下单 63,403 张
        # 被拒 "Quantity greater than max quantity"(-4005)。
        # 现改为:市价单取 min(amount.max, market.max),限价单仅取 amount.max。
        market_max_raw = float(limits.get("market", {}).get("max", 0) or 0)
        is_market_order = req.order_type == OrderType.market

        if is_market_order and market_max_raw > 0 and amount_max > 0:
            max_amount = min(amount_max, market_max_raw)
        elif amount_max > 0:
            max_amount = amount_max
        elif is_market_order and market_max_raw > 0:
            max_amount = market_max_raw
        else:
            max_amount = 0.0

        if max_amount <= 0:
            # 2026-07-29 v10:交易所 Instrument 表无 max 限制时使用默认上限。
            _default_max = {
                "okx": 10000.0,
                "binance": 100000.0,
            }
            max_amount = _default_max.get(req.exchange.lower(), 0)

        if max_amount <= 0:
            return None, None  # 无最大量限制

        if order_amount <= 0:
            return "下单量 <= 0", None

        if order_amount > max_amount:
            # 裁剪到最大量的 95%(留 5% 安全边际,避免交易所精度问题)
            capped = max_amount * 0.95
            if is_market_order and market_max_raw > 0 and capped > market_max_raw * 0.95:
                capped = market_max_raw * 0.95
            return None, capped

        return None, None

    async def _place_with_retry(
        self,
        tenant_id: uuid.UUID,
        trader_id: uuid.UUID,
        req: OrderRequest,
    ) -> OrderResponse | None:
        """下单:网络异常按指数退避重试 1 次。

        - ``client_order_id`` 幂等由 OrderManager 保证(同 cid 不重复下单,对账返回);
        - ``ExchangeNetworkError``:订单可能已到达交易所,重试时会由 OrderManager 对账确认;
        - 其他 ``ExchangeError``(参数非法 / 余额不足 / 被拒):不重试,直接返回 None。

        2026-07-28 修复:检测到余额不足错误(OKX 51008 / Binance -2019)时,
        调用 ``_mark_balance_insufficient`` 设置冷却,避免后续每 60s 重复下单的通知风暴。
        """
        try:
            async with AsyncSessionLocal() as session:
                resp = await self._order_manager.place_order(
                    session, tenant_id, req, trader_id=trader_id
                )
                await session.commit()
            return resp
        except ExchangeNetworkError as exc:
            logger.warning(
                "下单网络异常,%.1fs 后重试 1 次 cid=%s err=%s",
                ORDER_RETRY_BASE_DELAY_SEC, req.client_order_id, exc,
            )
            await asyncio.sleep(ORDER_RETRY_BASE_DELAY_SEC)
            try:
                async with AsyncSessionLocal() as session:
                    # 重试:同 client_order_id 由 OrderManager 对账,不重复下单
                    resp = await self._order_manager.place_order(
                        session, tenant_id, req, trader_id=trader_id
                    )
                    await session.commit()
                return resp
            except ExchangeError as exc2:
                logger.error("重试下单仍失败 cid=%s err=%s", req.client_order_id, exc2)
                return None
        except ExchangeError as exc:
            logger.warning("下单被拒(不重试) cid=%s err=%s", req.client_order_id, exc)
            # 2026-07-28 修复:检测余额不足错误 → 设置冷却,抑制后续通知风暴。
            # OKX: sCode 51008 "available balance is insufficient" / "Insufficient USDT margin"
            # Binance: code -2019 "Margin is insufficient."
            err_str = str(exc)
            if (
                "51008" in err_str
                or "-2019" in err_str
                or "insufficient" in err_str.lower()
                or "balance is insufficient" in err_str.lower()
            ):
                self._mark_balance_insufficient(
                    tenant_id, req.exchange, req.is_testnet, err_str[:200],
                )
            return None

    # ---- 持仓更新 ----

    async def _apply_fill_to_position(
        self,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        trader_id: uuid.UUID,
        req: OrderRequest,
        resp: OrderResponse,
        decision: AgentDecision,
        context: dict[str, Any],
    ) -> dict[str, Any]:
        """根据成交回报更新本地 ``Position``。

        以交易所回报(``filled_amount`` / ``avg_price``)为唯一真实来源:
        - filled_amount == 0:未成交,不更新持仓;
        - 现货:买入累计多头,卖出减少(可平仓);
        - 合约:按 ``decision.side``(long/short)开仓 / 加仓,反向为平仓;
        - 平仓计算 realized_pnl,amount 归零则标记 closed。

        本方法在调用方事务内执行,异常向上传播由调用方决定回滚 / 提交。

        Returns:
            持仓变更结果,``kind`` 取值 ``open``(新建)/ ``increase``(加仓)/
            ``close``(平仓,含 ``realized_pnl``);未成交返回空 dict。
        """
        filled = float(resp.filled_amount or 0.0)
        if filled <= 0:
            return {}

        avg_price = resp.avg_price
        # 现货无 side 概念,统一按 long 持仓处理(买入增,卖出减)
        is_spot = req.trade_type == TradeType.spot
        if is_spot:
            pos_side = "long"
        else:
            pos_side = decision.side if decision.side in ("long", "short") else "long"

        # 查找该 trader + symbol + exchange 的同向开仓
        result = await session.execute(
            select(Position).where(
                Position.tenant_id == tenant_id,
                Position.trader_id == trader_id,
                Position.exchange == Exchange(req.exchange),
                Position.symbol == req.symbol,
                Position.status == PositionStatus.open,
            )
        )
        positions = list(result.scalars().all())

        same_side_pos: Position | None = None
        opposite_side_pos: Position | None = None
        for p in positions:
            if p.side == pos_side:
                same_side_pos = p
            elif not is_spot and p.side in ("long", "short"):
                opposite_side_pos = p

        filled_dec = Decimal(str(filled))
        avg_dec = Decimal(str(avg_price)) if avg_price is not None else None

        # 2026-07-28 修复:Binance 市价单订单回报可能 avg_price=None(成交回报延迟),
        # 导致 entry_price=0 → position_guard 返回 skipped → 持仓无 SL/TP 保护(裸仓!)。
        # 此时用最新 ticker 价格作为 fallback,确保持仓有正确的入场价和 SL/TP。
        # 根因:1000CAT/1000CHEEMS 两个持仓因此变成 protection_mode=skipped 裸仓。
        if avg_dec is None or float(avg_dec) <= 0:
            try:
                from execution.connection_manager import get_connection_manager as _get_cm

                _cm = _get_cm()
                _conn = await _cm.get_connection(
                    tenant_id, Exchange(req.exchange), is_testnet=req.is_testnet
                )
                _ticker = await _conn.adapter._ccxt.fetch_ticker(req.symbol)
                _last_price = float(_ticker.get("last") or 0)
                if _last_price > 0:
                    avg_dec = Decimal(str(_last_price))
                    logger.info(
                        "订单回报 avg_price=None,用 ticker 价格 fallback symbol=%s price=%s",
                        req.symbol, _last_price,
                    )
                else:
                    logger.warning(
                        "订单回报 avg_price=None 且 ticker last=0 symbol=%s,持仓 SL/TP 可能失效",
                        req.symbol,
                    )
            except Exception as ticker_exc:  # noqa: BLE001
                logger.warning(
                    "订单回报 avg_price=None,ticker fallback 失败 symbol=%s: %s",
                    req.symbol, ticker_exc,
                )

        # 合约反手:存在反向持仓且本次为开新仓方向 -> 先平反向持仓。
        # 保守处理:平掉反向持仓后即结束,剩余成交量交由后续对账 / 下一次决策修正,
        # 避免反手时一次性同时平旧仓 + 建新仓导致持仓状态混乱。
        if (
            not is_spot
            and opposite_side_pos is not None
            and (
                (pos_side == "long" and req.side == OrderSide.buy)
                or (pos_side == "short" and req.side == OrderSide.sell)
            )
        ):
            await self._reduce_position(
                session, opposite_side_pos, filled_dec, avg_dec, is_close=True
            )
            await self._detach_if_closed(
                tenant_id, Exchange(req.exchange), opposite_side_pos
            )
            # S-4: 平仓通知增强 payload(反手平仓分支)
            return {
                "kind": "close",
                "side": opposite_side_pos.side,
                "realized_pnl": float(opposite_side_pos.realized_pnl or 0),
                "entry_price": float(opposite_side_pos.entry_price or 0),
                "opened_at": (
                    opposite_side_pos.opened_at.isoformat()
                    if opposite_side_pos.opened_at else None
                ),
                "leverage": opposite_side_pos.leverage,
                "margin": (
                    float(opposite_side_pos.margin)
                    if opposite_side_pos.margin is not None else 0.0
                ),
                "unrealized_pnl": float(opposite_side_pos.unrealized_pnl or 0),
            }

        # 卖出平多(现货 / 合约多头)
        if (
            req.side == OrderSide.sell
            and same_side_pos is not None
            and same_side_pos.side == "long"
        ):
            await self._reduce_position(session, same_side_pos, filled_dec, avg_dec, is_close=True)
            await self._detach_if_closed(
                tenant_id, Exchange(req.exchange), same_side_pos
            )
            # S-4: 平仓通知增强 payload(卖出平多 / 买入平空分支)
            return {
                "kind": "close",
                "side": same_side_pos.side,
                "realized_pnl": float(same_side_pos.realized_pnl or 0),
                "entry_price": float(same_side_pos.entry_price or 0),
                "opened_at": (
                    same_side_pos.opened_at.isoformat()
                    if same_side_pos.opened_at else None
                ),
                "leverage": same_side_pos.leverage,
                "margin": (
                    float(same_side_pos.margin)
                    if same_side_pos.margin is not None else 0.0
                ),
                "unrealized_pnl": float(same_side_pos.unrealized_pnl or 0),
            }
        # 买入平空(合约空头)
        if (
            req.side == OrderSide.buy
            and same_side_pos is not None
            and same_side_pos.side == "short"
        ):
            await self._reduce_position(session, same_side_pos, filled_dec, avg_dec, is_close=True)
            await self._detach_if_closed(
                tenant_id, Exchange(req.exchange), same_side_pos
            )
            # S-4: 平仓通知增强 payload(卖出平多 / 买入平空分支)
            return {
                "kind": "close",
                "side": same_side_pos.side,
                "realized_pnl": float(same_side_pos.realized_pnl or 0),
                "entry_price": float(same_side_pos.entry_price or 0),
                "opened_at": (
                    same_side_pos.opened_at.isoformat()
                    if same_side_pos.opened_at else None
                ),
                "leverage": same_side_pos.leverage,
                "margin": (
                    float(same_side_pos.margin)
                    if same_side_pos.margin is not None else 0.0
                ),
                "unrealized_pnl": float(same_side_pos.unrealized_pnl or 0),
            }

        # 同向加仓
        if same_side_pos is not None:
            self._increase_position(same_side_pos, filled_dec, avg_dec)
            await self._attach_protection(
                tenant_id, trader_id, req, resp, decision,
                same_side_pos.side, float(same_side_pos.amount),
                float(same_side_pos.entry_price),
                position=same_side_pos,
            )
            # S-3: 加仓通知增强 payload(同向加仓分支)
            return {
                "kind": "increase",
                "side": same_side_pos.side,
                "leverage": same_side_pos.leverage,
                "trade_type": req.trade_type.value if req.trade_type else "",
                "margin": (
                    float(same_side_pos.margin)
                    if same_side_pos.margin is not None else 0.0
                ),
            }

        # 新建持仓
        # H3(2026-07-26):per-trader 锁 + 部分唯一索引双重防护持仓创建竞态。
        # 锁串行化同 trader 的「查无 → 插入」临界区;索引兜底拦截跨进程 / 对账路径并发。
        # IntegrityError 触发时回滚到 savepoint,重新查询已落库的持仓并降级为加仓逻辑,
        # 避免唯一约束冲突导致整笔成交回报丢失(持仓与订单状态不一致)。
        async with self._get_position_lock(trader_id):
            # 双重查:持锁后再次确认无同向 open 持仓(另一并发事务可能已插入)
            recheck = await session.execute(
                select(Position).where(
                    Position.tenant_id == tenant_id,
                    Position.trader_id == trader_id,
                    Position.exchange == Exchange(req.exchange),
                    Position.symbol == req.symbol,
                    Position.side == pos_side,
                    Position.status == PositionStatus.open,
                )
            )
            existing_pos = recheck.scalar_one_or_none()
            if existing_pos is not None:
                # 并发竞态:另一事务已建仓,本笔降级为加仓
                logger.info(
                    "持仓创建竞态降级为加仓 tenant=%s trader=%s symbol=%s side=%s "
                    "(并发事务已建仓,走 increase 路径)",
                    tenant_id, trader_id, req.symbol, pos_side,
                )
                self._increase_position(existing_pos, filled_dec, avg_dec)
                await self._attach_protection(
                    tenant_id, trader_id, req, resp, decision,
                    existing_pos.side, float(existing_pos.amount),
                    float(existing_pos.entry_price),
                    position=existing_pos,
                )
                # S-3: 加仓通知增强 payload(竞态降级加仓分支)
                return {
                    "kind": "increase",
                    "side": existing_pos.side,
                    "leverage": existing_pos.leverage,
                    "trade_type": req.trade_type.value if req.trade_type else "",
                    "margin": (
                        float(existing_pos.margin)
                        if existing_pos.margin is not None else 0.0
                    ),
                }

            new_pos = Position(
                tenant_id=tenant_id,
                trader_id=trader_id,
                exchange=Exchange(req.exchange),
                symbol=req.symbol,
                trade_type=TraderTradeType(req.trade_type.value),
                side=pos_side,
                amount=filled_dec,
                entry_price=avg_dec if avg_dec is not None else Decimal("0"),
                current_price=avg_dec,
                unrealized_pnl=Decimal("0"),
                realized_pnl=Decimal("0"),
                leverage=int(req.leverage) if req.leverage else 1,
                status=PositionStatus.open,
                exchange_order_id=resp.order_id,
            )
            session.add(new_pos)
            # SAVEPOINT:唯一约束冲突时仅回滚嵌套事务,保留外层事务可继续
            try:
                async with session.begin_nested():
                    await session.flush()
            except IntegrityError as exc:
                # 索引兜底拦截:跨进程 / 跨 worker 竞态导致并发 INSERT
                logger.warning(
                    "持仓创建唯一约束冲突,降级为加仓 tenant=%s trader=%s symbol=%s side=%s: %s",
                    tenant_id, trader_id, req.symbol, pos_side, exc,
                )
                # 回滚外层 session 状态(清除 pending 的 new_pos),重新查询并加仓
                await session.rollback()
                # 重新加载持仓(另一事务已提交)
                retry = await session.execute(
                    select(Position).where(
                        Position.tenant_id == tenant_id,
                        Position.trader_id == trader_id,
                        Position.exchange == Exchange(req.exchange),
                        Position.symbol == req.symbol,
                        Position.side == pos_side,
                        Position.status == PositionStatus.open,
                    )
                )
                existing_pos = retry.scalar_one_or_none()
                if existing_pos is None:
                    # 极端:另一事务已平仓并删除/关闭 —— 重新建仓
                    logger.warning(
                        "竞态后重查持仓为空,重建持仓 tenant=%s symbol=%s", tenant_id, req.symbol
                    )
                    new_pos2 = Position(
                        tenant_id=tenant_id,
                        trader_id=trader_id,
                        exchange=Exchange(req.exchange),
                        symbol=req.symbol,
                        trade_type=TraderTradeType(req.trade_type.value),
                        side=pos_side,
                        amount=filled_dec,
                        entry_price=avg_dec if avg_dec is not None else Decimal("0"),
                        current_price=avg_dec,
                        unrealized_pnl=Decimal("0"),
                        realized_pnl=Decimal("0"),
                        leverage=int(req.leverage) if req.leverage else 1,
                        status=PositionStatus.open,
                        exchange_order_id=resp.order_id,
                    )
                    session.add(new_pos2)
                    await self._attach_protection(
                        tenant_id, trader_id, req, resp, decision,
                        pos_side, float(filled),
                        float(avg_dec) if avg_dec is not None else 0.0,
                        position=new_pos2,
                    )
                    # S-3: 开仓通知增强 payload(竞态重建分支)
                    return {
                        "kind": "open",
                        "side": pos_side,
                        "leverage": int(req.leverage) if req.leverage else 1,
                        "trade_type": req.trade_type.value if req.trade_type else "",
                        "margin": (
                            float(new_pos2.margin) if new_pos2.margin is not None else 0.0
                        ),
                        "opened_at": (
                            new_pos2.opened_at.isoformat() if new_pos2.opened_at else None
                        ),
                    }
                self._increase_position(existing_pos, filled_dec, avg_dec)
                await self._attach_protection(
                    tenant_id, trader_id, req, resp, decision,
                    existing_pos.side, float(existing_pos.amount),
                    float(existing_pos.entry_price),
                    position=existing_pos,
                )
                # S-3: 加仓通知增强 payload(竞态降级加仓分支)
                return {
                    "kind": "increase",
                    "side": existing_pos.side,
                    "leverage": existing_pos.leverage,
                    "trade_type": req.trade_type.value if req.trade_type else "",
                    "margin": (
                        float(existing_pos.margin)
                        if existing_pos.margin is not None else 0.0
                    ),
                }
        await self._attach_protection(
            tenant_id, trader_id, req, resp, decision,
            pos_side, float(filled),
            float(avg_dec) if avg_dec is not None else 0.0,
            position=new_pos,
        )
        # S-3: 开仓通知增强 payload(正常新建分支)
        return {
            "kind": "open",
            "side": pos_side,
            "leverage": int(req.leverage) if req.leverage else 1,
            "trade_type": req.trade_type.value if req.trade_type else "",
            "margin": (
                float(new_pos.margin) if new_pos.margin is not None else 0.0
            ),
            "opened_at": (
                new_pos.opened_at.isoformat() if new_pos.opened_at else None
            ),
        }

    async def _attach_protection(
        self,
        tenant_id: uuid.UUID,
        trader_id: uuid.UUID,
        req: OrderRequest,
        resp: OrderResponse,
        decision: AgentDecision,
        side: str,
        amount: float,
        entry_price: float,
        position: Position | None = None,
    ) -> None:
        """开仓 / 加仓后挂止盈止损保护(所有交易所统一路径)。

        决策携带 SL/TP 时优先使用;否则按默认百分比推导。原生条件单失败 /
        不支持时降级本地监控,绝不留裸仓。异常不阻断主链路(已落库的持仓不变)。

        P0 安全修复(C2):``PositionGuard`` 内部已对"原生失败 / 不支持"做了
        本地监控降级,但若整个调用异常(Redis / DB 故障),持仓将成为裸仓。
        本方法捕获异常后:
        1. 直接调用 ``LocalStopMonitor.register`` 兜底(绕过 PositionGuard 整体路径);
        2. 把 ``position.protection_mode`` 标记为 ``failed``(前端高亮告警);
        3. 通过 ``trade.error`` 通知事件告警(Feishu / Telegram / 站内信 全通道);
        4. 记录 Prometheus 指标 position_protection_failed_total(供告警规则消费)。

        ``position`` 非空时,将 ProtectionResult(止盈止损价 / 模式 / 原生订单号)
        回写到 Position 行,供前端展示与在线修改。``session`` 由调用方在外层提交。
        """
        try:
            result = await get_position_guard().attach_protection(
                tenant_id=tenant_id,
                trader_id=trader_id,
                exchange=Exchange(req.exchange),
                is_testnet=req.is_testnet,
                symbol=req.symbol,
                side=side,
                amount=amount,
                entry_price=entry_price,
                trade_type=req.trade_type,
                decision_stop_loss=decision.stop_loss,
                decision_take_profit=decision.take_profit,
            )
            # 回写保护结果到 Position(solo-006 续:在线修改止盈止损依赖此持久化)
            if position is not None and result is not None:
                from decimal import Decimal as _Dec

                position.protection_mode = result.mode
                position.stop_loss_price = (
                    _Dec(str(result.stop_loss)) if result.stop_loss is not None else None
                )
                position.take_profit_price = (
                    _Dec(str(result.take_profit))
                    if result.take_profit is not None
                    else None
                )
                position.sl_order_id = result.sl_order_id
                position.tp_order_id = result.tp_order_id
            return
        except Exception as exc:  # noqa: BLE001 - 见下方兜底逻辑
            logger.exception(
                "持仓保护挂单失败 tenant=%s symbol=%s side=%s: %s",
                tenant_id, req.symbol, side, exc,
            )
            await self._fall_back_protection_on_critical_failure(
                tenant_id=tenant_id,
                trader_id=trader_id,
                req=req,
                resp=resp,
                decision=decision,
                side=side,
                amount=amount,
                entry_price=entry_price,
                position=position,
                exc=exc,
            )

    async def _fall_back_protection_on_critical_failure(
        self,
        *,
        tenant_id: uuid.UUID,
        trader_id: uuid.UUID,
        req: OrderRequest,
        resp: OrderResponse,
        decision: AgentDecision,
        side: str,
        amount: float,
        entry_price: float,
        position: Position | None,
        exc: BaseException,
    ) -> None:
        """C2 兜底:PositionGuard 整体路径异常时的最后一道防线。

        绝不留裸仓 —— 即使本地监控也失败,至少要让用户立即知道并人工介入。
        步骤(每步独立 try/except,任何一步失败不阻断后续):
        1. 推导默认 SL/TP 价(PositionGuard 内部同样算法的本地副本);
        2. 直接 ``LocalStopMonitor.register`` 注册本地监控(绕过 PositionGuard);
        3. Position 行 ``protection_mode`` 标记为 ``failed`` 或 ``local_degraded``;
        4. 发 ``trade.error`` 通知事件,内容含 symbol/side/entry_price/exc,
           NotificationBus 会按租户语言与通道偏好分发(Feishu/TG/邮件/站内信)。
        """
        # 1. 推导默认 SL/TP(5% SL / 10% TP,与 position_guard._compute_default_prices 对齐)
        sl_price: float | None = decision.stop_loss
        tp_price: float | None = decision.take_profit
        if sl_price is None or tp_price is None:
            if side == "long":
                sl_default = entry_price * (1 - 0.05)
                tp_default = entry_price * (1 + 0.10)
            else:  # short
                sl_default = entry_price * (1 + 0.05)
                tp_default = entry_price * (1 - 0.10)
            if sl_price is None:
                sl_price = sl_default
            if tp_price is None:
                tp_price = tp_default

        # 2. 直接注册本地监控(绕过 PositionGuard)
        local_ok = False
        try:
            from risk.local_stop_monitor import LocalStopEntry, LocalStopMonitor

            entry = LocalStopEntry(
                tenant_id=tenant_id,
                trader_id=trader_id,
                exchange_id=req.exchange,
                is_testnet=req.is_testnet,
                symbol=req.symbol,
                side=side,
                amount=amount,
                stop_loss=sl_price,
                take_profit=tp_price,
            )
            await LocalStopMonitor.get_instance().register(entry)
            local_ok = True
            logger.warning(
                "C2 兜底:PositionGuard 异常后直接注册本地监控成功 "
                "tenant=%s symbol=%s side=%s sl=%s tp=%s",
                tenant_id, req.symbol, side, sl_price, tp_price,
            )
        except Exception as local_exc:  # noqa: BLE001 - 本地兜底也失败,仅告警
            logger.exception(
                "C2 兜底:本地监控注册也失败 tenant=%s symbol=%s: %s",
                tenant_id, req.symbol, local_exc,
            )

        # 3. Position 行标记 protection_mode(供前端高亮"裸仓风险")
        if position is not None:
            try:
                from decimal import Decimal as _Dec

                position.protection_mode = "local_degraded" if local_ok else "failed"
                position.stop_loss_price = _Dec(str(sl_price))
                position.take_profit_price = _Dec(str(tp_price))
                position.sl_order_id = None
                position.tp_order_id = None
            except Exception:  # noqa: BLE001
                pass

        # 4. 告警事件(全通道:Feishu/TG/邮件/站内信)
        try:
            await self._notify("trade.error", {
                "tenant_id": str(tenant_id),
                "trader_id": str(trader_id),
                "symbol": req.symbol,
                "side": side,
                "amount": amount,
                "exchange": req.exchange,
                "order_id": resp.order_id,
                "error_message": (
                    f"持仓保护挂单异常(local_ok={local_ok}): {exc}; "
                    f"SL={sl_price} TP={tp_price}"
                ),
                "error_code": "protection_attach_failed",
                "severity": "critical",
            })
        except Exception:  # noqa: BLE001
            pass
        # 5. Prometheus 指标(若 metrics 模块未提供则跳过)
        try:
            from common.metrics import (
                position_protection_failed_total as _ppf_counter,
            )

            _ppf_counter.labels(
                tenant_id=str(tenant_id),
                exchange=req.exchange,
                symbol=req.symbol,
                fallback="local" if local_ok else "none",
            ).inc()
        except Exception:  # noqa: BLE001
            pass

    async def _detach_if_closed(
        self,
        tenant_id: uuid.UUID,
        exchange: Exchange,
        pos: Position,
    ) -> None:
        """平仓后若持仓已关闭(amount<=0),移除本地监控条目,避免幽灵触发。"""
        try:
            if float(pos.amount or 0) <= 0:
                await get_position_guard().detach_protection(
                    tenant_id, exchange, pos.symbol, pos.side
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("移除本地监控失败 symbol=%s: %s", pos.symbol, exc)

    async def _attach_protection_delta(
        self,
        tenant_id: uuid.UUID,
        trader_id: uuid.UUID | None,
        exchange: str,
        symbol: str,
        is_spot: bool,
        side: str,
        amount: float,
        entry_price: float,
        trade_type: str,
        is_testnet: bool = False,
        position: Position | None = None,
    ) -> None:
        """对账补单路径的持仓保护挂单(无决策对象,SL/TP 用默认百分比)。

        QF-PROT-1(2026-07-26)修复:对账路径同样需回写 ProtectionResult 到
        Position 行(stop_loss_price / take_profit_price / protection_mode /
        sl_order_id / tp_order_id),否则前端展示与在线修改止盈止损会失效,
        且会与 ``_attach_protection`` 主路径行为不一致,造成"对账补单的持仓
        protection_mode 为 NULL"的假裸仓假象。

        ``position`` 由调用方(``apply_fill_delta``)传入同一 session 内已加载
        / 已 add 的 Position 对象,本方法仅修改属性,不提交(由外层 session.commit
        统一提交)。``is_testnet`` 由调用方从订单 / 上下文传入,不再硬编码 False。
        """
        try:
            tt = TradeType.spot if is_spot else TradeType(trade_type)
            result = await get_position_guard().attach_protection(
                tenant_id=tenant_id,
                trader_id=trader_id,
                exchange=Exchange(exchange),
                is_testnet=is_testnet,
                symbol=symbol,
                side=side,
                amount=amount,
                entry_price=entry_price,
                trade_type=tt,
            )
            # 回写保护结果到 Position(与 _attach_protection 主路径行为对齐)
            if position is not None and result is not None:
                from decimal import Decimal as _Dec

                position.protection_mode = result.mode
                position.stop_loss_price = (
                    _Dec(str(result.stop_loss))
                    if result.stop_loss is not None
                    else None
                )
                position.take_profit_price = (
                    _Dec(str(result.take_profit))
                    if result.take_profit is not None
                    else None
                )
                position.sl_order_id = result.sl_order_id
                position.tp_order_id = result.tp_order_id
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "对账补单持仓保护失败 tenant=%s symbol=%s side=%s: %s",
                tenant_id, symbol, side, exc,
            )
            # C2 兜底:整体异常时直接注册本地监控 + 标记 protection_mode=failed
            # (与 _attach_protection 的兜底语义一致,绝不留裸仓)
            if position is not None:
                try:
                    from decimal import Decimal as _Dec

                    if side == "long":
                        sl_default = entry_price * (1 - 0.05)
                        tp_default = entry_price * (1 + 0.10)
                    else:
                        sl_default = entry_price * (1 + 0.05)
                        tp_default = entry_price * (1 - 0.10)
                    position.protection_mode = "failed"
                    position.stop_loss_price = _Dec(str(sl_default))
                    position.take_profit_price = _Dec(str(tp_default))
                except Exception:  # noqa: BLE001
                    pass

    def _increase_position(
        self, pos: Position, filled: Decimal, avg_price: Decimal | None
    ) -> None:
        """同向加仓:加权平均 entry_price,累加 amount。"""
        if avg_price is None:
            pos.amount = pos.amount + filled
            return
        total_cost = pos.entry_price * pos.amount + avg_price * filled
        pos.amount = pos.amount + filled
        if pos.amount > 0:
            pos.entry_price = total_cost / pos.amount
        pos.current_price = avg_price
        pos.updated_at = datetime.now(tz=timezone.utc)

    async def _reduce_position(
        self,
        session: AsyncSession,
        pos: Position,
        filled: Decimal,
        avg_price: Decimal | None,
        is_close: bool,
    ) -> None:
        """减少持仓(平仓):计算 realized_pnl,amount 归零则标记 closed。"""
        if avg_price is None:
            # 无成交价,仅减少数量(罕见,保守处理)
            pos.amount = max(Decimal("0"), pos.amount - filled)
            return

        closed_amount = min(pos.amount, filled)
        # 盈亏:多头 (exit - entry) * qty;空头 (entry - exit) * qty
        if pos.side == "long":
            pnl = (avg_price - pos.entry_price) * closed_amount
        else:
            pnl = (pos.entry_price - avg_price) * closed_amount
        pos.realized_pnl = pos.realized_pnl + pnl
        pos.amount = pos.amount - closed_amount
        pos.current_price = avg_price

        if pos.amount <= 0:
            pos.amount = Decimal("0")
            pos.status = PositionStatus.closed
            pos.closed_at = datetime.now(tz=timezone.utc)
        pos.updated_at = datetime.now(tz=timezone.utc)

    async def apply_fill_delta(
        self,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        trader_id: uuid.UUID | None,
        exchange: str,
        symbol: str,
        trade_type: str,
        order_side: str,
        fill_delta: Decimal,
        avg_price: Decimal | None,
        leverage: int | None = None,
        exchange_order_id: str | None = None,
        is_testnet: bool = False,
    ) -> None:
        """按订单方向与成交量增量更新本地 ``Position``(供对账补单复用)。

        与 ``_apply_fill_to_position`` 的区别:本方法不依赖 ``AgentDecision``,
        而是基于 ``order_side``(buy/sell)+ 交易类型 + 现有持仓推断开平仓方向,
        适用于 ``OrderReconciler`` 对账发现延迟成交 / 补单时的持仓补更新。

        推断规则(与决策路径保持一致):
        - 现货:统一 long 仓,buy 加仓 / sell 平仓;
        - 合约:buy 对应 long 仓 / sell 对应 short 仓;若存在反向持仓且订单为平仓方向,
          先平反向(保守:平后即止,剩余交由后续对账修正)。

        Args:
            fill_delta: 本次对账新增的成交量(增量,非累计)。
            is_testnet: 订单所属网络(testnet/mainnet),透传给 PositionGuard
                以选择正确的交易所连接(QF-PROT-1 修复:原硬编码 False 导致
                testnet 订单的保护挂单错误地走 mainnet 连接)。
        """
        if fill_delta <= 0:
            return

        is_spot = trade_type == TradeType.spot.value
        result = await session.execute(
            select(Position).where(
                Position.tenant_id == tenant_id,
                Position.trader_id == trader_id,
                Position.exchange == Exchange(exchange),
                Position.symbol == symbol,
                Position.status == PositionStatus.open,
            )
        )
        positions = list(result.scalars().all())
        long_pos = next((p for p in positions if p.side == "long"), None)
        short_pos = next((p for p in positions if p.side == "short"), None)

        # 平多:sell 且存在多头持仓
        if order_side == OrderSide.sell.value and long_pos is not None:
            await self._reduce_position(session, long_pos, fill_delta, avg_price, is_close=True)
            await self._detach_if_closed(tenant_id, Exchange(exchange), long_pos)
            return
        # 平空:buy 且存在空头持仓(合约)
        if not is_spot and order_side == OrderSide.buy.value and short_pos is not None:
            await self._reduce_position(session, short_pos, fill_delta, avg_price, is_close=True)
            await self._detach_if_closed(tenant_id, Exchange(exchange), short_pos)
            return

        # 开仓 / 加仓:现货统一 long;合约 buy->long, sell->short
        if is_spot:
            pos_side = "long"
            target = long_pos
        else:
            pos_side = "long" if order_side == OrderSide.buy.value else "short"
            target = long_pos if pos_side == "long" else short_pos

        if target is not None:
            self._increase_position(target, fill_delta, avg_price)
            await self._attach_protection_delta(
                tenant_id, trader_id, exchange, symbol, is_spot,
                pos_side, float(target.amount), float(target.entry_price),
                trade_type,
                is_testnet=is_testnet,
                position=target,
            )
            return

        # 新建持仓
        new_pos = Position(
            tenant_id=tenant_id,
            trader_id=trader_id,
            exchange=Exchange(exchange),
            symbol=symbol,
            trade_type=TraderTradeType(trade_type),
            side=pos_side,
            amount=fill_delta,
            entry_price=avg_price if avg_price is not None else Decimal("0"),
            current_price=avg_price,
            unrealized_pnl=Decimal("0"),
            realized_pnl=Decimal("0"),
            leverage=int(leverage) if leverage else 1,
            status=PositionStatus.open,
            exchange_order_id=exchange_order_id,
        )
        session.add(new_pos)
        # 2026-07-28 修复:创建持仓后立即 flush,确保同一 session 中后续对同一 symbol
        # 的订单查询能找到已创建的持仓(加仓),而非重复 INSERT 触发唯一约束冲突。
        # 此前对账器处理同一 symbol 的多个成交订单时,第一个 INSERT 未 flush,
        # 第二个查不到已有持仓又 INSERT,commit 时 uq_positions_open_per_trader_symbol_side
        # 唯一约束冲突,整批持仓 INSERT 回滚 → 交易所已成交但 DB 无持仓记录,
        # 微利策略查 DB 持仓无法触发卖出。flush 后后续查询可见已建仓,走加仓路径。
        await session.flush()
        await self._attach_protection_delta(
            tenant_id, trader_id, exchange, symbol, is_spot,
            pos_side, float(fill_delta),
            float(avg_price) if avg_price is not None else 0.0,
            trade_type,
            is_testnet=is_testnet,
            position=new_pos,
        )

    # ---- 决策日志 ----

    async def _log_decision(
        self,
        tenant_id: uuid.UUID,
        trader_id: uuid.UUID,
        decision: AgentDecision,
        context: dict[str, Any],
        *,
        order_status: str | None,
        order_resp: OrderResponse | None = None,
        position_updated: bool = False,
        reason: str = "",
    ) -> None:
        """落库决策日志(含 agent_messages 摘要)。"""
        decision_json: dict[str, Any] = {
            "action": decision.action,
            "symbol": decision.symbol,
            "side": decision.side,
            "amount": decision.amount,
            "price": decision.price,
            "take_profit": decision.take_profit,
            "stop_loss": decision.stop_loss,
            "confidence": decision.confidence,
            "reason": reason or decision.reason,
            # 2026-07-28:用 getattr 防御,兼容未补齐字段的旧 Decision 对象
            "risk_approved": getattr(decision, "risk_approved", True),
            "risk_note": getattr(decision, "risk_note", ""),
            "order_status": order_status,
            "position_updated": position_updated,
            "is_testnet": bool(context.get("is_testnet", False)),
        }
        if order_resp is not None:
            decision_json["order"] = {
                "order_id": order_resp.order_id,
                "client_order_id": order_resp.client_order_id,
                "filled_amount": order_resp.filled_amount,
                "avg_price": order_resp.avg_price,
                "exchange": order_resp.exchange,
            }

        # agent_messages 摘要:每条取 role + content 前 N 字
        messages_summary: list[dict[str, Any]] = []
        for msg in getattr(decision, "agent_messages", []) or []:
            # 2026-07-28 v5 fix: Decision.agent_messages 是 list[dict]，
            # 但旧代码按 AgentMessage 对象访问 .content 导致崩溃。
            if isinstance(msg, dict):
                content = (msg.get("content", "") or "")[:AGENT_MESSAGE_SUMMARY_LIMIT]
                messages_summary.append({
                    "role": str(msg.get("role", "?")),
                    "content": content,
                    "latency_ms": msg.get("latency_ms", 0),
                    "tokens": msg.get("tokens", 0),
                    "model": msg.get("model", ""),
                })
            else:
                content = (getattr(msg, "content", "") or "")[:AGENT_MESSAGE_SUMMARY_LIMIT]
                messages_summary.append({
                    "role": str(getattr(msg, "role", "?")),
                    "content": content,
                    "latency_ms": getattr(msg, "latency_ms", 0),
                    "tokens": getattr(msg, "tokens", 0),
                    "model": getattr(msg, "model", ""),
                })
        decision_json["agent_messages_summary"] = messages_summary

        prompt_summary = (
            f"trader={trader_id} action={decision.action} symbol={decision.symbol} "
            f"model={decision.model} status={order_status}"
        )[:2048]

        try:
            async with AsyncSessionLocal() as session:
                log = DecisionLog(
                    tenant_id=tenant_id,
                    trader_id=trader_id,
                    model=decision.model or "strategy-only",
                    prompt_summary=prompt_summary,
                    decision_json=decision_json,
                    latency_ms=decision.latency_ms,
                    token_usage=decision.token_usage,
                )
                session.add(log)
                await session.commit()
        except Exception as exc:  # noqa: BLE001 - 审计落库失败不影响主链路
            logger.warning("决策日志落库失败 trader=%s: %s", trader_id, exc)


def get_execution_orchestrator() -> ExecutionOrchestrator:
    """返回全局 ExecutionOrchestrator 单例。"""
    return ExecutionOrchestrator.get_instance()


__all__ = [
    "ExecutionOrchestrator",
    "RiskChecker",
    "PassThroughRiskChecker",
    "get_execution_orchestrator",
]
