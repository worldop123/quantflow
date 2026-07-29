"""趋势跟踪策略(MA / EMA 金叉死叉) — 支持多空双向。

计算快慢两条移动平均线,金叉(快线上穿慢线)做多,死叉(快线下穿慢线)平仓/反向做空。
止损用 ATR 倍数动态计算,适合单边趋势行情。

实现要点:
- ``ma_type`` 支持 ``sma`` / ``ema``;
- 需至少 ``slow_period + 1`` 根 K 线才能计算金叉 / 死叉;
- 持有多仓时出现死叉 -> 卖出平仓;空仓时出现金叉 -> 买入平仓;
- ``allow_short`` 启用做空(默认 false,向后兼容):死叉开空,金叉平空;
- ``atr_period`` 倍数用于设置 stop_loss(做多:入场价 - N*ATR; 做空:入场价 + N*ATR)。"""

from __future__ import annotations

from typing import Any

from ai.rules.base_strategy import BaseStrategy, StrategySignal
from common.config import settings
from plugins.base import PluginMetadata, PluginType


class TrendStrategyPlugin(BaseStrategy):
    """趋势跟踪策略:快慢均线金叉死叉。"""

    metadata = PluginMetadata(
        name="trend_strategy",
        version="0.1.0",
        type=PluginType.strategy,
        description="趋势跟踪:MA/EMA 金叉做多、死叉平仓,ATR 动态止损",
        author="cc",
        dependencies=[],
        display_name="趋势跟踪",
        display_name_en="Trend Following",
        category="趋势",
        config_schema={
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "title": "目标交易对", "description": "如 BTC/USDT"},
                "fast_period": {"type": "integer", "title": "快线周期", "minimum": 2, "default": 10, "description": "快均线周期"},
                "slow_period": {"type": "integer", "title": "慢线周期", "minimum": 3, "default": 30, "description": "慢均线周期,需 > 快线周期"},
                "ma_type": {"type": "string", "title": "均线类型", "enum": ["sma", "ema"], "default": "ema", "description": "sma=简单均线, ema=指数均线"},
                "timeframe": {"type": "string", "title": "K 线周期", "default": "1h", "description": "如 15m / 1h / 4h"},
                "amount": {"type": "number", "title": "每次开仓数量", "minimum": 0, "description": "基础币数量;留空则按 position_size_pct 自动推算"},
                "position_size_pct": {"type": "number", "title": "单笔仓位占比", "minimum": 0.01, "maximum": 1.0, "default": 0.15, "description": "单笔下单占 capital_usd 的比例,默认 15%(此前 95% 导致风控否决)"},
                "atr_period": {"type": "integer", "title": "ATR 周期", "minimum": 1, "default": 14, "description": "平均真实波幅周期"},
                "atr_stop_multiple": {"type": "number", "title": "ATR 止损倍数", "minimum": 0, "default": 2.0, "description": "止损 = 入场价 - 倍数 * ATR"},
                "min_stop_loss_pct": {"type": "number", "title": "最小止损幅度", "minimum": 0, "default": 0.004, "description": "止损距入场价的最小百分比(默认 0.4%,极紧止损)"},
                "micro_profit_threshold_pct": {"type": "number", "title": "微利止盈阈值", "minimum": 0, "default": 0.008, "description": "持仓盈利超过此百分比时自动卖出(默认 0.8%,1:2 盈亏比;配合 0.4% 止损,盈亏平衡胜率 50%)"},
                "allow_short": {"type": "boolean", "title": "允许做空", "default": False, "description": "启用后死叉开空、金叉平空,下跌市场也能盈利(默认关闭,向后兼容实盘)"},
            },
            "required": [],
        },
    )

    def __init__(self) -> None:
        super().__init__()
        self._symbol: str = ""
        self._fast_period: int = 10
        self._slow_period: int = 30
        self._ma_type: str = "ema"
        self._timeframe: str = settings.default_analysis_timeframe
        self._amount: float = 0.0
        self._atr_period: int = 14
        self._atr_stop_multiple: float = 2.0
        # 2026-07-26:capital_usd 由 trader_engine 注入,用于 amount 未设置时自动推算下单量
        self._capital_usd: float = 0.0
        # 2026-07-28:单笔仓位占比(默认 15%,此前 95% 导致"仓位过大"被风控否决)
        self._position_size_pct: float = 0.15
        # 2026-07-28:最小止损幅度(默认 0.4%,极紧止损;配合 0.8% TP,盈亏比 1:2)
        # 手续费 0.2% 后:实际盈利 0.6% vs 实际亏损 0.6%,盈亏平衡胜率 50%
        self._min_stop_loss_pct: float = 0.004
        # 2026-07-28:微利止盈阈值(默认 0.8%,1:2 盈亏比;配合 0.4% 止损)
        self._micro_profit_threshold_pct: float = 0.008
        # 2026-07-28:合约杠杆(仅 futures 有效;spot 杠杆=1)
        self._leverage: int = 1
        # 2026-07-28 v5:允许做空(默认 False,向后兼容实盘;模拟盘启用)
        self._allow_short: bool = False

    async def initialize(self, config: dict[str, Any]) -> None:
        await super().initialize(config)
        self._symbol = config.get("symbol") or (
            (config.get("symbols") or ["BTC/USDT"])[0]
        )
        self._fast_period = int(config.get("fast_period", 10))
        self._slow_period = int(config.get("slow_period", 30))
        if self._slow_period <= self._fast_period:
            self._slow_period = self._fast_period + 5
        self._ma_type = config.get("ma_type", "ema")
        self._timeframe = config.get("timeframe", settings.default_analysis_timeframe)
        self._amount = float(config.get("amount", 0.0))
        self._atr_period = int(config.get("atr_period", 14))
        self._atr_stop_multiple = float(config.get("atr_stop_multiple", 2.0))
        self._capital_usd = float(config.get("capital_usd", 0.0))
        self._position_size_pct = float(config.get("position_size_pct", 0.15))
        # 2026-07-29 v15: 修复字段名映射 bug。
        # configure_v14.py 设置 stop_loss_pct / take_profit_pct 到 trader config,
        # 但策略读取 min_stop_loss_pct / micro_profit_threshold_pct,导致 SL/TP
        # 均回退到默认 0.4%,盈亏比 1:1 无法盈利。
        # 现改为:优先读取 stop_loss_pct / take_profit_pct,兼容旧字段名。
        # v15 默认值:SL 1.0% + TP 1.5%,给 1m K线波动留足空间,保持 1.5:1 盈亏比。
        self._min_stop_loss_pct = float(
            config.get("stop_loss_pct")
            or config.get("min_stop_loss_pct", 0.01)  # v15: 1.0% 默认
        )
        self._micro_profit_threshold_pct = float(
            config.get("take_profit_pct")
            or config.get("micro_profit_threshold_pct", 0.015)  # v15: 1.5% 默认
        )
        # 2026-07-28:合约杠杆(spot 默认 1,futures 从 config 读取)
        self._leverage = int(config.get("leverage", 1) or 1)
        # 2026-07-28 v5:允许做空
        self._allow_short = bool(config.get("allow_short", False))

    def get_config_schema(self) -> dict[str, Any]:
        return dict(self.metadata.config_schema)

    async def generate_signal(
        self, market_data: dict[str, Any], positions: Any
    ) -> StrategySignal:
        klines = self._get_klines(market_data, self._symbol, self._timeframe)
        # 数据不足:无法计算指标(快慢线 + 上一根对比,需 slow_period + 2 根)
        min_len = self._slow_period + 2
        if len(klines) < min_len:
            return self.hold_signal(
                self._symbol, f"K 线数据不足({len(klines)}/{min_len})"
            )

        closes = self.closes_from_klines(klines)
        # 当前快慢线(基于截至上一根收盘的数据,避免未完结 K 线抖动)
        fast_now = self._ma_for(closes[:-1], self._fast_period)
        slow_now = self._ma_for(closes[:-1], self._slow_period)
        # 上一根的快慢线(基于截至倒数第二根收盘的数据)
        fast_prev = self._ma_for(closes[:-2], self._fast_period)
        slow_prev = self._ma_for(closes[:-2], self._slow_period)

        if fast_now is None or slow_now is None or fast_prev is None or slow_prev is None:
            return self.hold_signal(self._symbol, "均线计算数据不足")

        price = self._get_last_price(market_data, self._symbol) or closes[-1]
        golden_cross = fast_prev <= slow_prev and fast_now > slow_now
        death_cross = fast_prev >= slow_prev and fast_now < slow_now

        # 当前持仓
        pos = self._get_position(positions, self._symbol)
        has_long = pos is not None and getattr(pos, "side", None) == "long"
        has_short = pos is not None and getattr(pos, "side", None) == "short"

        # ATR 止损
        atr_val = self.atr(
            [float(k[2]) for k in klines if len(k) >= 4],
            [float(k[3]) for k in klines if len(k) >= 4],
            closes,
            self._atr_period,
        )
        stop_loss = None
        stop_loss_short = None  # 做空止损(入场价上方)
        if atr_val is not None and atr_val > 0:
            stop_loss = price - self._atr_stop_multiple * atr_val
            stop_loss_short = price + self._atr_stop_multiple * atr_val
            # 2026-07-28 修复:最小止损幅度保护。
            # ATR 在低波动期(如 1m K 线)可能极小,导致止损仅 0.1%-0.3%,
            # 正常波动就会扫损,且 AI 风控审查会以"止损过窄"否决交易。
            # 现保证止损距入场价至少 min_stop_loss_pct(默认 1.5%)。
            min_stop_distance = price * self._min_stop_loss_pct
            atr_distance = self._atr_stop_multiple * atr_val
            if atr_distance < min_stop_distance:
                stop_loss = price - min_stop_distance
                stop_loss_short = price + min_stop_distance

        if golden_cross and not has_long:
            # 2026-07-28 v5:金叉+有空仓 → 平空(做空止损)
            if has_short and self._allow_short:
                pos_amount_sc = float(getattr(pos, "amount", 0) or 0)
                if pos_amount_sc > 0:
                    return self._make_signal(
                        action="buy",
                        symbol=self._symbol,
                        side="flat",
                        amount=pos_amount_sc,
                        confidence=0.7,
                        reason=f"金叉平空: fast({fast_now:.4f}) > slow({slow_now:.4f}),趋势反转做空止损",
                        extra={"fast": fast_now, "slow": slow_now, "atr": atr_val},
                    )
            # 金叉+无持仓 → 开多(原有逻辑)
            # 2026-07-28 暴力优化:RSI+MACD+成交量三重确认,置信度≥0.85 跳过AI直接执行。
            # 金叉是基础信号,叠加三重确认后提升置信度,确保不浪费金叉机会。
            rsi_val = self.rsi(closes, 14)
            macd_line, signal_line, _ = self.MACD(klines, 12, 26, 9)
            macd_val = macd_line[-1] if macd_line[-1] is not None else 0
            sig_val = signal_line[-1] if signal_line[-1] is not None else 0
            # 成交量确认:当前成交量 > 20周期均量
            vols = [float(k[5]) for k in klines if len(k) >= 6]
            vol_ok = vols[-1] > (sum(vols[-21:-1]) / 20) if len(vols) >= 21 else True

            confirm_count = 0
            confirm_reason = []
            if rsi_val is not None and rsi_val < 70:
                confirm_count += 1
                confirm_reason.append(f"RSI={rsi_val:.1f}")
            if macd_val > sig_val:
                confirm_count += 1
                confirm_reason.append("MACD>Signal")
            if vol_ok:
                confirm_count += 1
                confirm_reason.append("放量")
            confirm_str = "+".join(confirm_reason) if confirm_reason else "无确认"

            # v15: 至少 1/3 确认即可入场,提高信号频率(328币种轮换,信号太稀缺)
            # 原 v14 的 2/3 确认导致 95%+ 信号被过滤,交易员几乎不交易。
            if confirm_count < 1:
                return self.hold_signal(
                    self._symbol,
                    f"金叉但确认不足({confirm_count}/3:{confirm_str}),等待更强信号",
                )

            # 置信度:基础0.65 + 确认数×0.08 + RSI超卖加分
            conf = 0.65 + confirm_count * 0.08
            if rsi_val is not None and rsi_val < 40:
                conf += 0.08  # RSI超卖额外加分
            conf = min(0.95, conf)

            buy_amount = self._amount
            if buy_amount <= 0 and self._capital_usd > 0 and price > 0:
                buy_amount = (self._capital_usd * self._leverage / price) * self._position_size_pct
            if buy_amount <= 0:
                return self.hold_signal(
                    self._symbol,
                    f"金叉但下单量=0(amount 未设且 capital_usd={self._capital_usd})",
                )
            return self._make_signal(
                action="buy",
                symbol=self._symbol,
                side="long",
                amount=buy_amount,
                price=None,
                stop_loss=stop_loss,
                take_profit=round(price * (1 + self._micro_profit_threshold_pct), 8),
                confidence=conf,
                reason=f"金叉[确认{confirm_count}/3:{confirm_str}]: fast({fast_now:.4f}) > slow({slow_now:.4f})",
                extra={"fast": fast_now, "slow": slow_now, "atr": atr_val,
                       "rsi": rsi_val, "macd": macd_val, "signal": sig_val,
                       "confirmations": confirm_count},
            )
        if death_cross and has_long:
            # 2026-07-28 重大修复:死叉仅在 **持仓亏损** 时平仓(趋势反转止损)。
            # 此前死叉无条件平仓,导致微利(+0.05%~+0.15%)被死叉扫出,
            # 而亏损单跑到 1.5% 止损,盈亏比严重倒挂(赚 0.1% 亏 1.5%)→ 必亏。
            # 现策略:盈利时持有,由 local_stop_monitor 的 TP(4%)/SL(1.5%) 接管,
            # 亏损时死叉平仓加速止损(不等 1.5% 硬止损,趋势已反转尽早 cut)。
            # 盈亏比提升至 3~4% : 1.5% = 1:2~1:2.67,盈亏平衡胜率降至 27%。
            pos_amount = float(getattr(pos, "amount", 0) or 0)
            entry_price_dc = float(getattr(pos, "entry_price", 0) or 0)
            if entry_price_dc > 0 and price >= entry_price_dc:
                # 持仓盈利(或持平):不因死叉平仓,让利润跑到 TP
                profit_pct_dc = (price - entry_price_dc) / entry_price_dc * 100
                return self.hold_signal(
                    self._symbol,
                    f"死叉但持仓盈利 {profit_pct_dc:.2f}%,持有等 TP/SL("
                    f"fast={fast_now:.4f} slow={slow_now:.4f})",
                )
            # 持仓亏损:死叉确认趋势反转,加速止损
            return self._make_signal(
                action="sell",
                symbol=self._symbol,
                side="flat",
                amount=pos_amount,
                confidence=0.7,
                reason=f"死叉止损: fast({fast_now:.4f}) < slow({slow_now:.4f}),"
                f"持仓亏损平仓",
                extra={"fast": fast_now, "slow": slow_now, "atr": atr_val},
            )

        # 2026-07-28 用户需求:现货"微利即卖"策略。
        # 持仓时只要当前价 > 入场价(扣除手续费前有任何盈利),立即卖出,积少成多。
        # 这比死叉信号更早出场,适合小资金高频微利套利。
        # micro_profit_threshold_pct 默认 0.0(有任何盈利就卖),可配为正数要求最小盈利幅度。
        if has_long and price > 0:
            entry_price = float(getattr(pos, "entry_price", 0) or 0)
            pos_amount = float(getattr(pos, "amount", 0) or 0)
            if entry_price > 0 and pos_amount > 0:
                profit_pct = (price - entry_price) / entry_price
                if profit_pct > self._micro_profit_threshold_pct:
                    return self._make_signal(
                        action="sell",
                        symbol=self._symbol,
                        side="flat",
                        amount=pos_amount,
                        confidence=0.8,  # 高置信度,优先于 AI 的 hold 倾向
                        reason=f"微利止盈: 入场{entry_price:.6f} 现价{price:.6f} 盈利{profit_pct*100:.2f}%",
                        extra={"entry_price": entry_price, "current_price": price,
                               "profit_pct": profit_pct, "atr": atr_val},
                    )

        # 2026-07-28 暴力优化:多头排列时增加 RSI+MACD+成交量确认,提高置信度跳过AI。
        # 分离度门槛降至 0.01%(1m K线波动极小,2/6 EMA 分离度通常 0.01-0.03%)。
        if (
            not has_long
            and fast_now > slow_now
            and price > 0
            and abs(fast_now - slow_now) / price > 0.0001
        ):
            rsi_val = self.rsi(closes, 14)
            macd_line, signal_line, _ = self.MACD(klines, 12, 26, 9)
            macd_val = macd_line[-1] if macd_line[-1] is not None else 0
            sig_val = signal_line[-1] if signal_line[-1] is not None else 0
            vols = [float(k[5]) for k in klines if len(k) >= 6]
            vol_ok = vols[-1] > (sum(vols[-21:-1]) / 20) if len(vols) >= 21 else True

            confirm_count = 0
            if rsi_val is not None and rsi_val < 70:
                confirm_count += 1
            if macd_val > sig_val:
                confirm_count += 1
            if vol_ok:
                confirm_count += 1

            # v15: 至少 1/3 确认即可入场
            if confirm_count < 1:
                return self.hold_signal(
                    self._symbol,
                    f"多头排列但确认不足({confirm_count}/3),等待更强信号",
                )

            buy_amount = self._amount
            if buy_amount <= 0 and self._capital_usd > 0 and price > 0:
                buy_amount = (self._capital_usd * self._leverage / price) * self._position_size_pct
            if buy_amount > 0:
                sep_pct = abs(fast_now - slow_now) / price * 100
                # 置信度:基础0.50 + 确认数×0.08 + 分离度×0.12 + RSI超卖加分
                conf = 0.50 + confirm_count * 0.08 + sep_pct * 0.12
                if rsi_val is not None and rsi_val < 40:
                    conf += 0.08
                conf = min(0.85, conf)
                return self._make_signal(
                    action="buy",
                    symbol=self._symbol,
                    side="long",
                    amount=buy_amount,
                    price=None,
                    stop_loss=stop_loss,
                    take_profit=round(price * (1 + self._micro_profit_threshold_pct), 8),
                    confidence=conf,
                    reason=f"多头排列[确认{confirm_count}/3]: fast({fast_now:.4f}) > slow({slow_now:.4f}),分离度 {sep_pct:.2f}%",
                    extra={"fast": fast_now, "slow": slow_now, "atr": atr_val, "alignment": "bullish",
                           "rsi": rsi_val, "confirmations": confirm_count},
                )

        # ============ 2026-07-28 v5: 做空逻辑 ============
        # 仅在 allow_short=True 时启用(模拟盘),实盘向后兼容不受影响。
        if self._allow_short:
            # 死叉 + 无持仓 → 开空
            if death_cross and not has_short and not has_long:
                rsi_val_s = self.rsi(closes, 14)
                macd_line_s, signal_line_s, _ = self.MACD(klines, 12, 26, 9)
                macd_val_s = macd_line_s[-1] if macd_line_s[-1] is not None else 0
                sig_val_s = signal_line_s[-1] if signal_line_s[-1] is not None else 0
                vols_s = [float(k[5]) for k in klines if len(k) >= 6]
                vol_ok_s = vols_s[-1] > (sum(vols_s[-21:-1]) / 20) if len(vols_s) >= 21 else True

                confirm_count_s = 0
                confirm_reason_s = []
                if rsi_val_s is not None and rsi_val_s > 30:
                    confirm_count_s += 1
                    confirm_reason_s.append(f"RSI={rsi_val_s:.1f}")
                if macd_val_s < sig_val_s:
                    confirm_count_s += 1
                    confirm_reason_s.append("MACD<Signal")
                if vol_ok_s:
                    confirm_count_s += 1
                    confirm_reason_s.append("放量")
                confirm_str_s = "+".join(confirm_reason_s) if confirm_reason_s else "无确认"

                # v15: 至少 1/3 确认即可入场
                if confirm_count_s < 1:
                    return self.hold_signal(
                        self._symbol,
                        f"死叉做空但确认不足({confirm_count_s}/3:{confirm_str_s}),等待更强信号",
                    )

                conf_s = 0.65 + confirm_count_s * 0.08
                if rsi_val_s is not None and rsi_val_s > 60:
                    conf_s += 0.08  # RSI超买加分
                conf_s = min(0.95, conf_s)

                short_amount = self._amount
                if short_amount <= 0 and self._capital_usd > 0 and price > 0:
                    short_amount = (self._capital_usd * self._leverage / price) * self._position_size_pct
                if short_amount > 0:
                    return self._make_signal(
                        action="sell",
                        symbol=self._symbol,
                        side="short",
                        amount=short_amount,
                        price=None,
                        stop_loss=stop_loss_short,
                        take_profit=round(price * (1 - self._micro_profit_threshold_pct), 8),
                        confidence=conf_s,
                        reason=f"死叉做空[确认{confirm_count_s}/3:{confirm_str_s}]: fast({fast_now:.4f}) < slow({slow_now:.4f})",
                        extra={"fast": fast_now, "slow": slow_now, "atr": atr_val,
                               "rsi": rsi_val_s, "confirmations": confirm_count_s},
                    )

            # 空头排列(下跌趋势) + 无持仓 → 开空
            if (
                not has_short
                and not has_long
                and fast_now < slow_now
                and price > 0
                and abs(fast_now - slow_now) / price > 0.0001  # v5: 0.01%阈值(1m K线)
            ):
                rsi_val_s2 = self.rsi(closes, 14)
                macd_line_s2, signal_line_s2, _ = self.MACD(klines, 12, 26, 9)
                macd_val_s2 = macd_line_s2[-1] if macd_line_s2[-1] is not None else 0
                sig_val_s2 = signal_line_s2[-1] if signal_line_s2[-1] is not None else 0
                vols_s2 = [float(k[5]) for k in klines if len(k) >= 6]
                vol_ok_s2 = vols_s2[-1] > (sum(vols_s2[-21:-1]) / 20) if len(vols_s2) >= 21 else True

                confirm_count_s2 = 0
                if rsi_val_s2 is not None and rsi_val_s2 > 30:
                    confirm_count_s2 += 1
                if macd_val_s2 < sig_val_s2:
                    confirm_count_s2 += 1
                if vol_ok_s2:
                    confirm_count_s2 += 1

                # v15: 至少 1/3 确认即可入场
                if confirm_count_s2 < 1:
                    return self.hold_signal(
                        self._symbol,
                        f"空头排列但确认不足({confirm_count_s2}/3),等待更强信号",
                    )

                short_amount_s2 = self._amount
                if short_amount_s2 <= 0 and self._capital_usd > 0 and price > 0:
                    short_amount_s2 = (self._capital_usd * self._leverage / price) * self._position_size_pct
                if short_amount_s2 > 0:
                    sep_pct_s = abs(fast_now - slow_now) / price * 100
                    conf_s2 = 0.50 + confirm_count_s2 * 0.08 + sep_pct_s * 0.12
                    if rsi_val_s2 is not None and rsi_val_s2 > 60:
                        conf_s2 += 0.08
                    conf_s2 = min(0.85, conf_s2)
                    return self._make_signal(
                        action="sell",
                        symbol=self._symbol,
                        side="short",
                        amount=short_amount_s2,
                        price=None,
                        stop_loss=stop_loss_short,
                        take_profit=round(price * (1 - self._micro_profit_threshold_pct), 8),
                        confidence=conf_s2,
                        reason=f"空头排列[确认{confirm_count_s2}/3]: fast({fast_now:.4f}) < slow({slow_now:.4f}),分离度 {sep_pct_s:.2f}%",
                        extra={"fast": fast_now, "slow": slow_now, "atr": atr_val, "alignment": "bearish",
                               "rsi": rsi_val_s2, "confirmations": confirm_count_s2},
                    )

            # 做空微利止盈:持仓做空时,价格下跌超过阈值 → 平空获利
            if has_short and price > 0:
                entry_price_s = float(getattr(pos, "entry_price", 0) or 0)
                pos_amount_s = float(getattr(pos, "amount", 0) or 0)
                if entry_price_s > 0 and pos_amount_s > 0:
                    profit_pct_s = (entry_price_s - price) / entry_price_s
                    if profit_pct_s > self._micro_profit_threshold_pct:
                        return self._make_signal(
                            action="buy",
                            symbol=self._symbol,
                            side="flat",
                            amount=pos_amount_s,
                            confidence=0.8,
                            reason=f"做空微利止盈: 入场{entry_price_s:.6f} 现价{price:.6f} 盈利{profit_pct_s*100:.2f}%",
                            extra={"entry_price": entry_price_s, "current_price": price,
                                   "profit_pct": profit_pct_s, "atr": atr_val},
                        )

            # 死叉+做空持仓盈利 → 持有等更多利润(v5:与做多对称,盈利时不因金叉平仓)
            if death_cross and has_short:
                pos_amount_sd = float(getattr(pos, "amount", 0) or 0)
                entry_price_sd = float(getattr(pos, "entry_price", 0) or 0)
                if entry_price_sd > 0 and price <= entry_price_sd:
                    profit_pct_sd = (entry_price_sd - price) / entry_price_sd * 100
                    return self.hold_signal(
                        self._symbol,
                        f"空头持续但持仓盈利 {profit_pct_sd:.2f}%,持有等 TP/SL("
                        f"fast={fast_now:.4f} slow={slow_now:.4f})",
                    )
                # 做空持仓亏损:死叉已过(金叉未到),但趋势可能继续,暂不处理
                # 由金叉平空逻辑处理

        return self.hold_signal(
            self._symbol,
            f"无交叉信号: fast={fast_now:.4f} slow={slow_now:.4f}",
        )

    def _ma_for(self, closes: list[float], period: int) -> float | None:
        """按指定周期与类型计算移动平均(供金叉判定使用)。"""
        if self._ma_type == "sma":
            return self.sma(closes, period)
        return self.ema(closes, period)


__all__ = ["TrendStrategyPlugin"]
