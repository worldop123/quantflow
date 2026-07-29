"""CCXT 统一交易所适配层。

封装 ``ccxt.async_support``,提供跨交易所统一的下单 / 撤单 / 查询 / 持仓 / 余额接口。
所有交易所交互均为真实 API 调用(testnet 模式由连接层 ``is_testnet`` 控制),绝不 mock。

设计要点:
- 统一数据结构(OrderRequest / OrderResponse / Position / AccountBalance)屏蔽各交易所差异;
- ccxt 原生异常统一转换为自定义 ``ExchangeError`` 层级;
- 网络类错误(超时 / 不可达)自动按 ``max_retries`` 退避重试;
- 期权(options)能力因交易所而异,ccxt 不支持时抛 ``ExchangeNotSupportedError``,后续期权模块补全。
"""

from __future__ import annotations

import asyncio
import logging
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from enum import Enum
from typing import Any

import ccxt.async_support as ccxt
from pydantic import BaseModel, ConfigDict, Field

logger = logging.getLogger(__name__)

# 单次请求默认超时(秒)
DEFAULT_TIMEOUT_SECONDS: float = 15.0
# 默认网络错误重试次数
DEFAULT_MAX_RETRIES: int = 2


# ---------------- 异常层级 ----------------


class ExchangeError(Exception):
    """交易所交互基础异常。"""


class ExchangeNetworkError(ExchangeError):
    """网络层错误(超时 / 不可达 / 限流),通常可重试。"""


class ExchangeAuthError(ExchangeError):
    """鉴权 / 权限错误(key 无效、权限不足)。"""


class ExchangeOrderError(ExchangeError):
    """订单相关错误(参数非法、余额不足、订单不存在等)。"""


class ExchangeNotSupportedError(ExchangeError):
    """当前交易所不支持该能力(如期权)。"""


# ---------------- 枚举 ----------------


class TradeType(str, Enum):
    """交易类型。"""

    spot = "spot"
    futures = "futures"
    options = "options"


class OrderSide(str, Enum):
    """订单方向。"""

    buy = "buy"
    sell = "sell"


class OrderType(str, Enum):
    """订单类型。"""

    market = "market"
    limit = "limit"


# ---------------- 统一数据结构 ----------------


class OrderRequest(BaseModel):
    """统一下单请求。

    ``client_order_id`` 为幂等键:为空时由 OrderManager 生成(uuid + 时间戳);
    重复提交同一 ``client_order_id`` 不会重复下单。

    ``position_side`` 携带持仓方向(long / short),用于 OKX 双向持仓模式下的
    ``posSide`` 参数映射;现货或单向持仓模式可留空。
    """

    model_config = ConfigDict(extra="forbid")

    exchange: str  # ccxt 交易所 id,如 "binance"
    symbol: str
    trade_type: TradeType
    side: OrderSide
    order_type: OrderType
    amount: float = Field(gt=0)
    price: float | None = None
    leverage: int | None = Field(default=None, ge=1, le=125)
    client_order_id: str = ""
    stop_loss: float | None = None
    take_profit: float | None = None
    # 持仓方向(long / short),OKX 双向持仓模式必需,其他交易所可忽略
    position_side: str | None = None
    # 连接路由用:选择 testnet / mainnet 的 API Key
    is_testnet: bool = False
    # 2026-07-28 修复:平仓单必须 reduceOnly=True,确保只平仓不开反向新仓。
    # 此前 create_order 不透传 reduceOnly,平仓单在单向持仓模式下若 amount 超过
    # 持仓量(或部分成交精度问题)会开反向新仓,残留持仓被 ghost_patrol 反复接管,
    # 形成"接管→补挂SL/TP→触发平仓→开反向仓→再接管"的死循环 + 通知风暴。
    # close 分支由 _build_order_request 设 True;开仓分支保持 False(默认)。
    reduce_only: bool = False


class OrderResponse(BaseModel):
    """统一订单回报。"""

    model_config = ConfigDict(extra="forbid")

    exchange: str
    order_id: str | None
    client_order_id: str | None
    symbol: str
    status: str  # 归一化:pending/open/partially_filled/filled/canceled/rejected
    filled_amount: float
    avg_price: float | None
    created_at: datetime
    raw: dict[str, Any]


class Position(BaseModel):
    """统一持仓。"""

    model_config = ConfigDict(extra="forbid")

    exchange: str
    symbol: str
    trade_type: TradeType
    side: str  # long / short / none
    amount: float
    entry_price: float | None
    mark_price: float | None
    unrealized_pnl: float | None
    leverage: float | None
    margin: float | None
    liquidation_price: float | None


