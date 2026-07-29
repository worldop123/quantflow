"""持仓保护:开仓后自动挂止盈止损(统一入口,所有交易所一致)。

``PositionGuard`` 在每次开仓 / 加仓成交后调用,确保任何持仓都有止盈止损保护,
绝不留裸仓。逻辑统一,所有交易所走相同路径,无单所硬编码:

1. **确定 SL/TP 价格**:优先用决策(``decision.stop_loss`` / ``take_profit``);
   决策未提供时按 ``settings.position_default_*_pct`` 默认百分比推导;
2. **尝试原生条件单**:支持原生 SL/TP 的交易所(``ConditionalOrderManager``)
   下交易所服务端触发单,由交易所保证实时性;
3. **降级本地监控**:不支持原生条件单的交易所,注册 ``LocalStopMonitor``
   本地轮询触发市价平仓(默认 2s 轮询,接近实时);
4. **加仓更新**:同向加仓时先移除旧监控条目再按新均价 / 新数量重新注册,
   避免 SL/TP 与加仓后持仓不匹配。

设计原则(用户明确要求):
- 所有交易所逻辑一致,不单独修改一个交易所;
- 全面调用交易所相关 API 操作,不做硬编码硬操作;
- 实时监控,开仓后即时注册,不留时间窗口;
- 无幽灵持仓:加仓 / 平仓同步更新本地监控,避免残留触发。
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from common.config import settings
from execution.connection_manager import get_connection_manager
from execution.exchange_adapter import ExchangeError, TradeType
from notifications import emit_event
from risk.conditional_orders import ConditionalOrderManager
from risk.local_stop_monitor import LocalStopEntry, LocalStopMonitor

if TYPE_CHECKING:
    from common.models import Exchange

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ProtectionResult:
    """``attach_protection`` 返回值:保护挂单结果。

    - ``mode``:native / local_degraded / skipped / failed,与原返回字符串语义一致;
    - ``stop_loss`` / ``take_profit``:实际生效的止盈止损价(native 模式下为挂单价);
    - ``sl_order_id`` / ``tp_order_id``:原生条件单订单号(撤改时用);本地降级为 None。

    旧调用方仅消费 ``mode``(字符串),此处为 dataclass 保持向后兼容(赋值后
    按 ``.mode`` 取值即可)。新增字段供在线修改止盈止损时撤旧单 + 回写 Position。
    """

    mode: str
    stop_loss: float | None = None
    take_profit: float | None = None
    sl_order_id: str | None = None
    tp_order_id: str | None = None


def _compute_default_prices(
    entry_price: float, side: str
) -> tuple[float, float]:
    """按默认百分比推导止损 / 止盈价格。

    long 仓:止损 = entry * (1 - sl_pct),止盈 = entry * (1 + tp_pct);
    short 仓:止损 = entry * (1 + sl_pct),止盈 = entry * (1 - tp_pct)。

    2026-07-29 v24 手续费修复:止盈价必须覆盖来回手续费(开仓+平仓 taker ~0.12%),
    否则触发止盈时实际净利为负(用户反馈"一直扣手续费")。
    现在止盈价额外加 fee_buffer,确保触发时净利 ≥ tp_pct - fee > 0。
    止损价保持原样(止损时亏损 = sl_pct + fee,这是不可避免的成本)。
    """
    sl_pct = settings.position_default_stop_loss_pct
    tp_pct = settings.position_default_take_profit_pct
    # 来回手续费缓冲(开仓+平仓),止盈价必须超过此值才有净利
    fee_buffer = float(getattr(settings, "fee_round_trip_pct", 0.0012))
    # 止盈价加手续费缓冲:确保触发时价格变动 > tp_pct + fee → 净利 > tp_pct
    tp_pct_with_fee = tp_pct + fee_buffer
    if side == "short":
        return entry_price * (1 + sl_pct), entry_price * (1 - tp_pct_with_fee)
    # long(现货统一按 long 处理)
    return entry_price * (1 - sl_pct), entry_price * (1 + tp_pct_with_fee)


class PositionGuard:
    """持仓保护单例:开仓 / 加仓后自动挂止盈止损。

    单例语义:全局共享 ``ConditionalOrderManager`` 与 ``LocalStopMonitor``。
    由 ``ExecutionOrchestrator._apply_fill_to_position`` 在成交回报后调用。
    """

    _instance: PositionGuard | None = None

    def __init__(self) -> None:
        self._cm = get_connection_manager()
        self._conditional_mgr = ConditionalOrderManager()
        self._local_monitor = LocalStopMonitor.get_instance()

    @classmethod
    def get_instance(cls) -> PositionGuard:
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        cls._instance = None

    async def attach_protection(
        self,
        tenant_id: uuid.UUID,
        trader_id: uuid.UUID | None,
        exchange: Exchange,
        is_testnet: bool,
        symbol: str,
        side: str,
        amount: float,
        entry_price: float,
        trade_type: TradeType,
        decision_stop_loss: float | None = None,
        decision_take_profit: float | None = None,
    ) -> str:
        """为持仓挂止盈止损保护,返回模式标记。

        Args:
            entry_price: 成交均价(加权平均),用于推导默认 SL/TP。
            decision_stop_loss / decision_take_profit: 决策携带的 SL/TP;
                为 None 时按默认百分比推导。
            trade_type: 现货 / 合约 / 期权;现货通常无止损需求,但仍按 long
                仓挂保护(卖出止盈止损),与合约逻辑一致。

        Returns:
            ProtectionResult(.mode = "native" | "local_degraded" | "skipped" | "failed")
        """
        if not settings.position_guard_enabled:
            # H1:全局禁用时必须告警(原仅静默 skipped,运维误关闭后所有持仓零保护无感知)。
            logger.error(
                "position_guard 全局已禁用!tenant=%s symbol=%s side=%s 持仓无 SL/TP 保护。"
                "请检查 settings.position_guard_enabled —— 误关闭会导致资金无限亏损风险。",
                tenant_id, symbol, side,
            )
            return ProtectionResult(mode="skipped")
        if amount <= 0 or entry_price <= 0:
            return ProtectionResult(mode="skipped")
        if side not in ("long", "short"):
            return ProtectionResult(mode="skipped")

        # 1. 确定 SL/TP 价格
        sl_price = float(decision_stop_loss) if decision_stop_loss else None
        tp_price = float(decision_take_profit) if decision_take_profit else None
        if sl_price is None or tp_price is None:
            default_sl, default_tp = _compute_default_prices(entry_price, side)
            if sl_price is None:
                sl_price = default_sl
            if tp_price is None:
                tp_price = default_tp

        # 2. 加仓场景:先移除旧的本地监控条目(避免 SL/TP 与新持仓不匹配)
        key = LocalStopMonitor._entry_key(  # noqa: SLF001
            tenant_id, exchange.value, symbol, side
        )
        await self._local_monitor.remove(key)

        # 2026-07-28 用户明确要求:不相信交易所端硬止损(触发延迟/失效发现太晚),
        # 所有持仓统一走本地动态监控 —— 2s 轮询最新价,触发立即主动调交易所 API
        # 下市价 reduceOnly 平仓单。position_guard_prefer_native=False(默认)时
        # 跳过原生条件单,直接注册 LocalStopMonitor。
        if not settings.position_guard_prefer_native:
            return await self._register_local(
                tenant_id, trader_id, exchange, is_testnet,
                symbol, side, amount, sl_price, tp_price, entry_price,
            )

        # 3. 尝试原生条件单
        try:
            conn = await self._cm.get_connection(tenant_id, exchange, is_testnet)
        except ExchangeError as exc:
            logger.warning(
                "持仓保护获取连接失败 tenant=%s exchange=%s: %s,降级本地监控",
                tenant_id, exchange.value, exc,
            )
            return await self._register_local(
                tenant_id, trader_id, exchange, is_testnet,
                symbol, side, amount, sl_price, tp_price, entry_price,
            )

        close_side = "sell" if side == "long" else "buy"
        # QF-PROT-2(2026-07-26):原生条件单下单可能抛异常(OKX "Parameter ccy
        # can not be empty" / 网络错误 / 鉴权失败等),原代码未捕获异常直接传播
        # 到外层 _attach_protection(_delta) 的 try/except,被标记为 "failed"
        # 而非降级到本地监控。修复:捕获异常后降级本地监控,确保 SL/TP 仍有
        # LocalStopMonitor 兜底(绝不留裸仓)。
        try:
            sl_result = await self._conditional_mgr.place_stop_loss(
                conn, symbol, amount, sl_price, close_side
            )
            tp_result = await self._conditional_mgr.place_take_profit(
                conn, symbol, amount, tp_price, close_side
            )
        except Exception as native_exc:  # noqa: BLE001
            logger.warning(
                "原生条件单下单异常 tenant=%s exchange=%s symbol=%s side=%s: %s,"
                "降级本地监控兜底",
                tenant_id, exchange.value, symbol, side, native_exc,
            )
            return await self._register_local(
                tenant_id, trader_id, exchange, is_testnet,
                symbol, side, amount, sl_price, tp_price, entry_price,
            )

        # 4. 不支持原生 -> 降级本地监控
        if sl_result.unsupported and tp_result.unsupported:
            return await self._register_local(
                tenant_id, trader_id, exchange, is_testnet,
                symbol, side, amount, sl_price, tp_price, entry_price,
            )

        # 5. 原生支持但下单失败 -> 仍降级本地监控兜底(绝不留裸仓)
        # H2:原逻辑 `not sl_placed and not tp_placed` 仅检查"双边都失败",
        # 单边成功另一边失败时仍报告 mode=native(单边无限敞口)。
        # 修复:任一边未挂成功即降级本地监控,确保 SL+TP 双侧均有保护。
        # 已挂成功的原生单作为备份(本地监控触发时若仓位已平则 close 失败优雅降级)。
        if not sl_result.placed or not tp_result.placed:
            logger.warning(
                "原生条件单下单不全成功 tenant=%s symbol=%s sl_placed=%s tp_placed=%s "
                "sl_err=%s tp_err=%s,降级本地监控兜底(单边失败不再报告 native)",
                tenant_id, symbol, sl_result.placed, tp_result.placed,
                sl_result.error, tp_result.error,
            )
            return await self._register_local(
                tenant_id, trader_id, exchange, is_testnet,
                symbol, side, amount, sl_price, tp_price, entry_price,
            )

        mode = "native"
        logger.info(
            "持仓保护(原生)tenant=%s exchange=%s symbol=%s side=%s amount=%s "
            "sl=%s tp=%s sl_placed=%s tp_placed=%s",
            tenant_id, exchange.value, symbol, side, amount,
            sl_price, tp_price, sl_result.placed, tp_result.placed,
        )
        await emit_event(
            "position.protection_attached",
            {
                "tenant_id": str(tenant_id),
                "exchange": exchange.value,
                "symbol": symbol,
                "side": side,
                "amount": amount,
                "stop_loss": sl_price,
                "take_profit": tp_price,
                "mode": mode,
                "sl_placed": sl_result.placed,
                "tp_placed": tp_result.placed,
            },
        )
        return ProtectionResult(
            mode=mode,
            stop_loss=sl_price,
            take_profit=tp_price,
            sl_order_id=sl_result.order_id if sl_result.placed else None,
            tp_order_id=tp_result.order_id if tp_result.placed else None,
        )

    async def _register_local(
        self,
        tenant_id: uuid.UUID,
        trader_id: uuid.UUID | None,
        exchange: Exchange,
        is_testnet: bool,
        symbol: str,
        side: str,
        amount: float,
        sl_price: float,
        tp_price: float,
        entry_price: float,
    ) -> ProtectionResult:
        """降级注册本地监控条目。"""
        entry = LocalStopEntry(
            tenant_id=tenant_id,
            trader_id=trader_id,
            exchange_id=exchange.value,
            is_testnet=is_testnet,
            symbol=symbol,
            side=side,
            amount=amount,
            stop_loss=sl_price,
            take_profit=tp_price,
            entry_price=entry_price,  # 2026-07-28:微利止盈检查需要
        )
        await self._local_monitor.register(entry)
        logger.info(
            "持仓保护(本地降级)tenant=%s exchange=%s symbol=%s side=%s amount=%s "
            "sl=%s tp=%s",
            tenant_id, exchange.value, symbol, side, amount, sl_price, tp_price,
        )
        await emit_event(
            "position.protection_attached",
            {
                "tenant_id": str(tenant_id),
                "exchange": exchange.value,
                "symbol": symbol,
                "side": side,
                "amount": amount,
                "stop_loss": sl_price,
                "take_profit": tp_price,
                "mode": "local_degraded",
            },
        )
        return ProtectionResult(
            mode="local_degraded",
            stop_loss=sl_price,
            take_profit=tp_price,
        )

    async def detach_protection(
        self,
        tenant_id: uuid.UUID,
        exchange: Exchange,
        symbol: str,
        side: str,
    ) -> None:
        """平仓后移除本地监控条目(原生条件单由交易所按 reduceOnly 自动失效)。

        避免幽灵触发:平仓后残留监控条目会在下次价格触发时误下单。
        """
        key = LocalStopMonitor._entry_key(  # noqa: SLF001
            tenant_id, exchange.value, symbol, side
        )
        await self._local_monitor.remove(key)


def get_position_guard() -> PositionGuard:
    """返回全局 PositionGuard 单例。"""
    return PositionGuard.get_instance()


__all__ = ["PositionGuard", "ProtectionResult", "get_position_guard"]
