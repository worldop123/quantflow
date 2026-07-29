"""跨所账户余额聚合(QF-P1-4 账户余额/持仓总览)。

``BalanceAggregator`` 遍历租户所有已托管 API Key(按 exchange + is_testnet 去重),
通过 ``ConnectionManager`` 获取已认证连接,调用 ``adapter.get_balance`` 拉取
现货 + 合约余额,合并为统一 ``AggregatedBalance`` / ``ExchangeBalanceGroup`` 结构。

USDT 估值:
- 稳定币(USDT/USDC/BUSD/USD/DAI/TUSD/FDUSD)按 1:1 计价;
- 其他币种从 Redis 行情热缓存读取 ``ticker:{exchange}:{ASSET}/USDT`` 的 last 价格;
- 缓存缺失时尝试跨所兜底(任一所缓存的同一交易对);
- 仍缺失则 usdt_value = None(不计入总计,前端显示 "—")。

缓存:聚合结果写 Redis(TTL 15s,与持仓聚合一致),``refresh=True`` 强制实时拉取。
所有余额来自交易所真实 API,绝不 mock。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from common.converters import to_float as _to_float_shared
from common.db import AsyncSessionLocal
from common.models import ApiKey, Exchange
from common.redis_client import get_redis
from execution.connection_manager import get_connection_manager
from execution.exchange_adapter import (
    AccountBalance,
    ExchangeAuthError,
    ExchangeError,
    TradeType,
)

logger = logging.getLogger(__name__)

# 聚合结果 Redis 缓存 key 与 TTL(与持仓聚合一致)
_BALANCE_CACHE_KEY = "balances:agg:{tenant_id}"
_BALANCE_CACHE_TTL_SEC = 15

# M8(2026-07-26):鉴权失败熔断(与 PositionAggregator / GhostPatrol 同款 3/600s 机制)。
# BalanceAggregator 此前缺熔断,无效 key 每 3s 重试刷屏(其他 3 模块有熔断,唯独漏这个)。
# breaker key = (tenant_id, exchange_id, is_testnet);连续 AUTH_FAIL_THRESHOLD 次失败后熔断。
_AUTH_FAIL_THRESHOLD: int = 3
_AUTH_COOLDOWN_SEC: float = 600.0  # 10 分钟

# 稳定币白名单:按 1:1 折算 USDT(不计为持仓,但计入法币估值)
_STABLECOIN_ASSETS = {
    "USDT", "USDC", "BUSD", "USD", "DAI", "TUSD", "FDUSD",
    "USDS", "SUSDS", "USDP", "GUSD", "PAX",
}


def _to_float(v: Any) -> float:
    # 2026-07-26 DRY:统一走 common.converters.to_float(原逻辑等价:None/异常→0.0)
    result = _to_float_shared(v, default=0.0)
    return result if result is not None else 0.0


@dataclass
class AggregatedBalance:
    """单币种在某交易所的余额条目。"""

    exchange: str
    is_testnet: bool
    asset: str
    free: float
    used: float
    total: float
    # USDT 估值(基于 Redis 行情缓存);缓存缺失为 None
    usdt_value: float | None = None
    # 估值用的价格(1.0 表示稳定币或本身即 USDT);None 表示未取到价格
    price: float | None = None
    # 来源账户类型:spot / futures / options
    account_type: str = "spot"


@dataclass
class ExchangeBalanceGroup:
    """某交易所(含 testnet / mainnet)的余额汇总。"""

    exchange: str
    is_testnet: bool
    balances: list[AggregatedBalance] = field(default_factory=list)
    # 该交易所下所有币种 USDT 估值之和(跳过 usdt_value=None 的币种)
    total_usdt_value: float = 0.0
    # 拉取是否出错(连接失败 / 鉴权失败 等);error 非空时 balances 可能为空
    error: str | None = None


@dataclass
class AssetTotal:
    """跨所同币种聚合汇总。"""

    asset: str
    total_free: float
    total_used: float
    total_amount: float
    # 跨所合并后的 USDT 估值(取首个有效价格 × 总量)
    usdt_value: float | None = None
    price: float | None = None
    # 出现在几个交易所
    exchange_count: int = 0


@dataclass
class BalancesSnapshot:
    """跨所余额聚合快照。"""

    tenant_id: str
    timestamp: str
    exchanges: list[ExchangeBalanceGroup]
    assets: list[AssetTotal]
    # 全部交易所 USDT 估值总计
    total_usdt_value: float
    # 缓存命中标记(供前端显示"数据来自缓存,N 秒前刷新")
    cached: bool = False


class BalanceAggregator:
    """跨所账户余额聚合器(无内部状态,可直接实例化)。"""

    def __init__(self) -> None:
        self._cm = get_connection_manager()
        # M8:鉴权失败熔断状态(与 PositionAggregator 同款)。
        # key = (tenant_id, exchange_id, is_testnet);value = (连续失败次数, 熔断到期时间戳, 0|1)
        self._auth_fails: dict[tuple[str, str, bool], tuple[int, float, int]] = {}

    # ---- M8:鉴权熔断(与 PositionAggregator / GhostPatrol 同款 3/600s)----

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
        if fails >= _AUTH_FAIL_THRESHOLD:
            cooldown_until = time.monotonic() + _AUTH_COOLDOWN_SEC
            self._auth_fails[key] = (fails, cooldown_until, 1)
            logger.warning(
                "余额聚合鉴权熔断 %s/%s/testnet=%s:连续 %d 次失败,熔断 %.0f 秒。详情:%s",
                key[0], key[1], key[2], fails, _AUTH_COOLDOWN_SEC, detail,
            )
        else:
            self._auth_fails[key] = (fails, 0.0, 0)
            logger.info(
                "余额聚合鉴权失败(计数 %d/%d) %s/%s/testnet=%s: %s",
                fails, _AUTH_FAIL_THRESHOLD, key[0], key[1], key[2], detail,
            )

    # ---- ApiKey 枚举(与 PositionAggregator 一致)----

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

    # ---- 单所拉取 ----

    async def _fetch_exchange_balances(
        self,
        tenant_id: uuid.UUID,
        exchange: Exchange,
        is_testnet: bool,
    ) -> ExchangeBalanceGroup:
        """拉取某交易所的现货 + 合约余额,合并为 ``ExchangeBalanceGroup``。"""
        exchange_id = exchange.value
        group = ExchangeBalanceGroup(exchange=exchange_id, is_testnet=is_testnet)

        # M8:熔断检查 —— 熔断窗口内跳过该交易所,避免无效 key 每 3s 刷屏
        auth_key = (str(tenant_id), exchange_id, is_testnet)
        if self._is_circuit_open(auth_key):
            group.error = "鉴权熔断中(跳过)"
            logger.debug(
                "余额聚合熔断跳过 tenant=%s exchange=%s testnet=%s",
                tenant_id, exchange_id, is_testnet,
            )
            return group

        try:
            conn = await self._cm.get_connection(tenant_id, exchange, is_testnet)
        except ExchangeAuthError as exc:
            # M8:鉴权失败计入熔断
            self._record_auth_failure(auth_key, str(exc))
            group.error = "鉴权失败(已计入熔断)"
            logger.warning(
                "聚合余额鉴权失败 tenant=%s exchange=%s: %s",
                tenant_id, exchange_id, exc,
            )
            return group
        except ExchangeError as exc:
            group.error = f"连接失败: {exc}"
            logger.warning(
                "聚合余额获取连接失败 tenant=%s exchange=%s: %s",
                tenant_id, exchange_id, exc,
            )
            return group
        except Exception as exc:  # noqa: BLE001 - KMS 解密 / DB 异常等
            group.error = f"连接异常: {exc}"
            logger.warning(
                "聚合余额连接异常 tenant=%s exchange=%s: %s",
                tenant_id, exchange_id, exc,
            )
            return group

        # 现货 + 合约余额并发拉取(任一失败不影响另一个)
        spot_task = self._safe_get_balance(conn.adapter, exchange_id, TradeType.spot)
        futures_task = self._safe_get_balance(conn.adapter, exchange_id, TradeType.futures)
        try:
            spot_balances, futures_balances = await asyncio.gather(
                spot_task, futures_task
            )
        except ExchangeAuthError as exc:
            # M8:get_balance 阶段鉴权失败(连接已建立但调 API 时 401)—— 计入熔断
            self._record_auth_failure(auth_key, str(exc))
            group.error = "鉴权失败(已计入熔断)"
            logger.warning(
                "聚合余额 get_balance 鉴权失败 tenant=%s exchange=%s: %s",
                tenant_id, exchange_id, exc,
            )
            return group
        except ExchangeError as exc:
            group.error = f"拉取余额失败: {exc}"
            logger.warning(
                "聚合余额拉取失败 tenant=%s exchange=%s: %s",
                tenant_id, exchange_id, exc,
            )
            return group

        # 合并:同一币种在 spot 与 futures 可能都存在,保留分开记录(便于追溯)
        for b in spot_balances:
            if b.total <= 0:
                continue
            price = await self._fetch_asset_price(exchange_id, b.asset)
            usdt_value = self._calc_usdt_value(b.total, b.asset, price)
            group.balances.append(
                AggregatedBalance(
                    exchange=exchange_id,
                    is_testnet=is_testnet,
                    asset=b.asset,
                    free=_to_float(b.free),
                    used=_to_float(b.used),
                    total=_to_float(b.total),
                    usdt_value=usdt_value,
                    price=price,
                    account_type="spot",
                )
            )
        for b in futures_balances:
            if b.total <= 0:
                continue
            price = await self._fetch_asset_price(exchange_id, b.asset)
            usdt_value = self._calc_usdt_value(b.total, b.asset, price)
            group.balances.append(
                AggregatedBalance(
                    exchange=exchange_id,
                    is_testnet=is_testnet,
                    asset=b.asset,
                    free=_to_float(b.free),
                    used=_to_float(b.used),
                    total=_to_float(b.total),
                    usdt_value=usdt_value,
                    price=price,
                    account_type="futures",
                )
            )

        # 该交易所 USDT 估值合计(跳过 usdt_value=None)
        group.total_usdt_value = sum(
            b.usdt_value for b in group.balances if b.usdt_value is not None
        )
        return group

    async def _safe_get_balance(
        self,
        adapter: Any,
        exchange_id: str,
        trade_type: TradeType,
    ) -> list[AccountBalance]:
        """安全拉取余额:失败返回空列表(不影响其他交易所)。

        M8:``ExchangeAuthError`` 不在此处捕获(由 ``_fetch_exchange_balances``
        的 ``get_connection`` 统一计入熔断),此处仅做降级返回空列表。
        """
        try:
            return await adapter.get_balance(exchange_id, trade_type)
        except ExchangeAuthError:
            # M8:鉴权失败向上传播,由调用方 _fetch_exchange_balances 计入熔断
            raise
        except ExchangeError as exc:
            logger.debug(
                "拉取余额失败 exchange=%s trade_type=%s: %s",
                exchange_id, trade_type.value, exc,
            )
            return []
        except Exception as exc:  # noqa: BLE001
            logger.debug(
                "拉取余额异常 exchange=%s trade_type=%s: %s",
                exchange_id, trade_type.value, exc,
            )
            return []

    # ---- 价格查询 ----

    async def _fetch_asset_price(
        self, exchange: str, asset: str
    ) -> float | None:
        """从 Redis 行情热缓存读取 asset 对 USDT 的最新价。

        策略:
        1. 稳定币直接返回 1.0;
        2. 先查 ``ticker:{exchange}:{ASSET}/USDT``;
        3. 跨所兜底:遍历已知交易所列表查同一交易对;
        4. 仍无返回 None(估值留空)。
        """
        asset_upper = asset.upper()
        if asset_upper in _STABLECOIN_ASSETS:
            return 1.0

        symbol = f"{asset_upper}/USDT"
        # 1) 本所缓存
        price = await self._read_ticker_price(exchange, symbol)
        if price is not None:
            return price

        # 2) 跨所兜底(常见:本所无该交易对但其他所有)
        for fallback_exchange in ("binance", "okx", "bybit", "gate", "bitget"):
            if fallback_exchange == exchange:
                continue
            price = await self._read_ticker_price(fallback_exchange, symbol)
            if price is not None:
                return price
        return None

    async def _read_ticker_price(
        self, exchange: str, symbol: str
    ) -> float | None:
        """读 Redis ticker 缓存的 last 价格;无缓存返回 None。"""
        try:
            redis = get_redis()
            raw = await redis.get(f"ticker:{exchange}:{symbol}")
        except Exception:  # noqa: BLE001
            return None
        if not raw:
            return None
        try:
            data = json.loads(raw)
            last = data.get("last")
            return float(last) if last is not None else None
        except (ValueError, TypeError):
            return None

    def _calc_usdt_value(
        self, amount: float, asset: str, price: float | None
    ) -> float | None:
        """计算 USDT 估值;无价格返回 None。"""
        if price is None:
            return None
        return amount * price

    # ---- 主聚合 ----

    async def aggregate(self, tenant_id: uuid.UUID) -> BalancesSnapshot:
        """聚合租户全部交易所账户的真实余额。"""
        accounts = await self._list_exchange_accounts(tenant_id)

        # 并发拉取所有交易所(每个交易所内部 spot+futures 已并发)
        tasks = [
            self._fetch_exchange_balances(tenant_id, ex, is_testnet)
            for ex, is_testnet in accounts
        ]
        groups = await asyncio.gather(*tasks) if tasks else []

        # 按币种聚合跨所汇总
        asset_map: dict[str, AssetTotal] = {}
        for group in groups:
            seen_assets: set[str] = set()
            for b in group.balances:
                asset = b.asset.upper()
                if asset not in asset_map:
                    asset_map[asset] = AssetTotal(
                        asset=asset,
                        total_free=0.0,
                        total_used=0.0,
                        total_amount=0.0,
                        usdt_value=None,
                        price=None,
                        exchange_count=0,
                    )
                at = asset_map[asset]
                at.total_free += b.free
                at.total_used += b.used
                at.total_amount += b.total
                # 取首个有效价格作为跨所统一价格
                if at.price is None and b.price is not None:
                    at.price = b.price
                if asset not in seen_assets:
                    at.exchange_count += 1
                    seen_assets.add(asset)

        # 汇总每个币种的 USDT 估值(价格 × 跨所总量)
        for at in asset_map.values():
            if at.price is not None:
                at.usdt_value = at.total_amount * at.price

        # 全局 USDT 估值总计
        total_usdt = sum(
            at.usdt_value for at in asset_map.values() if at.usdt_value is not None
        )

        snapshot = BalancesSnapshot(
            tenant_id=str(tenant_id),
            timestamp=datetime.now(tz=timezone.utc).isoformat(),
            exchanges=list(groups),
            assets=list(asset_map.values()),
            total_usdt_value=total_usdt,
            cached=False,
        )

        # 写缓存
        await self._cache(tenant_id, snapshot)
        return snapshot

    # ---- 缓存 ----

    async def _cache(
        self, tenant_id: uuid.UUID, snapshot: BalancesSnapshot
    ) -> None:
        """写 Redis 热数据缓存。"""
        try:
            redis = get_redis()
            payload = json.dumps(self._snapshot_to_dict(snapshot), default=str)
            await redis.set(
                _BALANCE_CACHE_KEY.format(tenant_id=tenant_id),
                payload,
                ex=_BALANCE_CACHE_TTL_SEC,
            )
        except Exception as exc:  # noqa: BLE001 - 缓存失败不阻断聚合
            logger.warning("写余额缓存失败 tenant=%s err=%s", tenant_id, exc)

    async def get_cached(
        self, tenant_id: uuid.UUID
    ) -> BalancesSnapshot | None:
        """读取缓存;无缓存返回 None(调用方应回退到 aggregate)。"""
        try:
            redis = get_redis()
            raw = await redis.get(_BALANCE_CACHE_KEY.format(tenant_id=tenant_id))
        except Exception as exc:  # noqa: BLE001
            logger.warning("读余额缓存失败 tenant=%s err=%s", tenant_id, exc)
            return None
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return None
        return self._snapshot_from_dict(data)

    def _snapshot_to_dict(self, snapshot: BalancesSnapshot) -> dict[str, Any]:
        """序列化 BalancesSnapshot 为可 JSON 化的 dict。"""
        return {
            "tenant_id": snapshot.tenant_id,
            "timestamp": snapshot.timestamp,
            "total_usdt_value": snapshot.total_usdt_value,
            "cached": True,
            "exchanges": [
                {
                    "exchange": g.exchange,
                    "is_testnet": g.is_testnet,
                    "total_usdt_value": g.total_usdt_value,
                    "error": g.error,
                    "balances": [asdict(b) for b in g.balances],
                }
                for g in snapshot.exchanges
            ],
            "assets": [asdict(a) for a in snapshot.assets],
        }

    def _snapshot_from_dict(self, data: dict[str, Any]) -> BalancesSnapshot:
        """反序列化 BalancesSnapshot(从 Redis 缓存读回)。"""
        exchanges: list[ExchangeBalanceGroup] = []
        for gd in data.get("exchanges", []):
            balances = [
                AggregatedBalance(
                    exchange=b["exchange"],
                    is_testnet=b["is_testnet"],
                    asset=b["asset"],
                    free=b["free"],
                    used=b["used"],
                    total=b["total"],
                    usdt_value=b.get("usdt_value"),
                    price=b.get("price"),
                    account_type=b.get("account_type", "spot"),
                )
                for b in gd.get("balances", [])
            ]
            exchanges.append(
                ExchangeBalanceGroup(
                    exchange=gd["exchange"],
                    is_testnet=gd["is_testnet"],
                    balances=balances,
                    total_usdt_value=gd.get("total_usdt_value", 0.0),
                    error=gd.get("error"),
                )
            )
        assets = [
            AssetTotal(
                asset=a["asset"],
                total_free=a["total_free"],
                total_used=a["total_used"],
                total_amount=a["total_amount"],
                usdt_value=a.get("usdt_value"),
                price=a.get("price"),
                exchange_count=a.get("exchange_count", 0),
            )
            for a in data.get("assets", [])
        ]
        return BalancesSnapshot(
            tenant_id=data["tenant_id"],
            timestamp=data["timestamp"],
            exchanges=exchanges,
            assets=assets,
            total_usdt_value=data.get("total_usdt_value", 0.0),
            cached=True,
        )


__all__ = [
    "AggregatedBalance",
    "AssetTotal",
    "BalanceAggregator",
    "BalancesSnapshot",
    "ExchangeBalanceGroup",
]
