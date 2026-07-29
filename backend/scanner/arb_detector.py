"""跨所套利检测器:同币种跨交易所价差扫描。

核心逻辑:
- 输入:行情快照 ``{symbol: {exchange: ticker_dict}}``(由 ``OpportunityScanner``
  从行情总线实时聚合,``ticker_dict`` 含 bid/ask/last/volume/timestamp);
- 对每个币种,在所有可见交易所中找最低卖一价(最优买入所)与最高买一价
  (最优卖出所);
- 计算毛价差 = 卖一价(最优卖出所) - 买一价(最优买入所);
- 扣除双边 taker 手续费 + 滑点估算,得到净价差;
- **净价差 > 0** 才生成 ``ARB_SIGNAL``(买低所、卖高所),确保为真实可获利机会。

手续费 / 滑点均为保守估算(非 mock):取各交易所公开 taker 费率档位的保守上界,
滑点按双边各一定比例估算。保守估计保证信号不会被高估,只报真实净正收益机会。
"""

from __future__ import annotations

import logging
from typing import Any

from scanner import ARB_SIGNAL, RawOpportunity, is_allowed_quote

logger = logging.getLogger(__name__)

# 各交易所 taker(吃单)手续费保守估计(fraction,0.001 = 0.1%)。
# 实际费率随 VIP 等级 / 持币抵扣变化,此处取公开普通档位的保守上界,
# 确保净价差计算不低估成本(只有真实净正收益才出信号)。
DEFAULT_TAKER_FEE: float = 0.001
EXCHANGE_TAKER_FEES: dict[str, float] = {
    "binance": 0.001,
    "okx": 0.001,
    "bybit": 0.001,
    "gate": 0.002,
    "bitget": 0.0006,
    "deribit": 0.0005,
    "kraken": 0.0026,
    "kucoin": 0.001,
    "mexc": 0.001,
    "htx": 0.002,
    "coinbase": 0.006,
    "hyperliquid": 0.00035,
    "bitmex": 0.00075,
}

# 滑点估算比率:双边各按此比例估算滑点成本(保守值)。
SLIPPAGE_RATE: float = 0.0005
# 生成信号的最小净价差占比(相对买价),过滤噪声(0.05%)
MIN_NET_PCT: float = 0.0005
# 信号评分 / 置信度的映射基数
_MAX_NET_PCT_FOR_SCORE: float = 0.02  # 净占比达 2% 即满分置信


def _taker_fee(exchange: str) -> float:
    """返回指定交易所的 taker 手续费保守估计(未登记用默认值)。"""
    return EXCHANGE_TAKER_FEES.get(exchange, DEFAULT_TAKER_FEE)


