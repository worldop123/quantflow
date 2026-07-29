"""全币种机会扫描器:7x24 全交易所全币种实时机会扫描。

职责:
- 订阅行情总线(``MarketDataBus``),实时聚合全交易所全币种的 ticker / kline 快照;
- 周期性(默认 30s)运行 4 类检测器:
  * 趋势(``TREND_SIGNAL``):EMA 快慢线排列 + RSI 趋势强度;
  * 套利(``ARB_SIGNAL``):委托 ``ArbitrageDetector`` 跨所净价差检测;
  * 做市(``MAKING_SIGNAL``):盘口价差大且波动适中的做市窗口;
  * 期权波动率(``VOL_SIGNAL``):期权 IV 异常(需期权行情数据,期权模块
    接入后激活;当前无期权行情时优雅返回空,不 mock);
- 同币种同类型信号 **15 分钟冷却去重**,过期前不重复落库;
- 命中信号落库为 ``Opportunity``,并交由 ``OpportunityDispatcher`` 自动触发匹配的
  AI 交易员决策。

数据来源为真实行情总线(非 mock):无行情数据时检测器优雅返回空,绝不合成数据。
"""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select

from common.db import AsyncSessionLocal
from common.models import Opportunity
from plugins.base import PluginType
from plugins.manager import get_plugin_manager
from scanner import (
    ALLOWED_QUOTE_CURRENCIES,
    MAKING_SIGNAL,
    TREND_SIGNAL,
    VOL_SIGNAL,
    RawOpportunity,
    is_allowed_quote,
)
from scanner.arb_detector import ArbitrageDetector

logger = logging.getLogger(__name__)

# 扫描周期(秒):每轮跑一遍全部检测器
SCAN_INTERVAL_SEC: float = 30.0
# 同币种同类型信号冷却时间(秒):15 分钟去重
COOLDOWN_SEC: float = 900.0
# 单交易所单币种保留的 K 线数量上限(每个 timeframe)
KLINE_BUFFER_SIZE: int = 500
# 趋势检测所用 timeframe
TREND_TIMEFRAME: str = "1h"
# 趋势检测 EMA 快慢线周期
TREND_FAST_PERIOD: int = 10
TREND_SLOW_PERIOD: int = 30
TREND_RSI_PERIOD: int = 14
# 做市信号:最小盘口价差占比(0.3%)
MAKING_MIN_SPREAD_PCT: float = 0.003
# 做市信号:可接受的最大 ATR%(波动过大不适合做市)
MAKING_MAX_ATR_PCT: float = 5.0
# 机会默认有效期(秒):1 小时后自动过期
OPPORTUNITY_TTL_SEC: int = 3600
# 全币种发现刷新间隔(秒):每小时从 Instrument 表刷新一次交易对宇宙
INSTRUMENT_REFRESH_INTERVAL_SEC: float = 3600.0
# Instrument 表为空时(首次启动未发现)的回退默认交易对
DEFAULT_FALLBACK_SYMBOLS: tuple[str, ...] = ("BTC/USDT", "ETH/USDT")
# K 线缓存键:(exchange, symbol, timeframe) -> deque

# 2026-07-27 修复:最小成交额过滤(报价币种白名单 ALLOWED_QUOTE_CURRENCIES /
# is_allowed_quote 已提取到 scanner 包 __init__.py 供各检测器复用)。
# 此前扫描器对所有 ticker 一视同仁,导致 EUR/USD/USDC/TRY/BTC 等报价的小币种
# (如 MENGO/EUR、BIO/EUR、DOGE/USDC)因盘口价差大被误判为 MAKING_SIGNAL,
# 触发现货交易员对低流动性、不可对冲的币对下单。现仅保留 USDT 报价(覆盖
# 现货 BTC/USDT 与合约 BTC/USDT:USDT),并要求 24h 成交额 ≥ 阈值,过滤死币。
# 做市信号最小 24h 成交额(USDT 计):低于此值视为流动性不足,做市风险高
MAKING_MIN_QUOTE_VOLUME_USDT: float = 100_000.0
# 趋势信号最小 24h 成交额(USDT 计):低于此值的币种趋势不可靠
TREND_MIN_QUOTE_VOLUME_USDT: float = 50_000.0


