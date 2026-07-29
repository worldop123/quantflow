"""交易所原生条件单管理(11.2)。

通过交易所 API 下原生条件单(stop-loss / take-profit / OCO / trailing stop),
由交易所服务端触发,非本地轮询。不支持原生条件单的交易所返回 ``unsupported``
标记,调用方(幽灵巡检 / 交易员引擎)据此降级到 ``local_stop_monitor`` 本地监控。

能力判断:``NATIVE_CONDITIONAL_SUPPORT`` 基于各交易所官方 API 与 CCXT 统一
``stopLoss`` / ``takeProfit`` / OCO / trailing 能力调研(截至 2025 年)。
所有调用均为真实交易所 API,绝不 mock。
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from typing import Any

from execution.connection_manager import ExchangeConnection
from execution.exchange_adapter import (
    ExchangeError,
    ExchangeNotSupportedError,
    ExchangeOrderError,
)
from execution.exchange_matrix import get_capability

logger = logging.getLogger(__name__)


# ---------------- 能力矩阵 ----------------


@dataclass(frozen=True)
class ConditionalCapability:
    """单所条件单能力。"""

    stop_loss: bool
    take_profit: bool
    oco: bool  # One-Cancels-the-Other
    trailing_stop: bool


# 基于各交易所官方文档与 CCXT 能力调研:
# - binance 现货支持 OCO(止损 + 止盈二选一触发),合约支持 stopLoss/takeProfit/trailing;
# - okx 支持止盈止损条件单(swap/spot),trailing via trailingStop;
# - bybit 支持止损 / 止盈 / 追踪止损 / OCO(条件单);
# - bitget 支持止损止盈条件单,trailing 部分支持;
# - gate 合约支持止损止盈(计划委托),无原生 OCO / trailing;
# - deribit 期权 / 合约条件单能力有限,标记为不支持(走本地监控);
# - kraken / kucoin / mexc / htx / coinbase / hyperliquid / bitmex 默认不支持原生 OCO/trailing,
#   止损止盈按各所计划委托能力标记(保守起见部分标记 False,降级本地监控更安全)。
NATIVE_CONDITIONAL_SUPPORT: dict[str, ConditionalCapability] = {
    "binance": ConditionalCapability(True, True, True, True),
    "okx": ConditionalCapability(True, True, False, True),
    "bybit": ConditionalCapability(True, True, True, True),
    "bitget": ConditionalCapability(True, True, False, False),
    "gate": ConditionalCapability(True, True, False, False),
    "deribit": ConditionalCapability(False, False, False, False),
    "kraken": ConditionalCapability(False, False, False, False),
    "kucoin": ConditionalCapability(True, True, False, False),
    "mexc": ConditionalCapability(False, False, False, False),
    "htx": ConditionalCapability(False, False, False, False),
    "coinbase": ConditionalCapability(False, False, False, False),
    "hyperliquid": ConditionalCapability(False, False, False, False),
    "bitmex": ConditionalCapability(True, True, False, True),
}


def get_conditional_capability(exchange_id: str) -> ConditionalCapability:
    """返回指定交易所的条件单能力;未登记返回全 False(降级本地监控)。"""
    cap = NATIVE_CONDITIONAL_SUPPORT.get(exchange_id)
    if cap is None:
        # 交易所能力矩阵未登记的所,保守降级
        return ConditionalCapability(False, False, False, False)
    return cap


def supports_native(exchange_id: str, kind: str) -> bool:
    """判断该所是否支持指定原生条件单类型。

    kind 取值:stop_loss / take_profit / oco / trailing_stop。
    """
    cap = get_conditional_capability(exchange_id)
    mapping = {
        "stop_loss": cap.stop_loss,
        "take_profit": cap.take_profit,
        "oco": cap.oco,
        "trailing_stop": cap.trailing_stop,
    }
    return mapping.get(kind, False)


# ---------------- 结果 ----------------


@dataclass
class ConditionalOrderResult:
    """条件单下单结果。

    - ``placed=True`` 且 ``unsupported=False``:交易所已接受原生条件单;
    - ``unsupported=True``:该所不支持此原生条件单类型,调用方应降级本地监控;
    - ``placed=False`` 且 ``unsupported=False``:下单失败(参数 / 权限等),见 ``error``。
    """

    placed: bool
    unsupported: bool = False
    order_id: str | None = None
    mode: str = "native"  # native / unsupported
    error: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


def _unsupported(kind: str, exchange_id: str) -> ConditionalOrderResult:
    return ConditionalOrderResult(
        placed=False,
        unsupported=True,
        mode="unsupported",
        error=f"{exchange_id} 不支持原生 {kind} 条件单,需降级本地监控",
    )


def _get_ccxt(conn: ExchangeConnection) -> Any:
    """获取连接底层 ccxt 实例。

    ``CCXTAdapter`` 内部以 ``_ccxt`` 持有 ccxt 实例。条件单需直接调用 ccxt
    原生方法(createOrder 带 trigger 参数 / fetch_ticker 等),adapter 的
    ``create_order`` 仅覆盖基础下单,此处按需直连 ccxt。
    """
    adapter = conn.adapter
    return getattr(adapter, "_ccxt")  # noqa: SLF001 - 同后端代码内访问


def _okx_algo_ccy(symbol: str, side: str) -> str:
    """推导 OKX algo order 必填的 ``ccy`` 参数。

    OKX 算法订单(POST /api/v5/trade/order-algo)在现货 / 杠杆 / 多币保证金模式下
    要求显式 ``ccy``,语义为"花费的货币"(you spend this currency to trade)。

    - SELL BTC/USDT:卖出 BTC 换 USDT → ccy=BTC(花费 base)
    - BUY  BTC/USDT:用 USDT 买 BTC → ccy=USDT(花费 quote)

    SL/TP 触发后的 close_side 与持仓方向相反(long 仓 close_side=sell)。

    Args:
        symbol: ccxt 统一格式 "BTC/USDT" 或 "BTC/USDT:USDT"(合约取 base/quote)。
        side: 触发后执行方向 "buy" / "sell"。
    """
    # 去 futures 后缀 ":USDT"
    spot = symbol.split(":")[0] if ":" in symbol else symbol
    parts = spot.split("/")
    if len(parts) != 2:
        # 未知格式,兜底返回 quote(若无法拆分则原样返回,让交易所报错)
        return parts[0] if parts else symbol
    base, quote = parts[0], parts[1]
    # SELL 花费 base,BUY 花费 quote
    return base if side == "sell" else quote


async def _create_trigger_order(
    conn: ExchangeConnection,
    symbol: str,
    side: str,
    amount: float,
    params: dict[str, Any],
) -> dict[str, Any]:
    """统一调用 ccxt createOrder 下触发类条件单(market + trigger 参数)。"""
    ccxt_inst = _get_ccxt(conn)
    return await ccxt_inst.create_order(
        symbol=symbol,
        type="market",
        side=side,
        amount=amount,
        price=None,
        params=params,
    )


class ConditionalOrderManager:
    """交易所原生条件单管理器。

    所有方法接受一个已认证的 ``ExchangeConnection``(由 ConnectionManager 创建),
    返回 ``ConditionalOrderResult``。调用方据 ``unsupported`` 标记决定是否降级。
    """

    def __init__(self, tenant_id: uuid.UUID | None = None) -> None:
        self.tenant_id = tenant_id

    # ---- 止损 ----

    async def place_stop_loss(
        self,
        exchange_conn: ExchangeConnection,
        symbol: str,
        amount: float,
        stop_price: float,
        side: str,
        is_reduce_only: bool = True,
    ) -> ConditionalOrderResult:
        """下原生止损单。

        Args:
            side: 触发后的平仓方向(long 仓 -> "sell",short 仓 -> "buy")。
            is_reduce_only: 是否仅减仓(平仓止损应为 True)。
        """
        exchange_id = exchange_conn.exchange_id
        if not supports_native(exchange_id, "stop_loss"):
            logger.info("%s 不支持原生止损,降级本地监控 symbol=%s", exchange_id, symbol)
            return _unsupported("stop_loss", exchange_id)
        # OKX: 用 conditional 独立 algo order(传 stopLossPrice 触发 ccxt okx.py
        # conditional 路径,路由到 privatePostTradeOrderAlgo)。原 stopLoss dict
        # 会被 ccxt 当作 attachAlgoOrd 附在 market 主单上,对 sell 主单要求 SL>fill
        # price,与 long 仓 SL<entry 冲突,触发 sCode 51053。(2026-07-25 CLEAN-5 B6)
        # QF-PROT-3(2026-07-26):OKX algo order 必填 ccy(花费货币),否则 sCode 50014
        # "Parameter ccy can not be empty"。SELL 花费 base,BUY 花费 quote。
        if exchange_id == "okx":
            params: dict[str, Any] = {
                "stopLossPrice": stop_price,
                "slOrdPx": "-1",  # 市价触发后执行
                "reduceOnly": is_reduce_only,
                "ccy": _okx_algo_ccy(symbol, side),
            }
        else:
            params = {
                "stopLoss": {"triggerPrice": stop_price},
                "reduceOnly": is_reduce_only,
            }
            # 部分交易所需要显式触发价参数(stopPrice / stopPriceType)
            params.update(self._exchange_stop_params(exchange_id, stop_price))
        try:
            raw = await _create_trigger_order(
                exchange_conn, symbol, side, amount, params
            )
        except ExchangeNotSupportedError as exc:
            logger.info("%s 原生止损不被 ccxt 支持: %s", exchange_id, exc)
            return _unsupported("stop_loss", exchange_id)
        except (ExchangeOrderError, ExchangeError) as exc:
            logger.warning("原生止损下单失败 %s %s: %s", exchange_id, symbol, exc)
            return ConditionalOrderResult(placed=False, error=str(exc))
        order_id = str(raw.get("id")) if raw.get("id") is not None else None
        return ConditionalOrderResult(
            placed=True, order_id=order_id, mode="native", raw=raw
        )

    # ---- 止盈 ----

    async def place_take_profit(
        self,
        exchange_conn: ExchangeConnection,
        symbol: str,
        amount: float,
        take_profit_price: float,
        side: str,
        is_reduce_only: bool = True,
    ) -> ConditionalOrderResult:
        """下原生止盈单。"""
        exchange_id = exchange_conn.exchange_id
        if not supports_native(exchange_id, "take_profit"):
            return _unsupported("take_profit", exchange_id)
        # OKX: 同 place_stop_loss,用 conditional 独立 algo order(takeProfitPrice
        # 触发 ccxt conditional 路径)。原 takeProfit dict 走 attachAlgo 语义。
        # (2026-07-25 CLEAN-5 B6)
        # QF-PROT-3(2026-07-26):OKX algo order 必填 ccy(同 place_stop_loss)。
        if exchange_id == "okx":
            params: dict[str, Any] = {
                "takeProfitPrice": take_profit_price,
                "tpOrdPx": "-1",  # 市价触发后执行
                "reduceOnly": is_reduce_only,
                "ccy": _okx_algo_ccy(symbol, side),
            }
        else:
            params = {
                "takeProfit": {"triggerPrice": take_profit_price},
                "reduceOnly": is_reduce_only,
            }
            params.update(self._exchange_tp_params(exchange_id, take_profit_price))
        try:
            raw = await _create_trigger_order(
                exchange_conn, symbol, side, amount, params
            )
        except ExchangeNotSupportedError:
            return _unsupported("take_profit", exchange_id)
        except (ExchangeOrderError, ExchangeError) as exc:
            return ConditionalOrderResult(placed=False, error=str(exc))
        order_id = str(raw.get("id")) if raw.get("id") is not None else None
        return ConditionalOrderResult(
            placed=True, order_id=order_id, mode="native", raw=raw
        )

    # ---- OCO(止损 + 止盈,触发其一自动撤另一个)----

    async def place_oco(
        self,
        exchange_conn: ExchangeConnection,
        symbol: str,
        amount: float,
        stop_price: float,
        take_profit_price: float,
        side: str,
    ) -> ConditionalOrderResult:
        """下原生 OCO 单(止损 / 止盈二选一触发)。

        CCXT 对 OCO 的统一支持有限(binance 现货 ``createOrderWithOco`` /
        部分所通过 ``stopLoss`` + ``takeProfit`` 同时传参实现)。此处优先尝试
        同时附带 stopLoss + takeProfit;不支持的所标记 unsupported。
        """
        exchange_id = exchange_conn.exchange_id
        if not supports_native(exchange_id, "oco"):
            return _unsupported("oco", exchange_id)
        params: dict[str, Any] = {
            "stopLoss": {"triggerPrice": stop_price},
            "takeProfit": {"triggerPrice": take_profit_price},
            "reduceOnly": True,
        }
        try:
            raw = await _create_trigger_order(
                exchange_conn, symbol, side, amount, params
            )
        except ExchangeNotSupportedError:
            return _unsupported("oco", exchange_id)
        except (ExchangeOrderError, ExchangeError) as exc:
            return ConditionalOrderResult(placed=False, error=str(exc))
        order_id = str(raw.get("id")) if raw.get("id") is not None else None
        return ConditionalOrderResult(
            placed=True, order_id=order_id, mode="native", raw=raw
        )

    # ---- 追踪止损 ----

    async def place_trailing_stop(
        self,
        exchange_conn: ExchangeConnection,
        symbol: str,
        amount: float,
        callback_rate: float,
        side: str,
    ) -> ConditionalOrderResult:
        """下原生追踪止损单。

        Args:
            callback_rate: 回撤触发百分比(如 1.5 表示 1.5%)。
        """
        exchange_id = exchange_conn.exchange_id
        if not supports_native(exchange_id, "trailing_stop"):
            return _unsupported("trailing_stop", exchange_id)
        params = self._exchange_trailing_params(exchange_id, callback_rate)
        params["reduceOnly"] = True
        try:
            raw = await _create_trigger_order(
                exchange_conn, symbol, side, amount, params
            )
        except ExchangeNotSupportedError:
            return _unsupported("trailing_stop", exchange_id)
        except (ExchangeOrderError, ExchangeError) as exc:
            return ConditionalOrderResult(placed=False, error=str(exc))
        order_id = str(raw.get("id")) if raw.get("id") is not None else None
        return ConditionalOrderResult(
            placed=True, order_id=order_id, mode="native", raw=raw
        )

    # ---- 交易所差异化参数 ----

    @staticmethod
    def _exchange_stop_params(exchange_id: str, stop_price: float) -> dict[str, Any]:
        """各所止损触发参数差异。"""
        if exchange_id == "binance":
            # 合约 STOP_MARKET 需 stopPrice;现货 OCO 用 stopPrice
            return {"type": "STOP_MARKET", "stopPrice": stop_price}
        if exchange_id == "bybit":
            return {"triggerBy": "LastPrice"}
        return {}

    @staticmethod
    def _exchange_tp_params(exchange_id: str, tp_price: float) -> dict[str, Any]:
        """各所止盈触发参数差异。"""
        if exchange_id == "binance":
            return {"type": "TAKE_PROFIT_MARKET", "stopPrice": tp_price}
        return {}

    @staticmethod
    def _exchange_trailing_params(exchange_id: str, callback_rate: float) -> dict[str, Any]:
        """各所追踪止损参数差异。"""
        if exchange_id == "binance":
            return {"type": "TRAILING_STOP_MARKET", "callbackRate": callback_rate}
        if exchange_id == "bybit":
            return {"trailingStop": callback_rate}
        if exchange_id == "okx":
            return {"trailingStop": callback_rate}
        if exchange_id == "bitmex":
            return {"pegPriceType": "TrailingStopPeg", "pegOffsetValue": callback_rate}
        return {"callbackRate": callback_rate}


def is_exchange_capability_available(exchange_id: str) -> bool:
    """交易所是否在能力矩阵中登记(用于排查未登记所)。"""
    try:
        get_capability(exchange_id)
        return True
    except ValueError:
        return False


__all__ = [
    "ConditionalCapability",
    "NATIVE_CONDITIONAL_SUPPORT",
    "ConditionalOrderResult",
    "ConditionalOrderManager",
    "get_conditional_capability",
    "supports_native",
    "is_exchange_capability_available",
]
