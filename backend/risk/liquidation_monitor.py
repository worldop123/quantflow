"""强平监控:轮询合约持仓,接近强平时警告,实际强平时通知。

``LiquidationMonitor`` 在 main.py lifespan 启动,按 ``liquidation_check_interval_sec``
(默认 15s)轮询所有 open 合约持仓(trade_type=futures),对有 ``liquidation_price``
的持仓计算距强平价的距离百分比,低于阈值时发 ``position.liquidation_warning``;
持仓从 DB 消失(被交易所强平)且之前接近强平时发 ``risk.liquidation_executed``。

设计原则(用户明确要求):
- 合约交易需要详细、完整、频繁的通知(强平是最高优先级告警);
- 不破坏持仓保护逻辑(只读取 Position 表,不修改);
- 通知异常降级跳过,绝不阻塞监控循环;
- 每个持仓的 warning 告警去重(避免每个轮询周期都发),默认 5 分钟内不重复。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from common.config import settings
from common.db import AsyncSessionLocal
from common.models import Exchange, Position, PositionStatus, TraderTradeType
from execution.connection_manager import get_connection_manager
from notifications import emit_event
from sqlalchemy import select

logger = logging.getLogger(__name__)

# warning 去重窗口(秒,默认 300s = 5 分钟,避免每个轮询周期都发)
_WARNING_DEDUP_SEC = 300.0
# 无 API Key 跳过缓存 TTL(秒):租户在某交易所无 API Key 时,
# 暂时跳过该组合的持仓检查,避免每 15s 重复报错刷屏(2026-07-27 修复)
_NO_KEY_SKIP_SEC: float = 300.0


@dataclass
class _PosState:
    """持仓监控状态(内存追踪,用于消失检测 + warning 去重)。"""

    tenant_id: uuid.UUID
    trader_id: uuid.UUID | None
    exchange: str
    symbol: str
    side: str
    amount: float
    entry_price: float
    liquidation_price: float | None
    leverage: int
    margin: float
    last_warned_at: float = 0.0  # 上次发 warning 的 timestamp(用于去重)


class LiquidationMonitor:
    """强平监控单例。

    - ``start()``:启动 worker 协程(应用 lifespan 调用)。
    - ``stop()``:取消 worker 并等待退出。
    - 轮询 ``Position`` 表的 open 合约持仓,计算距强平距离,触发告警。
    """

    _instance: LiquidationMonitor | None = None

    def __init__(self) -> None:
        self._task: asyncio.Task[None] | None = None
        # 上次轮询的持仓状态:key = (tenant_id, exchange, symbol, side) → _PosState
        self._last_states: dict[tuple, _PosState] = {}
        # 无 API Key 跳过缓存:(tenant_id, exchange, is_testnet) → expire_at(monotonic)
        # 缓存命中时跳过该组合的所有持仓检查,避免每 15s 重复报错刷屏。
        # TTL=_NO_KEY_SKIP_SEC(5 分钟),到期后重试一次(用户可能刚添加了 Key)。
        self._no_key_cache: dict[tuple, float] = {}

    @classmethod
    def get_instance(cls) -> LiquidationMonitor:
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        cls._instance = None

    # ---------------- 生命周期 ----------------

    async def start(self) -> None:
        """启动 worker(若未启动)。"""
        if not settings.liquidation_monitor_enabled:
            logger.info("强平监控已禁用(liquidation_monitor_enabled=False)")
            return
        if self._task is not None and not self._task.done():
            return
        self._task = asyncio.create_task(
            self._poll_loop(), name="liquidation-monitor-worker"
        )
        logger.info(
            "LiquidationMonitor worker 已启动,轮询间隔=%ss 阈值=%s",
            settings.liquidation_check_interval_sec,
            settings.liquidation_warning_threshold,
        )

    async def stop(self) -> None:
        """取消 worker 并等待退出。"""
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        logger.info("LiquidationMonitor worker 已停止")

    # ---------------- 轮询循环 ----------------

    async def _poll_loop(self) -> None:
        """消费循环:按间隔轮询,异常不退出。"""
        while True:
            try:
                await self._tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.exception("LiquidationMonitor tick 异常: %s", exc)
            await asyncio.sleep(settings.liquidation_check_interval_sec)

    async def _tick(self) -> None:
        """单次轮询:查询 open 合约持仓 → 检查距强平距离 → 触发告警。"""
        # 1. 查询所有 open 合约持仓(有 liquidation_price 的)
        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(Position).where(
                    Position.status == PositionStatus.open,
                    Position.trade_type == TraderTradeType.futures,
                    Position.liquidation_price.is_not(None),
                )
            )
            positions = list(result.scalars().all())

        # 2. 构建本次轮询的持仓状态
        current_states: dict[tuple, _PosState] = {}
        current_keys: set[tuple] = set()
        for pos in positions:
            key = (pos.tenant_id, pos.exchange.value, pos.symbol, pos.side)
            current_keys.add(key)
            # 保留上次 warned 时间(去重)
            last_state = self._last_states.get(key)
            last_warned = last_state.last_warned_at if last_state else 0.0
            current_states[key] = _PosState(
                tenant_id=pos.tenant_id,
                trader_id=pos.trader_id,
                exchange=pos.exchange.value,
                symbol=pos.symbol,
                side=pos.side,
                amount=float(pos.amount or 0),
                entry_price=float(pos.entry_price or 0),
                liquidation_price=(
                    float(pos.liquidation_price) if pos.liquidation_price else None
                ),
                leverage=pos.leverage,
                margin=float(pos.margin) if pos.margin is not None else 0.0,
                last_warned_at=last_warned,
            )

        # 3. 检查消失的持仓(被强平)→ emit risk.liquidation_executed
        disappeared_keys = set(self._last_states.keys()) - current_keys
        for key in disappeared_keys:
            old_state = self._last_states[key]
            # 只对之前有 liquidation_price 的持仓发强平通知
            # (无 liquidation_price 的可能是用户主动平仓,不报强平)
            if old_state.liquidation_price is not None and old_state.last_warned_at > 0:
                await self._emit_liquidation_executed(old_state)

        # 4. 对当前持仓检查距强平距离 → emit position.liquidation_warning
        cm = get_connection_manager()
        now_ts = datetime.now(tz=timezone.utc).timestamp()
        import time as _time
        now_mono = _time.monotonic()
        for key, state in current_states.items():
            if state.liquidation_price is None or state.amount <= 0:
                continue
            # 无 API Key 跳过缓存:(tenant, exchange, testnet) 命中则跳过
            # 避免租户无 Key 时每 15s 重复报错刷屏(2026-07-27 修复)
            no_key_key = (state.tenant_id, state.exchange, True)
            skip_until = self._no_key_cache.get(no_key_key)
            if skip_until is not None and now_mono < skip_until:
                continue  # 缓存有效期内跳过
            try:
                # 获取最新价(通过 ConnectionManager 复用连接)
                exchange_enum = Exchange(state.exchange)
                conn = await cm.get_connection(
                    state.tenant_id, exchange_enum, is_testnet=True
                )
                ccxt_inst = getattr(conn.adapter, "_ccxt")  # noqa: SLF001
                ticker = await ccxt_inst.fetch_ticker(state.symbol)
                current_price = float(ticker.get("last") or ticker.get("close") or 0)
                if current_price <= 0:
                    continue

                # 计算距强平价的距离百分比
                liq_price = state.liquidation_price
                if state.side == "long":
                    # long:强平价在下方,distance = (current - liq) / current
                    distance_pct = (
                        (current_price - liq_price) / current_price * 100
                    )
                else:
                    # short:强平价在上方,distance = (liq - current) / current
                    distance_pct = (
                        (liq_price - current_price) / current_price * 100
                    )

                # 距强平 < 阈值(默认 1.5%)时警告
                # 注:阈值含义=距强平价的距离百分比,不是维持保证金率
                # 1.5% 距离 = 极接近强平,需立即告警
                warning_threshold_pct = (
                    settings.liquidation_warning_threshold
                )
                if distance_pct < warning_threshold_pct:
                    # 去重:5 分钟内不重复告警同一持仓
                    if now_ts - state.last_warned_at < _WARNING_DEDUP_SEC:
                        continue
                    state.last_warned_at = now_ts
                    await self._emit_liquidation_warning(
                        state, current_price, liq_price, distance_pct
                    )
            except Exception as exc:  # noqa: BLE001
                # 无 API Key:加入跳过缓存,5 分钟内不再重试该组合
                # 避免每 15s 重复报错刷屏(用户添加 Key 后 5 分钟自动恢复)
                exc_msg = str(exc)
                if "未找到租户" in exc_msg and "API Key" in exc_msg:
                    self._no_key_cache[no_key_key] = now_mono + _NO_KEY_SKIP_SEC
                    logger.info(
                        "LiquidationMonitor 跳过 %s/%s(testnet):租户无 API Key,"
                        "5 分钟内不再检查该组合的持仓(共 %d 个)",
                        state.exchange, state.tenant_id,
                        sum(1 for k in current_states
                            if k[0] == state.tenant_id and k[1] == state.exchange),
                    )
                else:
                    logger.debug(
                        "LiquidationMonitor 检查持仓失败 symbol=%s: %s",
                        state.symbol, exc,
                    )

        # 5. 更新内存状态
        self._last_states = current_states

    # ---------------- 通知发送 ----------------

    async def _emit_liquidation_warning(
        self,
        state: _PosState,
        current_price: float,
        liq_price: float,
        distance_pct: float,
    ) -> None:
        """发 position.liquidation_warning(接近强平预警)。"""
        payload: dict[str, Any] = {
            "tenant_id": str(state.tenant_id),
            "trader_id": str(state.trader_id) if state.trader_id else "",
            "exchange": state.exchange,
            "symbol": state.symbol,
            "side": state.side,
            "amount": state.amount,
            "entry_price": state.entry_price,
            "current_price": current_price,
            "liquidation_price": liq_price,
            "distance_pct": round(distance_pct, 2),
            "leverage": state.leverage,
            "margin": state.margin,
            "severity": "critical",
            "reason": f"距强平价仅 {distance_pct:.2f}%,接近强平",
        }
        try:
            await emit_event("position.liquidation_warning", payload)
            logger.warning(
                "强平预警 tenant=%s symbol=%s side=%s distance=%.2f%% "
                "current=%s liq=%s",
                state.tenant_id, state.symbol, state.side,
                distance_pct, current_price, liq_price,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("强平预警通知发送失败 symbol=%s: %s", state.symbol, exc)

    async def _emit_liquidation_executed(self, state: _PosState) -> None:
        """发 risk.liquidation_executed(持仓已被交易所强平)。

        触发条件:上次轮询存在且有 liquidation_price,本次轮询消失。
        (用户主动平仓的持仓通常无 liquidation_price 或 last_warned_at=0,不会误报)
        """
        # 估算已实现盈亏(用强平价作为平仓价)
        liq_price = state.liquidation_price or 0
        if state.side == "long":
            realized = (liq_price - state.entry_price) * state.amount
        else:
            realized = (state.entry_price - liq_price) * state.amount
        cost_basis = state.entry_price * state.amount
        loss_ratio = (realized / cost_basis * 100) if cost_basis > 0 else 0.0

        payload: dict[str, Any] = {
            "tenant_id": str(state.tenant_id),
            "trader_id": str(state.trader_id) if state.trader_id else "",
            "exchange": state.exchange,
            "symbol": state.symbol,
            "side": state.side,
            "amount": state.amount,
            "entry_price": state.entry_price,
            "liquidation_price": liq_price,
            "current_price": liq_price,  # 强平时标记价≈强平价
            "realized_pnl": round(realized, 4),
            "loss_ratio": round(loss_ratio, 2),
            "leverage": state.leverage,
            "margin": state.margin,
            "severity": "critical",
            "reason": "持仓已被交易所强平(从 DB 消失)",
        }
        try:
            await emit_event("risk.liquidation_executed", payload)
            logger.critical(
                "强平执行通知 tenant=%s symbol=%s side=%s amount=%s "
                "entry=%s liq=%s realized=%s loss_ratio=%.2f%%",
                state.tenant_id, state.symbol, state.side, state.amount,
                state.entry_price, liq_price, realized, loss_ratio,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "强平执行通知发送失败 symbol=%s: %s", state.symbol, exc
            )


def get_liquidation_monitor() -> LiquidationMonitor:
    """返回全局 LiquidationMonitor 单例。"""
    return LiquidationMonitor.get_instance()


__all__ = ["LiquidationMonitor", "get_liquidation_monitor"]
