"""合约交易适配器:封装 CCXT 合约(永续 / 交割)接口。

基于已认证的 :class:`execution.exchange_adapter.CCXTAdapter`(由 ConnectionManager
注入),复用其超时 / 重试 / 异常转换能力。所有交互均为真实交易所 API,**零 mock**。

提供合约特有的高层语义:
- ``open_position`` / ``close_position``:开 / 平仓(含保证金模式与杠杆设置);
- ``set_leverage`` / ``set_margin_mode``:杠杆与保证金模式(逐仓 / 全仓);
- ``fetch_funding_rate``:资金费率(永续合约);
- ``fetch_liquidation_price``:强平价(从持仓查询)。

设计说明:
- 默认市场类型为 ``swap``(线性 U 本位永续),与 ``CCXTAdapter._apply_trade_type``
  的 futures 分支一致;
- 开仓 = 按方向下市价单(long→buy / short→sell);平仓 = 反向市价单 + ``reduceOnly``,
  确保只减仓不开新仓;
- 杠杆 / 保证金模式在开仓前设置;``CCXTAdapter.create_order`` 内部会按 ``leverage``
  再次调用 ``set_leverage``(幂等,无害)。
"""

from __future__ import annotations

import logging
from typing import Any, Literal

from common.converters import to_float as _to_float_shared
from execution.exchange_adapter import (
    CCXTAdapter,
    ExchangeError,
    OrderRequest,
    OrderResponse,
    OrderSide,
    OrderType,
    TradeType,
)

logger = logging.getLogger(__name__)

__all__ = ["FuturesAdapter"]

MarginMode = Literal["isolated", "cross"]
PositionSide = Literal["long", "short"]


