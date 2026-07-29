"""机会调度器:命中信号自动触发匹配的 AI 交易员决策。

职责:
- ``dispatch``:对一条 ``Opportunity``,在当前运行中的 AI 交易员里匹配目标
  (交易所 + 交易对 / 跨所套利按币种),为每个匹配的交易员**即时触发一轮决策**
  (``TraderEngine._run_one_decision_tick``),并落库 ``OpportunityLog`` 审计;
- 无匹配交易员时仅记录日志(机会保持 open,等待后续扫描或手动触发);
- 支持手动触发(``action="manual"``),可限定租户范围(仅调度该租户的交易员)。

匹配规则:
- ``ARB_SIGNAL``(跨所套利):按币种匹配(任意交易所,因为套利涉及买低所卖高所);
- 单所信号(``TREND`` / ``MAKING``):按交易所 + 币种精确匹配;
- ``VOL_SIGNAL``(期权波动率,``exchange`` 为空):按币种前缀匹配期权交易员。

调度为 fire-and-forget:每个匹配交易员的决策在独立 ``asyncio.Task`` 中执行,
单交易员决策异常不影响其他交易员调度。订单幂等由 ``OrderManager`` 的
``client_order_id`` 保证,避免重复决策导致重复下单。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

from common.db import AsyncSessionLocal
from common.models import Opportunity, OpportunityLog
from common.rls import set_tenant_id
from scanner import ARB_SIGNAL

logger = logging.getLogger(__name__)


class OpportunityDispatcher:
    """机会调度器(单例):机会 -> 匹配运行中交易员 -> 即时触发决策 -> 落库审计。"""

    _instance: OpportunityDispatcher | None = None

    @classmethod
    def get_instance(cls) -> OpportunityDispatcher:
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        cls._instance = None

    # ---------------- 调度入口 ----------------

    async def dispatch(
        self,
        opportunity: Opportunity,
        *,
        tenant_filter: uuid.UUID | None = None,
        action: str = "dispatched",
    ) -> dict[str, Any]:
        """调度一条机会:匹配运行中交易员并即时触发决策。

        Args:
            opportunity: 待调度的机会(已落库)。
            tenant_filter: 限定租户(手动触发时仅调度该租户的交易员);None 表示
                全租户(自动扫描触发)。
            action: 调度日志的 action 标记;自动触发为 ``dispatched``,手动为 ``manual``。

        Returns:
            调度摘要 ``{"opportunity_id", "matched": N, "dispatched": N, "logs": [...]}``。
        """
        from ai.trader_engine import get_trader_engine

        engine = get_trader_engine()
        # 快照当前运行中的交易员 worker(内存态,实时反映运行中的交易员)
        workers = list(engine._workers.values())

        matched: list[Any] = []
        # 2026-07-28 修复:exclude_non_crypto 交易员的 symbol 过滤。
        # 此前 dispatcher 的 _matches 用 "ALL" 通配符匹配任意 symbol,完全绕过
        # trader_engine 的 exclude_non_crypto 过滤,导致 OKX 实盘在代币化股票
        # (ADBE/SNOW/FWDI/JNJ/HPE)上开仓(全部亏损)。现对 exclude_non_crypto=true
        # 的交易员,在 _matches 通过后再做一次 async crypto 校验(is_crypto_symbol),
        # 拦截股票/ETF/商品 symbol。过滤逻辑复用 common.crypto_filter 共享模块,
        # 与 trader_engine 保持一致。
        from common.crypto_filter import is_crypto_symbol

        for w in workers:
            trader = w.trader
            if tenant_filter is not None and trader.tenant_id != tenant_filter:
                continue
            # 跳过已停止 / 暂停的交易员(暂停态不应被机会唤醒)
            if not getattr(w, "active", True):
                continue
            if not getattr(w, "pause_event", None) or not w.pause_event.is_set():
                continue  # pause_event 未设置 -> 暂停态
            if not self._matches(trader, opportunity):
                continue
            # exclude_non_crypto 交易员:拦截非加密 symbol(股票/ETF/商品)
            if bool((trader.config or {}).get("exclude_non_crypto", False)):
                if not await is_crypto_symbol(opportunity.symbol):
                    logger.info(
                        "[dispatcher] 拦截非加密 symbol(股票/ETF/商品)"
                        " trader=%s symbol=%s (exclude_non_crypto=true)",
                        trader.id, opportunity.symbol,
                    )
                    continue
            matched.append(w)

        dispatched = 0
        log_summaries: list[dict[str, Any]] = []

        if not matched:
            # 无匹配交易员:记录日志(机会保持 open,无租户上下文故不落 OpportunityLog)
            logger.info(
                "[dispatcher] 机会 %s(%s %s)无匹配运行中交易员",
                opportunity.id, opportunity.signal_type, opportunity.symbol,
            )
            return {
                "opportunity_id": str(opportunity.id),
                "matched": 0,
                "dispatched": 0,
                "logs": [],
            }

        # 为每个匹配交易员即时触发一轮决策(fire-and-forget)+ 落库审计日志
        for w in matched:
            trader = w.trader
            ok = await self._trigger_decision(engine, w, opportunity.symbol)
            if ok:
                dispatched += 1
            await self._log_dispatch(
                trader_id=trader.id,
                tenant_id=trader.tenant_id,
                opportunity=opportunity,
                action=action,
                dispatched=ok,
                detail={
                    "trader_name": trader.name,
                    "exchange": (
                        trader.exchange.value
                        if hasattr(trader.exchange, "value")
                        else str(trader.exchange)
                    ),
                    "trade_type": (
                        trader.trade_type.value
                        if hasattr(trader.trade_type, "value")
                        else str(trader.trade_type)
                    ),
                    "strategy_plugin": trader.strategy_plugin,
                    "signal_side": opportunity.side,
                    "signal_score": float(opportunity.score),
                },
            )
            log_summaries.append(
                {"trader_id": str(trader.id), "dispatched": ok}
            )

        # 至少一个交易员成功触发 -> 机会标记为 dispatched
        if dispatched > 0:
            await self._update_opportunity_status(opportunity.id, "dispatched")

        logger.info(
            "[dispatcher] 机会 %s(%s %s)调度完成:匹配 %d,触发 %d",
            opportunity.id, opportunity.signal_type, opportunity.symbol,
            len(matched), dispatched,
        )
        return {
            "opportunity_id": str(opportunity.id),
            "matched": len(matched),
            "dispatched": dispatched,
            "logs": log_summaries,
        }

    # ---------------- 匹配规则 ----------------

    @staticmethod
    def _matches(trader: Any, opp: Opportunity) -> bool:
        """判断交易员是否匹配该机会(按信号类型差异化匹配)。

        支持 "ALL" 通配符:交易员 symbols 含 "ALL" 时,匹配同交易所 + 同 trade_type
        的任意 symbol 机会(全币种扫描交易)。此模式下由 scanner 负责发现机会,
        trader 被触发后对具体 symbol 做即时 AI 决策。
        """
        symbols = list(trader.symbols or [])
        symbols_set = set(symbols)
        has_all = any(str(s).upper() == "ALL" for s in symbols)
        ex_val = (
            trader.exchange.value
            if hasattr(trader.exchange, "value")
            else str(trader.exchange)
        )
        trade_type_val = (
            trader.trade_type.value
            if hasattr(trader.trade_type, "value")
            else str(trader.trade_type)
        )

        # "ALL" 通配符:同交易所即可匹配(跨所套利也匹配)
        # 额外校验 trade_type:合约交易员只匹配合约 symbol(含":"),现货只匹配现货
        if has_all:
            if opp.exchange is not None and ex_val != opp.exchange:
                return False  # 单所信号:交易所必须匹配
            # 2026-07-27 修复:trade_type 校验对所有信号类型生效(含 ARB_SIGNAL)。
            # 此前 ARB_SIGNAL 直接 return True 跳过 trade_type 校验,导致合约 ALL
            # 交易员被现货套利信号(AI/USDT、RSR/USDT 等)触发,对现货 symbol 做决策
            # 却用合约策略下单 → symbol 不匹配 / 下单失败。合约交易员只能交易合约
            # symbol(含":"),现货交易员只能交易现货 symbol(不含":")。
            if trade_type_val == "futures" and ":" not in opp.symbol:
                return False
            if trade_type_val == "spot" and ":" in opp.symbol:
                return False
            return True

        # 跨所套利:按币种匹配(任意交易所)
        if opp.signal_type == ARB_SIGNAL:
            return opp.symbol in symbols_set

        # 单所信号:交易所 + 币种精确匹配
        if opp.exchange is not None:
            return ex_val == opp.exchange and opp.symbol in symbols

        # exchange 为空(如 VOL_SIGNAL 期权波动率):按币种前缀匹配期权交易员
        # (机会 symbol 为标的如 "BTC",交易员 symbol 可能为 "BTC/USDT" 或期权合约)
        trade_type_val = (
            trader.trade_type.value
            if hasattr(trader.trade_type, "value")
            else str(trader.trade_type)
        )
        if trade_type_val != "options":
            return False
        return any(s.startswith(opp.symbol) for s in symbols)

    # ---------------- 触发决策 ----------------

    async def _trigger_decision(
        self, engine: Any, worker: Any, symbol: str | None = None
    ) -> bool:
        """即时触发交易员一轮决策(fire-and-forget),返回是否成功派发任务。

        委托 ``TraderEngine._run_one_decision_tick`` 执行策略信号 -> AI 增强 ->
        风控 -> 下单全链路。决策在独立 ``asyncio.Task`` 中执行,本方法不等待其
        完成(避免阻塞扫描循环);异常由 worker 内部捕获,不终止交易员。

        Args:
            symbol: 扫描器机会的具体 symbol(ALL 通配符模式下必需),
                传入后决策 tick 会为该 symbol 即时加载 K 线做 AI 决策。
        """
        try:
            # 2026-07-26 CLEAN-16:改用 spawn_background 持强引用,防 GC 导致
            # 决策 tick 静默丢失(交易信号触发但决策未执行,错失交易机会)。
            from common.background_tasks import spawn_background

            tid = getattr(worker.trader, "id", "?")
            spawn_background(
                engine._run_one_decision_tick(worker, symbol_override=symbol),
                name=f"decision-tick-{tid}-{symbol or 'default'}",
            )
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[dispatcher] 触发交易员 %s 决策失败: %s",
                getattr(worker.trader, "id", "?"), exc,
            )
            return False

    # ---------------- 审计日志 ----------------

    async def _log_dispatch(
        self,
        *,
        trader_id: uuid.UUID,
        tenant_id: uuid.UUID,
        opportunity: Opportunity,
        action: str,
        dispatched: bool,
        detail: dict[str, Any],
    ) -> None:
        """落库 ``OpportunityLog``(租户隔离,需 set_tenant_id)。"""
        try:
            async with AsyncSessionLocal() as session:
                await set_tenant_id(session, tenant_id)
                log = OpportunityLog(
                    tenant_id=tenant_id,
                    trader_id=trader_id,
                    opportunity_id=opportunity.id,
                    signal_type=opportunity.signal_type,
                    symbol=opportunity.symbol,
                    action=action,
                    dispatched=dispatched,
                    detail=detail,
                )
                session.add(log)
                await session.commit()
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[dispatcher] 调度日志落库失败(trader=%s opp=%s): %s",
                trader_id, opportunity.id, exc,
            )

    async def _update_opportunity_status(
        self, opportunity_id: uuid.UUID, new_status: str
    ) -> None:
        """更新机会状态(全局表,无 RLS)。"""
        from sqlalchemy import select

        try:
            async with AsyncSessionLocal() as session:
                result = await session.execute(
                    select(Opportunity).where(Opportunity.id == opportunity_id)
                )
                opp = result.scalar_one_or_none()
                if opp is not None and opp.status != new_status:
                    opp.status = new_status
                    await session.commit()
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[dispatcher] 更新机会 %s 状态失败: %s", opportunity_id, exc
            )


def get_dispatcher() -> OpportunityDispatcher:
    """返回全局机会调度器单例。"""
    return OpportunityDispatcher.get_instance()


__all__ = ["OpportunityDispatcher", "get_dispatcher"]