def estimate_quote_volume_usdt(
    volume: float | None, last: float | None
) -> float | None:
    """估算 24h 成交额(USDT 计)。

    normalizer 的 ``Ticker.volume`` 优先取 ``baseVolume``,回退 ``quoteVolume``:
    - baseVolume(如 BTC):需乘以 last 价格换算为 USDT;
    - quoteVolume(已是 USDT):乘以 last 会高估,但作为过滤阈值属保守方向
      (高估成交额 = 更宽松放行,不会误杀真实机会)。

    缺失 volume 或 last 时返回 None(调用方按业务决定是否放行)。
    """
    if volume is None or volume <= 0:
        return None
    if last is None or last <= 0:
        # 无价格时,假设 volume 已是 quote(保守放行,返回原值供阈值判断)
        return float(volume)
    return float(volume) * float(last)


class OpportunityScanner:
    """7x24 机会扫描器(单例):订阅行情总线,周期扫描 4 类信号并落库调度。

    单例语义:全系统共享一个扫描器,通过 ``get_instance()`` 获取。
    生命周期由 ``main.py`` 的 lifespan 管理(start 启动后台扫描循环,stop 停止)。
    """

    _instance: OpportunityScanner | None = None

    def __init__(self) -> None:
        # 行情快照:symbol -> {exchange -> ticker_dict}
        self._tickers: dict[str, dict[str, dict[str, Any]]] = {}
        # K 线缓存:(exchange, symbol, timeframe) -> deque[[ts,o,h,l,c,v], ...]
        self._klines: dict[tuple[str, str, str], deque] = {}
        # 期权 IV 快照:symbol -> {expiry: {strike: iv}}(期权模块接入后填充)
        self._option_ivs: dict[str, dict[str, dict[float, float]]] = {}
        # 冷却去重:(symbol, signal_type) -> 最近一次落库时间
        self._cooldown: dict[tuple[str, str], datetime] = {}
        # 全币种交易对宇宙:(exchange, symbol) 列表,定期从 Instrument 表刷新
        self._instruments: list[tuple[str, str]] = []
        self._instruments_refreshed_at: datetime | None = None
        # 运行态
        self._task: asyncio.Task[None] | None = None
        self._running: bool = False
        self._bus: Any = None
        self._arb_detector = ArbitrageDetector()

    # ---- 单例 ----

    @classmethod
    def get_instance(cls) -> OpportunityScanner:
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        cls._instance = None

    # ---------------- 生命周期 ----------------

    async def start(self) -> None:
        """启动扫描器:订阅行情总线 + 启动后台扫描循环(幂等)。"""
        if self._running:
            return
        self._running = True
        # 获取行情总线(通过行情数据源插件暴露的 .bus 属性)
        self._bus = self._resolve_bus()
        if self._bus is not None:
            try:
                await self._bus.subscribe(self._on_feed)
                logger.info("[scanner] 已订阅行情总线")
            except Exception as exc:  # noqa: BLE001
                logger.warning("[scanner] 订阅行情总线失败: %s", exc)
                self._bus = None
        else:
            logger.warning("[scanner] 未找到行情总线,扫描器将无实时行情(不 mock)")

        self._task = asyncio.create_task(self._scan_loop(), name="opportunity-scanner")
        logger.info("[scanner] 机会扫描器已启动,扫描间隔 %.0fs", SCAN_INTERVAL_SEC)

    async def stop(self) -> None:
        """停止扫描器:取消后台循环(幂等)。"""
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._task = None
        logger.info("[scanner] 机会扫描器已停止")

    # ---------------- 行情总线接入 ----------------

    @staticmethod
    def _resolve_bus() -> Any:
        """通过插件管理器获取行情数据源插件暴露的 ``MarketDataBus``。"""
        md_plugins = get_plugin_manager().get_plugins(PluginType.data_source)
        if not md_plugins:
            return None
        return getattr(md_plugins[0], "bus", None)

    async def _on_feed(self, feed: Any) -> None:
        """行情总线处理器:更新内存中的 ticker / kline 快照。

        单条消息异常不影响后续(行情处理器由总线包裹,此处仅做轻量更新)。
        """
        feed_type = getattr(feed, "type", None)
        if feed_type == "ticker":
            symbol = getattr(feed, "symbol", None)
            exchange = getattr(feed, "exchange", None)
            if not symbol or not exchange:
                return
            self._tickers.setdefault(symbol, {})[exchange] = {
                "bid": getattr(feed, "bid", None),
                "ask": getattr(feed, "ask", None),
                "last": getattr(feed, "last", None),
                "volume": getattr(feed, "volume", None),
                "timestamp": getattr(feed, "timestamp", 0),
            }
        elif feed_type == "kline":
            symbol = getattr(feed, "symbol", None)
            exchange = getattr(feed, "exchange", None)
            timeframe = getattr(feed, "timeframe", None)
            if not symbol or not exchange or not timeframe:
                return
            key = (exchange, symbol, timeframe)
            buf = self._klines.get(key)
            if buf is None:
                buf = deque(maxlen=KLINE_BUFFER_SIZE)
                self._klines[key] = buf
            buf.append([
                getattr(feed, "open_time", 0),
                getattr(feed, "open", 0.0),
                getattr(feed, "high", 0.0),
                getattr(feed, "low", 0.0),
                getattr(feed, "close", 0.0),
                getattr(feed, "volume", 0.0),
            ])

    # ---------------- 扫描循环 ----------------

    async def _get_all_instruments(self) -> list[tuple[str, str]]:
        """从 Instrument 表查询全部活跃交易对 (exchange, symbol)。

        带缓存:首次调用或缓存过期(超过 ``INSTRUMENT_REFRESH_INTERVAL_SEC``)时
        查询 DB。Instrument 表为空(首次启动未发现)时回退到 ``DEFAULT_FALLBACK_SYMBOLS``。
        """
        now = datetime.now(tz=timezone.utc)
        if (
            self._instruments_refreshed_at is not None
            and (now - self._instruments_refreshed_at).total_seconds()
            < INSTRUMENT_REFRESH_INTERVAL_SEC
        ):
            return self._instruments

        from common.models import Instrument

        rows: list[Any] = []
        try:
            async with AsyncSessionLocal() as session:
                stmt = select(Instrument.exchange, Instrument.symbol).where(
                    Instrument.is_active.is_(True)
                )
                result = await session.execute(stmt)
                rows = result.all()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[scanner] 查询 Instrument 表失败,回退默认 symbols: %s", exc)

        if rows:
            self._instruments = [(r[0], r[1]) for r in rows]
        else:
            # 表为空(首次启动未发现):回退默认 symbols(exchange 留空,跨所扫描)
            self._instruments = [("", s) for s in DEFAULT_FALLBACK_SYMBOLS]
        self._instruments_refreshed_at = now
        logger.info(
            "[scanner] 交易对宇宙已刷新:%d 个活跃 Instrument", len(self._instruments)
        )
        return self._instruments

    async def _scan_loop(self) -> None:
        """后台扫描循环:周期运行 4 类检测器,冷却去重后落库 + 调度。"""
        while self._running:
            try:
                await asyncio.sleep(SCAN_INTERVAL_SEC)
                if not self._running:
                    break
                await self._scan_once()
            except asyncio.CancelledError:
                logger.info("[scanner] 扫描循环被取消")
                raise
            except Exception as exc:  # noqa: BLE001 - 单轮异常不终止循环
                logger.exception("[scanner] 扫描循环异常: %s", exc)

    async def _scan_once(self) -> int:
        """执行一轮扫描:跑全部检测器,冷却去重后落库 + 调度。

        扫描范围为全币种交易对宇宙(``Instrument`` 表,定期刷新);检测器基于
        实时行情快照,无数据的交易对优雅跳过(不 mock)。Instrument 表为空时
        回退到 ``DEFAULT_FALLBACK_SYMBOLS``。

        Returns:
            本轮新落库的机会数。
        """
        # 刷新全币种交易对宇宙(带缓存),作为本轮扫描的权威交易对来源
        instruments = await self._get_all_instruments()

        # 1) 套利(跨所,基于 ticker 快照)
        raws: list[RawOpportunity] = []
        # 复制快照避免迭代中变更
        ticker_snapshot = {s: dict(v) for s, v in self._tickers.items()}
        raws.extend(self._arb_detector.detect(ticker_snapshot))

        # 仅在宇宙与实时覆盖存在缺口时记录(便于发现订阅遗漏)
        if instruments and ticker_snapshot:
            universe_symbols = {s for _, s in instruments if s}
            live_symbols = set(ticker_snapshot.keys())
            missing = universe_symbols - live_symbols
            if missing and len(missing) == len(universe_symbols):
                logger.debug(
                    "[scanner] %d 个 Instrument 暂无实时行情(全量缺口,可能首次启动)",
                    len(missing),
                )

        # 2) 趋势(基于 K 线)
        raws.extend(self._detect_trend())

        # 3) 做市(基于盘口价差 + 波动)
        raws.extend(self._detect_making(ticker_snapshot))

        # 4) 期权波动率(需期权 IV 数据,当前可能为空)
        raws.extend(self._detect_vol())

        if not raws:
            return 0

        # 冷却去重 + 落库 + 调度
        now = datetime.now(tz=timezone.utc)
        persisted = 0
        for raw in raws:
            if not self._is_cooled_down(raw.symbol, raw.signal_type, now):
                continue
            opp = await self._persist(raw, now)
            if opp is not None:
                self._cooldown[(raw.symbol, raw.signal_type)] = now
                persisted += 1
                # 命中信号自动触发匹配交易员决策
                await self._dispatch(opp)

        if persisted:
            logger.info("[scanner] 本轮扫描落库 %d 个机会(候选 %d)", persisted, len(raws))
        return persisted

    def _is_cooled_down(
        self, symbol: str, signal_type: str, now: datetime
    ) -> bool:
        """冷却校验:同币种同类型信号距上次落库需超过 COOLDOWN_SEC。"""
        last = self._cooldown.get((symbol, signal_type))
        if last is None:
            return True
        return (now - last).total_seconds() >= COOLDOWN_SEC

    # ---------------- 趋势检测 ----------------

    def _detect_trend(self) -> list[RawOpportunity]:
        """趋势信号检测:EMA 快慢线排列 + RSI 趋势强度。

        对每个 (exchange, symbol) 的 TREND_TIMEFRAME K 线计算:
        - EMA(快) > EMA(慢) 且 RSI > 50 -> 多头趋势(TREND_SIGNAL, side=long);
        - EMA(快) < EMA(慢) 且 RSI < 50 -> 空头趋势(side=short)。

        2026-07-27 过滤:仅 USDT 报价 + 24h 成交额 ≥ TREND_MIN_QUOTE_VOLUME_USDT,
        避免 EUR/USDC 等小币种趋势信号噪声。同币种取首个有效交易所结果。
        """
        # 延迟导入基类指标(纯静态方法,避免顶层依赖策略插件实例化)
        from ai.rules.base_strategy import BaseStrategy

        results: list[RawOpportunity] = []
        seen_symbols: set[str] = set()
        for (exchange, symbol, timeframe), buf in self._klines.items():
            if timeframe != TREND_TIMEFRAME:
                continue
            if symbol in seen_symbols:
                continue
            # 2026-07-27:报价币种白名单(仅 USDT)
            if not is_allowed_quote(symbol):
                continue
            klines = list(buf)
            if len(klines) < TREND_SLOW_PERIOD + 2:
                continue
            closes = BaseStrategy.closes_from_klines(klines)
            fast = BaseStrategy.ema(closes[:-1], TREND_FAST_PERIOD)
            slow = BaseStrategy.ema(closes[:-1], TREND_SLOW_PERIOD)
            rsi = BaseStrategy.rsi(closes[:-1], TREND_RSI_PERIOD)
            if fast is None or slow is None or rsi is None:
                continue

            price = closes[-1]
            side: str | None = None
            if fast > slow and rsi > 50:
                side = "long"
            elif fast < slow and rsi < 50:
                side = "short"
            if side is None:
                continue

            # 2026-07-27:最小成交额过滤(USDT 计),低流动性币种趋势不可靠
            ticker = self._tickers.get(symbol, {}).get(exchange, {})
            vol = ticker.get("volume") if isinstance(ticker, dict) else None
            quote_vol = estimate_quote_volume_usdt(vol, price)
            if (
                quote_vol is not None
                and quote_vol < TREND_MIN_QUOTE_VOLUME_USDT
            ):
                continue  # 24h 成交额不足,跳过

            seen_symbols.add(symbol)
            # 置信度:EMA 分离度 + RSI 偏离 50 的强度
            sep_pct = abs(fast - slow) / price if price > 0 else 0.0
            rsi_strength = abs(rsi - 50) / 50.0  # [0, 1]
            confidence = min(0.9, 0.4 + sep_pct * 20.0 + rsi_strength * 0.3)
            score = min(100.0, confidence * 100.0)
            detail = {
                "exchange": exchange,
                "price": price,
                "ema_fast": fast,
                "ema_slow": slow,
                "rsi": rsi,
                "sep_pct": sep_pct,
                "timeframe": TREND_TIMEFRAME,
            }
            trend_word = "多头" if side == "long" else "空头"
            reason = (
                f"趋势信号 {symbol}({exchange},{TREND_TIMEFRAME}):{trend_word}"
                f" EMA{TREND_FAST_PERIOD}={fast:.8f} vs EMA{TREND_SLOW_PERIOD}={slow:.8f}"
                f" RSI={rsi:.1f}"
            )
            results.append(
                RawOpportunity(
                    signal_type=TREND_SIGNAL,
                    symbol=symbol,
                    exchange=exchange,
                    side=side,
                    score=score,
                    confidence=confidence,
                    detail=detail,
                    reason=reason,
                )
            )
        return results

    # ---------------- 做市检测 ----------------

    def _detect_making(
        self, ticker_snapshot: dict[str, dict[str, dict[str, Any]]]
    ) -> list[RawOpportunity]:
        """做市信号检测:盘口价差大且波动适中的做市窗口。

        对每个 (exchange, symbol) 的 ticker 计算盘口价差占比:
        - spread_pct = (ask - bid) / mid;
        - spread_pct > MAKING_MIN_SPREAD_PCT 且 ATR% < MAKING_MAX_ATR_PCT -> MAKING_SIGNAL。

        2026-07-27 过滤:仅 USDT 报价 + 24h 成交额 ≥ MAKING_MIN_QUOTE_VOLUME_USDT,
        避免 EUR/USDC/TRY 等小币种因盘口价差大被误判(如 MENGO/EUR、BIO/EUR)。
        同币种同交易所至多一条。
        """
        from ai.rules.base_strategy import BaseStrategy

        results: list[RawOpportunity] = []
        for symbol, per_exchange in ticker_snapshot.items():
            # 2026-07-27:报价币种白名单(仅 USDT),过滤 EUR/USD/USDC/TRY/BTC 报价
            if not is_allowed_quote(symbol):
                continue
            for exchange, ticker in per_exchange.items():
                if not isinstance(ticker, dict):
                    continue
                bid = ticker.get("bid")
                ask = ticker.get("ask")
                try:
                    bid_f = float(bid) if bid is not None else None
                    ask_f = float(ask) if ask is not None else None
                except (TypeError, ValueError):
                    continue
                if bid_f is None or ask_f is None or bid_f <= 0 or ask_f <= 0:
                    continue
                mid = (bid_f + ask_f) / 2.0
                spread_pct = (ask_f - bid_f) / mid if mid > 0 else 0.0
                if spread_pct < MAKING_MIN_SPREAD_PCT:
                    continue

                # 2026-07-27:最小成交额过滤(USDT 计),流动性不足的币种做市风险高
                vol = ticker.get("volume")
                quote_vol = estimate_quote_volume_usdt(vol, mid)
                if (
                    quote_vol is not None
                    and quote_vol < MAKING_MIN_QUOTE_VOLUME_USDT
                ):
                    continue  # 24h 成交额不足,跳过

                # 波动率上下文:取该所该币种 TREND_TIMEFRAME K 线的 ATR%
                atr_pct = self._atr_pct(exchange, symbol, BaseStrategy)
                if atr_pct is not None and atr_pct > MAKING_MAX_ATR_PCT:
                    continue  # 波动过大,做市风险高,跳过

                # 评分:价差越大、波动越低,评分越高
                spread_score = min(
                    60.0, spread_pct / MAKING_MIN_SPREAD_PCT * 20.0
                )
                vol_score = 0.0
                if atr_pct is not None:
                    vol_score = max(0.0, 40.0 - atr_pct * 4.0)
                score = min(100.0, spread_score + vol_score)
                confidence = min(0.85, score / 100.0 * 0.85)
                detail = {
                    "exchange": exchange,
                    "bid": bid_f,
                    "ask": ask_f,
                    "mid": mid,
                    "spread_pct": spread_pct,
                    "atr_pct": atr_pct,
                }
                reason = (
                    f"做市信号 {symbol}({exchange}):价差 {spread_pct * 100:.3f}%"
                    f"{' ATR%=' + f'{atr_pct:.2f}' if atr_pct is not None else ''}"
                )
                results.append(
                    RawOpportunity(
                        signal_type=MAKING_SIGNAL,
                        symbol=symbol,
                        exchange=exchange,
                        side="flat",  # 双边挂单
                        score=score,
                        confidence=confidence,
                        detail=detail,
                        reason=reason,
                    )
                )
        return results

    def _atr_pct(self, exchange: str, symbol: str, base: type) -> float | None:
        """取指定 (exchange, symbol) TREND_TIMEFRAME K 线的 ATR%,无数据返回 None。"""
        key = (exchange, symbol, TREND_TIMEFRAME)
        buf = self._klines.get(key)
        if buf is None or len(buf) < TREND_RSI_PERIOD + 2:
            return None
        klines = list(buf)
        opens, highs, lows, closes, _ = base._extract_ohlcv(klines)
        atr = base.atr(highs, lows, closes, TREND_RSI_PERIOD)
        if atr is None or closes[-1] <= 0:
            return None
        return atr / closes[-1] * 100.0

    # ---------------- 期权波动率检测 ----------------

    def _detect_vol(self) -> list[RawOpportunity]:
        """期权波动率信号检测:IV 异常高 / 低、期限结构倒挂。

        依赖期权 IV 快照(``self._option_ivs``),由期权行情数据源(期权模块
        )接入后填充。当前无期权行情时优雅返回空列表(不 mock)。

        检测逻辑(数据可用时生效):
        - IV 显著高于历史均值(如 > 均值 + 2σ) -> 高波动率,可能卖出期权机会;
        - IV 显著低于历史均值 -> 低波动率,可能买入期权机会;
        - 近月 IV > 远月 IV -> 期限结构倒挂(事件驱动预期)。
        """
        if not self._option_ivs:
            return []  # 无期权 IV 数据,不产生信号(不 mock)

        results: list[RawOpportunity] = []
        for symbol, per_expiry in self._option_ivs.items():
            # 收集所有 IV 值计算均值 / 标准差
            all_ivs: list[float] = []
            for strikes in per_expiry.values():
                all_ivs.extend(strikes.values())
            if len(all_ivs) < 5:
                continue
            mean_iv = sum(all_ivs) / len(all_ivs)
            variance = sum((iv - mean_iv) ** 2 for iv in all_ivs) / len(all_ivs)
            std_iv = variance ** 0.5
            if std_iv <= 0:
                continue

            # IV 异常高 / 低检测
            max_iv = max(all_ivs)
            min_iv = min(all_ivs)
            if max_iv > mean_iv + 2 * std_iv:
                z = (max_iv - mean_iv) / std_iv
                results.append(
                    RawOpportunity(
                        signal_type=VOL_SIGNAL,
                        symbol=symbol,
                        exchange=None,
                        side="short",  # 高 IV -> 卖出期权
                        score=min(100.0, z * 30.0),
                        confidence=min(0.8, z * 0.2),
                        detail={
                            "iv": max_iv,
                            "mean_iv": mean_iv,
                            "std_iv": std_iv,
                            "z_score": z,
                            "regime": "high_iv",
                        },
                        reason=f"期权波动率信号 {symbol}:IV={max_iv:.4f} 异常高(z={z:.2f})",
                    )
                )
            elif min_iv < mean_iv - 2 * std_iv:
                z = (mean_iv - min_iv) / std_iv
                results.append(
                    RawOpportunity(
                        signal_type=VOL_SIGNAL,
                        symbol=symbol,
                        exchange=None,
                        side="long",  # 低 IV -> 买入期权
                        score=min(100.0, z * 30.0),
                        confidence=min(0.8, z * 0.2),
                        detail={
                            "iv": min_iv,
                            "mean_iv": mean_iv,
                            "std_iv": std_iv,
                            "z_score": z,
                            "regime": "low_iv",
                        },
                        reason=f"期权波动率信号 {symbol}:IV={min_iv:.4f} 异常低(z={z:.2f})",
                    )
                )

            # 期限结构倒挂:近月 IV > 远月 IV(按到期日排序)
            expiries = sorted(per_expiry.keys())
            if len(expiries) >= 2:
                near = per_expiry[expiries[0]]
                far = per_expiry[expiries[-1]]
                near_ivs = list(near.values())
                far_ivs = list(far.values())
                if near_ivs and far_ivs:
                    near_mean = sum(near_ivs) / len(near_ivs)
                    far_mean = sum(far_ivs) / len(far_ivs)
                    if near_mean > far_mean * 1.1:  # 近月高出 10% 视为倒挂
                        results.append(
                            RawOpportunity(
                                signal_type=VOL_SIGNAL,
                                symbol=symbol,
                                exchange=None,
                                side="flat",
                                score=70.0,
                                confidence=0.7,
                                detail={
                                    "near_expiry": expiries[0],
                                    "far_expiry": expiries[-1],
                                    "near_iv": near_mean,
                                    "far_iv": far_mean,
                                    "regime": "inverted_term",
                                },
                                reason=(
                                    f"期权波动率信号 {symbol}:期限结构倒挂"
                                    f"(近月 {near_mean:.4f} > 远月 {far_mean:.4f})"
                                ),
                            )
                        )
        return results

    # ---------------- 落库 / 调度 ----------------

    async def _persist(
        self, raw: RawOpportunity, now: datetime
    ) -> Opportunity | None:
        """将原始机会落库为 ``Opportunity``(状态 open,有效期 OPPORTUNITY_TTL_SEC)。"""
        opp = Opportunity(
            signal_type=raw.signal_type,
            exchange=raw.exchange,
            symbol=raw.symbol,
            side=raw.side,
            score=float(raw.score),
            confidence=float(raw.confidence),
            detail=dict(raw.detail),
            status="open",
            expires_at=now + timedelta(seconds=OPPORTUNITY_TTL_SEC),
        )
        try:
            async with AsyncSessionLocal() as session:
                session.add(opp)
                await session.commit()
                await session.refresh(opp)
            return opp
        except Exception as exc:  # noqa: BLE001
            logger.warning("[scanner] 机会落库失败(%s %s): %s", raw.signal_type, raw.symbol, exc)
            return None

    async def _dispatch(self, opp: Opportunity) -> None:
        """命中信号自动触发匹配交易员决策(委托 ``OpportunityDispatcher``)。"""
        try:
            from scanner.dispatcher import get_dispatcher

            await get_dispatcher().dispatch(opp)
        except Exception as exc:  # noqa: BLE001 - 调度失败不影响扫描循环
            logger.exception("[scanner] 调度机会 %s 失败: %s", opp.id, exc)

    # ---------------- 查询辅助(供 routes 用) ----------------

    @staticmethod
    async def list_opportunities(
        *,
        signal_type: str | None = None,
        symbol: str | None = None,
        status_filter: str | None = None,
        exchange: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[Opportunity], int]:
        """查询机会列表(全局表,分页 + 过滤),返回 (items, total)。"""
        conditions = []
        if signal_type:
            conditions.append(Opportunity.signal_type == signal_type)
        if symbol:
            conditions.append(Opportunity.symbol == symbol)
        if status_filter:
            conditions.append(Opportunity.status == status_filter)
        if exchange:
            conditions.append(Opportunity.exchange == exchange)

        from sqlalchemy import func

        async with AsyncSessionLocal() as session:
            stmt = select(Opportunity)
            if conditions:
                stmt = stmt.where(*conditions)
            count_stmt = select(func.count()).select_from(Opportunity)
            if conditions:
                count_stmt = count_stmt.where(*conditions)
            total = (await session.execute(count_stmt)).scalar_one()
            stmt = stmt.order_by(Opportunity.created_at.desc()).limit(limit).offset(offset)
            result = await session.execute(stmt)
            items = list(result.scalars().all())
        return items, int(total)


def get_scanner() -> OpportunityScanner:
    """返回全局机会扫描器单例。"""
    return OpportunityScanner.get_instance()


__all__ = ["OpportunityScanner", "get_scanner", "SCAN_INTERVAL_SEC", "COOLDOWN_SEC"]
