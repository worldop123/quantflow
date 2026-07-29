"""本地条件单监控(降级模式,11.2)。

对不支持原生条件单(stop-loss / take-profit / OCO / trailing)的交易所,
本地轮询最新价格,触发阈值时通过 ``OrderManager`` 下市价减仓单平仓。
所有监控项均标注 ``mode="local_degraded"``,与原生条件单(``native``)区分。

约束:
- 仅用于降级场景;支持原生条件单的所应优先走 ``ConditionalOrderManager``;
- 本地轮询存在延迟与滑点风险,默认 5s 轮询;
- 触发平仓后从监控中移除,避免重复触发;
- 价格来自交易所真实 ``fetch_ticker``(经 ccxt),绝不 mock。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from common.config import settings
from common.models import Exchange
from execution.connection_manager import ExchangeConnection, get_connection_manager
from execution.exchange_adapter import ExchangeError
from execution.order_manager import OrderManager

logger = logging.getLogger(__name__)

# 默认本地轮询间隔(秒)—— 从配置读取,默认 2s(接近实时)
DEFAULT_POLL_INTERVAL_SEC: float = getattr(
    settings, "local_stop_poll_interval_sec", 2.0
)


@dataclass
class LocalStopEntry:
    """本地监控的条件单条目。

    对一个持仓同时监控止损与止盈(二选一触发);触发后整体移除。
    """

    tenant_id: uuid.UUID
    trader_id: uuid.UUID | None
    exchange_id: str
    is_testnet: bool
    symbol: str
    side: str  # 持仓方向:long / short
    amount: float  # 待平仓数量
    stop_loss: float | None = None
    take_profit: float | None = None
    # 2026-07-28:入场价,用于微利止盈检查(盈利超 0.5% 立即平仓)
    entry_price: float = 0.0
    # H5:持仓交易类型(spot/futures/options),平仓时按此选择 OrderRequest.trade_type。
    # 原硬编码 TradeType.futures 导致现货持仓降级平仓被交易所拒(止损永远无法触发)。
    trade_type: str = "futures"
    # 标记降级模式(便于审计 / 前端展示)
    mode: str = "local_degraded"
    created_at: float = field(default_factory=lambda: datetime.now(tz=timezone.utc).timestamp())
    # 触发后记录
    triggered: bool = False
    trigger_reason: str = ""
    # P0-C3:平仓失败时的重试计数与下次重试时间戳(秒)。
    # 平仓失败不移除条目,最多重试 MAX_CLOSE_RETRIES 次;
    # 超过则停止重试并告警(避免无限循环 + 交易所限流)。
    close_attempts: int = 0
    next_retry_at: float = 0.0  # 0 = 立即可重试


# P0-C3:平仓失败最大重试次数(超过则停止重试,仅告警)。
# 每次 retry 间隔指数退避:2s / 4s / 8s / 16s / 32s(由 _close_backoff_sec 计算)。
MAX_CLOSE_RETRIES: int = 5


def _close_backoff_sec(attempt: int) -> float:
    """指数退避(秒):attempt=1 -> 2, 2 -> 4, 3 -> 8, ...上限 60s。"""
    return min(2.0 * (2 ** max(0, attempt - 1)), 60.0)


class LocalStopMonitor:
    """本地条件单监控器:注册条目 + 后台轮询 + 触发平仓。

    单例语义:全局共享一个监控器,由 ``main.py`` 在 lifespan 启动后台任务。
    """

    _instance: LocalStopMonitor | None = None

    def __init__(self, poll_interval: float = DEFAULT_POLL_INTERVAL_SEC) -> None:
        self._entries: dict[str, LocalStopEntry] = {}  # key -> entry
        self._lock = asyncio.Lock()
        self._poll_interval = poll_interval
        self._task: asyncio.Task[None] | None = None
        self._stopped = False
        self._order_manager = OrderManager()
        # 2026-07-28:轮询计数,用于周期性打 INFO 日志确认监控在运行
        self._tick_count: int = 0

    @classmethod
    def get_instance(cls) -> LocalStopMonitor:
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        cls._instance = None

    @staticmethod
    def _entry_key(
        tenant_id: uuid.UUID, exchange_id: str, symbol: str, side: str
    ) -> str:
        return f"{tenant_id}:{exchange_id}:{symbol}:{side}"

    # ---- 注册 / 移除 ----

    async def register(self, entry: LocalStopEntry) -> str:
        """注册一个本地监控条目,返回 entry key。"""
        key = self._entry_key(entry.tenant_id, entry.exchange_id, entry.symbol, entry.side)
        async with self._lock:
            self._entries[key] = entry
        logger.info(
            "注册本地条件单(降级)tenant=%s exchange=%s symbol=%s side=%s sl=%s tp=%s",
            entry.tenant_id, entry.exchange_id, entry.symbol, entry.side,
            entry.stop_loss, entry.take_profit,
        )
        return key

    async def remove(self, key: str) -> None:
        async with self._lock:
            self._entries.pop(key, None)

    async def list_entries(self) -> list[LocalStopEntry]:
        async with self._lock:
            return list(self._entries.values())

    # ---- 从 DB 重载(重启恢复) ----

    async def reload_from_db(self) -> int:
        """从 DB 加载所有需要本地监控的 open 持仓,返回加载数量。

        2026-07-28 修复:LocalStopMonitor 是纯内存监控器,重启后 ``_entries`` 清空,
        导致此前注册的 local_degraded 持仓变成裸仓(SL/TP 不会触发)。
        现在在 lifespan 启动时调用本方法,从 DB 读取所有 ``protection_mode='local_degraded'``
        的 open 持仓,重建内存监控条目。

        覆盖场景:
        - ghost_patrol 接管的持仓(protection_mode=local_degraded)
        - fix_position_protection.py 脚本补设的持仓
        - 任何因重启而丢失监控的降级持仓

        跳过场景:
        - protection_mode='native' 的持仓(由交易所原生条件单保护,无需本地监控)
        - protection_mode=NULL 且无 SL/TP 的持仓(无保护价无法监控)
        - 现货持仓的微利平仓(由 spot strategy 自行处理,不走 local_stop)
        """
        from sqlalchemy import select

        from common.db import AsyncSessionLocal
        from common.models import (
            Position as PositionORM,
            PositionStatus,
            Trader,
        )

        loaded = 0
        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(PositionORM, Trader)
                .join(Trader, PositionORM.trader_id == Trader.id, isouter=True)
                .where(
                    PositionORM.status == PositionStatus.open,
                    PositionORM.protection_mode == "local_degraded",
                    PositionORM.stop_loss_price.is_not(None),
                    PositionORM.take_profit_price.is_not(None),
                )
            )
            rows = result.all()

        for pos, trader in rows:
            try:
                # 从 trader config 读取 is_testnet(持仓表无此字段)
                config = (trader.config or {}) if trader else {}
                is_testnet = bool(config.get("is_testnet", False))
                # trade_type:合约 / 现货 / 期权
                trade_type = pos.trade_type.value if pos.trade_type else "futures"

                # 2026-07-29 v16 修复:验证连接可用性,避免注册无法获取连接的条目
                # (如旧租户 e2231d76 的持仓在 reload 时被加载,但该租户无对应 API key,
                # 导致 _tick 每 2s 报一次 "本地监控获取连接失败" 噪声日志)。
                try:
                    cm = get_connection_manager()
                    await cm.get_connection(
                        pos.tenant_id, pos.exchange, is_testnet
                    )
                except ExchangeError as exc:
                    logger.debug(
                        "reload_from_db 跳过持仓 %s(无法获取连接): %s", pos.symbol, exc,
                    )
                    continue

                entry = LocalStopEntry(
                    tenant_id=pos.tenant_id,
                    trader_id=pos.trader_id,
                    exchange_id=pos.exchange.value,
                    is_testnet=is_testnet,
                    symbol=pos.symbol,
                    side=(pos.side or "long"),
                    amount=float(pos.amount or 0),
                    stop_loss=float(pos.stop_loss_price),
                    take_profit=float(pos.take_profit_price),
                    entry_price=float(pos.entry_price or 0),  # 2026-07-28:微利止盈需要
                    trade_type=trade_type,
                    mode="local_degraded",
                )
                await self.register(entry)
                loaded += 1
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "reload_from_db 跳过持仓 %s: %s", pos.symbol, exc,
                )

        if loaded:
            logger.info(
                "reload_from_db: 从 DB 恢复 %d 个本地监控条目(重启恢复)", loaded,
            )
        return loaded

    # ---- 后台轮询 ----

    async def start(self) -> None:
        """启动后台轮询任务(幂等)。

        2026-07-28 修复:启动前自动调用 ``reload_from_db()`` 恢复重启前注册的监控条目,
        避免降级持仓因重启变成裸仓。
        """
        if self._task is not None and not self._task.done():
            return
        self._stopped = False
        # 启动轮询前先从 DB 恢复(异常不阻断启动)
        try:
            await self.reload_from_db()
        except Exception as exc:  # noqa: BLE001
            logger.exception("reload_from_db 异常(不阻断启动): %s", exc)
        self._task = asyncio.create_task(self._poll_loop(), name="local-stop-monitor")

    async def stop(self) -> None:
        """停止后台轮询。"""
        self._stopped = True
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _poll_loop(self) -> None:
        """轮询所有监控条目的最新价,触发阈值则平仓。"""
        while not self._stopped:
            try:
                await asyncio.sleep(self._poll_interval)
                await self._tick()
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001 - 保护后台任务
                logger.exception("本地条件单监控轮询异常: %s", exc)

    async def _tick(self) -> None:
        """单次轮询:按 (tenant, exchange) 聚合拉取价格,逐条判断触发。"""
        async with self._lock:
            entries = list(self._entries.values())
        if not entries:
            return

        # 2026-07-28:每 30 次轮询(约 60s)打一次 INFO 日志,确认监控在运行。
        # 无触发时 _tick 默认无日志,无法从日志确认轮询是否正常工作。
        # 周期性心跳日志让运维能从日志确认本地动态止损在持续工作。
        self._tick_count += 1
        if self._tick_count % 30 == 0:
            logger.info(
                "本地监控心跳: 正在监控 %d 个持仓 (第 %d 次轮询, 间隔 %.1fs)",
                len(entries), self._tick_count, self._poll_interval,
            )

        # 按 (tenant, exchange, is_testnet) 聚合,复用连接与 ticker 拉取
        groups: dict[tuple, list[LocalStopEntry]] = {}
        for e in entries:
            groups.setdefault((e.tenant_id, e.exchange_id, e.is_testnet), []).append(e)

        cm = get_connection_manager()
        for (tenant_id, exchange_id, is_testnet), group in groups.items():
            try:
                conn = await cm.get_connection(
                    tenant_id, Exchange(exchange_id), is_testnet
                )
            except ExchangeError as exc:
                # 2026-07-29 v16 修复:连接失败超过 3 次的条目自动移除,
                # 避免 reload_from_db 加载的无效条目(旧租户/无 API key)
                # 每 2s 报一次 WARNING 噪声日志。
                for e in group:
                    # 使用 close_attempts 字段作为连接失败计数器(复用)
                    e.close_attempts += 1
                    if e.close_attempts >= 3:
                        key = self._entry_key(e.tenant_id, e.exchange_id, e.symbol, e.side)
                        async with self._lock:
                            self._entries.pop(key, None)
                        logger.info(
                            "本地监控移除无效条目(连接失败 %d 次): tenant=%s exchange=%s symbol=%s",
                            e.close_attempts, e.tenant_id, e.exchange_id, e.symbol,
                        )
                continue
            # 收集需要的 symbol
            symbols = {e.symbol for e in group}
            prices: dict[str, float] = {}
            for symbol in symbols:
                try:
                    price = await self._fetch_last_price(conn, symbol)
                except ExchangeError as exc:
                    logger.warning("本地监控拉取价格失败 %s %s: %s", exchange_id, symbol, exc)
                    continue
                prices[symbol] = price
            for entry in group:
                price = prices.get(entry.symbol)
                if price is None:
                    continue
                await self._check_and_trigger(entry, price)

    async def _fetch_last_price(
        self, conn: ExchangeConnection, symbol: str
    ) -> float:
        """通过 ccxt fetch_ticker 获取最新成交价。"""
        ccxt_inst = getattr(conn.adapter, "_ccxt")  # noqa: SLF001
        ticker = await ccxt_inst.fetch_ticker(symbol)
        last = ticker.get("last") or ticker.get("close")
        if last is None:
            raise ExchangeError(f"{conn.exchange_id} {symbol} 无最新价")
        return float(last)

    async def _check_and_trigger(self, entry: LocalStopEntry, price: float) -> None:
        """判断价格是否触发止损 / 止盈,触发则下市价减仓单。

        P0-C3 修复:平仓失败时 **不移除** 监控条目,改为递增 ``close_attempts``
        并设置 ``next_retry_at``(指数退避),由后续轮询周期重试。
        超过 ``MAX_CLOSE_RETRIES`` 仍失败则停止重试,但保留条目并发告警,
        确保用户能感知"该仓位的本地降级止损已彻底失效",人工介入。
        """
        trigger_reason = ""
        # 2026-07-28 微利止盈:盈利超过阈值立即平仓锁定利润。
        # 2026-07-29 v24 手续费修复:微利止盈门槛必须 > 来回手续费,否则平仓即亏损。
        #   OKX/Binance taker 费率 ~0.05%/边,来回 0.10%。门槛 < 0.10% 时净利为负,
        #   高频交易下手续费复利消耗本金(用户反馈"一直扣手续费")。
        #   现强制门槛下限 = 来回手续费 * 1.5 = 0.15%,确保净利 ≥ 0.05%。
        MICRO_PROFIT_PCT = float(
            getattr(settings, "micro_profit_threshold_pct", 0.03)
        )
        # 来回手续费估算(开仓+平仓,taker 费率)
        FEE_ROUND_TRIP_PCT = float(
            getattr(settings, "fee_round_trip_pct", 0.0012)  # 默认 0.12%(保守上限)
        )
        # 微利止盈净利门槛:必须 > 手续费 * 1.5,否则不平仓(避免手续费亏损)
        MIN_PROFITABLE_PCT = FEE_ROUND_TRIP_PCT * 1.5
        effective_micro_profit = max(MICRO_PROFIT_PCT, MIN_PROFITABLE_PCT)
        if entry.entry_price and entry.entry_price > 0 and effective_micro_profit > 0:
            if entry.side == "long":
                profit_pct = (price - entry.entry_price) / entry.entry_price
            else:  # short
                profit_pct = (entry.entry_price - price) / entry.entry_price
            # 净利 = 价格盈利 - 来回手续费
            net_profit_pct = profit_pct - FEE_ROUND_TRIP_PCT
            if profit_pct >= effective_micro_profit and net_profit_pct > 0:
                trigger_reason = (
                    f"微利止盈触发: 毛利 {profit_pct*100:.2f}% >= {effective_micro_profit*100:.2f}%, "
                    f"净利(扣手续费{FEE_ROUND_TRIP_PCT*100:.2f}%) {net_profit_pct*100:.2f}%, "
                    f"入场 {entry.entry_price} 现价 {price}"
                )

        # long 仓:跌破止损 / 涨破止盈
        if not trigger_reason and entry.side == "long":
            if entry.stop_loss is not None and price <= entry.stop_loss:
                trigger_reason = f"止损触发: 价格 {price} <= {entry.stop_loss}"
            elif entry.take_profit is not None and price >= entry.take_profit:
                trigger_reason = f"止盈触发: 价格 {price} >= {entry.take_profit}"
        # short 仓:涨破止损 / 跌破止盈
        elif not trigger_reason and entry.side == "short":
            if entry.stop_loss is not None and price >= entry.stop_loss:
                trigger_reason = f"止损触发: 价格 {price} >= {entry.stop_loss}"
            elif entry.take_profit is not None and price <= entry.take_profit:
                trigger_reason = f"止盈触发: 价格 {price} <= {entry.take_profit}"
        if not trigger_reason:
            return

        # P0-C3:重试节流 —— 退避期内跳过,避免每个 poll 周期都重打交易所
        now = datetime.now(tz=timezone.utc).timestamp()
        if entry.triggered and entry.next_retry_at > now:
            return

        # 超过最大重试次数:停止重试,仅告警(每 poll 周期告警一次太吵,
        # 改为只在 attempt 跨过阈值的瞬间告警一次,通过 attempts==MAX+1 判定)
        if entry.close_attempts >= MAX_CLOSE_RETRIES:
            if entry.close_attempts == MAX_CLOSE_RETRIES:
                # 首次跨阈值:告警 + 计数器自增防止重复告警
                entry.close_attempts += 1
                logger.critical(
                    "本地条件单平仓重试 %d 次仍失败,停止重试(条目保留供人工处理)"
                    " tenant=%s symbol=%s side=%s reason=%s",
                    MAX_CLOSE_RETRIES, entry.tenant_id, entry.symbol,
                    entry.side, entry.trigger_reason,
                )
                await self._notify_close_failure(entry, exc=None, give_up=True)
            return

        if not entry.triggered:
            logger.warning(
                "本地条件单触发(降级)tenant=%s exchange=%s symbol=%s side=%s %s",
                entry.tenant_id, entry.exchange_id, entry.symbol, entry.side, trigger_reason,
            )
            entry.triggered = True
            entry.trigger_reason = trigger_reason

        # 下市价减仓单(传入触发价用于幽灵持仓 P&L 估算)
        success, close_exc = await self._close_position(entry, trigger_reason, price)
        if success:
            # 止盈 / 止损触发通知(异常降级跳过,不阻塞监控循环)
            await self._notify_trigger(entry, trigger_reason, price)
            # 平仓成功:移除监控条目
            key = self._entry_key(entry.tenant_id, entry.exchange_id, entry.symbol, entry.side)
            await self.remove(key)
        else:
            # P0-C3:平仓失败 —— 不移除条目,安排下次重试
            entry.close_attempts += 1
            backoff = _close_backoff_sec(entry.close_attempts)
            entry.next_retry_at = now + backoff
            logger.warning(
                "本地条件单平仓失败(将重试)tenant=%s symbol=%s attempt=%d/%d next_retry_in=%.1fs",
                entry.tenant_id, entry.symbol, entry.close_attempts,
                MAX_CLOSE_RETRIES, backoff,
            )
            await self._notify_close_failure(entry, exc=close_exc, give_up=False)

    async def _close_position(
        self, entry: LocalStopEntry, reason: str, trigger_price: float = 0.0
    ) -> tuple[bool, BaseException | None]:
        """通过 OrderManager 下市价减仓单平仓。

        P0-C3:返回 ``(True, None)`` 表示平仓成功,``(False, exc)`` 表示失败。
        调用方据此决定是否移除监控条目 / 安排重试 / 发送告警。
        原实现吞掉异常后无条件返回,导致裸仓风险。

        long 仓 -> sell;short 仓 -> buy。trade_type 取自 entry.trade_type(H5 修复,
        原硬编码 TradeType.futures 导致现货降级平仓被交易所拒)。

        2026-07-28:``trigger_price`` 传入幽灵持仓 P&L 估算用(交易所报无持仓时,
        用触发价近似平仓价计算 realized_pnl,避免全部记 0.00 隐藏真实亏损)。
        """
        from execution.exchange_adapter import OrderRequest, OrderSide, OrderType, TradeType

        # H5:按 entry.trade_type 选择交易类型(不再硬编码 futures)。
        # TradeType 是 str Enum,entry.trade_type 存字符串值(spot/futures/options)。
        try:
            tt = TradeType(entry.trade_type) if entry.trade_type else TradeType.futures
        except ValueError:
            logger.warning("entry.trade_type=%r 非法,回退 futures", entry.trade_type)
            tt = TradeType.futures
        close_side = OrderSide.sell if entry.side == "long" else OrderSide.buy
        req = OrderRequest(
            exchange=entry.exchange_id,
            symbol=entry.symbol,
            trade_type=tt,
            side=close_side,
            order_type=OrderType.market,
            amount=entry.amount,
            is_testnet=entry.is_testnet,
            # 2026-07-28 修复:合约止损平仓单必须 reduce_only=True。
            # 止损/止盈触发的是"平仓"而非"开新仓";若不带 reduceOnly,价格跳空或
            # 本地持仓数量与交易所不一致时,平仓单可能变成反向开新仓 → 亏损放大。
            # 现货无 reduceOnly 概念,保持 False(交易所忽略)。
            reduce_only=(tt != TradeType.spot),
            # client_order_id 走 OrderManager 统一生成(OKX 仅接受字母数字,
            # 原 lsm- 含 `-` 触发 sCode 51000,2026-07-25 CLEAN-5 B5 修复)
            client_order_id=self._order_manager._gen_client_order_id(
                entry.tenant_id, tag="lsm"
            ),
        )
        try:
            async with _session_ctx() as session:
                resp = await self._order_manager.place_order(
                    session, entry.tenant_id, req
                )
                await session.commit()
            # 2026-07-28 重大修复:平仓成功后立即更新 DB Position 为 closed。
            # 此前 _close_position 仅下单到交易所,从不更新 DB Position 记录,
            # 导致已平仓的持仓在 DB 中仍为 open(P&L 失真 + 并发持仓上限被占满
            # 阻塞新开仓)。仅依赖 ghost_patrol 30s 后才发现并清理,期间:
            #   1. P&L 报表显示错误(已实现利润未计入)
            #   2. max_concurrent_positions 计数虚高,新信号被拒
            #   3. 重复触发 TP(SL/TP 已移除但 DB 持仓仍 open)
            # 现用 OrderResponse.avg_price(实际成交价)计算 realized_pnl,
            # avg_price 不可用时回退到 trigger_price(触发时市场价)。
            close_price = float(resp.avg_price or 0) if resp and resp.avg_price else trigger_price
            await self._mark_position_closed_success(entry, reason, close_price)
            return True, None
        except Exception as exc:  # noqa: BLE001 - 平仓失败返回 False,由调用方重试/告警
            err_str = str(exc)
            # 2026-07-28 幽灵持仓自愈:交易所返回"无持仓可平"时,说明该持仓已被
            # 外部平仓(前一次止损成功/手动平仓/强平),但 DB 未更新 → LocalStopMonitor
            # 反复重试失败(51169/-2011)。此时应视为已平仓成功,标记 DB 持仓 closed
            # 并移除监控条目,避免无限重试 + 通知风暴。
            # OKX 51169:"don't have any positions in this direction"
            # Binance -2011:"unknown position sent"; -2019:保证金不足(不在此处理)
            _NO_POSITION_MARKERS = (
                "51169", "don't have any positions",
                "unknown position sent", "unknown position",
                "no position to reduce", "position is zero",
                "position size is zero",
            )
            if any(m.lower() in err_str.lower() for m in _NO_POSITION_MARKERS):
                logger.info(
                    "本地条件单:交易所报无持仓可平,视为已平仓(幽灵自愈)"
                    " tenant=%s symbol=%s reason=%s err=%s",
                    entry.tenant_id, entry.symbol, reason, err_str[:200],
                )
                # 标记 DB 持仓为已关闭(幽灵清理,传入触发价估算 P&L)
                await self._mark_position_closed_ghost(entry, reason, trigger_price)
                return True, None
            logger.exception(
                "本地条件单平仓失败 tenant=%s symbol=%s reason=%s err=%s",
                entry.tenant_id, entry.symbol, reason, exc,
            )
            return False, exc

    async def _mark_position_closed_ghost(
        self, entry: LocalStopEntry, reason: str, trigger_price: float = 0.0
    ) -> None:
        """幽灵持仓自愈:将 DB 中仍为 open 的持仓标记为 closed。

        当交易所返回"无持仓可平"时,说明该持仓已不存在于交易所,但 DB 仍为 open。
        将其标记为 closed,避免 LocalStopMonitor 反复重试 + 阻塞新开仓(并发上限)。

        2026-07-28 修复:此前仅标记 closed 不记录 realized_pnl(全部记 0.00),
        导致幽灵持仓的真实亏损被隐藏,P&L 追踪严重失真(OKX 6 笔中 4 笔记 0)。
        现用 trigger_price(止损/止盈触发时的市场价)近似平仓价,计算 realized_pnl:
        - long: (trigger_price - entry_price) × amount
        - short: (entry_price - trigger_price) × amount
        若 trigger_price 不可用则回退到 entry_price(P&L=0,仅作兜底)。
        """
        # 估算 realized_pnl(用触发价近似平仓价)
        est_realized_pnl = 0.0
        if trigger_price > 0 and entry.entry_price > 0:
            if entry.side == "long":
                est_realized_pnl = (trigger_price - entry.entry_price) * entry.amount
            else:  # short
                est_realized_pnl = (entry.entry_price - trigger_price) * entry.amount
        try:
            async with _session_ctx() as session:
                from common.models import Position, PositionStatus
                from sqlalchemy import update
                stmt = (
                    update(Position)
                    .where(
                        Position.tenant_id == entry.tenant_id,
                        Position.symbol == entry.symbol,
                        Position.status == PositionStatus.open,
                    )
                    .values(
                        status=PositionStatus.closed,
                        closed_at=datetime.now(tz=timezone.utc),
                        is_ghost=True,
                        # 2026-07-28:记录估算的 realized_pnl(不再记 0.00 隐藏亏损)
                        realized_pnl=est_realized_pnl,
                        current_price=trigger_price if trigger_price > 0 else None,
                        unrealized_pnl=0.0,
                    )
                )
                await session.execute(stmt)
                await session.commit()
                logger.info(
                    "幽灵持仓自愈:已标记 closed tenant=%s symbol=%s reason=%s "
                    "est_pnl=%.4f (entry=%s trigger=%s)",
                    entry.tenant_id, entry.symbol, reason,
                    est_realized_pnl, entry.entry_price, trigger_price,
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "幽灵持仓自愈标记失败(不阻塞)tenant=%s symbol=%s err=%s",
                entry.tenant_id, entry.symbol, exc,
            )

    async def _mark_position_closed_success(
        self, entry: LocalStopEntry, reason: str, close_price: float = 0.0
    ) -> None:
        """平仓成功后更新 DB Position 为 closed(正常路径,非幽灵)。

        2026-07-28 重大修复:此前 _close_position 仅向交易所下市价平仓单,
        成功后仅移除内存监控条目,从不更新 DB Position 记录。导致:
        - DB 中持仓永远停留在 open(直到 ghost_patrol 30s 后才发现并清理)
        - realized_pnl 不计入报表(P&L 严重失真,实盘显示亏损但实际已盈利)
        - 并发持仓上限被幽灵持仓占满,新信号被拒(无法开新仓赚回亏损)
        - 同一 symbol 的 open 持仓唯一约束冲突,新开仓失败

        本方法用实际成交价(close_price)计算 realized_pnl 并立即落库:
        - long: (close_price - entry_price) × amount
        - short: (entry_price - close_price) × amount

        与 ``_mark_position_closed_ghost`` 的区别:
        - is_ghost=False(正常平仓,非幽灵自愈)
        - close_price 用 OrderResponse.avg_price(实际成交价),非估算
        - 不需要等待 ghost_patrol 3 次确认,立即生效
        """
        est_realized_pnl = 0.0
        if close_price > 0 and entry.entry_price > 0:
            if entry.side == "long":
                est_realized_pnl = (close_price - entry.entry_price) * entry.amount
            else:  # short
                est_realized_pnl = (entry.entry_price - close_price) * entry.amount
        try:
            async with _session_ctx() as session:
                from common.models import Position, PositionStatus
                from sqlalchemy import update
                stmt = (
                    update(Position)
                    .where(
                        Position.tenant_id == entry.tenant_id,
                        Position.symbol == entry.symbol,
                        Position.status == PositionStatus.open,
                    )
                    .values(
                        status=PositionStatus.closed,
                        closed_at=datetime.now(tz=timezone.utc),
                        is_ghost=False,
                        realized_pnl=est_realized_pnl,
                        current_price=close_price if close_price > 0 else None,
                        unrealized_pnl=0.0,
                    )
                )
                await session.execute(stmt)
                await session.commit()
                logger.info(
                    "本地条件单平仓成功:已标记 closed tenant=%s symbol=%s reason=%s "
                    "realized_pnl=%.4f (entry=%s close=%s amount=%s)",
                    entry.tenant_id, entry.symbol, reason,
                    est_realized_pnl, entry.entry_price, close_price, entry.amount,
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "平仓成功后 DB 标记失败(不阻塞,ghost_patrol 兜底)tenant=%s "
                "symbol=%s err=%s",
                entry.tenant_id, entry.symbol, exc,
            )

    async def _notify_close_failure(
        self,
        entry: LocalStopEntry,
        *,
        exc: BaseException | None,
        give_up: bool,
    ) -> None:
        """C3:本地条件单平仓失败 / 放弃时告警(全通道:Feishu/TG/邮件/站内信)。

        - ``give_up=False``:平仓失败将重试(payload 含 attempt/next_retry);
        - ``give_up=True``:重试耗尽,需人工介入(payload 含 max_retries)。

        通知模块不可用时降级跳过,绝不阻塞监控循环。
        """
        try:
            from notifications import emit_event
        except Exception:  # noqa: BLE001
            return
        try:
            payload: dict[str, Any] = {
                "tenant_id": str(entry.tenant_id),
                "trader_id": str(entry.trader_id) if entry.trader_id else None,
                "exchange": entry.exchange_id,
                "symbol": entry.symbol,
                "side": entry.side,
                "amount": entry.amount,
                "trigger_reason": entry.trigger_reason,
                "error_code": "local_stop_close_failed",
                "severity": "critical" if give_up else "warning",
            }
            if give_up:
                payload["error_message"] = (
                    f"本地条件单平仓重试 {MAX_CLOSE_RETRIES} 次仍失败,已停止重试,"
                    f"请人工介入。trigger={entry.trigger_reason}"
                )
            else:
                payload["error_message"] = (
                    f"本地条件单平仓失败(将重试 attempt={entry.close_attempts}/"
                    f"{MAX_CLOSE_RETRIES}): {exc or '未知错误'}"
                )
            await emit_event("trade.error", payload)
        except Exception:  # noqa: BLE001
            logger.warning("本地条件单平仓失败告警发送失败: %s", exc)

    async def _notify_trigger(
        self, entry: LocalStopEntry, reason: str, price: float
    ) -> None:
        """止盈 / 止损触发后经通知事件总线广播 ``trade.tp`` / ``trade.sl``。

        按 ``reason`` 文案区分止盈(止盈)与止损(止损),payload 须含 ``tenant_id``
        才能由 NotificationBus 路由接收者。通知模块不可用或发送异常时降级跳过并日志
        告警,绝不阻塞监控循环,也不 mock 发送。

        S-5(2026-07-27):payload 增强——查询 Position 获取 entry_price / leverage /
        margin / opened_at / realized_pnl / unrealized_pnl,计算 pnl_pct / loss_ratio /
        holding_duration,使通知内容详细完整(用户要求"详细、完整、频繁")。

        Args:
            entry: 触发的本地条件单条目(含 tenant_id / symbol / side / amount 等)。
            reason: 触发原因文案(含 "止损" / "止盈" 关键字)。
            price: 触发时的最新成交价(作为 trigger_price / fill price)。
        """
        try:
            from notifications import emit_event
        except Exception as exc:  # noqa: BLE001
            logger.warning("通知模块不可用,跳过止盈止损通知: %s", exc)
            return

        # S-5: 查询 Position 获取详细字段(平仓后 status=closed,realized_pnl 已累加)
        pos_info = await self._fetch_position_info(entry)

        payload: dict[str, Any] = {
            "tenant_id": str(entry.tenant_id),
            "trader_id": str(entry.trader_id) if entry.trader_id else "",
            "exchange": entry.exchange_id,
            "symbol": entry.symbol,
            "side": entry.side,
            "amount": entry.amount,
            "price": price,
            "trigger_price": price,
            "reason": reason,
            # S-5: 增强字段(供 STOP_LOSS / TAKE_PROFIT 模板渲染)
            "entry_price": pos_info.get("entry_price", 0.0),
            "leverage": pos_info.get("leverage", 1),
            "margin": pos_info.get("margin", 0.0),
            "opened_at": pos_info.get("opened_at"),
            "holding_duration": pos_info.get("holding_duration", ""),
            "realized_pnl": pos_info.get("realized_pnl", 0.0),
            "unrealized_pnl": pos_info.get("unrealized_pnl", 0.0),
            "pnl_pct": pos_info.get("pnl_pct", 0.0),
            "loss_ratio": pos_info.get("loss_ratio", 0.0),
        }
        try:
            if "止损" in reason:
                payload["stop_loss"] = entry.stop_loss
                await emit_event("trade.sl", payload)
            elif "止盈" in reason:
                payload["take_profit"] = entry.take_profit
                await emit_event("trade.tp", payload)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "止盈止损通知发送失败 symbol=%s: %s", entry.symbol, exc
            )

    async def _fetch_position_info(
        self, entry: LocalStopEntry
    ) -> dict[str, Any]:
        """查询 Position 获取止盈止损通知所需的详细字段。

        平仓后 Position.status=closed,realized_pnl 已累加本次盈亏。
        查询条件:tenant_id + exchange + symbol + side,按 closed_at desc 取最新。
        查询失败返回空 dict(通知仍发送,字段用模板默认值 "—")。

        计算逻辑:
        - ``pnl_pct``:realized_pnl / (entry_price * amount) * 100
        - ``loss_ratio``:与 pnl_pct 相同(止损时为负,止盈时为正)
        - ``holding_duration``:opened_at 到 closed_at 的可读时长
        """
        try:
            from common.models import Position, Exchange as ExchangeEnum
            from sqlalchemy import select

            async with _session_ctx() as session:
                result = await session.execute(
                    select(Position).where(
                        Position.tenant_id == entry.tenant_id,
                        Position.exchange == ExchangeEnum(entry.exchange_id),
                        Position.symbol == entry.symbol,
                        Position.side == entry.side,
                    ).order_by(
                        Position.closed_at.desc().nulls_last()
                    ).limit(1)
                )
                pos = result.scalar_one_or_none()
                if pos is None:
                    return {}

                entry_price = float(pos.entry_price or 0)
                # 平仓后 pos.amount 可能已归零,用 entry.amount(触发时的仓位)
                close_amount = (
                    entry.amount if float(pos.amount or 0) <= 0
                    else float(pos.amount)
                )
                realized = float(pos.realized_pnl or 0)
                cost_basis = entry_price * close_amount
                pnl_pct = (
                    (realized / cost_basis * 100) if cost_basis > 0 else 0.0
                )
                # 持仓时长(opened_at → closed_at 或 now)
                holding_duration = ""
                if pos.opened_at:
                    try:
                        opened_at = pos.opened_at
                        if opened_at.tzinfo is None:
                            opened_at = opened_at.replace(tzinfo=timezone.utc)
                        closed_at = pos.closed_at or datetime.now(tz=timezone.utc)
                        if closed_at.tzinfo is None:
                            closed_at = closed_at.replace(tzinfo=timezone.utc)
                        total_sec = int(
                            (closed_at - opened_at).total_seconds()
                        )
                        if total_sec >= 3600:
                            holding_duration = (
                                f"{total_sec // 3600}h "
                                f"{(total_sec % 3600) // 60}m"
                            )
                        elif total_sec >= 60:
                            holding_duration = (
                                f"{total_sec // 60}m {total_sec % 60}s"
                            )
                        else:
                            holding_duration = f"{total_sec}s"
                    except Exception:  # noqa: BLE001
                        holding_duration = ""
                return {
                    "entry_price": entry_price,
                    "leverage": pos.leverage,
                    "margin": (
                        float(pos.margin) if pos.margin is not None else 0.0
                    ),
                    "opened_at": (
                        pos.opened_at.isoformat() if pos.opened_at else None
                    ),
                    "holding_duration": holding_duration,
                    "realized_pnl": realized,
                    "unrealized_pnl": float(pos.unrealized_pnl or 0),
                    "pnl_pct": round(pnl_pct, 2),
                    "loss_ratio": round(pnl_pct, 2),
                }
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "查询 Position 失败,通知字段用默认值 symbol=%s: %s",
                entry.symbol, exc,
            )
            return {}


# session 上下文辅助(独立 AsyncSession,本地监控不依赖请求生命周期)
from contextlib import asynccontextmanager as _asynccontextmanager


@_asynccontextmanager
async def _session_ctx():
    from common.db import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        yield session


__all__ = ["LocalStopEntry", "LocalStopMonitor", "DEFAULT_POLL_INTERVAL_SEC"]
