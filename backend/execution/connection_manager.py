"""交易所连接管理:ccxt 实例池、健康检查、按租户复用连接。

同一租户 + 交易所 + testnet 维度复用同一 ccxt 实例(线程 / 协程安全)。
API Key 明文仅在内存中短暂存在(从 KMS 解密后注入 ccxt 配置),绝不落盘 / 入日志。
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import ccxt.async_support as ccxt
from sqlalchemy import select

from common.ccxt_proxy import apply_proxy
from common.db import AsyncSessionLocal
from common.models import ApiKey, Exchange
from execution.exchange_adapter import (
    CCXTAdapter,
    DEFAULT_MAX_RETRIES,
    DEFAULT_TIMEOUT_SECONDS,
    ExchangeAdapter,
    ExchangeError,
)
from saas.kms import decrypt_api_key

logger = logging.getLogger(__name__)

# 连接配置
DEFAULT_TIMEOUT_MS: int = 15000
DEFAULT_RETRIES: int = DEFAULT_MAX_RETRIES
# 健康检查后台任务间隔(秒)
HEALTH_CHECK_INTERVAL_SECONDS: int = 60

# 2026-07-25 STAB:健康检查鉴权熔断(与 PositionAggregator/GhostPatrol 同款逻辑)。
# 此前 _health_loop 每 60s 无脑 ping 所有连接,无效 key 永远重试产生 "连接健康检查失败"
# 噪声日志 + 浪费 ccxt 连接资源(与 PositionAggregator/GhostPatrol 各自独立计数,不共享状态)。
# 现连续 HEALTH_AUTH_FAIL_THRESHOLD 次失败后熔断 HEALTH_AUTH_COOLDOWN_SEC 秒,
# 期间跳过 ping,到期自动放行重试一次。breaker key=api_key_id(UUID 全局唯一标识无效 key)。
HEALTH_AUTH_FAIL_THRESHOLD: int = 3
HEALTH_AUTH_COOLDOWN_SEC: float = 600.0  # 10 分钟(与其他模块对齐)


@dataclass
class ExchangeConnection:
    """一个租户在某交易所(testnet / mainnet)上的活跃连接。"""

    exchange_id: str
    adapter: ExchangeAdapter
    is_testnet: bool
    api_key_id: uuid.UUID
    last_health_check: datetime = field(
        default_factory=lambda: datetime.now(tz=timezone.utc)
    )
    is_healthy: bool = True


class ConnectionManager:
    """全局连接管理单例。

    - 连接池:按 (tenant_id, exchange_id, is_testnet) 复用 ccxt 实例;
    - 健康检查:后台任务定期 ping 所有活跃连接,标记不健康连接,
      下次 ``get_connection`` 自动重建;
    - 生命周期:应用关闭时调用 ``close_all`` 释放所有 ccxt 连接。
    """

    _instance: ConnectionManager | None = None

    def __init__(self) -> None:
        # key: (tenant_id, exchange_id, is_testnet, api_key_id)
        # 2026-07-26 BUG:此前注解为 3-tuple,但 L152 实际 key 是 4-tuple
        # (2026-07-25 新增 api_key_id 维度后未同步更新注解),导致类型检查失败。
        self._connections: dict[
            tuple[uuid.UUID, str, bool, uuid.UUID | None], ExchangeConnection
        ] = {}
        self._locks: dict[
            tuple[uuid.UUID, str, bool, uuid.UUID | None], asyncio.Lock
        ] = {}
        self._global_lock = asyncio.Lock()
        self._health_task: asyncio.Task[None] | None = None
        self._closed: bool = False
        # 2026-07-25 STAB:健康检查熔断状态。key = api_key_id;value = (连续失败次数, 熔断到期时间戳, 0|1)
        # 第 3 元素:0=计数中,1=已熔断。到期后清除条目自动放行。
        self._auth_fails: dict[uuid.UUID, tuple[int, float, int]] = {}

    # ---- 健康检查熔断 ----

    def _is_health_circuit_open(self, api_key_id: uuid.UUID) -> bool:
        """检查该 api_key_id 是否在熔断窗口内。"""
        state = self._auth_fails.get(api_key_id)
        if state is None:
            return False
        fails, cooldown_until, circuit = state
        if circuit == 1:
            if time.monotonic() < cooldown_until:
                return True
            # 熔断到期,清除状态准备重试一次
            self._auth_fails.pop(api_key_id, None)
        return False

    def _record_health_failure(
        self, api_key_id: uuid.UUID, exchange_id: str, is_testnet: bool
    ) -> None:
        """记录一次健康检查失败,达到阈值后熔断该 api_key_id。"""
        prev = self._auth_fails.get(api_key_id)
        fails = (prev[0] if prev else 0) + 1
        if fails >= HEALTH_AUTH_FAIL_THRESHOLD:
            cooldown_until = time.monotonic() + HEALTH_AUTH_COOLDOWN_SEC
            self._auth_fails[api_key_id] = (fails, cooldown_until, 1)
            logger.warning(
                "连接健康检查熔断 exchange=%s testnet=%s api_key_id=%s:连续 %d 次失败,"
                "熔断 %.0f 秒(期间跳过 ping,到期自动放行重试一次)。",
                exchange_id, is_testnet, api_key_id, fails, HEALTH_AUTH_COOLDOWN_SEC,
            )
        else:
            self._auth_fails[api_key_id] = (fails, 0.0, 0)
            logger.warning(
                "连接健康检查失败 exchange=%s testnet=%s api_key_id=%s(计数 %d/%d)",
                exchange_id, is_testnet, api_key_id, fails, HEALTH_AUTH_FAIL_THRESHOLD,
            )

    @classmethod
    def get_instance(cls) -> ConnectionManager:
        """返回(惰性创建)全局单例。"""
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        """重置单例(主要用于测试 / 应用重启)。"""
        cls._instance = None

    # ---- 连接获取 ----

    async def get_connection(
        self,
        tenant_id: uuid.UUID,
        exchange: Exchange,
        is_testnet: bool,
        api_key_id: uuid.UUID | None = None,
    ) -> ExchangeConnection:
        """获取(或创建并复用)指定租户 + 交易所 + 网络的连接。

        已存在且健康的连接直接复用;不健康则关闭旧实例并重建。

        2026-07-25 新增 ``api_key_id``:若提供,则按该 Key id 查 ApiKey 表(而非
        按 tenant+exchange+testnet 取最新),实现"用户指定用哪把 Key 下单"。
        连接缓存 key 也包含 ``api_key_id``,确保不同 Key 的连接隔离。
        """
        exchange_id = exchange.value
        # 缓存 key 含 api_key_id,确保不同 Key 的连接互不串用
        key = (tenant_id, exchange_id, is_testnet, api_key_id)

        # 快路径:已有健康连接
        conn = self._connections.get(key)
        if conn is not None and conn.is_healthy:
            return conn

        # 加锁创建 / 重连(同一 key 串行,避免重复建连)
        lock = await self._get_lock(key)
        async with lock:
            conn = self._connections.get(key)
            if conn is not None and conn.is_healthy:
                return conn
            # 旧连接不健康,先关闭
            if conn is not None:
                await self._close_connection(conn)
            conn = await self._create_connection(
                tenant_id, exchange_id, is_testnet, api_key_id
            )
            self._connections[key] = conn
            self._start_health_task()
            return conn

    async def _get_lock(
        self, key: tuple[uuid.UUID, str, bool, uuid.UUID | None]
    ) -> asyncio.Lock:
        async with self._global_lock:
            lock = self._locks.get(key)
            if lock is None:
                lock = asyncio.Lock()
                self._locks[key] = lock
            return lock

    async def _create_connection(
        self,
        tenant_id: uuid.UUID,
        exchange_id: str,
        is_testnet: bool,
        api_key_id: uuid.UUID | None = None,
    ) -> ExchangeConnection:
        """从 ApiKey 表读取该租户该交易所的 key,解密后创建 ccxt 实例。

        2026-07-25:``api_key_id`` 非空时按 id 精确查 Key(实现用户指定 Key);
        为空时回退旧版行为(按 tenant+exchange+testnet 取最新)。
        """
        async with AsyncSessionLocal() as session:
            if api_key_id is not None:
                # 按指定 id 查(仍带 tenant_id 防御,避免跨租户串用)
                result = await session.execute(
                    select(ApiKey)
                    .where(
                        ApiKey.id == api_key_id,
                        ApiKey.tenant_id == tenant_id,
                    )
                    .limit(1)
                )
            else:
                # 旧版行为:按 tenant+exchange+testnet 取最新
                result = await session.execute(
                    select(ApiKey)
                    .where(
                        ApiKey.tenant_id == tenant_id,
                        ApiKey.exchange == Exchange(exchange_id),
                        ApiKey.is_testnet == is_testnet,
                    )
                    .order_by(ApiKey.created_at.desc())
                    .limit(1)
                )
            api_key = result.scalar_one_or_none()

        if api_key is None:
            if api_key_id is not None:
                raise ExchangeError(
                    f"指定的 API Key(id={api_key_id})不存在或不属于本租户"
                )
            raise ExchangeError(
                f"未找到租户 {tenant_id} 在 {exchange_id}(testnet={is_testnet}) 的 API Key"
            )

        # 解密明文(仅内存中存在,不入日志)
        plain_key, plain_secret, plain_passphrase = decrypt_api_key(
            api_key.encrypted_key,
            api_key.encrypted_secret,
            api_key.encrypted_passphrase,
        )
        try:
            ccxt_inst = await self._create_ccxt_instance(
                exchange_id, plain_key, plain_secret, plain_passphrase, is_testnet
            )
        finally:
            # 最佳努力清理明文引用(覆盖局部变量,缩短明文在内存中的残留时间)
            # 注意:ccxt 实例内部仍持有 apiKey/secret(其 API 要求),无法避免;
            # 此处仅清理本作用域的额外引用,使原始字符串对象可被 GC 尽早回收
            plain_key = ""  # noqa: F841
            plain_secret = ""  # noqa: F841
            plain_passphrase = None  # noqa: F841
        adapter = CCXTAdapter(
            ccxt_inst,
            timeout=DEFAULT_TIMEOUT_SECONDS,
            max_retries=DEFAULT_RETRIES,
        )
        return ExchangeConnection(
            exchange_id=exchange_id,
            adapter=adapter,
            is_testnet=is_testnet,
            api_key_id=api_key.id,
        )

    async def _create_ccxt_instance(
        self,
        exchange_id: str,
        key: str,
        secret: str,
        passphrase: str | None,
        is_testnet: bool,
    ) -> ccxt.Exchange:
        """创建 ccxt 异步实例,配置 testnet / 超时 / 限速。

        2026-07-26:改为 async 以支持 ``apply_proxy`` 内部的 TCP 探活(检测 VPN 是否启动)。
        """
        exchange_class = getattr(ccxt, exchange_id, None)
        if exchange_class is None:
            raise ExchangeError(f"ccxt 不支持的交易所: {exchange_id}")

        config: dict[str, Any] = {
            "apiKey": key,
            "secret": secret,
            "enableRateLimit": True,
            "timeout": DEFAULT_TIMEOUT_MS,
            "options": {},
        }
        if passphrase:
            config["password"] = passphrase
        # 代理配置统一注入(2026-07-25 CLEAN-2 抽取到 common.ccxt_proxy.apply_proxy;
        # 2026-07-26 STAB:apply_proxy 改为 async,内置 TCP 探活 + 不可达自动回退直连):
        # 国内本地开发走 VPN,海外部署留空直连;显式 proxy 优先级高于环境变量;
        # VPN 未启动时探活失败自动跳过代理注入,避免请求全部 ExchangeNetworkError。
        await apply_proxy(config)

        inst = exchange_class(config)

        # 不同交易所 testnet 设置方式不同
        if is_testnet:
            self._enable_testnet(inst, exchange_id)
        return inst

    @staticmethod
    def _enable_testnet(inst: ccxt.Exchange, exchange_id: str) -> None:
        """按交易所差异启用 testnet / sandbox / demo 模式。

        - binance:``enable_demo_trading(True)``。Binance 已弃用期货 sandbox 模式
          (ccxt 会抛 "testnet/sandbox mode is not supported for futures anymore"),
          统一改用 demo.binance.com 模拟盘(现货 + 合约均覆盖)。
          参考: 参考文档库/ccxt-binance-demo-trading.md,来源 ccxt issue #29099。
        - okx:demoTrading 模拟盘,需切换沙箱并附带 ``x-simulated-trading`` 头。
        - 其余(bybit / gate / bitget / deribit 等):``set_sandbox_mode(True)``。
        """
        if exchange_id == "binance":
            # Binance 模拟盘:enable_demo_trading 切到 urls['demo'] 域名
            # (demo-fapi.binance.com / demo-spot),与 set_sandbox_mode 互斥。
            inst.enable_demo_trading(True)
            return
        if exchange_id == "okx":
            # OKX 模拟盘:同一域名,通过请求头标记模拟交易
            inst.set_sandbox_mode(True)
            inst.headers["x-simulated-trading"] = "1"
            return
        # 其余交易所统一走 set_sandbox_mode(ccxt 内部切换到 testnet 域名)
        inst.set_sandbox_mode(True)

    # ---- 全币种发现 ----

    async def discover_all_symbols(
        self, exchange: str, is_testnet: bool = False
    ) -> list[dict]:
        """拉取交易所全部活跃交易对并落库到 Instrument 表。

        ``fetch_markets`` 为公开接口,无需 API Key,故直接创建裸 ccxt 实例
        (不依赖租户 ApiKey)。返回新发现的交易对列表
        (symbol/base/quote/type)。定期调用(如每小时)保持 Instrument 表与交易所同步。
        """
        import json
        from datetime import datetime, timezone

        from common.models import AssetClass, Instrument
        from common.rls import bypass_rls
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        # 公开接口用裸 ccxt 实例(无需租户 ApiKey)
        ccxt_inst = await self._create_ccxt_instance(exchange, "", "", None, is_testnet)
        try:
            markets = await ccxt_inst.fetch_markets()
        finally:
            try:
                await ccxt_inst.close()
            except Exception as e:  # noqa: BLE001
                logger.warning("关闭发现用 ccxt 实例异常 exchange=%s err=%s", exchange, e)

        now = datetime.now(timezone.utc)
        new_symbols: list[dict] = []

        # 2026-07-27 修复:批量 upsert 替代逐行 INSERT。
        # 此前对 ~5000 个 markets 逐行 execute INSERT...ON CONFLICT,全部在单个
        # 事务中,commit 在循环末尾。导致:
        # 1. 5000+ 行锁持续整个循环(10-30s),其他 discover_all_symbols 并发调用
        #    被阻塞 → "idle in transaction" 堆积 → DB 连接池耗尽 → 全系统卡死;
        # 2. 任一行异常会 abort 整个事务,session 泄漏为 idle in transaction。
        # 现改为:先构建 values 列表,分块(500 行/块)批量 ON CONFLICT DO UPDATE,
        # 每块独立 commit,锁持有时间从 10-30s 降至 <1s。
        _BATCH_SIZE = 500
        batch_values: list[dict] = []
        for m in markets:
            if not m.get("active", True):
                continue
            symbol = m.get("symbol", "")
            base = m.get("base", "")
            quote = m.get("quote", "")
            mtype = m.get("type", "spot")
            if not symbol or not base:
                continue
            limits = m.get("limits")
            precision = m.get("precision")
            batch_values.append({
                "exchange": exchange,
                "symbol": symbol,
                "base": base,
                "quote": quote,
                "asset_class": AssetClass.crypto,
                "is_active": True,
                "is_testnet": is_testnet,
                "market_type": mtype,
                "limits_json": json.dumps(limits) if limits else None,
                "precision_json": json.dumps(precision) if precision else None,
                "last_synced_at": now,
            })
            new_symbols.append(
                {"symbol": symbol, "base": base, "quote": quote, "type": mtype}
            )

        # 2026-07-29 v12 修复:fetch_markets 可能返回重复 symbol(同 symbol 不同 type
        # 如 spot/swap),ON CONFLICT DO UPDATE 不允许同一行被影响两次。
        # 现按 (exchange, symbol, is_testnet) 去重,保留最后一个(最完整的)记录。
        _seen: set[tuple[str, str, bool]] = set()
        _deduped: list[dict] = []
        for row in reversed(batch_values):
            key = (row["exchange"], row["symbol"], row["is_testnet"])
            if key not in _seen:
                _seen.add(key)
                _deduped.append(row)
        _deduped.reverse()
        batch_values = _deduped
        # 同步更新 new_symbols(去重)
        _seen_sym: set[str] = set()
        new_symbols = [
            ns for ns in new_symbols
            if ns["symbol"] not in _seen_sym and not _seen_sym.add(ns["symbol"])
        ]

        # 分块批量 upsert,每块独立事务 + commit
        for chunk_start in range(0, len(batch_values), _BATCH_SIZE):
            chunk = batch_values[chunk_start:chunk_start + _BATCH_SIZE]
            async with AsyncSessionLocal() as session:
                await bypass_rls(session)
                try:
                    stmt = pg_insert(Instrument).values(chunk)
                    stmt = stmt.on_conflict_do_update(
                        constraint="uq_instrument_exch_sym_net",
                        set_={
                            "is_active": True,
                            "market_type": stmt.excluded.market_type,
                            "limits_json": stmt.excluded.limits_json,
                            "precision_json": stmt.excluded.precision_json,
                            "last_synced_at": now,
                        },
                    )
                    await session.execute(stmt)
                    await session.commit()
                except Exception:
                    await session.rollback()
                    raise

        logger.info(
            "[connection_manager] %s(testnet=%s)发现并同步 %d 个活跃交易对",
            exchange,
            is_testnet,
            len(new_symbols),
        )
        return new_symbols

    # ---- 健康检查 ----

    async def health_check(self, connection: ExchangeConnection) -> bool:
        """通过 adapter.ping 验证连接可用性,更新 ``is_healthy``。

        2026-07-25 STAB:接入鉴权熔断(与 PositionAggregator/GhostPatrol 同款)。
        此前 _health_loop 每 60s 无脑 ping 所有连接,无效 key 永远重试产生噪声 +
        浪费 ccxt 连接资源。现熔断窗口内直接跳过 ping(返回 is_healthy=False),
        到期自动放行重试一次,成功则清空计数。
        """
        # 熔断窗口内不 ping,直接保持 is_healthy=False(get_connection 会按需重建)
        if self._is_health_circuit_open(connection.api_key_id):
            connection.is_healthy = False
            return False
        ok = await connection.adapter.ping()
        connection.is_healthy = ok
        connection.last_health_check = datetime.now(tz=timezone.utc)
        if not ok:
            # 失败计数,达到阈值后熔断(只输出一行 warning,不再每 60s 刷屏)
            self._record_health_failure(
                connection.api_key_id, connection.exchange_id, connection.is_testnet
            )
        else:
            # 成功则清空失败计数(瞬态网络故障已恢复)
            self._auth_fails.pop(connection.api_key_id, None)
        return ok

    def _start_health_task(self) -> None:
        """惰性启动后台健康检查任务(仅启动一次)。"""
        if self._closed:
            return
        if self._health_task is None or self._health_task.done():
            self._health_task = asyncio.create_task(self._health_loop())

    async def _health_loop(self) -> None:
        """定期检查所有活跃连接;不健康连接标记后由 get_connection 触发重连。"""
        while not self._closed:
            try:
                await asyncio.sleep(HEALTH_CHECK_INTERVAL_SECONDS)
                for conn in list(self._connections.values()):
                    try:
                        await self.health_check(conn)
                    except Exception as e:  # noqa: BLE001 - 单连接异常不应中断循环
                        logger.exception("健康检查异常 exchange=%s err=%s", conn.exchange_id, e)
            except asyncio.CancelledError:
                break
            except Exception as e:  # noqa: BLE001 - 保护后台任务
                logger.exception("健康检查循环异常: %s", e)

    # ---- 生命周期 ----

    async def close_all(self) -> None:
        """关闭所有连接(应用停机时调用)。"""
        self._closed = True
        if self._health_task is not None:
            self._health_task.cancel()
            try:
                await self._health_task
            except asyncio.CancelledError:
                pass
            self._health_task = None
        for conn in list(self._connections.values()):
            await self._close_connection(conn)
        self._connections.clear()
        self._locks.clear()

    async def _close_connection(self, conn: ExchangeConnection) -> None:
        try:
            await conn.adapter.close()
        except Exception as e:  # noqa: BLE001
            logger.warning("关闭连接异常 exchange=%s err=%s", conn.exchange_id, e)


def get_connection_manager() -> ConnectionManager:
    """返回全局 ConnectionManager 单例。"""
    return ConnectionManager.get_instance()


__all__ = [
    "ConnectionManager",
    "ExchangeConnection",
    "get_connection_manager",
]