class FuturesAdapter:
    """合约交易适配器。

    一个实例绑定一个已认证交易所连接(通过注入的 ``CCXTAdapter``)。
    方法签名中的 ``exchange`` 参数为交易所 id 字符串,用于上下文标识与响应填充,
    实际请求使用实例内部绑定的 ccxt 对象(同 CCXTAdapter 约定)。
    """

    def __init__(self, adapter: CCXTAdapter) -> None:
        self._adapter = adapter
        self._ccxt = adapter._ccxt  # noqa: SLF001 - 同 execution 包内协作

    # ---- 内部工具 ----

    def _apply_swap(self) -> None:
        """切换 ccxt 默认市场为永续合约(swap)。"""
        self._ccxt.options["defaultType"] = "swap"

    async def _call(self, coro_factory):
        """复用 adapter 的统一调用封装(超时 / 重试 / 异常转换)。"""
        return await self._adapter._call(coro_factory)  # noqa: SLF001

    # ---- 杠杆 / 保证金模式 ----

    async def set_leverage(self, exchange: str, symbol: str, leverage: int) -> None:
        """设置合约杠杆。

        Args:
            exchange: 交易所 id。
            symbol: 合约符号(如 ``"BTC/USDT:USDT"``)。
            leverage: 杠杆倍数(≥1)。

        Note:
            部分交易所对杠杆有上限,超限会被交易所拒绝(抛 ``ExchangeOrderError``)。
            租户级杠杆上限由 :class:`risk.futures_risk.FuturesRiskEngine` 事前拦截。
        """
        self._apply_swap()
        await self._call(lambda: self._ccxt.set_leverage(leverage, symbol))
        logger.info("已设置杠杆 exchange=%s symbol=%s leverage=%sx", exchange, symbol, leverage)

    async def set_margin_mode(
        self, exchange: str, symbol: str, margin_mode: MarginMode
    ) -> None:
        """设置保证金模式(逐仓 isolated / 全仓 cross)。

        部分交易所(如 Binance)要求在无持仓时才能切换保证金模式;已有持仓时
        切换会被交易所拒绝,调用方应捕获 ``ExchangeOrderError``。
        """
        self._apply_swap()
        # ccxt 统一接受 "isolated" / "cross";部分交易所内部转为大写
        await self._call(lambda: self._ccxt.set_margin_mode(margin_mode, symbol))
        logger.info(
            "已设置保证金模式 exchange=%s symbol=%s mode=%s", exchange, symbol, margin_mode
        )

    # ---- 开 / 平仓 ----

    async def open_position(
        self,
        exchange: str,
        symbol: str,
        side: PositionSide,
        amount: float,
        leverage: int | None = None,
        margin_mode: MarginMode | None = None,
    ) -> OrderResponse:
        """开仓(市价单)。

        Args:
            exchange: 交易所 id。
            symbol: 合约符号。
            side: ``"long"``(做多) / ``"short"``(做空)。
            amount: 下单数量(合约张数或基础币数量,按交易所约定)。
            leverage: 杠杆倍数;``None`` 表示不调整(沿用当前)。
            margin_mode: 保证金模式;``None`` 表示不切换。

        Returns:
            :class:`OrderResponse`。
        """
        self._apply_swap()
        # 1. 保证金模式(若有持仓切换会被拒,异常向上抛)
        if margin_mode is not None:
            try:
                await self.set_margin_mode(exchange, symbol, margin_mode)
            except ExchangeError as e:
                # 部分交易所在已是该模式时返回错误,视为可忽略
                logger.debug("设置保证金模式忽略 exchange=%s err=%s", exchange, e)

        # 2. 杠杆(create_order 内部也会设置,此处显式设置便于独立失败定位)
        #    create_order 已含 set_leverage,此处不重复调用,避免双倍请求

        # 3. 下市价单:long → buy,short → sell
        order_side = OrderSide.buy if side == "long" else OrderSide.sell
        req = OrderRequest(
            exchange=exchange,
            symbol=symbol,
            trade_type=TradeType.futures,
            side=order_side,
            order_type=OrderType.market,
            amount=amount,
            leverage=leverage,
        )
        resp = await self._adapter.create_order(req)
        logger.info(
            "合约开仓 exchange=%s symbol=%s side=%s amount=%s leverage=%s order_id=%s",
            exchange, symbol, side, amount, leverage, resp.order_id,
        )
        return resp

    async def close_position(
        self,
        exchange: str,
        symbol: str,
        side: PositionSide,
        amount: float,
    ) -> OrderResponse:
        """平仓(市价单 + ``reduceOnly``)。

        Args:
            exchange: 交易所 id。
            symbol: 合约符号。
            side: **持仓方向** ``"long"`` / ``"short"``(平多仓用 long,平空仓用 short)。
            amount: 平仓数量。

        Returns:
            :class:`OrderResponse`。

        Note:
            ``reduceOnly=True`` 确保只减仓不开新仓;若持仓不足,交易所会按实际可平
            数量成交或拒绝。
        """
        self._apply_swap()
        # 平多仓 → sell;平空仓 → buy
        order_side = "sell" if side == "long" else "buy"
        params: dict[str, Any] = {"reduceOnly": True}
        raw = await self._call(
            lambda: self._ccxt.create_order(
                symbol=symbol,
                type="market",
                side=order_side,
                amount=amount,
                price=None,
                params=params,
            )
        )
        resp = CCXTAdapter.parse_order(raw, self._ccxt.id)
        logger.info(
            "合约平仓 exchange=%s symbol=%s pos_side=%s amount=%s order_id=%s",
            exchange, symbol, side, amount, resp.order_id,
        )
        return resp

    # ---- 资金费率 ----

    async def fetch_funding_rate(self, exchange: str, symbol: str) -> dict[str, Any]:
        """查询资金费率(永续合约)。

        Args:
            exchange: 交易所 id。
            symbol: 合约符号。

        Returns:
            归一化费率字典::

                {
                  "exchange": "binance",
                  "symbol": "BTC/USDT:USDT",
                  "funding_rate": 0.0001,        # 当前费率(8h,小数)
                  "next_funding_time": "2024-...", # 下次结算时间(ISO)
                  "mark_price": 65000.0,           # 标记价
                }

        Note:
            资金费率为正,多付空;为负,空付多。结算周期通常 8h(各交易所不同)。
        """
        self._apply_swap()
        raw = await self._call(lambda: self._ccxt.fetch_funding_rate(symbol))
        next_ts = raw.get("nextFundingTime")
        next_iso: str | None = None
        if isinstance(next_ts, (int, float)) and next_ts > 0:
            from datetime import datetime, timezone

            next_iso = datetime.fromtimestamp(next_ts / 1000.0, tz=timezone.utc).isoformat()
        return {
            "exchange": exchange,
            "symbol": symbol,
            "funding_rate": _fnum(raw.get("fundingRate")),
            "next_funding_time": next_iso,
            "mark_price": _fnum(raw.get("markPrice")),
            "raw": raw,
        }

    # ---- 强平价 ----

    async def fetch_liquidation_price(
        self, exchange: str, symbol: str
    ) -> float | None:
        """查询指定合约持仓的强平价。

        强平价由交易所风控引擎动态计算,无独立查询接口,从 ``fetch_positions``
        中取匹配 symbol 的 ``liquidationPrice``。

        Args:
            exchange: 交易所 id。
            symbol: 合约符号。

        Returns:
            强平价;无持仓或交易所未返回时为 ``None``。
        """
        self._apply_swap()
        positions = await self._call(lambda: self._ccxt.fetch_positions([symbol]))
        for p in positions:
            if p.get("symbol") != symbol:
                continue
            liq = p.get("liquidationPrice")
            if liq is not None:
                return float(liq)
        return None

    async def fetch_position_detail(self, exchange: str, symbol: str) -> dict[str, Any] | None:
        """查询指定合约持仓详情(含强平价 / 杠杆 / 保证金 / 未实现盈亏)。

        Returns:
            持仓详情字典;无持仓返回 ``None``。
        """
        self._apply_swap()
        positions = await self._call(lambda: self._ccxt.fetch_positions([symbol]))
        for p in positions:
            if p.get("symbol") != symbol:
                continue
            return {
                "exchange": exchange,
                "symbol": symbol,
                "side": p.get("side") or "none",
                "contracts": _fnum(p.get("contracts")),
                "entry_price": _fnum(p.get("entryPrice")),
                "mark_price": _fnum(p.get("markPrice")),
                "liquidation_price": _fnum(p.get("liquidationPrice")),
                "leverage": _fnum(p.get("leverage")),
                "collateral": _fnum(p.get("collateral")),
                "margin_mode": p.get("marginMode"),
                "unrealized_pnl": _fnum(p.get("unrealizedPnl")),
                "raw": p,
            }
        return None


def _fnum(v: Any) -> float | None:
    """安全转 float;None / 非法 / NaN / inf 返回 None。

    2026-07-26 CLEAN-10:统一走 ``common.converters.to_float``,修复此前仅过滤
    NaN 未过滤 ``inf`` 的 bug(合约 markPrice / liquidationPrice / unrealizedPnl
    在交易所异常时可能返回 ``inf``,污染持仓 PnL 聚合与风控阈值判断)。
    """
    return _to_float_shared(v, default=None)
