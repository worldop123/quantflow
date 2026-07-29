"""跨所跨账户持仓聚合(12.1)。

``PositionAggregator`` 遍历租户所有已托管 API Key(按 exchange + is_testnet 去重),
通过 ``ConnectionManager`` 获取已认证连接,调用 ``adapter.get_positions``(合约)
与 ``adapter.get_balance``(现货)拉取真实持仓,合并为统一 ``AggregatedPosition`` 列表。

计算字段:
- 未实现盈亏:合约直接取交易所返回;现货按 (mark - entry) * amount 估算(无成本基础则为 0);
- 已实现盈亏:从本地 ``Position`` 表对应持仓的 ``realized_pnl`` 累计;
- 保证金 / 强平价 / 杠杆:合约取交易所返回;现货为 None / 1。

缓存:聚合结果写 Redis(热数据,TTL 15s);同时 upsert 本地 ``Position`` 表
(由幽灵巡检 / 监控模块复用)。所有持仓来自交易所真实 API,绝不 mock。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import select

from common.converters import to_float as _to_float_shared
from common.db import AsyncSessionLocal
from common.models import (
    ApiKey,
    Exchange,
    Position as PositionORM,
    PositionStatus,
    TraderTradeType,
)
from common.redis_client import get_redis
from execution.connection_manager import get_connection_manager
from execution.exchange_adapter import (
    AccountBalance,
    ExchangeAuthError,
    ExchangeError,
    Position as ExchangePosition,
    TradeType,
)

logger = logging.getLogger(__name__)

# 2026-07-25 修复:鉴权失败熔断(与 GhostPatrol 同款逻辑)。
# PositionMonitor 每 3s 调 aggregate(),若 bybit API key 无效,每轮都重试
# 合约持仓 + 现货余额两个调用,产生大量噪声 + 浪费 ccxt 连接资源。
# 连续 AUTH_FAIL_THRESHOLD 次 ExchangeAuthError 后熔断 AUTH_COOLDOWN_SEC 秒。
AUTH_FAIL_THRESHOLD: int = 3
AUTH_COOLDOWN_SEC: float = 600.0  # 10 分钟

# 聚合结果 Redis 缓存 key 与 TTL
_POSITIONS_CACHE_KEY = "positions:agg:{tenant_id}"
_POSITIONS_CACHE_TTL_SEC = 15
# 2026-07-29 SWR(stale-while-revalidate):陈旧缓存 key 与 TTL。
# 根因:鲜缓存 15s 过期后,首个请求同步走 aggregate() → 交易所 API 串行调用
# (每账户 get_positions + get_balance,网络抖动时 30s+),首页/持仓页全卡死。
# 方案:另写一份 10 分钟 TTL 的陈旧副本;鲜缓存 miss 时先返回陈旧数据,
# 后台任务异步刷新,前端永远秒开。
_POSITIONS_STALE_KEY = "positions:agg-stale:{tenant_id}"
_POSITIONS_STALE_TTL_SEC = 600

# 2026-07-25 LAT-1 修复:fetch_my_trades 的 limit 按交易所上限取值。
# 此前 _fetch_trade_history 内虽定义了局部 _EXCHANGE_TRADE_LIMIT 字典并计算 limit,
# 但实际调用仍写死 limit=500,导致 OKX(上限 100)每轮触发 code 51000
# "Parameter limit error"(实测 5 分钟 270 次失败,浪费 ccxt 连接 + 拖累聚合延迟)。
# 现将字典提到模块级(避免每次调用重建),并在调用处真正使用计算出的 limit。
# 各交易所上限:Binance/KuCoin=1000,OKX/Bybit/Gate/Bitget/Kraken/MEXC/HTX/Coinbase/
# HyperLiquid/BitMEX/Deribit=100。未列出的交易所取安全默认 100(全所通用最小上限)。
_EXCHANGE_TRADE_LIMIT: dict[str, int] = {
    "binance": 1000,
    "kucoin": 1000,
    "okx": 100,
    "bybit": 100,
    "gate": 100,
    "bitget": 100,
    "kraken": 100,
    "mexc": 100,
    "htx": 100,
    "coinbase": 100,
    "hyperliquid": 100,
    "bitmex": 100,
    "deribit": 100,
}
_EXCHANGE_TRADE_LIMIT_DEFAULT: int = 100

# 2026-07-28 修复:aggregator 标记关闭的系统管理持仓宽限期(秒)。
# 交易所 API 可能假阴性(momentarily 返回 amount=0 或不返回持仓),
# 系统管理持仓在宽限期内不标记 closed,交给 position_monitor / local_stop_monitor
# 同步。孤儿持仓(trader_id=None)无宽限期,立即标记。
# 与 ghost_patrol.GHOST_GRACE_PERIOD_SEC 保持一致(120s)。
_AGGREGATOR_GRACE_PERIOD_SEC: float = 120.0


@dataclass
class AggregatedPosition:
    """聚合后的统一持仓视图(跨所跨账户)。"""

    tenant_id: str
    exchange: str
    is_testnet: bool
    symbol: str
    trade_type: str  # spot / futures / options
    side: str  # long / short / flat
    amount: float
    entry_price: float | None
    current_price: float | None  # mark / last
    unrealized_pnl: float
    realized_pnl: float  # 来自本地累计
    # 2026-07-28:leverage 改为 float | None,None 表示交易所未返回(不覆盖已有值)。
    leverage: float | None
    margin: float | None
    liquidation_price: float | None
    # 持仓来源:exchange(交易所真实)/ local(本地推断)
    source: str = "exchange"
    # 关联交易员(本地推断,可能为空表示 external)
    trader_id: str | None = None
    api_key_id: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    # 持仓保护(止盈止损,solo-006 续):从本地 Position 行回填,供前端展示与修改
    stop_loss_price: float | None = None
    take_profit_price: float | None = None
    protection_mode: str | None = None
    # 本地 Position 行 ID(solo-006 续):前端调 /positions/{id}/protection 用
    position_id: str | None = None


def _to_float(v: Any) -> float:
    # 2026-07-26 DRY:统一走 common.converters.to_float;原实现 None→0.0 且无 try/except,
    # 对脏交易所数据(字符串/NaN)会抛异常中断聚合。现 default=0.0 + NaN/inf 兜底,更稳。
    result = _to_float_shared(v, default=0.0)
    return result if result is not None else 0.0


def _norm_side(side: str | None) -> str:
    """归一化持仓方向:exchange 的 none -> flat。"""
    if not side:
        return "flat"
    s = side.lower()
    if s in ("long", "short", "flat"):
        return s
    return "flat"


class PositionAggregator:
    """跨所持仓聚合器。

    单例语义可选;无内部状态,可直接实例化使用。
    """

    def __init__(self) -> None:
        self._cm = get_connection_manager()
        # 2026-07-25 修复:鉴权失败熔断状态(与 GhostPatrol 同款)。
        # key = (tenant_id, exchange_id, is_testnet);value = (连续失败次数, 熔断到期时间戳, 0|1)
        self._auth_fails: dict[tuple[str, str, bool], tuple[int, float, int]] = {}

    # per-tenant 锁串行化持仓 upsert,防止并发 aggregate 的
    # read-modify-write 竞态(两个 aggregate 同时 SELECT 同一开仓行后各自写入,
    # 导致重复 INSERT 或互相覆盖)
    _persist_locks: dict[uuid.UUID, asyncio.Lock] = {}
    _persist_locks_guard = asyncio.Lock()

    def _is_circuit_open(self, key: tuple[str, str, bool]) -> bool:
        """检查该 (tenant, exchange, testnet) 组合是否在熔断窗口内。"""
        state = self._auth_fails.get(key)
        if state is None:
            return False
        fails, cooldown_until, circuit = state
        if circuit == 1:
            if time.monotonic() < cooldown_until:
                return True
            # 熔断到期,清除状态准备重试
            self._auth_fails.pop(key, None)
        return False

    def _record_auth_failure(self, key: tuple[str, str, bool], detail: str) -> None:
        """记录一次鉴权失败,达到阈值后熔断。"""
        prev = self._auth_fails.get(key)
        fails = (prev[0] if prev else 0) + 1
        if fails >= AUTH_FAIL_THRESHOLD:
            cooldown_until = time.monotonic() + AUTH_COOLDOWN_SEC
            self._auth_fails[key] = (fails, cooldown_until, 1)
            logger.warning(
                "持仓聚合鉴权熔断 %s/%s/testnet=%s:连续 %d 次失败,熔断 %.0f 秒。"
                "详情:%s",
                key[0], key[1], key[2], fails, AUTH_COOLDOWN_SEC, detail,
            )
        else:
            self._auth_fails[key] = (fails, 0.0, 0)
            logger.info(
                "持仓聚合鉴权失败(计数 %d/%d) %s/%s/testnet=%s: %s",
                fails, AUTH_FAIL_THRESHOLD, key[0], key[1], key[2], detail,
            )

    @classmethod
    async def _get_persist_lock(cls, tenant_id: uuid.UUID) -> asyncio.Lock:
        """获取(或创建)租户级持仓持久化锁,串行化同一租户的 _persist。"""
        async with cls._persist_locks_guard:
            lock = cls._persist_locks.get(tenant_id)
            if lock is None:
                lock = asyncio.Lock()
                cls._persist_locks[tenant_id] = lock
            return lock

    # ---- ApiKey 枚举 ----

    async def _list_exchange_accounts(
        self, tenant_id: uuid.UUID
    ) -> list[tuple[Exchange, bool]]:
        """返回租户已托管的不重复 (exchange, is_testnet) 组合。"""
        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(ApiKey.exchange, ApiKey.is_testnet)
                .where(ApiKey.tenant_id == tenant_id)
                .distinct()
            )
            return [(row[0], row[1]) for row in result.all()]

    # ---- 本地已实现盈亏映射 ----

    async def _local_realized_map(
        self, tenant_id: uuid.UUID
    ) -> dict[tuple[str, str, str], float]:
        """从本地 Position 表汇总已实现盈亏,key=(exchange, symbol, trade_type)。"""
        mapping: dict[tuple[str, str, str], float] = {}
        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(PositionORM).where(
                    PositionORM.tenant_id == tenant_id,
                    PositionORM.status == PositionStatus.open,
                )
            )
            for p in result.scalars().all():
                key = (p.exchange.value, p.symbol, p.trade_type.value)
                mapping[key] = mapping.get(key, 0.0) + _to_float(p.realized_pnl)
        return mapping

    async def _local_protection_map(
        self, tenant_id: uuid.UUID
    ) -> dict[tuple[str, str, str, str], tuple[float | None, float | None, str | None, str | None]]:
        """从本地 Position 表读止盈止损保护,key=(exchange, symbol, trade_type, side)。

        返回 (stop_loss, take_profit, mode, position_id);同一 key 命中多个开仓行时
        取第一条(幽灵持仓与真实持仓共用同一保护)。solo-006 续:供前端展示与在线修改。
        """
        mapping: dict[
            tuple[str, str, str, str],
            tuple[float | None, float | None, str | None, str | None],
        ] = {}
        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(PositionORM).where(
                    PositionORM.tenant_id == tenant_id,
                    PositionORM.status == PositionStatus.open,
                )
            )
            for p in result.scalars().all():
                key = (p.exchange.value, p.symbol, p.trade_type.value, _norm_side(p.side))
                if key in mapping:
                    continue
                mapping[key] = (
                    _to_float(p.stop_loss_price) if p.stop_loss_price is not None else None,
                    _to_float(p.take_profit_price) if p.take_profit_price is not None else None,
                    p.protection_mode,
                    str(p.id),
                )
        return mapping

    async def _local_trader_map(
        self, tenant_id: uuid.UUID
    ) -> dict[tuple[str, str], uuid.UUID]:
        """从 Trader 表推断 (exchange, symbol) -> trader_id 映射。

        按交易员配置的 symbols 与 exchange 关联;同一 (exchange, symbol) 命中
        多个交易员时取第一个(后续可扩展为更精确归属)。
        """
        from common.models import Trader

        mapping: dict[tuple[str, str], uuid.UUID] = {}
        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(Trader).where(Trader.tenant_id == tenant_id)
            )
            for t in result.scalars().all():
                ex = t.exchange.value
                for symbol in (t.symbols or []):
                    key = (ex, symbol)
                    if key not in mapping:
                        mapping[key] = t.id
        return mapping

    # ---- 主聚合 ----

    async def aggregate(
        self, tenant_id: uuid.UUID
    ) -> list[AggregatedPosition]:
        """聚合租户全部交易所账户的真实持仓。"""
        accounts = await self._list_exchange_accounts(tenant_id)
        realized_map = await self._local_realized_map(tenant_id)
        trader_map = await self._local_trader_map(tenant_id)
        protection_map = await self._local_protection_map(tenant_id)

        aggregated: list[AggregatedPosition] = []
        for exchange, is_testnet in accounts:
            exchange_id = exchange.value

            # 2026-07-25 修复:鉴权熔断检查(避免无效 key 每 3s 重试)
            auth_key = (str(tenant_id), exchange_id, is_testnet)
            if self._is_circuit_open(auth_key):
                continue

            try:
                conn = await self._cm.get_connection(tenant_id, exchange, is_testnet)
            except ExchangeError as exc:
                logger.warning(
                    "聚合持仓获取连接失败 tenant=%s exchange=%s: %s",
                    tenant_id, exchange_id, exc,
                )
                continue

            # 合约持仓
            try:
                futures_positions = await conn.adapter.get_positions(
                    exchange_id, TradeType.futures
                )
            except ExchangeAuthError as exc:
                # 鉴权失败:计数 + 熔断(避免无效 key 每 3s 重试)
                self._record_auth_failure(auth_key, str(exc))
                continue
            except ExchangeError as exc:
                # 非鉴权错误(网络/限流):不熔断,仅记日志
                logger.warning(
                    "拉取合约持仓失败 tenant=%s exchange=%s: %s",
                    tenant_id, exchange_id, exc,
                )
                futures_positions = []
            for p in futures_positions:
                agg = self._from_exchange_position(
                    p, tenant_id, is_testnet, realized_map, trader_map, conn,
                    protection_map=protection_map,
                )
                aggregated.append(agg)

            # 现货余额作为 long 持仓
            try:
                balances = await conn.adapter.get_balance(exchange_id, TradeType.spot)
            except ExchangeAuthError as exc:
                # 鉴权失败:计数 + 熔断
                self._record_auth_failure(auth_key, str(exc))
                continue
            except ExchangeError as exc:
                logger.warning(
                    "拉取现货余额失败 tenant=%s exchange=%s: %s",
                    tenant_id, exchange_id, exc,
                )
                balances = []

            # 持仓/余额拉取成功 -> 清除熔断计数(若之前曾失败,现已恢复)
            self._auth_fails.pop(auth_key, None)
            for b in balances:
                if b.total <= 0:
                    continue
                agg = await self._from_spot_balance(
                    b, tenant_id, is_testnet, trader_map, conn
                )
                if agg is not None:
                    aggregated.append(agg)

        # 持久化 + 缓存
        await self._persist(tenant_id, aggregated)
        await self._cache(tenant_id, aggregated)
        return aggregated

    # ---- 转换 ----

    def _from_exchange_position(
        self,
        p: ExchangePosition,
        tenant_id: uuid.UUID,
        is_testnet: bool,
        realized_map: dict[tuple[str, str, str], float],
        trader_map: dict[tuple[str, str], uuid.UUID],
        conn: Any,
        protection_map: dict[
            tuple[str, str, str, str],
            tuple[float | None, float | None, str | None, str | None],
        ] | None = None,
    ) -> AggregatedPosition:
        trade_type = p.trade_type.value if hasattr(p.trade_type, "value") else str(p.trade_type)
        realized = realized_map.get((p.exchange, p.symbol, trade_type), 0.0)
        trader_id = trader_map.get((p.exchange, p.symbol))
        norm_side = _norm_side(p.side)
        # 止盈止损保护:按 (exchange, symbol, trade_type, side) 命中本地 Position 行
        sl: float | None = None
        tp: float | None = None
        mode: str | None = None
        pos_id: str | None = None
        if protection_map is not None:
            entry = protection_map.get((p.exchange, p.symbol, trade_type, norm_side))
            if entry is not None:
                sl, tp, mode, pos_id = entry
        return AggregatedPosition(
            tenant_id=str(tenant_id),
            exchange=p.exchange,
            is_testnet=is_testnet,
            symbol=p.symbol,
            trade_type=trade_type,
            side=norm_side,
            amount=_to_float(p.amount),
            entry_price=_to_float(p.entry_price) if p.entry_price is not None else None,
            current_price=_to_float(p.mark_price) if p.mark_price is not None else None,
            unrealized_pnl=_to_float(p.unrealized_pnl),
            realized_pnl=realized,
            # 2026-07-28 修复:交易所(尤其 Binance)可能返回 leverage=None,
            # 此前默认 1.0 会被 _upsert_open 覆盖到 Position 行,把正确的 5x 覆盖成 1x。
            # 现保留 None,_upsert_open 仅在交易所返回有效杠杆时才更新。
            leverage=_to_float(p.leverage) if p.leverage is not None else None,
            margin=_to_float(p.margin) if p.margin is not None else None,
            liquidation_price=(
                _to_float(p.liquidation_price) if p.liquidation_price is not None else None
            ),
            source="exchange",
            trader_id=str(trader_id) if trader_id else None,
            api_key_id=str(conn.api_key_id),
            stop_loss_price=sl,
            take_profit_price=tp,
            protection_mode=mode,
            position_id=pos_id,
        )

    async def _from_spot_balance(
        self,
        b: AccountBalance,
        tenant_id: uuid.UUID,
        is_testnet: bool,
        trader_map: dict[tuple[str, str], uuid.UUID],
        conn: Any,
    ) -> AggregatedPosition | None:
        # 现货余额构造 symbol:优先 USDT 计价对(如 BTC -> BTC/USDT);稳定币跳过
        asset = b.asset.upper()
        if asset in ("USDT", "USDC", "BUSD", "USD", "DAI", "TUSD", "FDUSD"):
            # 稳定币不计为持仓(视为现金)
            return None
        symbol = f"{b.asset}/USDT"
        trader_id = trader_map.get((b.exchange, symbol))

        # 真实成本基础:从交易所交易历史计算加权平均成本与总手续费
        # fetch_my_trades 可能因权限不足失败,降级为 avg_cost=0(盈亏为 0)
        trades = await self._fetch_trade_history(
            conn, symbol, is_testnet, tenant_id, b.exchange
        )
        avg_cost, total_fees = self._calc_avg_cost(trades)

        # 当前价格:从行情热缓存读取
        current_price = await self._fetch_current_price(b.exchange, symbol)

        amount = b.total
        unrealized_pnl = 0.0
        if current_price is not None and amount > 0:
            # 真实未实现盈亏 = (当前价 - 加权平均成本) * 持仓量 - 总手续费
            unrealized_pnl = (current_price - avg_cost) * amount - total_fees

        return AggregatedPosition(
            tenant_id=str(tenant_id),
            exchange=b.exchange,
            is_testnet=is_testnet,
            symbol=symbol,
            trade_type=TraderTradeType.spot.value,
            side="long",
            amount=amount,
            entry_price=avg_cost if avg_cost > 0 else None,
            current_price=current_price,
            unrealized_pnl=unrealized_pnl,
            realized_pnl=0.0,
            leverage=1.0,
            margin=None,
            liquidation_price=None,
            source="exchange",
            trader_id=str(trader_id) if trader_id else None,
            api_key_id=str(conn.api_key_id),
            extra={"asset": b.asset, "free": b.free, "used": b.used},
        )

    async def _fetch_trade_history(
        self,
        conn: Any,
        symbol: str,
        is_testnet: bool,
        tenant_id: uuid.UUID,
        exchange_id: str,
    ) -> list:
        """从交易所拉取交易历史并落库 TradeHistory,返回交易列表。

        fetch_my_trades 可能因权限不足失败,此时返回空列表(降级为无成本基础)。

        2026-07-25 STAB-续:OKX 报 ``code=51000 Parameter limit error`` —— OKX 的
        ``fetch_my_trades`` 限制 limit ∈ [1, 100],原硬编码 ``limit=500`` 触发拒绝。
        现按交易所取 max(limit):binance/kucoin 允许 1000;okx/bybit/gate/bitget
        /kraken/mexc/htx 限 100;其余未知交易所降级 100(最安全)。
        参考 OKX 文档: https://www.okx.com/docs-v5/en/#order-book-trading-account-get-order-history-last-7-days
        """
        from common.models import TradeHistory
        from common.rls import set_tenant_id
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        exchange_inst = getattr(conn.adapter, "_ccxt", None)
        if exchange_inst is None:
            return []

        # LAT-1:按交易所上限取 limit(模块级 _EXCHANGE_TRADE_LIMIT),避免 OKX 51000。
        limit = _EXCHANGE_TRADE_LIMIT.get(exchange_id, _EXCHANGE_TRADE_LIMIT_DEFAULT)

        try:
            trades = await exchange_inst.fetch_my_trades(symbol, limit=limit)
        except Exception as exc:  # noqa: BLE001 - 权限不足等降级为无成本基础
            logger.debug(
                "拉取交易历史失败 tenant=%s exchange=%s symbol=%s: %s",
                tenant_id, exchange_id, symbol, exc,
            )
            return []

        if not trades:
            return []

        try:
            async with AsyncSessionLocal() as session:
                await set_tenant_id(session, tenant_id)
                for t in trades:
                    ts = t.get("timestamp")
                    dt = (
                        datetime.fromtimestamp(ts / 1000, tz=timezone.utc)
                        if ts
                        else datetime.now(tz=timezone.utc)
                    )
                    fee_obj = t.get("fee")
                    stmt = pg_insert(TradeHistory).values(
                        tenant_id=tenant_id,
                        exchange=exchange_id,
                        symbol=symbol,
                        trade_id=str(t.get("id", "")),
                        order_id=str(t.get("order")) if t.get("order") else None,
                        timestamp=dt,
                        side=t.get("side", "buy"),
                        amount=float(t.get("amount", 0)),
                        price=float(t.get("price", 0)),
                        fee=(
                            float(fee_obj.get("cost", 0))
                            if isinstance(fee_obj, dict)
                            else 0.0
                        ),
                        fee_currency=(
                            fee_obj.get("currency")
                            if isinstance(fee_obj, dict)
                            else None
                        ),
                        cost=float(t.get("cost", 0)),
                        is_testnet=is_testnet,
                    )
                    stmt = stmt.on_conflict_do_nothing(
                        constraint="uq_trade_hist_exch_tid",
                    )
                    await session.execute(stmt)
                await session.commit()
        except Exception as exc:  # noqa: BLE001 - 落库失败不影响盈亏计算
            logger.warning(
                "交易历史落库失败 tenant=%s exchange=%s symbol=%s: %s",
                tenant_id, exchange_id, symbol, exc,
            )

        return trades

    def _calc_avg_cost(self, trades: list) -> tuple[float, float]:
        """从交易历史计算加权平均成本和总手续费(FIFO 减仓)。

        买入累加成本,卖出按比例减少成本基础。返回 (avg_cost, total_fees)。
        """
        total_cost = 0.0
        total_amount = 0.0
        total_fees = 0.0

        for t in sorted(trades, key=lambda x: x.get("timestamp", 0)):
            side = t.get("side", "buy")
            amount = float(t.get("amount", 0))
            price = float(t.get("price", 0))
            fee_obj = t.get("fee")
            fee = (
                float(fee_obj.get("cost", 0))
                if isinstance(fee_obj, dict)
                else 0.0
            )

            total_fees += fee
            if side == "buy":
                total_cost += amount * price
                total_amount += amount
            elif side == "sell" and total_amount > 0:
                # FIFO:卖出按比例减少成本基础
                ratio = min(amount / total_amount, 1.0)
                total_cost *= (1 - ratio)
                total_amount -= min(amount, total_amount)

        avg_cost = total_cost / total_amount if total_amount > 0 else 0.0
        return avg_cost, total_fees

    async def _fetch_current_price(
        self, exchange: str, symbol: str
    ) -> float | None:
        """从 Redis 行情热缓存读取最新价;无缓存返回 None。"""
        try:
            redis = get_redis()
            raw = await redis.get(f"ticker:{exchange}:{symbol}")
        except Exception:  # noqa: BLE001 - 缓存读取失败降级为无当前价
            return None
        if not raw:
            return None
        try:
            data = json.loads(raw)
            last = data.get("last")
            return float(last) if last is not None else None
        except (ValueError, TypeError):
            return None

    # ---- 持久化 ----

    async def _persist(
        self, tenant_id: uuid.UUID, positions: list[AggregatedPosition]
    ) -> None:
        """upsert 本地 Position 表(按 tenant+exchange+symbol+trade_type 唯一开仓)。

        仅持久化合约持仓(现货余额无强平 / 保证金概念,本地表以合约为主)。
        已实现盈亏字段保留本地累计值不被覆盖。
        """
        if not positions:
            return
        # per-tenant 锁串行化持仓 upsert,防止并发 aggregate 的
        # read-modify-write 竞态(两个 aggregate 同时 SELECT 同一开仓行后各自写入,
        # 导致重复 INSERT 或互相覆盖)。锁仅覆盖持久化临界区,不阻塞上游交易所拉取。
        lock = await self._get_persist_lock(tenant_id)
        async with lock:
            async with AsyncSessionLocal() as session:
                for ap in positions:
                    if ap.trade_type != TraderTradeType.futures.value:
                        continue
                    if ap.amount == 0:
                        # 交易所已无持仓,本地若仍 open 则标记 closed
                        await self._mark_closed(session, tenant_id, ap)
                        continue
                    await self._upsert_open(session, tenant_id, ap)
                await session.commit()

    async def _upsert_open(
        self, session: Any, tenant_id: uuid.UUID, ap: AggregatedPosition
    ) -> None:
        """更新或新建 open Position 行。"""
        result = await session.execute(
            select(PositionORM).where(
                PositionORM.tenant_id == tenant_id,
                PositionORM.exchange == Exchange(ap.exchange),
                PositionORM.symbol == ap.symbol,
                PositionORM.trade_type == TraderTradeType(ap.trade_type),
                PositionORM.status == PositionStatus.open,
            )
        )
        existing = result.scalar_one_or_none()
        trader_id = uuid.UUID(ap.trader_id) if ap.trader_id else None
        if existing is not None:
            existing.amount = Decimal(str(ap.amount))
            if ap.entry_price is not None:
                existing.entry_price = Decimal(str(ap.entry_price))
            existing.current_price = (
                Decimal(str(ap.current_price)) if ap.current_price is not None else None
            )
            existing.unrealized_pnl = Decimal(str(ap.unrealized_pnl))
            # 2026-07-28 修复:交易所(尤其 Binance)可能返回 leverage=None,
            # _from_exchange_position 保留 None 而非默认 1.0。
            # 仅当交易所返回有效杠杆(>0)时才更新,保留 execution_orchestrator
            # 创建时写入的正确杠杆值(如 config=5)。
            if ap.leverage is not None and int(ap.leverage) > 0:
                existing.leverage = int(ap.leverage)
            existing.margin = Decimal(str(ap.margin)) if ap.margin is not None else None
            existing.liquidation_price = (
                Decimal(str(ap.liquidation_price))
                if ap.liquidation_price is not None
                else None
            )
            if trader_id is not None and existing.trader_id is None:
                existing.trader_id = trader_id
            existing.updated_at = datetime.now(tz=timezone.utc)
        else:
            # 2026-07-28 修复:aggregator 不再创建新持仓,只更新已有。
            # 此前 aggregator 发现交易所持仓本地无时,创建 trader_id=None 的孤儿
            # 持仓(ap.trader_id 来自交易所,不携带 trader_id 概念 → 恒为 None)。
            # 这导致 92+ 条 NULL trader_id 持仓,is_ghost=False,被 ghost_patrol
            # 当孤儿每轮发 "ghost.closed_not_synced" 通知 → 通知风暴。
            # 创建持仓(接管)是 ghost_patrol 的职责:它有 _trader_map 推断 trader_id
            # (ALL 通配符匹配) + SL/TP 补挂逻辑。aggregator 只负责更新已有持仓的
            # 实时数据(current_price / unrealized_pnl / amount),不接管创建。
            # 孤儿持仓由 ghost_patrol 30s 内接管,延迟可接受。
            logger.debug(
                "aggregator 跳过创建持仓(交给 ghost_patrol 接管)"
                "tenant=%s exchange=%s symbol=%s amount=%s(本地无 open 记录)",
                tenant_id, ap.exchange, ap.symbol, ap.amount,
            )

    async def _mark_closed(
        self, session: Any, tenant_id: uuid.UUID, ap: AggregatedPosition
    ) -> None:
        """交易所已无该持仓,本地 open 记录标记 closed。

        2026-07-28 修复:系统管理持仓(trader_id 非空)增加宽限期,
        避免交易所 API 假阴性( momentarily 返回 amount=0 或不返回持仓)
        导致本地误标记 closed → ghost_patrol 接管 → 通知风暴。
        仅宽限期后(或孤儿持仓 trader_id=None)才标记 closed。
        """
        result = await session.execute(
            select(PositionORM).where(
                PositionORM.tenant_id == tenant_id,
                PositionORM.exchange == Exchange(ap.exchange),
                PositionORM.symbol == ap.symbol,
                PositionORM.trade_type == TraderTradeType(ap.trade_type),
                PositionORM.status == PositionStatus.open,
            )
        )
        now = datetime.now(tz=timezone.utc)
        for p in result.scalars().all():
            # 系统管理持仓:宽限期内跳过(交给 position_monitor / local_stop_monitor 同步)
            if p.trader_id is not None and p.opened_at is not None:
                age = (now - p.opened_at).total_seconds()
                if age < _AGGREGATOR_GRACE_PERIOD_SEC:
                    logger.debug(
                        "aggregator 跳过标记关闭(系统管理持仓宽限期内)"
                        "tenant=%s exchange=%s symbol=%s age=%.0fs < %.0fs",
                        tenant_id, ap.exchange, ap.symbol, age, _AGGREGATOR_GRACE_PERIOD_SEC,
                    )
                    continue
            p.status = PositionStatus.closed
            p.closed_at = now
            p.updated_at = now

    # ---- 缓存 ----

    async def _cache(
        self, tenant_id: uuid.UUID, positions: list[AggregatedPosition]
    ) -> None:
        """写 Redis 热数据缓存(鲜缓存 15s + 陈旧副本 10min,SWR 用)。"""
        try:
            redis = get_redis()
            payload = json.dumps([asdict(p) for p in positions], default=str)
            key = _POSITIONS_CACHE_KEY.format(tenant_id=tenant_id)
            stale_key = _POSITIONS_STALE_KEY.format(tenant_id=tenant_id)
            pipe = redis.pipeline(transaction=False)
            pipe.set(key, payload, ex=_POSITIONS_CACHE_TTL_SEC)
            pipe.set(stale_key, payload, ex=_POSITIONS_STALE_TTL_SEC)
            await pipe.execute()
        except Exception as exc:  # noqa: BLE001 - 缓存失败不阻断聚合
            logger.warning("写持仓缓存失败 tenant=%s err=%s", tenant_id, exc)

    async def get_cached(
        self, tenant_id: uuid.UUID
    ) -> list[AggregatedPosition] | None:
        """读取缓存;无缓存返回 None(调用方应回退到 aggregate)。"""
        try:
            redis = get_redis()
            raw = await redis.get(_POSITIONS_CACHE_KEY.format(tenant_id=tenant_id))
        except Exception as exc:  # noqa: BLE001
            logger.warning("读持仓缓存失败 tenant=%s err=%s", tenant_id, exc)
            return None
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return None
        return [AggregatedPosition(**d) for d in data]

    async def get_stale(
        self, tenant_id: uuid.UUID
    ) -> list[AggregatedPosition] | None:
        """读取陈旧缓存(SWR 兜底);无则返回 None。"""
        try:
            redis = get_redis()
            raw = await redis.get(_POSITIONS_STALE_KEY.format(tenant_id=tenant_id))
        except Exception as exc:  # noqa: BLE001
            logger.warning("读持仓陈旧缓存失败 tenant=%s err=%s", tenant_id, exc)
            return None
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return None
        return [AggregatedPosition(**d) for d in data]


__all__ = ["AggregatedPosition", "PositionAggregator"]
