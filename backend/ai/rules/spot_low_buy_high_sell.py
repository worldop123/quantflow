"""现货低买高卖策略(Solo-010)。

单交易所内低买高卖(无跨所套利),全币种支持,多周期联合分析,卖出前校验扣费后
净利润 > 0(防手续费/滑点亏损),DeepSeek-v4-flash 高频决策增强,策略参数可由
GA 优化器进化。

核心机制:
1. **多周期联合分析**:在 ``analysis_timeframes`` 配置的多个 K 线周期上分别识别
   支撑位(近期 lows 滚动窗口最低值)与阻力位(近期 highs 滚动窗口最高值),
   取多周期中位数作为最终支撑/阻力(降低单一周期噪声)。
2. **支撑位分批买入**:价格触及支撑位时按 ``grid_levels`` 分批建仓,每层占
   ``per_level_ratio`` 比例预算,相邻层间距 ``level_spacing_pct``(价格每再跌
   1% 加一仓),避免一次性全仓。
3. **阻力位卖出 + 净利润校验**:价格触及阻力位时产出卖出信号,先调用
   ``spot.profit_calculator.should_execute`` 校验扣费后净利润 > 阈值,不达标则
   降级为 hold(避免小亏卖出)。
4. **动态止盈止损**:基于 ATR 计算止盈价(``take_profit_atr_mult``)与止损价
   (``stop_loss_atr_mult``),写入信号 ``take_profit`` / ``stop_loss`` 字段,
   供 PositionGuard 自动挂单。
5. **DeepSeek-v4-flash 高频决策**:每 ``deepseek_interval_sec`` 秒调用 DeepSeek
   评级当前价相对支撑/阻力的位置;LLM 评级置信度 ≥ ``deepseek_min_confidence``
   时增强信号 confidence,否则降级为纯规则信号。
6. **全币种支持**:不限定 symbol;可填 "ALL" 由 TraderEngine 展开为全币种列表,
   每个币种独立计算支撑/阻力与持仓。
7. **GA 进化兼容**:所有可调参数集中在 ``config_schema`` 与 ``settings.spot_lbhs_*``,
   GA 优化器通过 ``ParamSpec`` 声明参数空间即可寻优。

设计要点:
- 策略为无状态计算单元:输入(行情 + 持仓)→ 输出(信号),不直接下单;
- 内存状态仅保留下次可加仓层级索引(单实例状态),多交易员场景由 TraderEngine
  为每个交易员加载独立插件实例,天然隔离;
- DeepSeek 调用失败不阻断策略:降级为纯规则信号 + 日志告警。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from typing import Any

from ai.agents.llm_provider import get_provider
from ai.rules.base_strategy import BaseStrategy, StrategySignal
from common.config import settings
from plugins.base import PluginMetadata, PluginType
from spot.profit_calculator import should_execute as profit_should_execute

logger = logging.getLogger(__name__)


# DeepSeek 决策 prompt 模板(中英双语,模型理解更稳定)
_DEEPSEEK_PROMPT = """你是加密货币现货高频交易决策助手。请基于以下多周期支撑/阻力数据,
判断当前应 buy / hold / sell,并给出置信度(0~1)。

交易对: {symbol}
交易所: {exchange}
当前价: {last_price}
多周期支撑位(中位数): {support}
多周期阻力位(中位数): {resistance}
当前持仓: {position_amt} (基础币种)
仓位成本: {entry_price}
ATR(波动率): {atr}
分批建仓下一层价: {next_buy_level}