class AccountBalance(BaseModel):
    """统一账户余额。"""

    model_config = ConfigDict(extra="forbid")

    exchange: str
    asset: str
    free: float
    used: float
    total: float


# ---------------- 工具函数 ----------------


def sanitize_client_order_id(raw: str, max_len: int = 30) -> str:
    """清洗 client_order_id 以兼容所有交易所的 clOrdId 规则。

    各交易所 clOrdId 限制:
    - OKX: 1-32 位字母数字(区分大小写),不接受 `-` / `_` 等分隔符,
      否则报 sCode 51000 "Parameter clOrdId error"。
    - Gate: text 上限 30 字符。
    - Binance / Bybit: max 36 字符。
    取最小公共上限 30,且仅保留 [a-zA-Z0-9] 字符。

    清洗规则:
    1. 去除所有非字母数字字符(`-` / `_` / 空格等);
    2. 截断到 max_len(默认 30,兼容 Gate);
    3. 清洗后若为空(原 raw 全是非法字符),返回空串,由调用方决定是否传给交易所。

    Args:
        raw: 原始 client_order_id(可能含 `-` 或超长)。
        max_len: 最大长度,默认 30(Gate 上限,所有交易所兼容)。

    Returns:
        清洗后的 client_order_id,仅含 [a-zA-Z0-9],长度 ≤ max_len。
        若清洗后为空,返回空串。
    """
    if not raw:
        return ""
    cleaned = "".join(ch for ch in raw if ch.isalnum())
    return cleaned[:max_len]


# ---------------- 抽象基类 ----------------


class ExchangeAdapter(ABC):
    """交易所适配器统一接口。

    一个实例绑定一个已认证的交易所连接(由 ConnectionManager 创建并注入)。
    各方法签名中的 ``exchange`` 参数用于上下文标识 / 响应字段填充,实际请求
    使用实例内部绑定的 ccxt 对象。
    """

    @abstractmethod
    async def create_order(self, req: OrderRequest) -> OrderResponse:
        """提交订单。"""

    @abstractmethod
    async def cancel_order(self, exchange: str, symbol: str, order_id: str) -> bool:
        """撤销订单。成功返回 True;订单不存在 / 已终结返回 False。"""

    @abstractmethod
    async def get_order(self, exchange: str, symbol: str, order_id: str) -> OrderResponse:
        """查询单个订单(按交易所订单号)。"""

    @abstractmethod
    async def get_open_orders(
        self, exchange: str, symbol: str | None = None
    ) -> list[OrderResponse]:
        """查询未成交订单;``symbol`` 为空时查询全部。"""

    @abstractmethod
    async def get_positions(self, exchange: str, trade_type: TradeType) -> list[Position]:
        """查询持仓(现货无持仓概念,返回空列表)。"""

    @abstractmethod
    async def get_balance(self, exchange: str, trade_type: TradeType) -> list[AccountBalance]:
        """查询账户余额。"""

    @abstractmethod
    async def ping(self) -> bool:
        """轻量健康检查(通常 fetch_balance),返回连接是否可用。"""

    @abstractmethod
    async def close(self) -> None:
        """释放底层连接资源。"""

    async def get_order_by_client_id(
        self, exchange: str, symbol: str, client_order_id: str
    ) -> OrderResponse | None:
        """按 client_order_id 查询订单。

        默认实现:先尝试 ccxt 直查(部分交易所支持按 clientOrderId 解析),
        再回退扫描未成交订单匹配。子类可覆写为更高效的直查。
        找不到返回 None。
        """
        # 默认基于未成交订单扫描;具体实现见 CCXTAdapter。
        orders = await self.get_open_orders(exchange, symbol)
        for o in orders:
            if o.client_order_id == client_order_id:
                return o
        return None


# ---------------- CCXT 实现 ----------------