class ArbitrageDetector:
    """跨所套利检测器:对同币种跨所报价做净价差(扣费 + 滑点)计算。

    无状态:每次 ``detect`` 接收一份行情快照,独立计算,产出 0 或多个
    ``RawOpportunity``(每币种至多一条最优套利)。
    """

    def detect(
        self, market_snapshot: dict[str, dict[str, dict[str, Any]]]
    ) -> list[RawOpportunity]:
        """扫描行情快照,返回所有净正收益的跨所套利机会。

        Args:
            market_snapshot: ``{symbol: {exchange: ticker_dict}}``,
                ``ticker_dict`` 需含 ``bid`` / ``ask``(可为 None,缺值跳过该所)。

        Returns:
            ``ARB_SIGNAL`` 机会列表,按净价差占比降序。
        """
        opportunities: list[RawOpportunity] = []
        for symbol, per_exchange in market_snapshot.items():
            if not per_exchange or len(per_exchange) < 2:
                continue  # 不足两所,无套利可能
            # 2026-07-27:报价币种白名单(仅 USDT),过滤 EUR/USDC/TRY 等小币种套利
            if not is_allowed_quote(symbol):
                continue
            opp = self._detect_symbol(symbol, per_exchange)
            if opp is not None:
                opportunities.append(opp)

        # 按净价差占比降序(收益越高的机会越靠前)
        opportunities.sort(
            key=lambda o: float(o.detail.get("net_pct", 0.0)), reverse=True
        )
        return opportunities

    def _detect_symbol(
        self, symbol: str, per_exchange: dict[str, dict[str, Any]]
    ) -> RawOpportunity | None:
        """单币种跨所套利检测:找最优买入所(最低 ask)与最优卖出所(最高 bid)。"""
        best_buy: tuple[str, float] | None = None  # (exchange, ask)
        best_sell: tuple[str, float] | None = None  # (exchange, bid)

        for exchange, ticker in per_exchange.items():
            if not isinstance(ticker, dict):
                continue
            ask = ticker.get("ask")
            bid = ticker.get("bid")
            try:
                ask_f = float(ask) if ask is not None else None
                bid_f = float(bid) if bid is not None else None
            except (TypeError, ValueError):
                continue
            if ask_f is not None and ask_f > 0:
                if best_buy is None or ask_f < best_buy[1]:
                    best_buy = (exchange, ask_f)
            if bid_f is not None and bid_f > 0:
                if best_sell is None or bid_f > best_sell[1]:
                    best_sell = (exchange, bid_f)

        if best_buy is None or best_sell is None:
            return None
        # 买卖所需不同所;同所无跨所套利
        if best_buy[0] == best_sell[0]:
            return None

        buy_exchange, buy_price = best_buy
        sell_exchange, sell_price = best_sell
        if sell_price <= buy_price:
            return None  # 卖一价不高于买一价,无正向价差

        gross_spread = sell_price - buy_price
        # 双边手续费:买入按 ask 计费,卖出按 bid 计费
        buy_fee = buy_price * _taker_fee(buy_exchange)
        sell_fee = sell_price * _taker_fee(sell_exchange)
        # 滑点估算:双边各按 SLIPPAGE_RATE 计
        buy_slippage = buy_price * SLIPPAGE_RATE
        sell_slippage = sell_price * SLIPPAGE_RATE
        net_spread = (
            gross_spread - buy_fee - sell_fee - buy_slippage - sell_slippage
        )
        net_pct = net_spread / buy_price if buy_price > 0 else 0.0

        # 净价差必须为正,且超过最小占比阈值(过滤噪声)
        if net_spread <= 0 or net_pct < MIN_NET_PCT:
            return None

        # 评分 [0, 100]:净占比越高评分越高(2% 即满分)
        score = min(100.0, net_pct / _MAX_NET_PCT_FOR_SCORE * 100.0)
        # 置信度 [0, 1]:与评分同步,套利为统计型机会,封顶 0.9
        confidence = min(0.9, score / 100.0 * 0.9)

        detail = {
            "buy_exchange": buy_exchange,
            "sell_exchange": sell_exchange,
            "buy_price": buy_price,
            "sell_price": sell_price,
            "gross_spread": gross_spread,
            "buy_fee": buy_fee,
            "sell_fee": sell_fee,
            "buy_slippage": buy_slippage,
            "sell_slippage": sell_slippage,
            "net_spread": net_spread,
            "net_pct": net_pct,
            "fee_rate_buy": _taker_fee(buy_exchange),
            "fee_rate_sell": _taker_fee(sell_exchange),
        }
        reason = (
            f"跨所套利 {symbol}: 买 {buy_exchange}@{buy_price:.8f} -> "
            f"卖 {sell_exchange}@{sell_price:.8f},净价差 {net_spread:.8f}"
            f"({net_pct * 100:.3f}%)"
        )
        return RawOpportunity(
            signal_type=ARB_SIGNAL,
            symbol=symbol,
            exchange=None,  # 跨所套利,具体买卖所写入 detail
            side="arb",
            score=score,
            confidence=confidence,
            detail=detail,
            reason=reason,
        )


__all__ = ["ArbitrageDetector", "DEFAULT_TAKER_FEE", "SLIPPAGE_RATE"]