规则约束:
- 单交易所内低买高卖,不跨所套利。
- 价格接近或跌破支撑位 → 偏向 buy。
- 价格接近或涨破阻力位 → 偏向 sell(若持仓为正)。
- 价格在支撑阻力之间 → 偏向 hold。
- 必须输出 JSON:{{"action": "buy|sell|hold", "confidence": 0.0~1.0, "reason": "简短说明"}}
"""


def _parse_llm_action(content: str) -> tuple[str, float, str] | None:
    """解析 DeepSeek 输出 JSON 为 (action, confidence, reason)。

    容错:JSON 解析失败 / action 字段缺失 / action 取值非法 时返回 None,
    调用方降级为纯规则信号。
    """
    if not content:
        return None
    # 兼容模型偶发输出 ```json ... ``` 包裹
    text = content.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:].strip()
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        # 尝试提取第一个 JSON 对象
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end <= start:
            return None
        try:
            obj = json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            return None
    # action 字段必须显式存在且取值合法(缺失 → None,降级规则信号)
    raw_action = obj.get("action")
    if raw_action is None:
        return None
    action = str(raw_action).lower().strip()
    if action not in ("buy", "sell", "hold"):
        return None
    try:
        confidence = float(obj.get("confidence", 0.5))
    except (TypeError, ValueError):
        confidence = 0.5
    confidence = max(0.0, min(1.0, confidence))
    reason = str(obj.get("reason", ""))[:200]
    return action, confidence, reason


class SpotLowBuyHighSellStrategy(BaseStrategy):
    """现货低买高卖:多周期支撑/阻力 + 分批建仓 + 动态止盈止损 + 净利润校验 + DeepSeek 决策。"""

    metadata = PluginMetadata(
        name="spot_low_buy_high_sell",
        version="0.1.0",
        type=PluginType.strategy,
        description=(
            "现货低买高卖(单交易所内):多周期支撑阻力 + 分批建仓 + 动态止盈止损"
            " + 扣费后净利润校验 + DeepSeek-v4-flash 高频决策增强,全币种支持"
        ),
        author="cc",
        dependencies=[],
        display_name="现货低买高卖",
        display_name_en="Spot Low Buy High Sell",
        category="现货",
        config_schema={
            "type": "object",
            "properties": {
                "symbol": {
                    "type": "string",
                    "title": "目标交易对",
                    "description": "如 BTC/USDT;填 ALL 由 TraderEngine 展开为全币种",
                },
                "exchange": {
                    "type": "string",
                    "title": "目标交易所",
                    "default": "binance",
                    "description": "如 binance / okx / bybit;单交易所内执行,不跨所",
                },
                "analysis_timeframes": {
                    "type": "array",
                    "title": "分析多周期组合",
                    "items": {"type": "string"},
                    "default": ["5m", "15m", "1h", "4h"],
                    "description": "多周期联合识别支撑/阻力,降低单一周期噪声",
                },
                "trading_timeframe": {
                    "type": "string",
                    "title": "交易周期",
                    "default": "5m",
                    "description": "下单时机参考的短周期 K 线",
                },
                "support_window": {
                    "type": "integer",
                    "title": "支撑位窗口",
                    "minimum": 5,
                    "default": 20,
                    "description": "近期 lows 滚动窗口长度(根 K 线)",
                },
                "resistance_window": {
                    "type": "integer",
                    "title": "阻力位窗口",
                    "minimum": 5,
                    "default": 20,
                    "description": "近期 highs 滚动窗口长度(根 K 线)",
                },
                "buy_pullback_pct": {
                    "type": "number",
                    "title": "买入回撤比例",
                    "minimum": 0,
                    "default": 0.0,
                    "description": "价格跌破支撑位此比例后触发买入(0=触及即买)",
                },
                "sell_breakout_pct": {
                    "type": "number",
                    "title": "卖出突破比例",
                    "minimum": 0,
                    "default": 0.0,
                    "description": "价格涨破阻力位此比例后触发卖出(0=触及即卖)",
                },
                "grid_levels": {
                    "type": "integer",
                    "title": "分批建仓层级",
                    "minimum": 1,
                    "maximum": 20,
                    "default": 3,
                    "description": "分批建仓总层数(1=单次全仓,3=3 批)",
                },
                "per_level_ratio": {
                    "type": "number",
                    "title": "每层预算比例",
                    "minimum": 0.01,
                    "maximum": 1.0,
                    "default": 0.34,
                    "description": "每层占总预算比例(所有层之和应 ≤ 1)",
                },
                "level_spacing_pct": {
                    "type": "number",
                    "title": "层间距比例",
                    "minimum": 0,
                    "default": 0.01,
                    "description": "相邻层级价格间距(0.01=每跌 1% 加一仓)",
                },
                "take_profit_atr_mult": {
                    "type": "number",
                    "title": "止盈 ATR 倍数",
                    "minimum": 0,
                    "default": 2.0,
                    "description": "止盈价 = 买入价 + N * ATR;0=禁用 ATR 止盈",
                },
                "stop_loss_atr_mult": {
                    "type": "number",
                    "title": "止损 ATR 倍数",
                    "minimum": 0,
                    "default": 1.5,
                    "description": "止损价 = 买入价 - N * ATR;0=禁用 ATR 止损",
                },
                "atr_period": {
                    "type": "integer",
                    "title": "ATR 周期",
                    "minimum": 5,
                    "default": 14,
                    "description": "ATR 计算窗口(根 K 线)",
                },
                "order_size_usd": {
                    "type": "number",
                    "title": "单次下单预算(USD)",
                    "minimum": 0,
                    "default": 0,
                    "description": "0=按 capital_usd / grid_levels 自动推算",
                },
                "max_position_usd": {
                    "type": "number",
                    "title": "单对最大持仓预算(USD)",
                    "minimum": 0,
                    "default": 1000.0,
                    "description": "0=不限",
                },
                "min_net_profit_usd": {
                    "type": "number",
                    "title": "净利润门槛(USD)",
                    "default": 0.0,
                    "description": "卖出预期净利润 > 此值才执行",
                },
                "deepseek_enabled": {
                    "type": "boolean",
                    "title": "DeepSeek 决策增强",
                    "default": True,
                    "description": "True=启用 LLM 评级增强,False=纯规则信号",
                },
                "deepseek_interval_sec": {
                    "type": "integer",
                    "title": "DeepSeek 调用间隔(秒)",
                    "minimum": 1,
                    "default": 60,
                    "description": "避免每轮决策都触发 LLM",
                },
                "deepseek_model": {
                    "type": "string",
                    "title": "DeepSeek 模型",
                    "default": "deepseek-v4-flash",
                    "description": "默认 Flash 高频;可配 deepseek-v4-pro 深度",
                },
                "deepseek_min_confidence": {
                    "type": "number",
                    "title": "DeepSeek 置信度门槛",
                    "minimum": 0,
                    "maximum": 1,
                    "default": 0.5,
                    "description": "LLM 置信度低于此值则降级为纯规则信号",
                },
            },
            "required": [],
        },
    )

    def __init__(self) -> None:
        super().__init__()
        # 基础配置
        self._symbol: str = "BTC/USDT"
        self._exchange: str = "binance"
        self._analysis_timeframes: list[str] = list(settings.spot_lbhs_analysis_timeframes)
        self._trading_timeframe: str = settings.spot_lbhs_trading_timeframe
        # 支撑/阻力识别
        self._support_window: int = settings.spot_lbhs_support_window
        self._resistance_window: int = settings.spot_lbhs_resistance_window
        self._buy_pullback_pct: float = settings.spot_lbhs_buy_pullback_pct
        self._sell_breakout_pct: float = settings.spot_lbhs_sell_breakout_pct
        # 分批建仓
        self._grid_levels: int = settings.spot_lbhs_grid_levels
        self._per_level_ratio: float = settings.spot_lbhs_per_level_ratio
        self._level_spacing_pct: float = settings.spot_lbhs_level_spacing_pct
        # 止盈止损
        self._tp_atr_mult: float = settings.spot_lbhs_take_profit_atr_mult
        self._sl_atr_mult: float = settings.spot_lbhs_stop_loss_atr_mult
        self._atr_period: int = settings.spot_lbhs_atr_period
        # 预算
        self._order_size_usd: float = settings.spot_lbhs_order_size_usd
        self._max_position_usd: float = settings.spot_lbhs_max_position_usd
        self._min_net_profit_usd: float = settings.spot_lbhs_min_net_profit_usd
        # DeepSeek
        self._deepseek_enabled: bool = settings.spot_lbhs_deepseek_enabled
        self._deepseek_interval_sec: int = settings.spot_lbhs_deepseek_interval_sec
        self._deepseek_model: str = settings.spot_lbhs_deepseek_model
        self._deepseek_min_confidence: float = settings.spot_lbhs_deepseek_min_confidence
        # TraderEngine 注入
        self._tenant_id: str | uuid.UUID | None = None
        self._trader_id: str | uuid.UUID | None = None
        self._capital_usd: float = 0.0
        self._trade_type: str = "spot"
        # 分批建仓内存状态:symbol -> 已加仓层级索引(0=未加仓,1=已加第一仓, ...)
        self._filled_levels: dict[str, int] = {}
        # DeepSeek 节流时间戳(monotonic)
        self._last_deepseek_ts: float = 0.0

    async def initialize(self, config: dict[str, Any]) -> None:
        await super().initialize(config)
        # symbol 可填 ALL;否则取 symbol / symbols[0] / 默认 BTC/USDT
        self._symbol = config.get("symbol") or (
            (config.get("symbols") or ["BTC/USDT"])[0]
        )
        self._exchange = config.get("exchange", "binance")
        # 多周期:优先用配置传入,其次 settings 默认
        atf = config.get("analysis_timeframes")
        if isinstance(atf, list) and atf:
            self._analysis_timeframes = [str(t) for t in atf]
        self._trading_timeframe = config.get(
            "trading_timeframe", settings.spot_lbhs_trading_timeframe
        )
        # 支撑/阻力
        self._support_window = int(config.get("support_window", settings.spot_lbhs_support_window))
        self._resistance_window = int(
            config.get("resistance_window", settings.spot_lbhs_resistance_window)
        )
        self._buy_pullback_pct = float(
            config.get("buy_pullback_pct", settings.spot_lbhs_buy_pullback_pct)
        )
        self._sell_breakout_pct = float(
            config.get("sell_breakout_pct", settings.spot_lbhs_sell_breakout_pct)
        )
        # 分批建仓
        gl = int(config.get("grid_levels", settings.spot_lbhs_grid_levels))
        if not 1 <= gl <= 20:
            gl = settings.spot_lbhs_grid_levels
        self._grid_levels = gl
        plr = float(config.get("per_level_ratio", settings.spot_lbhs_per_level_ratio))
        if not 0.0 < plr <= 1.0:
            plr = settings.spot_lbhs_per_level_ratio
        self._per_level_ratio = plr
        self._level_spacing_pct = float(
            config.get("level_spacing_pct", settings.spot_lbhs_level_spacing_pct)
        )
        # 止盈止损
        self._tp_atr_mult = float(
            config.get("take_profit_atr_mult", settings.spot_lbhs_take_profit_atr_mult)
        )
        self._sl_atr_mult = float(
            config.get("stop_loss_atr_mult", settings.spot_lbhs_stop_loss_atr_mult)
        )
        self._atr_period = int(config.get("atr_period", settings.spot_lbhs_atr_period))
        # 预算
        self._order_size_usd = float(
            config.get("order_size_usd", settings.spot_lbhs_order_size_usd)
        )
        self._max_position_usd = float(
            config.get("max_position_usd", settings.spot_lbhs_max_position_usd)
        )
        self._min_net_profit_usd = float(
            config.get("min_net_profit_usd", settings.spot_lbhs_min_net_profit_usd)
        )
        # DeepSeek
        self._deepseek_enabled = bool(
            config.get("deepseek_enabled", settings.spot_lbhs_deepseek_enabled)
        )
        self._deepseek_interval_sec = int(
            config.get("deepseek_interval_sec", settings.spot_lbhs_deepseek_interval_sec)
        )
        self._deepseek_model = config.get(
            "deepseek_model", settings.spot_lbhs_deepseek_model
        )
        self._deepseek_min_confidence = float(
            config.get("deepseek_min_confidence", settings.spot_lbhs_deepseek_min_confidence)
        )
        # TraderEngine 注入的上下文
        self._tenant_id = config.get("tenant_id")
        self._trader_id = config.get("trader_id")
        self._capital_usd = float(config.get("capital_usd", 0.0))
        self._trade_type = config.get("trade_type", "spot")
        # 重置内存状态
        self._filled_levels = {}
        self._last_deepseek_ts = 0.0

    def get_config_schema(self) -> dict[str, Any]:
        return dict(self.metadata.config_schema)

    # ---------------- 信号生成 ----------------

    async def generate_signal(
        self, market_data: dict[str, Any], positions: Any
    ) -> StrategySignal:
        # ALL 模式:遍历全部 symbol,选择最优信号
        if str(self._symbol).upper() == "ALL":
            return await self._signal_for_all(market_data, positions)
        return await self._signal_for_symbol(self._symbol, market_data, positions)

    async def _signal_for_all(
        self, market_data: dict[str, Any], positions: Any
    ) -> StrategySignal:
        """ALL 模式:遍历全币种,选择置信度最高的可执行信号。"""
        tickers = market_data.get("tickers") or {}
        symbols = list(tickers.keys())
        if not symbols:
            return self.hold_signal("ALL", "无可用交易对行情")

        # 串行计算(单实例,避免并发污染 _filled_levels)
        best_signal: StrategySignal | None = None
        for sym in symbols:
            sig = await self._signal_for_symbol(sym, market_data, positions)
            if sig.is_actionable() and (
                best_signal is None
                or sig.confidence > best_signal.confidence
            ):
                best_signal = sig

        if best_signal is not None:
            return best_signal
        return self.hold_signal("ALL", "全币种扫描无可执行信号")

    async def _signal_for_symbol(
        self, symbol: str, market_data: dict[str, Any], positions: Any
    ) -> StrategySignal:
        """单币种:多周期支撑/阻力 + 分批建仓 + 净利润校验 + DeepSeek 增强。"""
        last_price = self._get_last_price(market_data, symbol)
        if last_price is None or last_price <= 0:
            return self.hold_signal(symbol, "无最新价或价格非法")

        # 多周期支撑/阻力
        sr = self._compute_support_resistance(market_data, symbol)
        if sr is None:
            return self.hold_signal(symbol, "多周期 K 线数据不足,无法识别支撑/阻力")
        support, resistance, atr_val = sr

        # ATR 缺失时用支撑阻力间距的 5% 兜底,避免止盈止损无法计算
        if atr_val is None or atr_val <= 0:
            atr_val = (resistance - support) * 0.05

        # 当前持仓
        pos = self._get_position(positions, symbol, self._exchange or None)
        has_long = pos is not None and getattr(pos, "side", None) == "long"
        pos_amount = float(getattr(pos, "amount", 0) or 0) if has_long else 0.0
        entry_price = float(getattr(pos, "entry_price", 0) or 0) if has_long else 0.0

        # 计算下次加仓层级价格(分批建仓)
        filled = self._filled_levels.get(symbol, 0)
        next_level_price = self._next_buy_level_price(support, filled)

        # 规则信号(基础)
        rule_signal = self._rule_signal(
            symbol=symbol,
            last_price=last_price,
            support=support,
            resistance=resistance,
            atr_val=atr_val,
            pos=pos,
            has_long=has_long,
            pos_amount=pos_amount,
            entry_price=entry_price,
            next_level_price=next_level_price,
            filled=filled,
        )

        # DeepSeek 增强(可选)
        if self._deepseek_enabled and self._should_call_deepseek():
            enhanced = await self._deepseek_enhance(
                symbol=symbol,
                last_price=last_price,
                support=support,
                resistance=resistance,
                atr_val=atr_val,
                pos_amount=pos_amount,
                entry_price=entry_price,
                next_level_price=next_level_price,
                rule_signal=rule_signal,
            )
            if enhanced is not None:
                rule_signal = enhanced

        # 卖出信号:净利润校验(不达标降级 hold)
        if rule_signal.action == "sell" and rule_signal.amount > 0:
            checked = self._apply_profit_check(
                symbol=symbol,
                sell_price=last_price,
                entry_price=entry_price if entry_price > 0 else last_price * 0.99,
                amount=rule_signal.amount,
                signal=rule_signal,
            )
            if not checked.should_execute:
                # 净利润不达标:记录已加仓层级重置(若原卖出为全部平仓)
                # 仍保留 hold 信号 + reason 含净利润明细
                hold = self.hold_signal(symbol, checked.reason)
                # 复制原信号 extra,避免修改原 signal 的 dict
                hold.extra = dict(rule_signal.extra)
                hold.extra["profit_check"] = {
                    "should_execute": False,
                    "net_profit": checked.estimate.net_profit if checked.estimate else None,
                }
                return hold
            # 校验通过:回写净利润到 extra 供审计
            rule_signal.extra["profit_check"] = {
                "should_execute": True,
                "net_profit": checked.estimate.net_profit if checked.estimate else None,
                "fee_source": checked.extra.get("fee_source"),
            }
            # 卖出执行后:重置该 symbol 的加仓层级
            if rule_signal.action == "sell" and pos_amount > 0 and rule_signal.amount >= pos_amount:
                self._filled_levels[symbol] = 0

        # 买入信号执行后:推进加仓层级
        if rule_signal.action == "buy" and rule_signal.amount > 0:
            self._filled_levels[symbol] = filled + 1

        return rule_signal

    # ---------------- 多周期支撑/阻力计算 ----------------

    def _compute_support_resistance(
        self, market_data: dict[str, Any], symbol: str
    ) -> tuple[float, float, float | None] | None:
        """多周期联合计算支撑位、阻力位、ATR。

        - 在每个 analysis_timeframe 的 K 线上:
          - support = min(lows[-support_window:-1])(截至上一根,避免未完结 K 线抖动);
          - resistance = max(highs[-resistance_window:-1]);
          - ATR 用 trading_timeframe 计算(更敏感于短期波动)。
        - 多周期中位数:取所有周期 support/resistance 的中位数,降低单一周期噪声。
        - ATR 取 trading_timeframe 的当前 ATR(单值)。

        Returns:
            (support, resistance, atr) 或 None(K 线数据不足)。
        """
        supports: list[float] = []
        resistances: list[float] = []
        for tf in self._analysis_timeframes:
            klines = self._get_klines(market_data, symbol, tf)
            if not klines:
                continue
            # 截至上一根(排除未完结当前 K 线)
            recent = klines[-(self._support_window + 1) : -1] if len(klines) > 1 else klines
            if len(recent) < self._support_window:
                # 数据不足时降级用全部可用 K 线
                recent = klines[-self._support_window :] if len(klines) >= self._support_window else klines
            if not recent:
                continue
            lows = [float(k[3]) for k in recent if len(k) >= 5]
            highs = [float(k[2]) for k in recent if len(k) >= 5]
            if lows and highs:
                supports.append(min(lows))
                resistances.append(max(highs))

        if not supports or not resistances:
            return None

        support = _median(supports)
        resistance = _median(resistances)
        if resistance <= support:
            # 极端情况:支撑阻力倒挂(强趋势中常见),用 ±0.5% 间距兜底
            mid = (support + resistance) / 2.0
            support = mid * 0.995
            resistance = mid * 1.005

        # ATR 用 trading_timeframe
        atr_val = self._compute_atr(market_data, symbol, self._trading_timeframe)
        return support, resistance, atr_val

    def _compute_atr(
        self, market_data: dict[str, Any], symbol: str, timeframe: str
    ) -> float | None:
        """计算指定周期 K 线的 ATR(单值,最新一根)。"""
        klines = self._get_klines(market_data, symbol, timeframe)
        if not klines or len(klines) < self._atr_period + 1:
            return None
        recent = klines[-(self._atr_period + 1) :]
        highs = [float(k[2]) for k in recent if len(k) >= 5]
        lows = [float(k[3]) for k in recent if len(k) >= 5]
        closes = [float(k[4]) for k in recent if len(k) >= 5]
        return self.atr(highs, lows, closes, self._atr_period)

    # ---------------- 分批建仓 ----------------

    def _next_buy_level_price(self, support: float, filled_levels: int) -> float:
        """计算下一层加仓触发价。

        第 0 层:support(触及支撑即买首仓)。
        第 1 层:support * (1 - level_spacing_pct)(再跌 spacing 加一仓)。
        第 N 层:support * (1 - N * level_spacing_pct)。

        Args:
            support: 多周期支撑位。
            filled_levels: 已加仓层级数(0 表示未加仓,下次是首仓)。

        Returns:
            下一层触发价。
        """
        if filled_levels >= self._grid_levels:
            # 已加满所有层:返回负值表示不再加仓
            return -1.0
        return support * (1.0 - filled_levels * self._level_spacing_pct)

    def _compute_buy_amount(self, last_price: float) -> float:
        """计算本次买入数量(基础币种)。

        - ``order_size_usd`` > 0:按 ``order_size_usd / price`` 计算;
        - 否则:按 ``capital_usd * per_level_ratio / price`` 计算;
        - ``capital_usd`` 为 0 时返回 0(避免 0 数量信号)。
        """
        budget = self._order_size_usd
        if budget <= 0:
            budget = self._capital_usd * self._per_level_ratio
        if budget <= 0 or last_price <= 0:
            return 0.0
        return budget / last_price

    # ---------------- 规则信号(基础,无 LLM) ----------------

    def _rule_signal(
        self,
        *,
        symbol: str,
        last_price: float,
        support: float,
        resistance: float,
        atr_val: float,
        pos: Any,
        has_long: bool,
        pos_amount: float,
        entry_price: float,
        next_level_price: float,
        filled: int,
    ) -> StrategySignal:
        """纯规则信号:支撑位分批买 + 阻力位/止盈止损卖。"""
        # 卖出优先(止盈止损 / 阻力位)
        if has_long and pos_amount > 0:
            # 止损:当前价低于 entry - sl_atr_mult * ATR
            if self._sl_atr_mult > 0 and entry_price > 0:
                stop_loss_price = entry_price - self._sl_atr_mult * atr_val
                if last_price <= stop_loss_price:
                    return self._make_signal(
                        action="sell",
                        symbol=symbol,
                        side="flat",
                        amount=pos_amount,
                        confidence=0.85,
                        reason=(
                            f"止损触发:价 {last_price:.6f} ≤ "
                            f"entry({entry_price:.6f}) - {self._sl_atr_mult}*ATR({atr_val:.6f})"
                        ),
                        extra={
                            "support": support,
                            "resistance": resistance,
                            "atr": atr_val,
                            "entry_price": entry_price,
                            "trigger": "stop_loss",
                            "filled_levels": filled,
                        },
                    )
            # 止盈:当前价高于 entry + tp_atr_mult * ATR
            if self._tp_atr_mult > 0 and entry_price > 0:
                take_profit_price = entry_price + self._tp_atr_mult * atr_val
                if last_price >= take_profit_price:
                    return self._make_signal(
                        action="sell",
                        symbol=symbol,
                        side="flat",
                        amount=pos_amount,
                        confidence=0.8,
                        reason=(
                            f"止盈触发:价 {last_price:.6f} ≥ "
                            f"entry({entry_price:.6f}) + {self._tp_atr_mult}*ATR({atr_val:.6f})"
                        ),
                        extra={
                            "support": support,
                            "resistance": resistance,
                            "atr": atr_val,
                            "entry_price": entry_price,
                            "trigger": "take_profit",
                            "filled_levels": filled,
                        },
                    )
            # 阻力位卖出
            resistance_trigger = resistance * (1.0 + self._sell_breakout_pct)
            if last_price >= resistance_trigger:
                return self._make_signal(
                    action="sell",
                    symbol=symbol,
                    side="flat",
                    amount=pos_amount,
                    confidence=0.7,
                    reason=(
                        f"触及阻力位卖出:价 {last_price:.6f} ≥ "
                        f"阻力({resistance:.6f})*{1+self._sell_breakout_pct:.4f}"
                    ),
                    extra={
                        "support": support,
                        "resistance": resistance,
                        "atr": atr_val,
                        "entry_price": entry_price,
                        "trigger": "resistance",
                        "filled_levels": filled,
                    },
                )

        # 买入:支撑位分批建仓
        if filled < self._grid_levels and next_level_price > 0:
            buy_trigger = support * (1.0 - self._buy_pullback_pct)
            # 第 0 层触及 support 即买;第 N 层需触及 support*(1-N*spacing)
            level_price = next_level_price * (1.0 - self._buy_pullback_pct)
            if last_price <= level_price:
                # 检查最大持仓预算
                if self._max_position_usd > 0:
                    current_value = pos_amount * last_price
                    if current_value >= self._max_position_usd:
                        return self.hold_signal(
                            symbol,
                            f"已达单对最大持仓预算 {self._max_position_usd} USD",
                        )
                amount = self._compute_buy_amount(last_price)
                if amount <= 0:
                    return self.hold_signal(symbol, "买入预算为 0,跳过")
                # 止盈止损价(供 PositionGuard 自动挂单)
                tp = (
                    last_price + self._tp_atr_mult * atr_val
                    if self._tp_atr_mult > 0
                    else None
                )
                sl = (
                    last_price - self._sl_atr_mult * atr_val
                    if self._sl_atr_mult > 0
                    else None
                )
                return self._make_signal(
                    action="buy",
                    symbol=symbol,
                    side="long",
                    amount=amount,
                    price=None,  # 市价跟进(限价单可由执行层决定)
                    take_profit=tp,
                    stop_loss=sl,
                    confidence=0.65,
                    reason=(
                        f"分批建仓第 {filled+1}/{self._grid_levels} 层:"
                        f"价 {last_price:.6f} ≤ 支撑({support:.6f})*"
                        f"{1-filled*self._level_spacing_pct-self._buy_pullback_pct:.4f}"
                    ),
                    extra={
                        "support": support,
                        "resistance": resistance,
                        "atr": atr_val,
                        "next_level_price": next_level_price,
                        "filled_levels": filled,
                        "trigger": "support",
                        "take_profit": tp,
                        "stop_loss": sl,
                    },
                )

        hold = self.hold_signal(
            symbol,
            (
                f"价 {last_price:.6f} 位于支撑 {support:.6f} 与阻力 "
                f"{resistance:.6f} 之间,持有(已加仓 {filled}/{self._grid_levels})"
            ),
        )
        hold.extra = {
            "support": support,
            "resistance": resistance,
            "atr": atr_val,
            "filled_levels": filled,
        }
        return hold

    # ---------------- 净利润校验 ----------------

    def _apply_profit_check(
        self,
        *,
        symbol: str,
        sell_price: float,
        entry_price: float,
        amount: float,
        signal: StrategySignal,
    ) -> Any:
        """对卖出信号应用净利润校验。

        买入价 = max(entry_price, 0.0001)(防止 entry 为 0 时除零);
        卖出价 = sell_price(当前最新价,已隐含市价单滑点);
        amount = 信号 amount;
        阈值 = self._min_net_profit_usd。
        """
        buy_price = max(entry_price, 0.0001)
        return profit_should_execute(
            buy_price=buy_price,
            sell_price=sell_price,
            amount=amount,
            min_net_profit_usd=self._min_net_profit_usd,
        )

    # ---------------- DeepSeek 增强 ----------------

    def _should_call_deepseek(self) -> bool:
        """节流:DeepSeek 调用间隔未到则跳过。"""
        now = time.monotonic()
        if now - self._last_deepseek_ts < self._deepseek_interval_sec:
            return False
        return True

    async def _deepseek_enhance(
        self,
        *,
        symbol: str,
        last_price: float,
        support: float,
        resistance: float,
        atr_val: float,
        pos_amount: float,
        entry_price: float,
        next_level_price: float,
        rule_signal: StrategySignal,
    ) -> StrategySignal | None:
        """调用 DeepSeek-v4-flash 增强 rule_signal 的 confidence 与 action。

        - LLM 评级置信度 ≥ ``deepseek_min_confidence`` 且 action 与 rule_signal 一致 →
          提升 confidence(取两者最大值),保留规则信号;
        - LLM 评级置信度 ≥ 阈值但 action 不一致 → 采用 LLM action,但 confidence 降级;
        - LLM 评级置信度 < 阈值 或调用失败 → 保留 rule_signal(降级)。

        Returns:
            增强后的信号;None 表示降级为纯规则信号(保留 rule_signal)。
        """
        now = time.monotonic()
        self._last_deepseek_ts = now  # 节流时间戳(失败也刷新,避免紧密重试)

        try:
            provider = get_provider(self._deepseek_model)
            prompt = _DEEPSEEK_PROMPT.format(
                symbol=symbol,
                exchange=self._exchange,
                last_price=f"{last_price:.6f}",
                support=f"{support:.6f}",
                resistance=f"{resistance:.6f}",
                position_amt=f"{pos_amount:.6f}",
                entry_price=f"{entry_price:.6f}",
                atr=f"{atr_val:.6f}",
                next_buy_level=f"{next_level_price:.6f}",
            )
            response = await provider.chat(
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "你是加密货币现货高频交易决策助手,"
                            "必须严格输出 JSON: "
                            '{"action": "buy|sell|hold", "confidence": 0.0~1.0, "reason": "..."}'
                        ),
                    },
                    {"role": "user", "content": prompt},
                ],
                model=self._deepseek_model,
                temperature=0.2,  # 高频决策偏确定性
                max_tokens=200,  # 简短 JSON 输出
                response_format={"type": "json_object"},
            )
        except Exception as exc:  # noqa: BLE001 - LLM 失败降级为纯规则
            logger.warning(
                "[spot_lbhs] %s DeepSeek 调用失败,降级为纯规则信号: %s",
                symbol,
                exc,
            )
            return None

        parsed = _parse_llm_action(response.content)
        if parsed is None:
            logger.warning(
                "[spot_lbhs] %s DeepSeek 输出解析失败,降级为纯规则信号: %s",
                symbol,
                response.content[:200],
            )
            return None

        llm_action, llm_conf, llm_reason = parsed
        # 置信度低于门槛:保留规则信号
        if llm_conf < self._deepseek_min_confidence:
            return None

        # LLM 与规则信号 action 一致:提升 confidence
        if llm_action == rule_signal.action:
            enhanced = self._make_signal(
                action=rule_signal.action,
                symbol=symbol,
                side=rule_signal.side,
                amount=rule_signal.amount,
                price=rule_signal.price,
                take_profit=rule_signal.take_profit,
                stop_loss=rule_signal.stop_loss,
                confidence=max(rule_signal.confidence, llm_conf),
                reason=f"{rule_signal.reason} | DeepSeek 一致({llm_reason[:80]})",
                extra=dict(rule_signal.extra),
            )
            enhanced.extra["deepseek"] = {
                "action": llm_action,
                "confidence": llm_conf,
                "reason": llm_reason,
                "model": self._deepseek_model,
            }
            return enhanced

        # LLM 与规则信号 action 不一致:仅当 LLM 强烈建议 hold 时降级为 hold(防御)
        if llm_action == "hold":
            return self.hold_signal(
                symbol,
                f"DeepSeek 建议持有(置信度 {llm_conf:.2f}):{llm_reason[:80]}",
            )

        # LLM 建议 buy/sell 但与规则不一致:保留 rule_signal(规则更可靠,LLM 仅辅助)
        return None


# ---------------- 辅助函数 ----------------


def _median(values: list[float]) -> float:
    """计算中位数(空列表返回 0)。"""
    if not values:
        return 0.0
    sorted_vals = sorted(values)
    n = len(sorted_vals)
    mid = n // 2
    if n % 2 == 1:
        return sorted_vals[mid]
    return (sorted_vals[mid - 1] + sorted_vals[mid]) / 2.0


__all__ = ["SpotLowBuyHighSellStrategy"]
