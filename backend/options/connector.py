"""期权交易所连接器:对接 Deribit / OKX / Binance 期权 API。

基于已认证的 :class:`execution.exchange_adapter.CCXTAdapter`(由 ConnectionManager
注入),复用其超时 / 重试 / 异常转换能力。所有数据来自真实交易所 API,**零 mock**。

能力差异处理:
- **Deribit**(主力):ccxt 完整支持期权(``defaultType='option'``),
  ``load_markets`` 返回全部期权合约,``fetch_tickers`` 可批量取行情(含 IV),
  ``fetch_positions`` / ``create_order`` 支持期权交易;
- **OKX / Binance**:ccxt 期权支持有限,本连接器尽量走统一接口;不支持的
  能力会抛 ``ExchangeNotSupportedError``,调用方可据此回退或提示。

期权合约符号约定(ccxt unified):Deribit 形如 ``BTC-28DEC24-50000-C``;
OKX 形如 ``BTC-USD-241228-50000-C``。市场结构中含 ``strike`` / ``expiry`` /
``option`` 字段,本模块统一解析。
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from common.converters import to_float as _to_float_shared
from execution.exchange_adapter import (
    CCXTAdapter,
    ExchangeError,
    ExchangeNotSupportedError,
    OrderRequest,
    OrderResponse,
    OrderSide,
    OrderType,
    Position,
    TradeType,
)

logger = logging.getLogger(__name__)

__all__ = ["OptionsConnector"]


class OptionsConnector:
    """期权交易所连接器,封装期权链 / 行情 / 下单 / 持仓查询。

    一个实例绑定一个已认证交易所连接(通过注入的 ``CCXTAdapter``)。
    方法签名中的 ``exchange`` 参数为交易所 id 字符串,仅用于上下文标识与
    响应字段填充,实际请求使用实例内部绑定的 ccxt 对象(同 CCXTAdapter 约定)。
    """

    def __init__(self, adapter: CCXTAdapter) -> None:
        self._adapter = adapter
        # 复用底层 ccxt 实例与统一调用封装(超时 / 重试 / 异常转换)
        self._ccxt = adapter._ccxt  # noqa: SLF001 - 同 execution 包内协作

    # ---- 内部工具 ----

    def _apply_option_market(self) -> None:
        """切换 ccxt 默认市场为期权。"""
        self._ccxt.options["defaultType"] = "option"

    async def _call(self, coro_factory):
        """复用 adapter 的统一调用封装(超时 / 重试 / 异常转换)。"""
        return await self._adapter._call(coro_factory)  # noqa: SLF001

    # ---- 期权链 ----

    async def fetch_option_chain(self, exchange: str, underlying: str) -> dict[str, Any]:
        """获取期权链(所有到期日 + 行权价的 call/put)。

        Args:
            exchange: 交易所 id(如 ``"deribit"``)。
            underlying: 标的(如 ``"BTC"``)。

        Returns:
            结构::

                {
                  "exchange": "deribit",
                  "underlying": "BTC",
                  "spot": 65000.0,           # 标的现价(指数/永续近似),取不到为 None
                  "expiries": ["2024-12-27T08:00:00+00:00", ...],
                  "chain": {
                    "<expiry_iso>": [
                      {"symbol","type":"call","strike":60000.0,
                       "expiry":"<iso>","bid","ask","mid","mark","iv"},
                      ...
                    ]
                  }
                }

        实现策略:
        1. ``load_markets`` 取全部市场,过滤 ``type=='option'`` 且 ``base==underlying``;
        2. ``fetch_tickers`` 批量取行情(若交易所支持),提取 bid/ask/mark/iv;
        3. 标的现价取永续合约 ``{UNDER}-PERPETUAL`` 行情近似(Deribit);
           取不到时为 None,由调用方自行补充。
        """
        self._apply_option_market()

        # 1. 加载市场并过滤期权
        try:
            markets = await self._call(lambda: self._ccxt.load_markets())
        except ExchangeError:
            # 部分交易所 load_markets 在 option 模式下可能失败,尝试 fetch_markets
            markets = await self._call(lambda: self._ccxt.fetch_markets())

        options = [m for m in markets.values() if _is_option_for(m, underlying)]
        if not options:
            logger.warning("未找到 %s 在 %s 的期权市场", underlying, exchange)
            return {
                "exchange": exchange,
                "underlying": underlying,
                "spot": None,
                "expiries": [],
                "chain": {},
            }

        symbols = [m["symbol"] for m in options]

        # 2. 批量行情
        tickers: dict[str, Any] = {}
        try:
            tickers = await self._call(lambda: self._ccxt.fetch_tickers(symbols))
        except (ExchangeError, ExchangeNotSupportedError) as e:
            logger.info("fetch_tickers 不可用,期权链仅返回市场元数据: %s", e)

        # 3. 标的现价(Deribit: {UNDER}-PERPETUAL;其他交易所取不到则 None)
        spot = await self._fetch_underlying_spot(underlying)

        # 4. 组装期权链(按到期日分组)
        chain: dict[str, list[dict[str, Any]]] = {}
        expiries_set: set[str] = set()
        for m in options:
            entry = _build_option_entry(m, tickers.get(m["symbol"]))
            exp_iso = entry["expiry"]
            if exp_iso is None:
                continue
            chain.setdefault(exp_iso, []).append(entry)
            expiries_set.add(exp_iso)

        # 每个到期日按行权价、类型排序(call 在前)
        for items in chain.values():
            items.sort(key=lambda e: (e["strike"], 0 if e["type"] == "call" else 1))

        expiries = sorted(expiries_set)
        return {
            "exchange": exchange,
            "underlying": underlying,
            "spot": spot,
            "expiries": expiries,
            "chain": chain,
        }

    async def _fetch_underlying_spot(self, underlying: str) -> float | None:
        """获取标的现价近似值。

        Deribit 期权以永续合约定价标记,取 ``{UNDER}-PERPETUAL`` 的 last/mark
        作为现价近似。OKX / Binance 期权以现货为标的,回退尝试 ``{UNDER}/USDT``
        与 ``{UNDER}/USD`` 现货对。失败返回 None(调用方可从行情总线补充)。
        """
        # 2026-07-26 CLEAN-14c:删除 ``{underlying}/{underlying}`` 无效 fallback
        # (如 "BTC/BTC" 不是合法 ccxt symbol,fetch_ticker 必抛 BadSymbol,
        # 被 except 静默吞掉,等于无效兜底)。改为现货对 {UNDER}/USDT 与 {UNDER}/USD,
        # 覆盖 OKX/Binance 期权标的主流报价。
        candidates = (
            f"{underlying}-PERPETUAL",  # Deribit 永续
            f"{underlying}/USDT",       # OKX/Binance 现货(USDT 本位)
            f"{underlying}/USD",         # 部分交易所(如 Bitfinex)USD 本位
        )
        tried: list[str] = []
        for sym in candidates:
            try:
                ticker = await self._call(lambda s=sym: self._ccxt.fetch_ticker(s))
                last = _fnum(ticker.get("last"))
                if last is not None and last > 0:
                    return last
                mark = _fnum(ticker.get("markPrice"))
                if mark is not None and mark > 0:
                    return mark
                tried.append(f"{sym}(no price)")
            except (ExchangeError, ExchangeNotSupportedError) as e:
                tried.append(f"{sym}({type(e).__name__})")
                continue
        # 2026-07-26 CLEAN-14d:全部 fallback 失败时记录 info,便于排查为何
        # 波动率曲面 / 期权链 spot 字段为 None(此前完全静默)。
        logger.info(
            "期权标的现价获取失败 underlying=%s tried=%s",
            underlying, tried,
        )
        return None

    # ---- 单合约行情 ----

    async def fetch_option_ticker(self, exchange: str, option_symbol: str) -> dict[str, Any]:
        """获取单只期权行情(含 IV 与 Greeks,若交易所提供)。

        Args:
            exchange: 交易所 id。
            option_symbol: 期权合约符号(如 ``"BTC-28DEC24-50000-C"``)。

        Returns:
            含 ``symbol / bid / ask / mid / mark / last / iv / volume /
            underlying_price / greeks`` 的字典。交易所未提供的字段为 None。
        """
        self._apply_option_market()
        raw = await self._call(lambda: self._ccxt.fetch_ticker(option_symbol))
        return _parse_option_ticker(raw, exchange)

    # ---- 下单 ----

    async def place_option_order(
        self,
        exchange: str,
        option_symbol: str,
        side: str,
        amount: float,
        price: float | None = None,
    ) -> OrderResponse:
        """提交期权订单(真实交易所下单)。

        Args:
            exchange: 交易所 id。
            option_symbol: 期权合约符号。
            side: ``"buy"`` / ``"sell"``。
            amount: 张数。
            price: 限价单价格;``None`` 为市价单。

        Returns:
            :class:`OrderResponse`。
        """
        self._apply_option_market()
        order_type = OrderType.limit if price is not None else OrderType.market
        req = OrderRequest(
            exchange=exchange,
            symbol=option_symbol,
            trade_type=TradeType.options,
            side=OrderSide(side),
            order_type=order_type,
            amount=amount,
            price=price,
        )
        return await self._adapter.create_order(req)

    # ---- 持仓 ----

    async def fetch_option_positions(self, exchange: str) -> list[Position]:
        """查询期权持仓(真实交易所数据)。

        返回统一 :class:`Position` 列表(含 symbol / side / amount / entry_price /
        mark_price / unrealized_pnl 等)。
        """
        return await self._adapter.get_positions(exchange, TradeType.options)


# ---------------- 市场结构解析辅助 ----------------


def _is_option_for(market: dict[str, Any], underlying: str) -> bool:
    """判断 ccxt 市场是否为指定标的的期权市场。

    期权市场认定:ccxt 标记 ``type=='option'``,或含 ``option`` 子结构,或含
    ``strike`` 字段(三者满足其一);现货 / 永续市场均不满足,自动排除。
    """
    is_option = (
        market.get("type") == "option"
        or bool(market.get("option"))
        or market.get("strike") is not None
    )
    if not is_option:
        return False
    base = str(market.get("base") or "").upper()
    if base and base != underlying.upper():
        return False
    return True


def _option_meta(market: dict[str, Any]) -> tuple[float | None, datetime | None, str]:
    """从市场结构提取 (strike, expiry_datetime, option_type)。

    兼容 ccxt 不同版本:优先 ``market['strike']`` / ``market['expiry']`` /
    ``market['optionType']``,其次 ``market['option']`` 子字典。
    """
    opt = market.get("option") or {}
    strike = market.get("strike")
    if strike is None:
        strike = opt.get("strike")
    expiry_raw = market.get("expiry")
    if expiry_raw is None:
        expiry_raw = opt.get("expiry")
    otype = market.get("optionType")
    if otype is None:
        otype = opt.get("type")
    expiry_dt = _to_datetime(expiry_raw)
    return (
        float(strike) if strike is not None else None,
        expiry_dt,
        str(otype or "").lower(),
    )


def _to_datetime(value: Any) -> datetime | None:
    """把毫秒时间戳 / ISO 字符串 / datetime 统一为带时区 datetime。"""
    if value is None:
        return None
    try:
        if isinstance(value, datetime):
            dt = value
        elif isinstance(value, (int, float)):
            dt = datetime.fromtimestamp(float(value) / 1000.0, tz=timezone.utc)
        else:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _build_option_entry(market: dict[str, Any], ticker: dict[str, Any] | None) -> dict[str, Any]:
    """组装期权链单个条目(市场元数据 + 行情)。"""
    strike, expiry_dt, otype = _option_meta(market)
    entry: dict[str, Any] = {
        "symbol": market.get("symbol", ""),
        "type": otype or "",
        "strike": strike,
        "expiry": expiry_dt.isoformat() if expiry_dt else None,
        "bid": None,
        "ask": None,
        "mid": None,
        "mark": None,
        "last": None,
        "iv": None,
        "volume": None,
        "open_interest": None,
    }
    if ticker:
        info = ticker.get("info") or {}
        bid = _fnum(ticker.get("bid"))
        ask = _fnum(ticker.get("ask"))
        entry["bid"] = bid
        entry["ask"] = ask
        if bid is not None and ask is not None and bid > 0 and ask > 0:
            entry["mid"] = (bid + ask) / 2.0
        entry["mark"] = _fnum(ticker.get("markPrice") or info.get("mark_price"))
        entry["last"] = _fnum(ticker.get("last"))
        entry["volume"] = _fnum(ticker.get("baseVolume") or ticker.get("quoteVolume"))
        entry["open_interest"] = _fnum(info.get("open_interest") or info.get("openInterest"))
        # IV:Deribit 在 info 中提供 mark_iv / bid_iv / ask_iv(小数形式)
        entry["iv"] = _fnum(
            info.get("mark_iv")
            or info.get("markIv")
            or ticker.get("iv")
        )
    return entry


def _parse_option_ticker(raw: dict[str, Any], exchange: str) -> dict[str, Any]:
    """解析单只期权 ticker 为结构化字典(含 IV / Greeks,若交易所提供)。"""
    info = raw.get("info") or {}
    bid = _fnum(raw.get("bid"))
    ask = _fnum(raw.get("ask"))
    mid = None
    if bid is not None and ask is not None and bid > 0 and ask > 0:
        mid = (bid + ask) / 2.0

    # Greeks:Deribit info 含 greeks 子对象(delta/gamma/theta/vega/rho)
    greeks_raw = info.get("greeks") or {}
    greeks = {
        "delta": _fnum(greeks_raw.get("delta")),
        "gamma": _fnum(greeks_raw.get("gamma")),
        "theta": _fnum(greeks_raw.get("theta")),
        "vega": _fnum(greeks_raw.get("vega")),
        "rho": _fnum(greeks_raw.get("rho")),
    }

    return {
        "exchange": exchange,
        "symbol": raw.get("symbol", ""),
        "bid": bid,
        "ask": ask,
        "mid": mid,
        "mark": _fnum(raw.get("markPrice") or info.get("mark_price")),
        "last": _fnum(raw.get("last")),
        "iv": _fnum(info.get("mark_iv") or info.get("markIv") or raw.get("iv")),
        "volume": _fnum(raw.get("baseVolume") or raw.get("quoteVolume")),
        "underlying_price": _fnum(info.get("underlying_price") or info.get("underlyingPrice")),
        "open_interest": _fnum(info.get("open_interest") or info.get("openInterest")),
        "timestamp": raw.get("datetime"),
        "greeks": greeks,
        "raw": raw,
    }


def _fnum(v: Any) -> float | None:
    """安全转 float;None / 非法 / NaN / inf 返回 None。

    2026-07-26 CLEAN-10:统一走 ``common.converters.to_float``,修复此前仅过滤
    NaN 未过滤 ``inf`` 的 bug(``float('inf')`` 会污染 IV / Greeks / PnL 计算)。
    """
    return _to_float_shared(v, default=None)
