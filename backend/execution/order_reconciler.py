"""订单回报监控与异常自愈:定时对账 / 超时撤单 / 断连全量补单。

核心目标:**不重复不漏单**。以 ``client_order_id`` 为幂等锚点,以交易所为唯一真实来源。

职责:
1. 定时(默认 30s)扫描本地未终结订单(pending / open / partially_filled),向交易所查询
   真实状态并更新本地:
   - filled / partially_filled -> 用新增成交量(``fill_delta``)补更新本地 ``Position`` 与盈亏;
   - canceled / rejected -> 标记本地订单终态;
   - 仍 pending / open 且超过 ``order_timeout_sec`` -> 主动撤单,避免挂单遗留。
2. 断连恢复后全量对账:拉交易所近期未成交订单与本地比对,补漏(本地缺失但交易所存在的
   订单——通常为本地下单后崩溃未落库,由 ``client_order_id`` 幂等保证不重复)。
3. 状态不一致一律以交易所为准;本地订单在交易所查不到且无 ``exchange_order_id`` 时标记
   canceled(保守处理,避免幽灵挂单)。

复用 ``OrderManager.sync_open_orders`` 完成订单状态对账,复用
``ExecutionOrchestrator.apply_fill_delta`` 完成持仓增量更新(保持持仓逻辑单点维护)。

无 mock:对账全部基于真实 CCXT API 查询;无 API Key 时 ``ConnectionManager`` 抛错,
本模块不伪造任何状态。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import select

from common.db import ReconSessionLocal
from common.models import Exchange, Order
from execution.exchange_adapter import ExchangeError
from execution.execution_orchestrator import get_execution_orchestrator
from execution.order_manager import OrderManager, OrderState

logger = logging.getLogger(__name__)

# 对账扫描间隔(秒)
DEFAULT_RECONCILE_INTERVAL_SEC: float = 30.0
# 订单超时阈值(秒):超过则主动撤单,避免挂单长期遗留
DEFAULT_ORDER_TIMEOUT_SEC: int = 600
# 未终结订单状态集合
_OPEN_STATES: tuple[str, ...] = (
    OrderState.pending.value,
    OrderState.open.value,
    OrderState.partially_filled.value,
)


class OrderReconciler:
    """订单对账与异常自愈器。

    单例语义可选;``get_order_reconciler`` 返回全局实例,生命周期由应用管理
    (``main.py`` 启动后台任务,停机时 ``stop``)。
    """

    _instance: OrderReconciler | None = None

    def __init__(
        self,
        interval_sec: float = DEFAULT_RECONCILE_INTERVAL_SEC,
        order_timeout_sec: int = DEFAULT_ORDER_TIMEOUT_SEC,
    ) -> None:
        self._interval = interval_sec
        self._order_timeout = order_timeout_sec
        self._order_manager = OrderManager()
        self._orchestrator = get_execution_orchestrator()
        self._task: asyncio.Task[None] | None = None
        self._running = False
        self._last_run_at: datetime | None = None
        self._last_run_summary: dict[str, Any] = {}

    # ---- 单例 ----

    @classmethod
    def get_instance(cls) -> OrderReconciler:
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        cls._instance = None

    # ---- 生命周期 ----

    def start(self) -> None:
        """启动后台对账循环(幂等,重复调用安全)。"""
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._loop(), name="order-reconciler")
        logger.info(
            "OrderReconciler 已启动,对账间隔=%.0fs 超时撤单=%ds",
            self._interval, self._order_timeout,
        )

    async def stop(self) -> None:
        """停止后台对账循环。"""
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        logger.info("OrderReconciler 已停止")

    @property
    def last_run_summary(self) -> dict[str, Any]:
        """返回最近一次对账的摘要(供状态查询 / 前端展示)。"""
        return dict(self._last_run_summary)

    # ---- 后台循环 ----

    async def _loop(self) -> None:
        """定时对账主循环。单轮异常不终止循环。"""
        while self._running:
            try:
                await asyncio.sleep(self._interval)
                await self.reconcile_all_now()
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001 - 保护后台任务
                logger.exception("OrderReconciler 对账循环异常: %s", exc)
                await asyncio.sleep(self._interval)

    # ---- 全量对账(定时 / 断连恢复) ----

    async def reconcile_all_now(self) -> dict[str, Any]:
        """扫描所有租户的未终结订单,按 (tenant, exchange, is_testnet) 分组对账。

        Returns:
            摘要字典:{"groups": N, "reconciled": N, "filled_delta": N,
                      "canceled": N, "timeout_canceled": N, "errors": N}。
        """
        # 1) 拉取所有未终结订单,按组聚合
        groups: dict[tuple[uuid.UUID, str, bool], set[str]] = defaultdict(set)
        async with ReconSessionLocal() as session:
            result = await session.execute(
                select(Order.client_order_id, Order.tenant_id, Order.exchange, Order.is_testnet)
                .where(Order.status.in_(_OPEN_STATES))
            )
            for cid, tenant_id, exchange, is_testnet in result.all():
                groups[(tenant_id, exchange.value, is_testnet)].add(cid)

        summary: dict[str, Any] = {
            "groups": len(groups),
            "reconciled": 0,
            "filled_delta": 0,
            "canceled": 0,
            "timeout_canceled": 0,
            "errors": 0,
            "started_at": datetime.now(tz=timezone.utc).isoformat(),
        }

        if not groups:
            self._last_run_at = datetime.now(tz=timezone.utc)
            self._last_run_summary = summary
            return summary

        # 2) 逐组对账(每组独立事务,避免长事务与跨租户干扰)
        for (tenant_id, exchange_id, is_testnet) in groups:
            try:
                grp = await self._reconcile_group(tenant_id, exchange_id, is_testnet)
                for k in ("reconciled", "filled_delta", "canceled", "timeout_canceled", "errors"):
                    summary[k] += grp.get(k, 0)
            except Exception as exc:  # noqa: BLE001 - 单组失败不中断其他组
                summary["errors"] += 1
                logger.exception(
                    "对账组失败 tenant=%s exchange=%s testnet=%s: %s",
                    tenant_id, exchange_id, is_testnet, exc,
                )

        summary["finished_at"] = datetime.now(tz=timezone.utc).isoformat()
        self._last_run_at = datetime.now(tz=timezone.utc)
        self._last_run_summary = summary
        logger.info(
            "OrderReconciler 全量对账完成: groups=%s reconciled=%s filled_delta=%s "
            "canceled=%s timeout_canceled=%s errors=%s",
            summary["groups"], summary["reconciled"], summary["filled_delta"],
            summary["canceled"], summary["timeout_canceled"], summary["errors"],
        )
        return summary

    async def reconcile_tenant(
        self,
        tenant_id: uuid.UUID,
        exchange: Exchange | None = None,
        is_testnet: bool | None = None,
    ) -> dict[str, Any]:
        """手动触发某租户的对账(供路由调用 / 断连恢复)。

        ``exchange`` / ``is_testnet`` 为空时对账该租户所有有未终结订单的组合。
        """
        # 确定待对账组合
        if exchange is not None and is_testnet is not None:
            combos: list[tuple[uuid.UUID, str, bool]] = [(tenant_id, exchange.value, is_testnet)]
        else:
            combos = []
            async with ReconSessionLocal() as session:
                result = await session.execute(
                    select(Order.exchange, Order.is_testnet)
                    .where(
                        Order.tenant_id == tenant_id,
                        Order.status.in_(_OPEN_STATES),
                    )
                    .distinct()
                )
                for ex, tn in result.all():
                    combos.append((tenant_id, ex.value, bool(tn)))

        summary: dict[str, Any] = {
            "tenant_id": str(tenant_id),
            "groups": len(combos),
            "reconciled": 0,
            "filled_delta": 0,
            "canceled": 0,
            "timeout_canceled": 0,
            "errors": 0,
        }
        for (tid, ex_id, tn) in combos:
            try:
                grp = await self._reconcile_group(tid, ex_id, tn)
                for k in ("reconciled", "filled_delta", "canceled", "timeout_canceled", "errors"):
                    summary[k] += grp.get(k, 0)
            except Exception as exc:  # noqa: BLE001
                summary["errors"] += 1
                logger.exception(
                    "租户对账组失败 tenant=%s exchange=%s testnet=%s: %s",
                    tid, ex_id, tn, exc,
                )
        return summary

    # ---- 单组对账 ----

    async def _reconcile_group(
        self,
        tenant_id: uuid.UUID,
        exchange_id: str,
        is_testnet: bool,
    ) -> dict[str, Any]:
        """对账单个 (tenant, exchange, is_testnet) 组。

        流程:
        1. 快照本地未终结订单的 ``filled_amount``(对账前基线);
        2. ``OrderManager.sync_open_orders`` 拉交易所状态更新本地;
        3. 对比快照,对 ``filled_amount`` 增加的订单用增量补更新持仓;
        4. 对超时仍 pending/open 且有 ``exchange_order_id`` 的订单主动撤单;
        5. 全量对账补漏:交易所存在但本地无记录的订单(client_order_id 幂等保证不重复)。
        """
        grp_summary: dict[str, Any] = {
            "reconciled": 0, "filled_delta": 0,
            "canceled": 0, "timeout_canceled": 0, "errors": 0,
        }
        exchange_enum = Exchange(exchange_id)
        now = datetime.now(tz=timezone.utc)

        # 2026-07-27(solo-006 FIX-11):会话绑定舱壁池(ReconSessionLocal)。
        # 本函数会话生命周期 = sync_open_orders / cancel_order 的交易所网络耗时
        # (走 VPN 代理单组可达数十秒),原与交易核心共主池,对账慢时挤兑主池
        # 引发 QueuePool 耗尽事故;舱壁池隔离后对账只占专用连接。
        async with ReconSessionLocal() as session:
            # 1) 快照:cid -> (filled_amount, raw)
            snapshot: dict[str, Decimal] = {}
            local_orders_before = await self._order_manager._list_local_open_orders(
                session, tenant_id, exchange_enum, is_testnet
            )
            for o in local_orders_before:
                snapshot[o.client_order_id] = o.filled_amount or Decimal("0")

            # 2) 对账:拉交易所状态更新本地
            try:
                updated_orders = await self._order_manager.sync_open_orders(
                    session, tenant_id, exchange_enum, is_testnet=is_testnet
                )
            except ExchangeError as exc:
                logger.warning(
                    "拉取交易所订单失败(可能连接异常)tenant=%s exchange=%s: %s",
                    tenant_id, exchange_id, exc,
                )
                grp_summary["errors"] += 1
                await session.rollback()
                return grp_summary

            # 3) 增量持仓更新:对比快照
            for o in updated_orders:
                grp_summary["reconciled"] += 1
                old_filled = snapshot.get(o.client_order_id, Decimal("0"))
                new_filled = o.filled_amount or Decimal("0")
                fill_delta = new_filled - old_filled
                if fill_delta > 0:
                    grp_summary["filled_delta"] += 1
                    await self._apply_fill_delta_safe(
                        session, tenant_id, o, fill_delta,
                    )
                # 终态计数
                if o.status in (OrderState.canceled.value, OrderState.rejected.value):
                    grp_summary["canceled"] += 1

            # 4) 超时撤单:重新查未终结订单(sync_open_orders 后仍 open 的)
            still_open = await self._order_manager._list_local_open_orders(
                session, tenant_id, exchange_enum, is_testnet
            )
            for o in still_open:
                created = o.created_at
                if created is None:
                    continue
                if created.tzinfo is None:
                    created = created.replace(tzinfo=timezone.utc)
                if (now - created) > timedelta(seconds=self._order_timeout):
                    if not o.exchange_order_id:
                        # 无交易所订单号,无法撤单,保守标记 canceled(避免幽灵挂单)
                        o.status = OrderState.canceled.value
                        o.raw = {**(o.raw or {}), "_timeout_no_oid": True}
                        o.updated_at = now
                        grp_summary["timeout_canceled"] += 1
                        continue
                    try:
                        ok = await self._order_manager.cancel_order(
                            session, tenant_id, exchange_enum, o.symbol, o.exchange_order_id
                        )
                        if ok:
                            grp_summary["timeout_canceled"] += 1
                    except ExchangeError as exc:
                        logger.warning(
                            "超时撤单失败 oid=%s: %s", o.exchange_order_id, exc
                        )
                        grp_summary["errors"] += 1

            await session.commit()

        # 5) 全量对账补漏:交易所近期订单与本地比对(独立事务,失败不阻断主对账)
        try:
            await self._reconcile_missing(tenant_id, exchange_enum, is_testnet)
        except Exception as exc:  # noqa: BLE001
            logger.debug("补漏对账失败(非致命)tenant=%s exchange=%s: %s", tenant_id, exchange_id, exc)

        return grp_summary

    async def _apply_fill_delta_safe(
        self,
        session: Any,
        tenant_id: uuid.UUID,
        order: Order,
        fill_delta: Decimal,
    ) -> None:
        """安全地对账补更新持仓:从 ``Order.raw`` 提取 trader_id,失败仅记录。"""
        raw = order.raw or {}
        trader_id_str = raw.get("_trader_id")
        trader_id = uuid.UUID(trader_id_str) if trader_id_str else None
        if trader_id is None:
            logger.info(
                "对账发现成交但订单无 _trader_id,跳过持仓补更新 cid=%s symbol=%s delta=%s",
                order.client_order_id, order.symbol, fill_delta,
            )
            return

        avg_price = order.avg_price
        avg_dec = Decimal(str(avg_price)) if avg_price is not None else None
        try:
            await self._orchestrator.apply_fill_delta(
                session=session,
                tenant_id=tenant_id,
                trader_id=trader_id,
                exchange=order.exchange.value,
                symbol=order.symbol,
                trade_type=order.trade_type,
                order_side=order.side,
                fill_delta=fill_delta,
                avg_price=avg_dec,
                exchange_order_id=order.exchange_order_id,
                # QF-PROT-1(2026-07-26):透传订单 is_testnet 给 apply_fill_delta,
                # 否则 _attach_protection_delta 硬编码 False 会用 mainnet 连接挂保护单,
                # 导致 testnet 订单的保护挂单失败(protection_mode=failed)。
                is_testnet=bool(getattr(order, "is_testnet", False)),
            )
        except Exception as exc:  # noqa: BLE001 - 持仓补更新失败不阻断对账
            logger.warning(
                "对账持仓补更新失败 cid=%s: %s", order.client_order_id, exc
            )

    async def _reconcile_missing(
        self,
        tenant_id: uuid.UUID,
        exchange: Exchange,
        is_testnet: bool,
    ) -> None:
        """断连恢复后补漏:拉交易所未成交订单,本地缺失的记录为已知(幂等锚点防重复)。

        本地下单后崩溃未落库的订单会出现在交易所但本地无记录。此处仅记录日志,
        实际补录需结合交易所订单的 ``client_order_id`` 与本地下单意图——由于本地无
        记录无法获知 trader_id / 决策上下文,保守起见不自动补建持仓,仅告警供人工
        或下一轮决策修正。``client_order_id`` 幂等保证后续不会重复下单。
        """
        conn = await self._order_manager._cm.get_connection(tenant_id, exchange, is_testnet)
        remote_orders = await conn.adapter.get_open_orders(exchange.value)

        # 本地该组所有订单的 cid 集合(不限状态)
        local_cids: set[str] = set()
        async with ReconSessionLocal() as session:
            result = await session.execute(
                select(Order.client_order_id).where(
                    Order.tenant_id == tenant_id,
                    Order.exchange == exchange,
                    Order.is_testnet == is_testnet,
                )
            )
            local_cids = {row[0] for row in result.all() if row[0]}

        for r in remote_orders:
            if r.client_order_id and r.client_order_id not in local_cids:
                logger.warning(
                    "对账发现交易所存在但本地缺失的订单 cid=%s symbol=%s status=%s "
                    "(可能为崩溃未落库,client_order_id 幂等已防止重复下单)",
                    r.client_order_id, r.symbol, r.status,
                )


def get_order_reconciler() -> OrderReconciler:
    """返回全局 OrderReconciler 单例。"""
    return OrderReconciler.get_instance()


__all__ = ["OrderReconciler", "get_order_reconciler"]
