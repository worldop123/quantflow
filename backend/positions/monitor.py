"""持仓监控:WebSocket 推送源 + 实时告警(12.2 / 12.3)。

``PositionMonitor`` 为后端推送源:
- 定时(默认 5s)对所有租户聚合持仓,发布到 Redis pub/sub 频道
  ``positions:{tenant_id}``,前端 WebSocket 路由订阅该频道转发(见 routes.py);
- 告警检查:亏损阈值 / 保证金率 / 临近强平,触发时发通知事件
  (logger 占位 + ``notifications.emit_event``)。

租户列表从 DB ``Tenant`` 表枚举(真实数据,不写死)。聚合复用
``PositionAggregator``(交易所真实 API)。前端实时推送在 M5 / 前端任务接入,
本模块仅提供后端推送源。
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from dataclasses import asdict
from datetime import datetime, timezone

from sqlalchemy import select

from common.config import settings
from common.db import AsyncSessionLocal
from common.metrics import set_positions_open, set_pnl_total
from common.models import Tenant
from common.redis_client import get_redis
from notifications import emit_event
from positions.aggregator import PositionAggregator

logger = logging.getLogger(__name__)

# 推送频道前缀
_POSITIONS_CHANNEL = "positions:{tenant_id}"
# solo-20260728-001:盈亏推送频道(前端 /positions 页「实时盈亏曲线」订阅源)。
# 缺口修复:main.py WS 路由早已把 "pnl.update" 映射到 pnl:{tenant_id},
# 但后端一直没有发布者 → 曲线永远显示"等待实时盈亏推送"。
_PNL_CHANNEL = "pnl:{tenant_id}"
# 默认推送间隔(秒)—— 从配置读取,默认 3s(原 5s)
DEFAULT_PUSH_INTERVAL_SEC: float = getattr(
    settings, "position_push_interval_sec", 3.0
)

# ---- 告警阈值(默认;后续可改为按租户风控配置读取)----
# 单仓未实现亏损占保证金的比例(合约),超过即告警 + 自动平仓
DEFAULT_LOSS_RATIO_THRESHOLD: float = getattr(
    settings, "position_auto_close_loss_ratio", 0.5
)  # 50%
# 保证金率(保证金 / 名义价值)低于该值告警
DEFAULT_MARGIN_RATE_FLOOR: float = 0.05  # 5%
# 标记价距强平价的距离百分比(<= 该值告警)
DEFAULT_LIQUIDATION_DISTANCE_PCT: float = 5.0  # 5%

# P0-C4:紧急平仓失败最大重试次数(超过则停止重试,仅告警)。
# 原 bug:无论平仓成功 / 失败都 add(key) 到 _alerted,失败后永不重试 -> 裸仓风险。
MAX_EMERGENCY_CLOSE_RETRIES: int = 5


def _emergency_close_backoff_sec(attempt: int) -> float:
    """指数退避(秒):attempt=1 -> 3, 2 -> 6, 3 -> 12 ...上限 120s。

    与 PositionMonitor 默认 3s 轮询对齐,首重试在下一轮(3s 后)即可发生。
    """
    return min(3.0 * (2 ** max(0, attempt - 1)), 120.0)


class PositionMonitor:
    """持仓监控与推送源(后端)。

    单例语义:全局共享,由 ``main.py`` 在 lifespan 启动 / 停止。
    """

    _instance: PositionMonitor | None = None

    def __init__(
        self,
        push_interval: float = DEFAULT_PUSH_INTERVAL_SEC,
    ) -> None:
        self._push_interval = push_interval
        self._aggregator = PositionAggregator()
        self._task: asyncio.Task[None] | None = None
        self._stopped = False
        # 已告警去重(避免每轮重复发):key=(tenant, exchange, symbol, alert_kind)
        self._alerted: set[tuple[str, str, str, str]] = set()
        # P0-C4:紧急平仓重试计数与下次重试时间戳。
        # key=(tenant, exchange, symbol, alert_kind) 与 _alerted 对齐。
        # 平仓失败时 add(_alerted) 会被 discard,允许下一轮重试;
        # 超过 MAX_EMERGENCY_CLOSE_RETRIES 则保留 _alerted 阻止重试,并发 critical 告警。
        self._close_attempts: dict[tuple[str, str, str, str], int] = {}
        self._close_next_retry_at: dict[tuple[str, str, str, str], float] = {}

    @classmethod
    def get_instance(cls) -> PositionMonitor:
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        cls._instance = None

    # ---- 生命周期 ----

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stopped = False
        self._task = asyncio.create_task(self._loop(), name="position-monitor")

    async def stop(self) -> None:
        self._stopped = True
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _loop(self) -> None:
        """主循环:定时聚合 + 推送 + 告警检查。"""
        while not self._stopped:
            try:
                await asyncio.sleep(self._push_interval)
                await self._tick()
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001 - 保护后台任务
                logger.exception("持仓监控循环异常: %s", exc)

    async def _tick(self) -> None:
        """单轮:遍历租户,聚合持仓,推送 + 告警。"""
        tenant_ids = await self._list_tenants()
        for tenant_id in tenant_ids:
            try:
                positions = await self._aggregator.aggregate(tenant_id)
            except Exception as exc:  # noqa: BLE001 - 单租户异常不影响其他
                logger.warning("聚合持仓失败 tenant=%s err=%s", tenant_id, exc)
                continue
            await self._publish(tenant_id, positions)
            await self._check_alerts(tenant_id, positions)
            # 记录持仓数 / 盈亏指标(供业务 / 交易 / 风控看板)
            self._record_position_metrics(tenant_id, positions)

    def _record_position_metrics(self, tenant_id: uuid.UUID, positions: list) -> None:
        """按交易所聚合开仓数,按租户聚合累计盈亏,写入 Prometheus 指标。

        数据来自 PositionAggregator 的真实持仓(交易所 API + 本地已实现盈亏)。
        """
        try:
            count_by_exchange: dict[str, int] = {}
            total_pnl = 0.0
            for p in positions or []:
                ex = getattr(p, "exchange", "") or ""
                count_by_exchange[ex] = count_by_exchange.get(ex, 0) + 1
                total_pnl += float(getattr(p, "unrealized_pnl", 0.0) or 0.0)
                total_pnl += float(getattr(p, "realized_pnl", 0.0) or 0.0)
            tid = str(tenant_id)
            for ex, cnt in count_by_exchange.items():
                set_positions_open(tenant_id=tid, exchange=ex, count=cnt)
            set_pnl_total(tenant_id=tid, pnl_usd=total_pnl)
        except Exception:  # noqa: BLE001 - 指标记录不阻断监控循环
            pass

    async def _list_tenants(self) -> list[uuid.UUID]:
        """枚举所有租户(真实数据)。"""
        async with AsyncSessionLocal() as session:
            result = await session.execute(select(Tenant.id))
            return [row[0] for row in result.all()]

    # ---- 推送 ----

    async def _publish(self, tenant_id: uuid.UUID, positions: list) -> None:
        """发布持仓快照到 Redis pub/sub 频道(+ 盈亏汇总到 pnl 频道)。"""
        try:
            redis = get_redis()
            now_iso = datetime.now(tz=timezone.utc).isoformat()
            payload = json.dumps(
                {
                    "tenant_id": str(tenant_id),
                    "timestamp": now_iso,
                    "positions": [asdict(p) for p in positions],
                },
                default=str,
            )
            await redis.publish(_POSITIONS_CHANNEL.format(tenant_id=tenant_id), payload)

            # solo-20260728-001:同步发布盈亏汇总,前端「实时盈亏曲线」按点累积。
            # 字段与前端 ws 处理器对齐:total_pnl / unrealized_pnl / timestamp。
            total_unrealized = 0.0
            total_realized = 0.0
            for p in positions or []:
                total_unrealized += float(getattr(p, "unrealized_pnl", 0.0) or 0.0)
                total_realized += float(getattr(p, "realized_pnl", 0.0) or 0.0)
            pnl_payload = json.dumps(
                {
                    "tenant_id": str(tenant_id),
                    "timestamp": now_iso,
                    "total_pnl": total_unrealized + total_realized,
                    "unrealized_pnl": total_unrealized,
                    "realized_pnl": total_realized,
                }
            )
            await redis.publish(_PNL_CHANNEL.format(tenant_id=tenant_id), pnl_payload)
        except Exception as exc:  # noqa: BLE001 - 推送失败不阻断
            logger.warning("持仓推送失败 tenant=%s err=%s", tenant_id, exc)

    # ---- 告警 ----

    async def _check_alerts(self, tenant_id: uuid.UUID, positions: list) -> None:
        """逐持仓检查告警条件,触发则发通知事件(带去重)。

        亏损阈值 / 保证金率过低 / 临近强平触发时,除了发通知,还执行紧急市价平仓
        (作为 SL/TP 本地监控的兜底安全网,避免持仓呆滞不动)。所有交易所走统一路径。

        P0-C4 修复:告警去重(``_alerted``)与平仓重试(``_close_attempts``)分离。
        - 告警只发一次(条件持续期间不重复发);
        - 平仓失败按指数退避重试,最多 ``MAX_EMERGENCY_CLOSE_RETRIES`` 次;
        - 重试耗尽发 critical 告警并停止重试,直到条件恢复后重新计数。
        """
        current_keys: set[tuple[str, str, str, str]] = set()
        for p in positions:
            # 仅合约持仓有保证金 / 强平概念
            if p.trade_type != "futures":
                continue
            base = (str(tenant_id), p.exchange, p.symbol)

            # 1. 亏损阈值:未实现亏损占保证金比例 -> 告警 + 紧急平仓
            if (
                p.margin
                and p.margin > 0
                and p.unrealized_pnl < 0
                and abs(p.unrealized_pnl) / p.margin >= DEFAULT_LOSS_RATIO_THRESHOLD
            ):
                key = (*base, "loss_threshold")
                current_keys.add(key)
                if key not in self._alerted:
                    loss_ratio = abs(p.unrealized_pnl) / p.margin
                    await emit_event(
                        "position.loss_threshold",
                        {
                            "tenant_id": str(tenant_id),
                            "exchange": p.exchange,
                            "symbol": p.symbol,
                            "side": p.side,
                            "unrealized_pnl": p.unrealized_pnl,
                            "margin": p.margin,
                            "loss_ratio": loss_ratio,
                            "auto_close_triggered": True,
                        },
                    )
                    self._alerted.add(key)
                if self._should_attempt_close(key):
                    await self._try_emergency_close(
                        key, tenant_id, p, f"亏损阈值触发(loss_ratio={abs(p.unrealized_pnl) / p.margin:.2%})"
                    )

            # 2. 保证金率告警 -> 告警 + 紧急平仓(避免强平)
            notional = abs(p.amount) * (p.current_price or 0.0)
            if p.margin and notional > 0:
                margin_rate = p.margin / notional
                if margin_rate < DEFAULT_MARGIN_RATE_FLOOR:
                    key = (*base, "margin_warning")
                    current_keys.add(key)
                    if key not in self._alerted:
                        await emit_event(
                            "position.margin_warning",
                            {
                                "tenant_id": str(tenant_id),
                                "exchange": p.exchange,
                                "symbol": p.symbol,
                                "margin_rate": margin_rate,
                                "margin": p.margin,
                                "notional": notional,
                                "auto_close_triggered": True,
                            },
                        )
                        self._alerted.add(key)
                    if self._should_attempt_close(key):
                        await self._try_emergency_close(
                            key, tenant_id, p, f"保证金率过低(margin_rate={margin_rate:.2%})"
                        )

            # 3. 临近强平:标记价距强平价距离 -> 告警 + 紧急平仓
            if (
                p.liquidation_price is not None
                and p.current_price is not None
                and p.current_price > 0
            ):
                distance_pct = abs(
                    p.liquidation_price - p.current_price
                ) / p.current_price * 100.0
                if distance_pct <= DEFAULT_LIQUIDATION_DISTANCE_PCT:
                    key = (*base, "liquidation_warning")
                    current_keys.add(key)
                    if key not in self._alerted:
                        await emit_event(
                            "position.liquidation_warning",
                            {
                                "tenant_id": str(tenant_id),
                                "exchange": p.exchange,
                                "symbol": p.symbol,
                                "side": p.side,
                                "current_price": p.current_price,
                                "liquidation_price": p.liquidation_price,
                                "distance_pct": distance_pct,
                                "auto_close_triggered": True,
                            },
                        )
                        self._alerted.add(key)
                    if self._should_attempt_close(key):
                        await self._try_emergency_close(
                            key, tenant_id, p, f"临近强平(distance={distance_pct:.2f}%)"
                        )

        # 清理已恢复(不再触发)的告警去重项 + 重试计数,允许下次再次告警 / 重试
        stale = self._alerted - current_keys
        self._alerted -= stale
        for key in list(self._close_attempts.keys()):
            if key not in current_keys:
                self._close_attempts.pop(key, None)
                self._close_next_retry_at.pop(key, None)

    def _should_attempt_close(self, key: tuple[str, str, str, str]) -> bool:
        """C4:是否应在本轮尝试紧急平仓(退避 + 重试上限检查)。

        - 已达重试上限:返回 False(放弃重试,等待条件恢复后重新计数);
        - 在退避期内:返回 False;
        - 否则:返回 True(允许尝试)。
        """
        attempts = self._close_attempts.get(key, 0)
        if attempts >= MAX_EMERGENCY_CLOSE_RETRIES:
            return False
        now = datetime.now(tz=timezone.utc).timestamp()
        if self._close_next_retry_at.get(key, 0.0) > now:
            return False
        return True

    async def _try_emergency_close(
        self,
        key: tuple[str, str, str, str],
        tenant_id: uuid.UUID,
        position: object,
        reason: str,
    ) -> None:
        """C4:带重试计数的紧急平仓包装。

        - 成功:清理 _close_attempts / _close_next_retry_at(key 保留在 _alerted
          做告警去重,直到条件恢复被 stale 清理);
        - 失败且未超上限:increment attempts,设置 next_retry_at(指数退避);
        - 失败且超上限:发 critical 告警,_should_attempt_close 后续返回 False
          阻止重试,直到条件恢复(stale 清理 attempts)后重新计数。
        """
        success = await self._emergency_close(tenant_id, position, reason)
        if success:
            self._close_attempts.pop(key, None)
            self._close_next_retry_at.pop(key, None)
            return

        attempts = self._close_attempts.get(key, 0) + 1
        self._close_attempts[key] = attempts
        if attempts >= MAX_EMERGENCY_CLOSE_RETRIES:
            self._close_next_retry_at.pop(key, None)
            logger.critical(
                "紧急平仓重试 %d 次仍失败,放弃重试(需人工介入)"
                " tenant=%s symbol=%s reason=%s",
                MAX_EMERGENCY_CLOSE_RETRIES, tenant_id,
                getattr(position, "symbol", "?"), reason,
            )
            try:
                await emit_event("trade.error", {
                    "tenant_id": str(tenant_id),
                    "exchange": getattr(position, "exchange", ""),
                    "symbol": getattr(position, "symbol", ""),
                    "side": getattr(position, "side", ""),
                    "amount": float(getattr(position, "amount", 0) or 0),
                    "error_code": "emergency_close_give_up",
                    "severity": "critical",
                    "error_message": (
                        f"紧急平仓重试 {MAX_EMERGENCY_CLOSE_RETRIES} 次仍失败,"
                        f"已停止重试,请人工介入。reason={reason}"
                    ),
                })
            except Exception:  # noqa: BLE001
                pass
            return

        # 未超上限:安排下次重试(指数退避)
        backoff = _emergency_close_backoff_sec(attempts)
        self._close_next_retry_at[key] = (
            datetime.now(tz=timezone.utc).timestamp() + backoff
        )
        logger.warning(
            "紧急平仓失败(将重试)tenant=%s symbol=%s attempt=%d/%d next_retry_in=%.1fs",
            tenant_id, getattr(position, "symbol", "?"),
            attempts, MAX_EMERGENCY_CLOSE_RETRIES, backoff,
        )

    async def _emergency_close(
        self, tenant_id: uuid.UUID, position: object, reason: str
    ) -> bool:
        """紧急市价平仓(兜底安全网)。

        通过 ``OrderManager`` 下反向市价减仓单。所有交易所走统一路径
        (OrderManager -> ConnectionManager -> ccxt),无单所硬编码。

        P0-C4:返回 ``True`` 表示平仓成功,``False`` 表示失败。调用方
        ``_try_emergency_close`` 据此安排重试 / 告警。
        """
        try:
            from execution.exchange_adapter import (
                OrderRequest, OrderSide, OrderType, TradeType,
            )
            from execution.order_manager import OrderManager

            amount = float(getattr(position, "amount", 0) or 0)
            if amount <= 0:
                return True  # 无量可平视为成功
            side = getattr(position, "side", "long")
            exchange_id = getattr(position, "exchange", "")
            exchange_val = (
                exchange_id.value if hasattr(exchange_id, "value") else str(exchange_id)
            )
            # long 仓 -> sell 平仓;short 仓 -> buy 平仓
            close_side = OrderSide.sell if side == "long" else OrderSide.buy
            req = OrderRequest(
                exchange=exchange_val,
                symbol=getattr(position, "symbol", ""),
                trade_type=TradeType.futures,
                side=close_side,
                order_type=OrderType.market,
                amount=amount,
                is_testnet=bool(getattr(position, "is_testnet", False)),
                # client_order_id 走 OrderManager 统一生成(OKX 仅接受字母数字,
                # 原 emc- 含 `-` 触发 sCode 51000,2026-07-25 CLEAN-5 B5 修复)
                client_order_id=OrderManager._gen_client_order_id(tenant_id, tag="emc"),
            )
            logger.warning(
                "紧急平仓触发 tenant=%s exchange=%s symbol=%s side=%s amount=%s reason=%s",
                tenant_id, exchange_val, req.symbol, side, amount, reason,
            )
            async with AsyncSessionLocal() as session:
                mgr = OrderManager()
                await mgr.place_order(session, tenant_id, req)
                await session.commit()
            await emit_event(
                "position.emergency_closed",
                {
                    "tenant_id": str(tenant_id),
                    "exchange": exchange_val,
                    "symbol": req.symbol,
                    "side": side,
                    "amount": amount,
                    "reason": reason,
                },
            )
            return True
        except Exception as exc:  # noqa: BLE001 - 平仓失败返回 False,由调用方重试
            logger.exception(
                "紧急平仓失败 tenant=%s symbol=%s reason=%s: %s",
                tenant_id, getattr(position, "symbol", "?"), reason, exc,
            )
            return False


__all__ = [
    "PositionMonitor",
    "DEFAULT_PUSH_INTERVAL_SEC",
    "DEFAULT_LOSS_RATIO_THRESHOLD",
    "DEFAULT_MARGIN_RATE_FLOOR",
    "DEFAULT_LIQUIDATION_DISTANCE_PCT",
    "MAX_EMERGENCY_CLOSE_RETRIES",
]
