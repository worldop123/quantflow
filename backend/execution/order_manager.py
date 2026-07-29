"""订单管理:幂等下单、状态对账、本地持久化。

幂等保证:``client_order_id`` 作为唯一幂等键。
- 调用方未提供时由 OrderManager 生成(uuid + 时间戳);
- 同一 ``client_order_id`` 重复请求 -> 不重复下单,直接对账返回交易所真实状态;
- 下单遇到网络异常(订单可能已到达交易所)-> 按 ``client_order_id`` 向交易所对账,
  确认是否已成交,避免重复下单。
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from common.latency import STAGE_ORDER_PLACE, monitor
from common.models import Exchange, Order, Trader
from execution.connection_manager import ConnectionManager, ExchangeConnection
from execution.exchange_adapter import (
    ExchangeError,
    ExchangeNetworkError,
    ExchangeOrderError,
    OrderRequest,
    OrderResponse,
)

logger = logging.getLogger(__name__)


class OrderState(str, Enum):
    """订单状态。"""

    pending = "pending"
    open = "open"
    partially_filled = "partially_filled"
    filled = "filled"
    canceled = "canceled"
    rejected = "rejected"
    error = "error"


class OrderManager:
    """订单管理器:封装幂等下单与对账。

    方法均接受 ``session: AsyncSession``(遵循 apikey_service 模式),
    事务由调用方(get_db 依赖)统一提交 / 回滚。
    """

    # per-cid 锁,防止并发 place_order 竞态
    # (两个相同 cid 的 place_order 同时通过存在性检查,导致重复下单)
    _cid_locks: dict[str, asyncio.Lock] = {}
    _cid_locks_guard = asyncio.Lock()

    # 2026-07-25 LAT-2 优化:trader_id -> api_key_id 的 TTL 缓存,消除每单一次 SELECT Trader。
    # 此前每次 place_order(trader_id=...) 都执行 select(Trader).where(id=trader_id) 取
    # api_key_id,高频下单场景(网格/AI 决策循环)每单多一次 DB 往返(~1-3ms 本地、
    # 跨区域更高)。api_key_id 仅在用户重绑 Key 时变更(极低频),60s TTL 足够安全,
    # 失效后下次下单自动回填新值。
    _trader_key_cache: dict[uuid.UUID, tuple[uuid.UUID | None, float]] = {}
    _TRADER_KEY_CACHE_TTL_SEC: float = 60.0

    @classmethod
    async def _get_cid_lock(cls, cid: str) -> asyncio.Lock:
        """获取(或创建)cid 级锁,串行化相同 client_order_id 的下单。"""
        async with cls._cid_locks_guard:
            lock = cls._cid_locks.get(cid)
            if lock is None:
                lock = asyncio.Lock()
                cls._cid_locks[cid] = lock
            return lock

    def __init__(self, connection_manager: ConnectionManager | None = None) -> None:
        self._cm = connection_manager or ConnectionManager.get_instance()

    # ---- 工具 ----

    @staticmethod
    def _gen_client_order_id(tenant_id: uuid.UUID, tag: str = "") -> str:
        """生成全局唯一 client_order_id(uuid + 时间戳),适配各交易所长度限制。

        OKX clOrdId 上限 32 字符且仅允许字母数字(sCode 51000 Parameter clOrdId
        error,含 `-` 等分隔符会被拒);Gate text 上限 30;Binance/Bybit max 36。
        取最小公共上限 30 以全交易所兼容,且仅使用 [a-z0-9] 字符(禁用 `-`)。

        格式:{tag}{11位十六进制毫秒时间戳}{uuid hex},固定总长 30。
        - tag 默认 'c'(普通单);可传 'emc'(紧急平仓)/'lsm'(本地止损)等纯小写
          字母标签,便于日志与对账识别来源。tag 必须为纯字母数字且长度 1-3,
          非法值回退 'c',不阻断下单。
        - 11 hex(44bit)可承载至 ~17.5T ms(约公元 2525 年),足够。
        - uuid hex 段长度 = 30 - len(tag) - 11,随 tag 长度自适应缩短,
          碰撞概率仍极低(时间戳 + uuid 双重兜底)。
        """
        normalized = (tag or "c").lower()
        if not normalized.isalnum() or not (1 <= len(normalized) <= 3):
            normalized = "c"
        ts_hex = f"{int(time.time() * 1000):011x}"
        uuid_len = 30 - len(normalized) - 11
        return f"{normalized}{ts_hex}{uuid.uuid4().hex[:uuid_len]}"

    @staticmethod
    def _to_decimal(value: float | None) -> Decimal | None:
        """float -> Decimal(经 str 中转避免浮点误差)。"""
        if value is None:
            return None
        return Decimal(str(value))

    async def _get_local_order_by_cid(
        self,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        client_order_id: str,
    ) -> Order | None:
        result = await session.execute(
            select(Order).where(
                Order.tenant_id == tenant_id,
                Order.client_order_id == client_order_id,
            )
        )
        return result.scalar_one_or_none()

    async def _get_local_order_by_exchange_id(
        self,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        exchange_order_id: str,
    ) -> Order | None:
        result = await session.execute(
            select(Order).where(
                Order.tenant_id == tenant_id,
                Order.exchange_order_id == exchange_order_id,
            )
        )
        return result.scalar_one_or_none()

    async def _list_local_open_orders(
        self,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        exchange: Exchange,
        is_testnet: bool,
    ) -> list[Order]:
        """查询本地未终结订单(pending / open / partially_filled)。"""
        result = await session.execute(
            select(Order).where(
                Order.tenant_id == tenant_id,
                Order.exchange == exchange,
                Order.is_testnet == is_testnet,
                Order.status.in_(
                    [
                        OrderState.pending.value,
                        OrderState.open.value,
                        OrderState.partially_filled.value,
                    ]
                ),
            )
        )
        return list(result.scalars().all())

    async def _persist_order(
        self,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        req: OrderRequest,
        client_order_id: str,
        resp: OrderResponse,
        trader_id: uuid.UUID | None = None,
    ) -> Order:
        """落库订单记录。

        ``trader_id`` 写入 ``raw["_trader_id"]``(而非 Order.trader_id 列),用于订单与
        交易员关联查询,避免触碰 Order.trader_id 的既有外键约束(users.id)。查询某交易员
        订单时通过 JSONB 路径 ``raw->>'_trader_id'`` 过滤。
        """
        # 合并交易所原始回报与本地关联信息(不污染原始 raw 字段则拷贝)
        raw_payload: dict[str, Any] = dict(resp.raw or {})
        if trader_id is not None:
            raw_payload["_trader_id"] = str(trader_id)
            raw_payload["_tenant_id"] = str(tenant_id)
        order = Order(
            tenant_id=tenant_id,
            exchange=Exchange(req.exchange),
            is_testnet=req.is_testnet,
            symbol=req.symbol,
            trade_type=req.trade_type.value,
            side=req.side.value,
            order_type=req.order_type.value,
            amount=self._to_decimal(req.amount) or Decimal("0"),
            price=self._to_decimal(req.price),
            client_order_id=client_order_id,
            exchange_order_id=resp.order_id,
            status=resp.status,
            filled_amount=self._to_decimal(resp.filled_amount) or Decimal("0"),
            avg_price=self._to_decimal(resp.avg_price),
            raw=raw_payload,
        )
        session.add(order)
        await session.flush()
        return order

    def _apply_remote_to_local(self, local: Order, resp: OrderResponse) -> None:
        """用交易所回报更新本地订单字段。

        注意:``raw`` 字段合并而非覆盖 —— 交易所回报(``resp.raw``)只含交易所原始数据,
        本地元数据(``_trader_id`` / ``_tenant_id`` / ``_timeout_no_oid`` 等)由
        ``_persist_order`` 写入。直接 ``local.raw = resp.raw`` 会丢失这些元数据,
        导致 ``OrderReconciler._apply_fill_delta_safe`` 取不到 ``_trader_id`` 而跳过
        持仓补更新(订单成交但持仓不更新)。此处先拷贝本地 raw,再用交易所 raw 覆盖
        同名字段,保留本地元数据。
        """
        local.exchange_order_id = resp.order_id or local.exchange_order_id
        local.status = resp.status
        local.filled_amount = self._to_decimal(resp.filled_amount) or Decimal("0")
        local.avg_price = self._to_decimal(resp.avg_price)
        merged_raw: dict[str, Any] = dict(local.raw or {})
        merged_raw.update(resp.raw or {})
        local.raw = merged_raw
        local.updated_at = datetime.now(tz=timezone.utc)

    # ---- 下单 ----

    async def place_order(
        self,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        req: OrderRequest,
        trader_id: uuid.UUID | None = None,
    ) -> OrderResponse:
        """幂等下单。

        流程:
        1. 生成 / 复用 client_order_id(幂等键);
        2. 本地已存在该 cid 的订单 -> 不重复下单,直接对账返回;
        3. 调用 adapter.create_order,成功后落库;
        4. 网络异常(订单可能已到达交易所)-> 按 cid 对账,确认是否已成交。

        Args:
            trader_id: 可选,交易员 ID。写入 ``Order.raw["_trader_id"]`` 用于订单与
                交易员关联查询(不写入 Order.trader_id 列以规避既有外键约束)。

        全程延迟通过 ``monitor.track(STAGE_ORDER_PLACE)`` 记录,
        供 ``trading_latency_seconds`` 直方图与 200ms 阈值告警消费。
        """
        async with monitor.track(STAGE_ORDER_PLACE):
            return await self._place_order_impl(session, tenant_id, req, trader_id)

    async def _place_order_impl(
        self,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        req: OrderRequest,
        trader_id: uuid.UUID | None = None,
    ) -> OrderResponse:
        """``place_order`` 的实际实现(分离以包裹延迟监控,逻辑不变)。"""
        if not req.client_order_id:
            req.client_order_id = self._gen_client_order_id(tenant_id)
        cid = req.client_order_id

        # per-cid 锁防止并发竞态
        # (两个相同 cid 的 place_order 同时通过存在性检查后都调用 create_order)
        lock = await self._get_cid_lock(cid)
        async with lock:
            # 幂等:同一 cid 重复请求 -> 不重复下单,对账返回
            existing = await self._get_local_order_by_cid(session, tenant_id, cid)
            if existing is not None:
                logger.info("订单 client_order_id=%s 已存在,执行对账而非重复下单", cid)
                return await self.reconcile_order(
                    session, tenant_id, Exchange(req.exchange), existing.symbol, cid
                )

            # 2026-07-25(S-7):trader 绑定 api_key_id 后,按该 Key 取连接
            # (ConnectionManager 按 api_key_id 隔离不同 Key 的连接,避免串用)。
            # trader_id 为 None 的调用路径(如对账补单)回退旧版按
            # tenant+exchange+testnet 取最新 Key 的行为。
            # LAT-2:优先读 TTL 缓存(60s),命中则跳过 DB 查询,降低下单延迟。
            _trader_api_key_id: uuid.UUID | None = None
            if trader_id is not None:
                cached = self._trader_key_cache.get(trader_id)
                now = time.monotonic()
                if cached is not None and (now - cached[1]) < self._TRADER_KEY_CACHE_TTL_SEC:
                    _trader_api_key_id = cached[0]
                else:
                    _trader_row = (
                        await session.execute(
                            select(Trader).where(Trader.id == trader_id)
                        )
                    ).scalar_one_or_none()
                    if _trader_row is not None:
                        _trader_api_key_id = _trader_row.api_key_id
                    # 回填缓存(含 None 情况,避免反复查不存在的 trader_id)
                    self._trader_key_cache[trader_id] = (
                        _trader_api_key_id, now
                    )

            conn = await self._cm.get_connection(
                tenant_id,
                Exchange(req.exchange),
                req.is_testnet,
                api_key_id=_trader_api_key_id if _trader_api_key_id is not None else None,
            )
            adapter = conn.adapter

            try:
                resp = await adapter.create_order(req)
            except ExchangeNetworkError as e:
                # 网络异常:订单可能已到达交易所。按 cid 对账,避免重复下单
                logger.warning("下单网络异常,启动对账 cid=%s err=%s", cid, e)
                return await self._reconcile_after_error(
                    session, tenant_id, conn, req, cid, trader_id=trader_id
                )
            except ExchangeError as e:
                # 明确的交易所错误(参数非法 / 余额不足 / 被拒):记录后抛出
                logger.warning("下单被拒 cid=%s err=%s", cid, e)
                raise

            # 成功:落库
            await self._persist_order(session, tenant_id, req, cid, resp, trader_id=trader_id)
            return resp

    async def _reconcile_after_error(
        self,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        conn: ExchangeConnection,
        req: OrderRequest,
        cid: str,
        *,
        trader_id: uuid.UUID | None = None,
    ) -> OrderResponse:
        """网络异常后按 client_order_id 向交易所对账,确认订单是否已成交。"""
        try:
            resp = await conn.adapter.get_order_by_client_id(
                conn.exchange_id, req.symbol, cid
            )
        except ExchangeError as e:
            logger.error("对账查询失败 cid=%s err=%s", cid, e)
            raise ExchangeNetworkError(f"下单后对账失败 cid={cid}") from e

        if resp is not None:
            # 订单已到达交易所,落库并返回真实状态
            await self._persist_order(
                session, tenant_id, req, cid, resp, trader_id=trader_id
            )
            logger.info("对账确认订单已存在 cid=%s status=%s", cid, resp.status)
            return resp

        # 交易所无此订单,可安全重试(由调用方决定)
        raise ExchangeNetworkError(
            f"下单异常且交易所未找到订单 cid={cid},可重试"
        )

    # ---- 对账 ----

    async def reconcile_order(
        self,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        exchange: Exchange,
        symbol: str,
        client_order_id: str,
    ) -> OrderResponse:
        """从交易所查询订单真实状态,更新本地。

        优先用本地存储的交易所订单号直查;无交易所订单号时按 client_order_id 查。
        """
        local = await self._get_local_order_by_cid(session, tenant_id, client_order_id)
        is_testnet = local.is_testnet if local is not None else False
        conn = await self._cm.get_connection(tenant_id, exchange, is_testnet)
        adapter = conn.adapter

        resp: OrderResponse | None = None
        # 1) 优先用交易所订单号直查
        if local is not None and local.exchange_order_id:
            try:
                resp = await adapter.get_order(
                    exchange.value, symbol, local.exchange_order_id
                )
            except ExchangeOrderError:
                resp = None
        # 2) 回退:按 client_order_id 查
        if resp is None:
            resp = await adapter.get_order_by_client_id(
                exchange.value, symbol, client_order_id
            )

        if resp is None:
            # 交易所查不到,标记本地为 error
            logger.warning("对账未找到订单 cid=%s", client_order_id)
            if local is not None:
                local.status = OrderState.error.value
                local.raw = {**(local.raw or {}), "reconcile": "not_found"}
                local.updated_at = datetime.now(tz=timezone.utc)
                await session.flush()
            raise ExchangeError(f"交易所未找到订单 cid={client_order_id}")

        # 更新本地
        if local is not None:
            self._apply_remote_to_local(local, resp)
            await session.flush()
        return resp

    # ---- 撤单 ----

    async def cancel_order(
        self,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        exchange: Exchange,
        symbol: str,
        order_id: str,
    ) -> bool:
        """撤销订单。``order_id`` 为交易所订单号。

        L1(2026-07-26):撤单 API 成功后,主动 get_order 复核交易所真实终态。
        撤单请求与成交可能竞态(市价单在撤单到达前已成交),若仅按撤单成功就标记
        canceled,会导致已成交订单被误标 canceled,后续持仓 / PnL 计算错乱。
        复核失败(网络抖动)时降级标记 canceled(保持原行为,不阻断撤单流程)。
        """
        local = await self._get_local_order_by_exchange_id(session, tenant_id, order_id)
        is_testnet = local.is_testnet if local is not None else False
        conn = await self._cm.get_connection(tenant_id, exchange, is_testnet)
        ok = await conn.adapter.cancel_order(exchange.value, symbol, order_id)
        if ok and local is not None:
            # L1:复核交易所真实终态,避免撤单/成交竞态导致状态错乱
            final_status: str = OrderState.canceled.value  # 默认假设撤单成功
            try:
                remote = await conn.adapter.get_order(exchange.value, symbol, order_id)
                # OrderResponse.status 已归一化为 pending/open/partially_filled/filled/canceled/rejected
                # 与 OrderState 枚举值一致,直接透传;非法值降级 canceled
                if remote.status in {s.value for s in OrderState}:
                    final_status = remote.status
                    if remote.status != OrderState.canceled.value:
                        logger.warning(
                            "撤单复核:订单 %s 实际终态=%s(非 canceled,可能撤单前已成交/部分成交)",
                            order_id, remote.status,
                        )
                # 同步最新成交量(部分成交场景)—— 用 _to_decimal 保持与 Order 模型 Decimal 类型一致
                if remote.filled_amount is not None:
                    local.filled_amount = self._to_decimal(remote.filled_amount) or Decimal("0")
                if remote.avg_price is not None:
                    local.avg_price = self._to_decimal(remote.avg_price)
            except Exception as exc:  # noqa: BLE001 - 复核失败不阻断撤单
                logger.warning(
                    "撤单复核 get_order 失败 order=%s,降级标记 canceled: %s",
                    order_id, exc,
                )
            local.status = final_status
            local.updated_at = datetime.now(tz=timezone.utc)
            await session.flush()
        return ok

    # ---- 批量对账 ----

    async def sync_open_orders(
        self,
        session: AsyncSession,
        tenant_id: uuid.UUID,
        exchange: Exchange,
        is_testnet: bool = False,
    ) -> list[Order]:
        """从交易所拉取所有未成交订单,与本地对账。

        - 本地订单在交易所存在 -> 用最新状态更新;
        - 本地订单在交易所已消失(已成交 / 已撤销)-> 按交易所订单号直查终态更新,
          无交易所订单号则标记为 canceled。
        返回更新后的本地订单列表。
        """
        conn = await self._cm.get_connection(tenant_id, exchange, is_testnet)
        remote_orders = await conn.adapter.get_open_orders(exchange.value)

        remote_by_cid: dict[str, OrderResponse] = {
            o.client_order_id: o for o in remote_orders if o.client_order_id
        }
        remote_by_oid: dict[str, OrderResponse] = {
            o.order_id: o for o in remote_orders if o.order_id
        }

        local_orders = await self._list_local_open_orders(
            session, tenant_id, exchange, is_testnet
        )
        for local in local_orders:
            remote = remote_by_cid.get(local.client_order_id)
            if remote is None and local.exchange_order_id:
                remote = remote_by_oid.get(local.exchange_order_id)

            if remote is not None:
                self._apply_remote_to_local(local, remote)
                continue

            # 交易所已无此订单:已成交或已撤销,按交易所订单号直查确认终态
            if local.exchange_order_id:
                try:
                    resp = await conn.adapter.get_order(
                        exchange.value, local.symbol, local.exchange_order_id
                    )
                    self._apply_remote_to_local(local, resp)
                except ExchangeError as e:
                    logger.warning(
                        "对账订单失败 oid=%s err=%s", local.exchange_order_id, e
                    )
            else:
                local.status = OrderState.canceled.value
                local.updated_at = datetime.now(tz=timezone.utc)

        await session.flush()
        return local_orders


__all__ = ["OrderManager", "OrderState"]