class CCXTAdapter(ExchangeAdapter):
    """基于 ``ccxt.async_support`` 的统一适配器实现。"""

    def __init__(
        self,
        ccxt_exchange: ccxt.Exchange,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_retries: int = DEFAULT_MAX_RETRIES,
    ) -> None:
        self._ccxt = ccxt_exchange
        self._timeout = timeout
        self._max_retries = max_retries
        # 2026-07-25 LAT-3 下单延迟优化:缓存"已设置过杠杆"的 (symbol, leverage) 组合,
        # 避免每笔合约订单都调用 set_leverage(50-200ms 交易所 API)。
        # 杠杆是账户级 + 品种级设置,一次设置后持续生效,无需重复调用。
        # 缓存键:(symbol, leverage);命中即跳过 set_leverage 调用。
        # 失效场景:用户在交易所手动改杠杆 → 本缓存感知不到,但交易所会以最新设置为准,
        # 不会导致下单错误(只是本地缓存与实际略有延迟)。
        self._leverage_set: set[tuple[str, int]] = set()
        # 2026-07-25 LAT-3:OKX 账户持仓模式(net / long_short)是账户级设置,
        # 一次设置后整个会话无需重试。缓存 None=未尝试 / True=已切到 net / False=切失败。
        self._okx_net_mode_cache: bool | None = None
        # M9(2026-07-26):defaultType 互斥锁,防止并发跨类型调用竞态。
        # _apply_trade_type 修改实例共享 options['defaultType'],若 spot 与 futures
        # 协程并发执行,一个类型设置会被另一个覆盖,导致下单到错误市场。
        # 用 asyncio.Lock 串行化 (apply_trade_type + 依赖 defaultType 的 ccxt 调用) 临界区。
        self._trade_type_lock: asyncio.Lock = asyncio.Lock()

    # ---- 内部工具 ----

    def _apply_trade_type(self, trade_type: TradeType) -> None:
        """根据交易类型设置 ccxt 默认市场类型。

        注:此处直接修改实例 ``options['defaultType']``。同一实例上并发跨类型
        调用存在竞态(实际交易逻辑通常单类型串行),后续可按需加锁或改为按
        symbol 显式指定市场。
        """
        if trade_type == TradeType.spot:
            self._ccxt.options["defaultType"] = "spot"
        elif trade_type == TradeType.futures:
            # 优先 swap(线性 U 本位),可按需扩展为 future
            self._ccxt.options["defaultType"] = "swap"
        elif trade_type == TradeType.options:
            self._ccxt.options["defaultType"] = "option"

    async def _call(self, coro_factory: Callable[[], Awaitable[Any]]) -> Any:
        """统一超时、重试与异常转换。

        入参为零参可调用,每次调用返回一个新的协程,便于网络错误重试时重建。
        - 超时 / 网络错误:退避重试(max_retries 次);
        - 鉴权 / 订单 / 不支持等错误:立即抛出对应自定义异常。
        """
        last_exc: ExchangeError | None = None
        for attempt in range(self._max_retries + 1):
            try:
                return await asyncio.wait_for(coro_factory(), timeout=self._timeout)
            except asyncio.TimeoutError:
                last_exc = ExchangeNetworkError(f"交易所请求超时({self._timeout}s)")
            except (ccxt.AuthenticationError, ccxt.PermissionDenied) as e:
                raise ExchangeAuthError(str(e)) from e
            except ccxt.InsufficientFunds as e:
                raise ExchangeOrderError(str(e)) from e
            except ccxt.InvalidOrder as e:
                raise ExchangeOrderError(str(e)) from e
            except ccxt.NotSupported as e:
                raise ExchangeNotSupportedError(str(e)) from e
            except ccxt.NetworkError as e:
                last_exc = ExchangeNetworkError(str(e))
            except ccxt.ExchangeError as e:
                raise ExchangeError(str(e)) from e
            except ccxt.BaseError as e:
                raise ExchangeError(str(e) or e.__class__.__name__) from e
            # 可重试错误(超时 / 网络):指数退避后重试
            if attempt < self._max_retries:
                await asyncio.sleep(0.5 * (attempt + 1))
        assert last_exc is not None
        raise last_exc

    @staticmethod
    def _normalize_order_status(status: str | None, filled: float) -> str:
        """将 ccxt 订单状态归一化为本地状态字符串。"""
        if status is None:
            return "pending"
        s = status.lower()
        mapping = {
            "open": "open",
            "closed": "filled",
            "canceled": "canceled",
            "cancelled": "canceled",
            "expired": "canceled",
            "rejected": "rejected",
        }
        normalized = mapping.get(s, s)
        # 未完结但有成交 -> 部分成交
        if normalized == "open" and filled > 0:
            return "partially_filled"
        return normalized

    @staticmethod
    def parse_order(raw: dict[str, Any], exchange_id: str) -> OrderResponse:
        """将 ccxt 订单原始结构解析为 OrderResponse。"""
        filled = float(raw.get("filled") or 0.0)
        ts = raw.get("timestamp")
        if ts:
            created_at = datetime.fromtimestamp(ts / 1000, tz=timezone.utc)
        else:
            created_at = datetime.now(tz=timezone.utc)
        raw_id = raw.get("id")
        return OrderResponse(
            exchange=exchange_id,
            order_id=str(raw_id) if raw_id is not None else None,
            client_order_id=raw.get("clientOrderId"),
            symbol=raw.get("symbol", ""),
            status=CCXTAdapter._normalize_order_status(raw.get("status"), filled),
            filled_amount=filled,
            avg_price=float(raw["average"]) if raw.get("average") is not None else None,
            created_at=created_at,
            raw=raw,
        )

    # ---- 接口实现 ----

    async def create_order(self, req: OrderRequest) -> OrderResponse:
        # M9:整个 (apply_trade_type + set_leverage + create_order) 临界区加锁,
        # 防止并发跨类型调用覆盖 defaultType 导致下单到错误市场。
        async with self._trade_type_lock:
            self._apply_trade_type(req.trade_type)

            # 合约设置杠杆(期权 / 现货无需)
            # 2026-07-25 LAT-3:缓存 (symbol, leverage) 已设置过的组合,
            # 避免每笔合约订单都调用 set_leverage(省 50-200ms 交易所 API)。
            # 杠杆是账户级设置,一次设置后持续生效;用户改杠杆后缓存可能滞后,
            # 但下单仍以交易所最新状态为准,不会出错。
            if req.trade_type == TradeType.futures and req.leverage is not None:
                lev_key = (req.symbol, int(req.leverage))
                if lev_key not in self._leverage_set:
                    await self._call(lambda: self._ccxt.set_leverage(req.leverage, req.symbol))
                    self._leverage_set.add(lev_key)

            params: dict[str, Any] = {}
            if req.client_order_id:
                # 防御性清洗:OKX 仅接受字母数字(sCode 51000),Gate 上限 30。
                # 即便上游误传含 `-` 或超长的 clOrdId,此处兜底避免被交易所拒单。
                # (2026-07-25 CLEAN-5 B5 修复)
                sanitized = sanitize_client_order_id(req.client_order_id)
                if sanitized != req.client_order_id:
                    logger.warning(
                        "client_order_id 被清洗 original=%r sanitized=%r "
                        "(含非法字符或超长,建议上游走 OrderManager._gen_client_order_id 生成)",
                        req.client_order_id, sanitized,
                    )
                if sanitized:
                    params["clientOrderId"] = sanitized
            # 2026-07-28 修复:平仓单透传 reduceOnly,确保只平仓不开反向新仓。
            # Binance/OKX/Bybit 合约均支持 reduceOnly;现货无效但交易所会忽略,
            # 无需按 trade_type 条件化(现货 close 走现货余额扣减,reduceOnly 无副作用)。
            if req.reduce_only:
                params["reduceOnly"] = True
            # 2026-07-26 修复:不再向交易所 create_order 传 stopLoss / takeProfit。
            # 原因:① Binance Spot 不支持附带 SL/TP,报 -1104 "Not all sent parameters
            #   were read"(发送了 stopLoss 参数但 Binance Spot endpoint 不识别);
            # ② OKX/Binance Futures 虽支持,但与项目"统一持仓保护"硬约束冲突
            #   (project_memory: All exchange integrations must use unified position
            #   protection logic without exchange-specific hardcoding);
            # ③ 系统已有 LocalStopMonitor(2s) + GhostPatrol(30s) + PositionMonitor(3s)
            #   三层本地监控负责 SL/TP 触发与执行,无需交易所端条件单。
            # SL/TP 仍随 OrderRequest 传入,由 OrderManager 落库 + LocalStopMonitor
            # 注册监控,只是不透传到交易所 create_order params。
            # if req.stop_loss is not None:
            #     params["stopLoss"] = {"triggerPrice": req.stop_loss}
            # if req.take_profit is not None:
            #     params["takeProfit"] = {"triggerPrice": req.take_profit}

            # OKX 合约 posSide 处理:
            # OKX 有两种持仓模式:
            # - net_mode(单向):下单无需 posSide,传了反而报 51000
            # - long_short_mode(双向):下单必须传 posSide(long/short),不传报 51000
            # 2026-07-28 修复:此前用 set_position_mode 尝试**切换**账户模式,
            # 但账户有持仓时切换会失败/有副作用,且修改账户级设置可能影响其他策略。
            # 改为用 private_get_account_config **查询**当前模式,根据结果决定是否传 posSide。
            # 另加 51000 错误自动反转重试(缓存与实际不一致时自愈)。
            # 2026-07-25 LAT-3:OKX 账户持仓模式是账户级设置,缓存首次结果,
            # 后续 OKX 合约订单直接复用,省 50-200ms 交易所 API。
            if (
                self._ccxt.id == "okx"
                and req.trade_type == TradeType.futures
            ):
                if self._okx_net_mode_cache is None:
                    self._okx_net_mode_cache = await self._query_okx_position_mode()
                in_net_mode = self._okx_net_mode_cache
                if not in_net_mode and req.position_side in ("long", "short"):
                    params["posSide"] = req.position_side

            # 市价单不传 price
            price = req.price if req.order_type == OrderType.limit else None

            try:
                raw = await self._call(
                    lambda: self._ccxt.create_order(
                        symbol=req.symbol,
                        type=req.order_type.value,
                        side=req.side.value,
                        amount=req.amount,
                        price=price,
                        params=params,
                    )
                )
            except ExchangeError as exc:
                # 2026-07-28 修复:OKX 51000 posSide 错误自动反转重试。
                # 场景:持仓模式缓存与实际不一致(用户在交易所手动改模式,
                # 或查询 API 返回与实际下单端点要求不一致)。
                # 策略:捕获 51000,反转 posSide 策略(传→不传 / 不传→传),
                # 更新缓存,重试一次。仍失败则抛出原异常。
                if not (
                    self._ccxt.id == "okx"
                    and req.trade_type == TradeType.futures
                    and "51000" in str(exc)
                ):
                    raise
                logger.warning(
                    "OKX 51000 posSide 错误,反转策略重试 symbol=%s side=%s "
                    "原缓存 net_mode=%s: %s",
                    req.symbol, req.position_side, self._okx_net_mode_cache, exc,
                )
                # 反转缓存:net→双向 / 双向→net
                self._okx_net_mode_cache = not self._okx_net_mode_cache
                if self._okx_net_mode_cache:
                    # 切到 net 模式策略:不传 posSide
                    params.pop("posSide", None)
                else:
                    # 切到双向模式策略:传 posSide
                    if req.position_side in ("long", "short"):
                        params["posSide"] = req.position_side
                # 重试一次(不再捕获 51000,失败直接抛出)
                raw = await self._call(
                    lambda: self._ccxt.create_order(
                        symbol=req.symbol,
                        type=req.order_type.value,
                        side=req.side.value,
                        amount=req.amount,
                        price=price,
                        params=params,
                    )
                )
            return self.parse_order(raw, self._ccxt.id)

    async def _query_okx_position_mode(self) -> bool:
        """查询 OKX 账户当前持仓模式,返回 True=net 模式,False=双向模式。

        2026-07-28 修复:不再尝试**切换**持仓模式(此前 ``set_position_mode``
        在账户有持仓时会失败,且修改账户级设置可能影响其他策略/持仓)。
        改为用 ``private_get_account_config`` 只读查询当前模式。

        OKX posMode 值:
        - ``net_mode``:单向持仓,下单无需 posSide(传了反而报 51000)
        - ``long_short_mode``:双向持仓,下单必须传 posSide(long/short)

        Returns:
            True 表示 net 模式(不传 posSide);False 表示双向模式(需传 posSide)。
            查询失败时默认返回 True(net 模式),避免误传 posSide 导致 51000。
        """
        try:
            config = await self._call(lambda: self._ccxt.private_get_account_config())
            # OKX 原生返回 {"code":"0","data":[{"posMode":"net_mode",...}]}
            # ccxt 已解析,通常返回 data 列表;兼容 dict 与 list 两种形态
            data: Any = config
            if isinstance(config, dict) and "data" in config:
                data = config["data"]
            if isinstance(data, list) and data:
                pos_mode = data[0].get("posMode", "net_mode")
            elif isinstance(data, dict):
                pos_mode = data.get("posMode", "net_mode")
            else:
                pos_mode = "net_mode"
            is_net = pos_mode == "net_mode"
            logger.info("OKX 持仓模式查询: posMode=%s is_net=%s", pos_mode, is_net)
            return is_net
        except ExchangeError as exc:
            logger.warning("OKX 持仓模式查询失败,假设 net 模式(不传 posSide): %s", exc)
            return True

    async def cancel_order(self, exchange: str, symbol: str, order_id: str) -> bool:
        try:
            await self._call(lambda: self._ccxt.cancel_order(order_id, symbol))
            return True
        except ExchangeOrderError as e:
            # 订单不存在 / 已成交 / 已撤销:视为撤单失败,非致命
            logger.warning(
                "撤单失败 exchange=%s symbol=%s order_id=%s err=%s",
                exchange,
                symbol,
                order_id,
                e,
            )
            return False

    async def get_order(self, exchange: str, symbol: str, order_id: str) -> OrderResponse:
        raw = await self._call(lambda: self._ccxt.fetch_order(order_id, symbol))
        return self.parse_order(raw, self._ccxt.id)

    async def get_open_orders(
        self, exchange: str, symbol: str | None = None
    ) -> list[OrderResponse]:
        if symbol:
            raw_list = await self._call(lambda: self._ccxt.fetch_open_orders(symbol))
        else:
            raw_list = await self._call(lambda: self._ccxt.fetch_open_orders())
        return [self.parse_order(r, self._ccxt.id) for r in raw_list]

    async def get_positions(self, exchange: str, trade_type: TradeType) -> list[Position]:
        if trade_type == TradeType.spot:
            # 现货无持仓概念
            return []
        # M9:加锁防止 defaultType 被并发覆盖
        async with self._trade_type_lock:
            self._apply_trade_type(trade_type)
            raw_list = await self._call(lambda: self._ccxt.fetch_positions())
        positions: list[Position] = []
        for r in raw_list:
            positions.append(
                Position(
                    exchange=self._ccxt.id,
                    symbol=r.get("symbol", ""),
                    trade_type=trade_type,
                    side=r.get("side") or "none",
                    amount=float(r.get("contracts") or 0.0),
                    entry_price=float(r["entryPrice"]) if r.get("entryPrice") is not None else None,
                    mark_price=float(r["markPrice"]) if r.get("markPrice") is not None else None,
                    unrealized_pnl=(
                        float(r["unrealizedPnl"]) if r.get("unrealizedPnl") is not None else None
                    ),
                    leverage=float(r["leverage"]) if r.get("leverage") is not None else None,
                    margin=float(r["collateral"]) if r.get("collateral") is not None else None,
                    liquidation_price=(
                        float(r["liquidationPrice"])
                        if r.get("liquidationPrice") is not None
                        else None
                    ),
                )
            )
        return positions

    async def get_balance(self, exchange: str, trade_type: TradeType) -> list[AccountBalance]:
        # M9:加锁防止 defaultType 被并发覆盖
        async with self._trade_type_lock:
            self._apply_trade_type(trade_type)
            raw = await self._call(lambda: self._ccxt.fetch_balance())
        balances: list[AccountBalance] = []
        # ccxt fetch_balance 同时返回 per-asset 字典与聚合的 free/used/total,需过滤
        skip_keys = {"info", "free", "used", "total"}
        for asset, entry in raw.items():
            if asset in skip_keys or not isinstance(entry, dict):
                continue
            free = float(entry.get("free") or 0.0)
            used = float(entry.get("used") or 0.0)
            total = float(entry.get("total") or 0.0)
            if total == 0 and free == 0 and used == 0:
                continue
            balances.append(
                AccountBalance(
                    exchange=self._ccxt.id, asset=asset, free=free, used=used, total=total
                )
            )
        return balances

    async def get_order_by_client_id(
        self, exchange: str, symbol: str, client_order_id: str
    ) -> OrderResponse | None:
        """按 client_order_id 查询订单。

        1) 尝试 ccxt fetch_order 直查(部分交易所支持按 clientOrderId 解析);
        2) 回退扫描未成交订单匹配。
        """
        try:
            raw = await self._call(
                lambda: self._ccxt.fetch_order(
                    client_order_id, symbol, {"clientOrderId": client_order_id}
                )
            )
            if raw:
                return self.parse_order(raw, self._ccxt.id)
        except (ExchangeOrderError, ExchangeNotSupportedError):
            pass
        # 回退:扫描未成交订单
        open_orders = await self.get_open_orders(exchange, symbol)
        for o in open_orders:
            if o.client_order_id == client_order_id:
                return o
        return None

    async def ping(self) -> bool:
        try:
            await self._call(lambda: self._ccxt.fetch_balance())
            return True
        except ExchangeError as e:
            logger.debug("ping 失败 exchange=%s err=%s", self._ccxt.id, e)
            return False

    async def close(self) -> None:
        try:
            await self._ccxt.close()
        except Exception as e:  # noqa: BLE001 - 关闭时吞掉所有异常
            logger.warning("关闭 ccxt 连接异常 exchange=%s err=%s", self._ccxt.id, e)
