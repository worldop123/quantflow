"""策略插件基类与通用辅助。

定义:
- ``StrategySignal``:策略产出的交易信号数据类(所有策略插件统一返回该结构);
- ``BaseStrategy``:继承 ``StrategyPlugin``,提供通用辅助方法(技术指标计算、
  仓位查询、信号构造),具体策略(grid / dca / trend / arbitrage)继承此类。

设计要点:
- 策略为无状态计算单元:输入(行情 + 持仓)-> 输出(信号),不直接下单;
- 通用指标(SMA / EMA / RSI / ATR)在基类提供静态方法,避免各策略重复实现;
- ``market_data`` 参数约定为 ``dict``,可包含 ``ticker`` / ``order_book`` /
  ``klines``(按 timeframe -> candles 列表),由 ``TraderEngine`` 组装。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from plugins.base import PluginState, StrategyPlugin


# ---------------- 信号数据类 ----------------


@dataclass
class StrategySignal:
    """策略交易信号。

    由 ``StrategyPlugin.generate_signal`` 返回,上层 ``TraderEngine`` 消费后
    可叠加 AI 引擎决策与风控校验再执行下单。

    Attributes:
        action: 买卖动作:buy / sell / hold / close。
        symbol: 目标交易对(ccxt 统一符号,如 "BTC/USDT")。
        side: 持仓方向:long / short / flat(action=hold 时为 flat)。
        amount: 下单数量(基础币种);action=hold 时为 0。
        price: 限价单价格;None 表示市价单。
        take_profit: 止盈价;None 表示不设置。
        stop_loss: 止损价;None 表示不设置。
        confidence: 信号置信度 [0, 1],供 AI 引擎 / 风控加权参考。
        reason: 信号产生原因(人类可读,落库审计)。
        source: 信号来源策略名(自动填充为插件 metadata.name)。
        extra: 策略私有扩展字段(如网格节点编号),不参与标准决策。
    """

    action: str  # buy / sell / hold / close
    symbol: str
    side: str = "flat"  # long / short / flat
    amount: float = 0.0
    price: float | None = None
    take_profit: float | None = None
    stop_loss: float | None = None
    confidence: float = 0.0
    reason: str = ""
    source: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def is_actionable(self) -> bool:
        """是否为可执行动作(hold 视为不可执行)。"""
        return self.action != "hold" and self.amount > 0


# ---------------- 策略基类 ----------------


class BaseStrategy(StrategyPlugin):
    """策略插件通用基类。

    提供通用生命周期实现(子类通常只需覆写 ``generate_signal`` 与
    ``get_config_schema``)与技术指标 / 仓位查询辅助方法。

    子类约定:
    - 通过 ``self._config`` 读取策略参数(initialize 时已注入);
    - 在 ``generate_signal`` 中使用 ``self.hold_signal()`` 返回持有信号;
    - 信号 ``source`` 字段由 ``_make_signal`` 自动填充为插件名。
    """

    # ---- 生命周期(通用实现,子类一般无需覆写) ----

    async def initialize(self, config: dict[str, Any]) -> None:
        """注入策略配置,标记为已初始化。"""
        self._config = dict(config)

    async def start(self) -> None:
        """标记为运行态。"""
        self._set_state(PluginState.running)

    async def stop(self) -> None:
        """标记为已停止。"""
        self._set_state(PluginState.stopped)

    async def health_check(self) -> bool:
        """健康检查:状态为 running 即可用。"""
        return self._state == PluginState.running

    # ---- 信号构造辅助 ----

    def hold_signal(self, symbol: str, reason: str = "无触发条件") -> StrategySignal:
        """构造持有信号(无动作)。"""
        return self._make_signal(
            action="hold", symbol=symbol, reason=reason, confidence=0.0
        )

    def _make_signal(
        self,
        *,
        action: str,
        symbol: str,
        side: str = "flat",
        amount: float = 0.0,
        price: float | None = None,
        take_profit: float | None = None,
        stop_loss: float | None = None,
        confidence: float = 0.5,
        reason: str = "",
        extra: dict[str, Any] | None = None,
    ) -> StrategySignal:
        """构造信号并自动填充 source。"""
        return StrategySignal(
            action=action,
            symbol=symbol,
            side=side,
            amount=amount,
            price=price,
            take_profit=take_profit,
            stop_loss=stop_loss,
            confidence=max(0.0, min(1.0, confidence)),
            reason=reason,
            source=self.metadata.name,
            extra=extra or {},
        )

    # ---- 行情数据访问辅助 ----

    @staticmethod
    def _get_ticker(market_data: dict[str, Any], symbol: str) -> dict[str, Any] | None:
        """从 market_data 提取指定 symbol 的 ticker。

        market_data 约定结构::
            {
                "tickers": {"BTC/USDT": {<Ticker model_dump>}, ...},
                "klines": {"BTC/USDT": {"1m": [[ts,o,h,l,c,v], ...]}, ...},
                "order_books": {"BTC/USDT": {<OrderBook model_dump>}, ...},
            }
        """
        tickers = market_data.get("tickers") or {}
        return tickers.get(symbol)

    @staticmethod
    def _get_klines(
        market_data: dict[str, Any], symbol: str, timeframe: str = "1m"
    ) -> list[list[float]]:
        """从 market_data 提取指定 symbol + timeframe 的 K 线序列。

        返回 [[open_time, o, h, l, c, v], ...](与 ccxt ohlcv 一致)。
        """
        klines = market_data.get("klines") or {}
        per_symbol = klines.get(symbol) or {}
        return list(per_symbol.get(timeframe) or [])

    @staticmethod
    def _get_last_price(market_data: dict[str, Any], symbol: str) -> float | None:
        """从 market_data 提取最新价(优先 ticker.last,其次 ticker.bid/ask 中点)。"""
        ticker = BaseStrategy._get_ticker(market_data, symbol)
        if not ticker:
            return None
        last = ticker.get("last")
        if last is not None:
            return float(last)
        bid = ticker.get("bid")
        ask = ticker.get("ask")
        if bid is not None and ask is not None:
            return (float(bid) + float(ask)) / 2.0
        if bid is not None:
            return float(bid)
        if ask is not None:
            return float(ask)
        return None

    # ---- 仓位查询辅助 ----

    @staticmethod
    def _get_position(
        positions: list[Any], symbol: str, exchange: str | None = None
    ) -> Any | None:
        """从持仓列表中查找指定 symbol 的开仓持仓。

        ``positions`` 元素为本地 ``Position`` ORM 记录或 pydantic 模型,
        只要有 ``symbol`` / ``exchange`` / ``status`` / ``side`` 属性即可。
        """
        for p in positions or []:
            if getattr(p, "symbol", None) != symbol:
                continue
            if exchange is not None and getattr(p, "exchange", None) != exchange:
                continue
            # status 可能是枚举或字符串
            status = getattr(p, "status", None)
            status_val = getattr(status, "value", status)
            if str(status_val) == "open":
                return p
        return None

    @staticmethod
    def _position_exposure_usd(positions: list[Any]) -> float:
        """计算所有开仓持仓的总敞口(USD,按 amount * entry_price 近似)。"""
        total = 0.0
        for p in positions or []:
            status = getattr(p, "status", None)
            status_val = getattr(status, "value", status)
            if str(status_val) != "open":
                continue
            try:
                amount = float(getattr(p, "amount", 0) or 0)
                entry = float(getattr(p, "entry_price", 0) or 0)
                total += amount * entry
            except (TypeError, ValueError):
                continue
        return total

    # ---- 技术指标(纯函数,无外部依赖) ----

    @staticmethod
    def sma(closes: list[float], period: int) -> float | None:
        """简单移动平均。数据不足返回 None。"""
        if period <= 0 or len(closes) < period:
            return None
        return sum(closes[-period:]) / period

    @staticmethod
    def ema(closes: list[float], period: int) -> float | None:
        """指数移动平均(标准 EMA:alpha = 2/(period+1))。

        从首根 K 线以 SMA 作为种子递推。数据不足返回 None。
        """
        if period <= 0 or len(closes) < period:
            return None
        alpha = 2.0 / (period + 1)
        # 种子:前 period 根的 SMA
        ema_val = sum(closes[:period]) / period
        for price in closes[period:]:
            ema_val = alpha * price + (1 - alpha) * ema_val
        return ema_val

    @staticmethod
    def rsi(closes: list[float], period: int = 14) -> float | None:
        """相对强弱指标(RSI,Wilder 平滑)。

        Returns:
            RSI 值 [0, 100];数据不足返回 None。
        """
        if period <= 0 or len(closes) < period + 1:
            return None
        gains = 0.0
        losses = 0.0
        for i in range(1, period + 1):
            change = closes[i] - closes[i - 1]
            if change >= 0:
                gains += change
            else:
                losses -= change
        avg_gain = gains / period
        avg_loss = losses / period
        # Wilder 平滑剩余数据
        for i in range(period + 1, len(closes)):
            change = closes[i] - closes[i - 1]
            gain = change if change >= 0 else 0.0
            loss = -change if change < 0 else 0.0
            avg_gain = (avg_gain * (period - 1) + gain) / period
            avg_loss = (avg_loss * (period - 1) + loss) / period
        if avg_loss == 0:
            return 100.0
        rs = avg_gain / avg_loss
        return 100.0 - (100.0 / (1.0 + rs))

    @staticmethod
    def atr(
        highs: list[float], lows: list[float], closes: list[float], period: int = 14
    ) -> float | None:
        """平均真实波幅(ATR,Wilder 平滑)。

        Returns:
            ATR 值;数据不足返回 None。
        """
        n = len(closes)
        if period <= 0 or n < period + 1 or len(highs) != n or len(lows) != n:
            return None
        trs: list[float] = []
        for i in range(1, n):
            tr = max(
                highs[i] - lows[i],
                abs(highs[i] - closes[i - 1]),
                abs(lows[i] - closes[i - 1]),
            )
            trs.append(tr)
        if len(trs) < period:
            return None
        # 首个 ATR = 前 period 个 TR 的简单平均
        atr_val = sum(trs[:period]) / period
        for tr in trs[period:]:
            atr_val = (atr_val * (period - 1) + tr) / period
        return atr_val

    @staticmethod
    def closes_from_klines(klines: list[list[float]]) -> list[float]:
        """从 K 线序列提取收盘价列表(按时间正序)。"""
        return [float(k[4]) for k in klines if len(k) >= 5]

    # ---- 扩展技术指标(接收 list[Kline] 或 list[dict],纯 Python 实现) ----
    #
    # 以下指标均接收 K 线序列,元素可为:
    #   - ``market_data.normalizer.Kline`` pydantic 模型(属性访问 open/high/low/close/volume);
    #   - ``dict``,需含 close/high/low/volume 键(open 可选)。
    # 返回与输入等长的数值列表;预热期(数据不足)位置为 ``None``。
    # 序列型指标(OBV/VWAP)从首根 K 线起即有值。

    @staticmethod
    def _extract_ohlcv(
        klines: list[Any],
    ) -> tuple[list[float], list[float], list[float], list[float], list[float]]:
        """从 K 线序列提取 OHLCV(兼容 Kline 模型 / dict / CCXT list 三种格式)。

        返回 (opens, highs, lows, closes, volumes),均按时间正序。
        缺失字段以 0.0 兜底(正常 Kline / dict 不应缺失)。

        支持的三种 K 线元素格式:
        - ``Kline`` pydantic 模型(属性访问 ``.open`` / ``.high`` 等);
        - ``dict``,需含 ``open`` / ``high`` / ``low`` / ``close`` / ``volume`` 键;
        - ``list`` / ``tuple``,CCXT ohlcv 标准格式 ``[open_time, open, high, low, close, volume]``
          (与 ``_get_klines`` 返回格式一致)。

        Solo-016 S-9 修复(2026-07-26):此前仅处理 dict / 模型两种格式,
        对 list 格式误走 ``getattr(k, "open", None)`` 分支(list 无 .open 属性),
        导致所有 OHLCV 取 None → 全部回退为 0.0,使 MACD / BOLL / KDJ / OBV /
        CCI / WilliamsR / Stochastic / VWAP / ATR_percent / Ichimoku 等扩展指标
        在 list 格式 K 线上全部输出 0,策略信号失效。现已增加 list 分支按索引取值。
        """
        opens: list[float] = []
        highs: list[float] = []
        lows: list[float] = []
        closes: list[float] = []
        volumes: list[float] = []
        for k in klines:
            if isinstance(k, dict):
                o = k.get("open")
                h = k.get("high")
                lo = k.get("low")
                c = k.get("close")
                v = k.get("volume")
            elif isinstance(k, (list, tuple)):
                # CCXT ohlcv 标准格式:[open_time, open, high, low, close, volume]
                # 索引固定,缺失元素(短列表)按 None 处理 → 兜底 0.0
                o = k[1] if len(k) > 1 else None
                h = k[2] if len(k) > 2 else None
                lo = k[3] if len(k) > 3 else None
                c = k[4] if len(k) > 4 else None
                v = k[5] if len(k) > 5 else None
            else:
                o = getattr(k, "open", None)
                h = getattr(k, "high", None)
                lo = getattr(k, "low", None)
                c = getattr(k, "close", None)
                v = getattr(k, "volume", None)
            opens.append(float(o) if o is not None else 0.0)
            highs.append(float(h) if h is not None else 0.0)
            lows.append(float(lo) if lo is not None else 0.0)
            closes.append(float(c) if c is not None else 0.0)
            volumes.append(float(v) if v is not None else 0.0)
        return opens, highs, lows, closes, volumes

    @staticmethod
    def _ema_series(values: list[float], period: int) -> list[float | None]:
        """计算 EMA 序列(与单值 ``ema`` 一致:SMA 种子 + 递推)。

        返回与 ``values`` 等长的序列;前 ``period - 1`` 个为 ``None``,
        索引 ``period - 1`` 处为前 ``period`` 个值的 SMA(种子),其后递推。
        """
        n = len(values)
        out: list[float | None] = [None] * n
        if period <= 0 or n < period:
            return out
        alpha = 2.0 / (period + 1)
        ema_val = sum(values[:period]) / period
        out[period - 1] = ema_val
        for i in range(period, n):
            ema_val = alpha * values[i] + (1 - alpha) * ema_val
            out[i] = ema_val
        return out

    @staticmethod
    def _rolling_highest(highs: list[float], i: int, period: int) -> float:
        """返回 highs[i-period+1 : i+1] 窗口的最高值(调用方保证窗口有效)。"""
        return max(highs[i - period + 1 : i + 1])

    @staticmethod
    def _rolling_lowest(lows: list[float], i: int, period: int) -> float:
        """返回 lows[i-period+1 : i+1] 窗口的最低值(调用方保证窗口有效)。"""
        return min(lows[i - period + 1 : i + 1])

    @staticmethod
    def MACD(
        klines: list[Any], fast: int = 12, slow: int = 26, signal: int = 9
    ) -> tuple[list[float | None], list[float | None], list[float | None]]:
        """移动平均收敛/发散指标(MACD)。

        - MACD 线 = EMA(fast) - EMA(slow);
        - 信号线 = MACD 线的 EMA(signal);
        - 柱状图 = MACD 线 - 信号线。

        Returns:
            (macd_line, signal_line, histogram),均与输入等长,预热期为 None。
        """
        _, _, _, closes, _ = BaseStrategy._extract_ohlcv(klines)
        n = len(closes)
        fast_ema = BaseStrategy._ema_series(closes, fast)
        slow_ema = BaseStrategy._ema_series(closes, slow)

        macd_line: list[float | None] = [None] * n
        for i in range(n):
            f = fast_ema[i]
            s = slow_ema[i]
            if f is not None and s is not None:
                macd_line[i] = f - s

        # 信号线:对 MACD 线的有效段做 EMA(signal)
        signal_line: list[float | None] = [None] * n
        histogram: list[float | None] = [None] * n
        valid_start: int | None = None
        for i in range(n):
            if macd_line[i] is not None:
                valid_start = i
                break
        if valid_start is not None:
            valid_macd: list[float] = [
                macd_line[i] for i in range(valid_start, n)  # type: ignore[misc]
            ]
            sig_series = BaseStrategy._ema_series(valid_macd, signal)
            for j, val in enumerate(sig_series):
                idx = valid_start + j
                signal_line[idx] = val
                m = macd_line[idx]
                if val is not None and m is not None:
                    histogram[idx] = m - val
        return macd_line, signal_line, histogram

    @staticmethod
    def BOLL(
        klines: list[Any], period: int = 20, std_dev: float = 2
    ) -> tuple[list[float | None], list[float | None], list[float | None]]:
        """布林带(Bollinger Bands)。

        - 中轨 = 收盘价 SMA(period);
        - 上下轨 = 中轨 ± std_dev * 总体标准差(除以 N)。

        Returns:
            (upper, middle, lower),均与输入等长,前 period-1 个为 None。
        """
        _, _, _, closes, _ = BaseStrategy._extract_ohlcv(klines)
        n = len(closes)
        upper: list[float | None] = [None] * n
        middle: list[float | None] = [None] * n
        lower: list[float | None] = [None] * n
        for i in range(period - 1, n):
            window = closes[i - period + 1 : i + 1]
            mean = sum(window) / period
            variance = sum((x - mean) ** 2 for x in window) / period
            std = variance ** 0.5
            middle[i] = mean
            upper[i] = mean + std_dev * std
            lower[i] = mean - std_dev * std
        return upper, middle, lower

    @staticmethod
    def KDJ(
        klines: list[Any], n: int = 9
    ) -> tuple[list[float | None], list[float | None], list[float | None]]:
        """KDJ 随机指标(经典 SMA 平滑版)。

        - RSV = (close - LL(n)) / (HH(n) - LL(n)) * 100;
        - K = 2/3 * K_prev + 1/3 * RSV(种子 K=50);
        - D = 2/3 * D_prev + 1/3 * K(种子 D=50);
        - J = 3 * K - 2 * D。

        Returns:
            (K, D, J),均与输入等长,前 n-1 个为 None。
        """
        _, highs, lows, closes, _ = BaseStrategy._extract_ohlcv(klines)
        length = len(closes)
        k_list: list[float | None] = [None] * length
        d_list: list[float | None] = [None] * length
        j_list: list[float | None] = [None] * length
        prev_k = 50.0
        prev_d = 50.0
        for i in range(n - 1, length):
            hh = BaseStrategy._rolling_highest(highs, i, n)
            ll = BaseStrategy._rolling_lowest(lows, i, n)
            if hh == ll:
                rsv = 50.0
            else:
                rsv = (closes[i] - ll) / (hh - ll) * 100.0
            k = (2.0 / 3.0) * prev_k + (1.0 / 3.0) * rsv
            d = (2.0 / 3.0) * prev_d + (1.0 / 3.0) * k
            j = 3.0 * k - 2.0 * d
            k_list[i] = k
            d_list[i] = d
            j_list[i] = j
            prev_k = k
            prev_d = d
        return k_list, d_list, j_list

    @staticmethod
    def OBV(klines: list[Any]) -> list[float]:
        """能量潮指标(On-Balance Volume)。

        - 收涨:OBV += volume;收跌:OBV -= volume;收平:不变。
        - 首根 OBV = 0。

        Returns:
            与输入等长的 OBV 序列。
        """
        _, _, _, closes, volumes = BaseStrategy._extract_ohlcv(klines)
        n = len(closes)
        obv: list[float] = [0.0] * n
        for i in range(1, n):
            if closes[i] > closes[i - 1]:
                obv[i] = obv[i - 1] + volumes[i]
            elif closes[i] < closes[i - 1]:
                obv[i] = obv[i - 1] - volumes[i]
            else:
                obv[i] = obv[i - 1]
        return obv

    @staticmethod
    def CCI(klines: list[Any], period: int = 20) -> list[float | None]:
        """商品通道指标(Commodity Channel Index)。

        - TP = (high + low + close) / 3;
        - CCI = (TP - SMA(TP, period)) / (0.015 * 平均绝对偏差)。

        Returns:
            与输入等长的 CCI 序列,前 period-1 个为 None。
        """
        _, highs, lows, closes, _ = BaseStrategy._extract_ohlcv(klines)
        n = len(closes)
        cci: list[float | None] = [None] * n
        tp = [(highs[i] + lows[i] + closes[i]) / 3.0 for i in range(n)]
        for i in range(period - 1, n):
            window = tp[i - period + 1 : i + 1]
            mean = sum(window) / period
            md = sum(abs(x - mean) for x in window) / period
            if md == 0:
                cci[i] = 0.0
            else:
                cci[i] = (tp[i] - mean) / (0.015 * md)
        return cci

    @staticmethod
    def WilliamsR(klines: list[Any], period: int = 14) -> list[float | None]:
        """威廉指标(Williams %R)。

        %R = (HH(period) - close) / (HH(period) - LL(period)) * -100,取值 [-100, 0]。

        Returns:
            与输入等长的 %R 序列,前 period-1 个为 None。
        """
        _, highs, lows, closes, _ = BaseStrategy._extract_ohlcv(klines)
        n = len(closes)
        wr: list[float | None] = [None] * n
        for i in range(period - 1, n):
            hh = BaseStrategy._rolling_highest(highs, i, period)
            ll = BaseStrategy._rolling_lowest(lows, i, period)
            if hh == ll:
                wr[i] = -50.0
            else:
                wr[i] = (hh - closes[i]) / (hh - ll) * -100.0
        return wr

    @staticmethod
    def Stochastic(
        klines: list[Any], period: int = 14
    ) -> tuple[list[float | None], list[float | None]]:
        """随机指标(Stochastic Oscillator)。

        - %K(快线)= (close - LL(period)) / (HH(period) - LL(period)) * 100;
        - %D(慢线)= %K 的 3 周期 SMA。

        Returns:
            (K, D),均与输入等长;K 自 period-1 起有效,D 自 period+1 起有效。
        """
        _, highs, lows, closes, _ = BaseStrategy._extract_ohlcv(klines)
        n = len(closes)
        raw_k: list[float | None] = [None] * n
        for i in range(period - 1, n):
            hh = BaseStrategy._rolling_highest(highs, i, period)
            ll = BaseStrategy._rolling_lowest(lows, i, period)
            if hh == ll:
                raw_k[i] = 50.0
            else:
                raw_k[i] = (closes[i] - ll) / (hh - ll) * 100.0

        k_list: list[float | None] = list(raw_k)
        d_list: list[float | None] = [None] * n
        smooth = 3
        # 需要 raw_k[i-2..i] 均有效,最早 i = (period-1) + (smooth-1) = period+1
        for i in range(period + smooth - 2, n):
            window = raw_k[i - smooth + 1 : i + 1]
            if any(v is None for v in window):
                continue
            d_list[i] = sum(window) / smooth  # type: ignore[arg-type]
        return k_list, d_list

    @staticmethod
    def VWAP(klines: list[Any]) -> list[float | None]:
        """成交量加权平均价(Volume Weighted Average Price)。

        典型价 TP = (high + low + close) / 3;按累计 ``TP * volume`` / ``累计 volume`` 计算。
        注意:无交易时段信息时为全序列累计 VWAP(不按日重置)。

        Returns:
            与输入等长的 VWAP 序列;累计成交量为 0 处为 None。
        """
        _, highs, lows, closes, volumes = BaseStrategy._extract_ohlcv(klines)
        n = len(closes)
        vwap: list[float | None] = [None] * n
        cum_pv = 0.0
        cum_v = 0.0
        for i in range(n):
            tp = (highs[i] + lows[i] + closes[i]) / 3.0
            cum_pv += tp * volumes[i]
            cum_v += volumes[i]
            vwap[i] = None if cum_v == 0 else cum_pv / cum_v
        return vwap

    @staticmethod
    def ATR_percent(klines: list[Any], period: int = 14) -> list[float | None]:
        """ATR 百分比(波动率)= ATR / close * 100。

        ATR 采用 Wilder 平滑(与 ``atr`` 一致)。

        Returns:
            与输入等长的 ATR% 序列;首个有效值在索引 period 处,之前为 None。
        """
        _, highs, lows, closes, _ = BaseStrategy._extract_ohlcv(klines)
        n = len(closes)
        out: list[float | None] = [None] * n
        if period <= 0 or n < period + 1:
            return out
        # 真实波幅 TR,trs[k] 对应 closes 索引 k+1
        trs: list[float] = []
        for i in range(1, n):
            trs.append(
                max(
                    highs[i] - lows[i],
                    abs(highs[i] - closes[i - 1]),
                    abs(lows[i] - closes[i - 1]),
                )
            )
        if len(trs) < period:
            return out
        # 首个 ATR = 前 period 个 TR 的均值,落在 closes 索引 period
        atr_val = sum(trs[:period]) / period
        BaseStrategy._set_atr_percent(out, period, atr_val, closes[period])
        for j in range(period, len(trs)):
            atr_val = (atr_val * (period - 1) + trs[j]) / period
            idx = j + 1
            BaseStrategy._set_atr_percent(out, idx, atr_val, closes[idx])
        return out

    @staticmethod
    def _set_atr_percent(
        out: list[float | None], idx: int, atr_val: float, close: float
    ) -> None:
        """写入 ATR% 到 out[idx](close 为 0 时写 None,避免除零)。"""
        out[idx] = None if close == 0 else atr_val / close * 100.0

    @staticmethod
    def Ichimoku(klines: list[Any]) -> dict[str, list[float | None]]:
        """一目均衡表(Ichimoku Cloud)。

        标准周期:转换线 9、基准线 26、先行带B 52、位移 26。
        - 转换线(Tenkan)=(HH(9) + LL(9)) / 2;
        - 基准线(Kijun)=(HH(26) + LL(26)) / 2;
        - 先行带A(Senkou A)=(转换线 + 基准线) / 2;
        - 先行带B(Senkou B)=(HH(52) + LL(52)) / 2;
        - 滞后带(Chikou)= 收盘价。

        返回值与输入等长并对齐到对应 K 线索引(未位移)。按标准用法,绘制时
        先行带 A/B 应前移 26 根(投射到未来),滞后带应后移 26 根(投射到过去);
        信号生成时通常比较当前价与当前索引的云层(先行带 A/B)。

        Returns:
            dict 键:``tenkan`` / ``kijun`` / ``senkou_a`` / ``senkou_b`` / ``chikou``。
        """
        _, highs, lows, closes, _ = BaseStrategy._extract_ohlcv(klines)
        n = len(closes)
        tenkan: list[float | None] = [None] * n
        kijun: list[float | None] = [None] * n
        senkou_a: list[float | None] = [None] * n
        senkou_b: list[float | None] = [None] * n
        chikou: list[float | None] = [None] * n
        for i in range(n):
            # 转换线(9)
            if i >= 8:
                hh = BaseStrategy._rolling_highest(highs, i, 9)
                ll = BaseStrategy._rolling_lowest(lows, i, 9)
                tenkan[i] = (hh + ll) / 2.0
            # 基准线(26)
            if i >= 25:
                hh = BaseStrategy._rolling_highest(highs, i, 26)
                ll = BaseStrategy._rolling_lowest(lows, i, 26)
                kijun[i] = (hh + ll) / 2.0
            # 先行带A(需转换线与基准线同时有效)
            t = tenkan[i]
            k = kijun[i]
            if t is not None and k is not None:
                senkou_a[i] = (t + k) / 2.0
            # 先行带B(52)
            if i >= 51:
                hh = BaseStrategy._rolling_highest(highs, i, 52)
                ll = BaseStrategy._rolling_lowest(lows, i, 52)
                senkou_b[i] = (hh + ll) / 2.0
            # 滞后带 = 收盘价(绘制时后移 26)
            chikou[i] = closes[i]
        return {
            "tenkan": tenkan,  # 转换线
            "kijun": kijun,  # 基准线
            "senkou_a": senkou_a,  # 先行带A(绘制前移 26)
            "senkou_b": senkou_b,  # 先行带B(绘制前移 26)
            "chikou": chikou,  # 滞后带(绘制后移 26)
        }


__all__ = ["StrategySignal", "BaseStrategy"]
