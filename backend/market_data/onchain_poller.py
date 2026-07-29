"""链上数据全量持久化采集器(2026-07-25 集成)。

**核心思路**:周期性调用 ``common.onchain.get_onchain_metrics`` +
``get_whale_transfers`` 拉取链上数据,upsert 到 ``onchain_snapshots`` 与
``whale_transfers`` 表,供前端链上数据页面 + AI 决策上下文(``build_context``)消费。

**数据源**:
- ``common.onchain.get_onchain_metrics``(web3.py 直连以太坊 / BSC / Polygon / Arbitrum)
- ``common.onchain.get_whale_transfers``(鲸鱼转账扫描,当前为占位实现)
- 未来可接入 Glassnode / Santiment / Etherscan API(需 Key)

**职责**:
1. 周期性(默认 5min)拉取主流币种的链上指标;
2. 归一化为 ``OnChainSnapshot`` 结构 upsert;
3. 鲸鱼转账单独落 ``whale_transfers`` 表(去重);
4. web3 不可用时降级返回空,不阻断主链路。

**不依赖租户 API Key**:链上数据是公共链上状态,系统级共享(无 tenant_id)。
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.dialects.postgresql import insert as pg_insert

from common.db import AsyncSessionLocal
from common.models import OnChainSnapshot, WhaleTransfer
from common.onchain import get_onchain_metrics, get_whale_transfers

logger = logging.getLogger(__name__)


def _coerce_timestamp(value: Any) -> datetime:
    """把鲸鱼转账 timestamp 字段转为带时区的 datetime。

    ``common.onchain.get_whale_transfers`` 返回的 timestamp 有三种来源:
    1. Etherscan API:字符串/整数 unix 秒(如 1784995583);
    2. web3.py ``_block_timestamp``:整数 unix 秒(如 1784995583);
    3. 解析失败:None。

    DB 的 ``whale_transfers.timestamp`` 字段是 ``TIMESTAMP WITH TIME ZONE``,
    asyncpg 不接受 int,必须转 datetime。
    """
    if value is None:
        return datetime.now(tz=timezone.utc)
    if isinstance(value, datetime):
        # 已是 datetime;补时区(若有 naive 时间则假设 UTC)
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return datetime.now(tz=timezone.utc)
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return datetime.now(tz=timezone.utc)
        # 优先尝试 unix 秒(纯数字)
        if s.isdigit():
            try:
                return datetime.fromtimestamp(int(s), tz=timezone.utc)
            except (OverflowError, OSError, ValueError):
                pass
        # 其次 ISO 8601
        try:
            return datetime.fromisoformat(s.replace("Z", "+00:00"))
        except (ValueError, TypeError):
            pass
    return datetime.now(tz=timezone.utc)


# 默认拉取间隔(秒):5 分钟(链上数据变化相对慢)
_DEFAULT_POLL_INTERVAL_SEC = 300.0

# 2026-07-25 修复:并发采集上限。此前 11 组 (symbol, chain) 串行执行,单组耗时
# 10-25 秒(同步 web3 调用),总耗时 110-275 秒。现:
# 1. web3 调用已用 asyncio.to_thread 包装(见 common/onchain.py),不阻塞事件循环;
# 2. 11 组用 Semaphore(3) 并发执行,总耗时降到 max(单组耗时) × ceil(11/3) ≈ 4 × 单组,
#    且在线程池里跑,事件循环完全释放给 HTTP 请求与其它协程。
_MAX_CONCURRENT_FETCHES = 3

# 监控的币种 -> 链映射(主流币种跨多链)
_SYMBOL_CHAINS: list[tuple[str, str]] = [
    ("ETH", "ethereum"),
    ("ETH", "arbitrum"),
    ("ETH", "polygon"),
    ("USDT", "ethereum"),
    ("USDT", "bsc"),
    ("USDT", "tron"),  # 注:tron 暂不在 _DEFAULT_RPCS,会降级返回空
    ("BTC", "ethereum"),  # WBTC
    ("BNB", "bsc"),
    ("MATIC", "polygon"),
    ("ARB", "arbitrum"),
    ("OP", "ethereum"),  # Optimism 在以太坊 L1 的代理合约
]


async def _fetch_and_persist_symbol_chain(
    symbol: str, chain: str
) -> dict[str, Any]:
    """拉取单个 symbol+chain 的链上指标 + 鲸鱼转账,落库。

    返回统计 dict(count_metrics=1 / count_whales=N)。
    """
    # 1) 链上指标
    metrics = await get_onchain_metrics(symbol, chain=chain)
    count_metrics = 0
    if metrics and metrics.get("block_number") is not None:
        snapshot = OnChainSnapshot(
            chain=chain,
            symbol=symbol,
            block_number=metrics.get("block_number"),
            gas_price_gwei=metrics.get("gas_price_gwei"),
            tx_count_estimate=metrics.get("tx_count_estimate"),
            active_addresses=metrics.get("active_addresses"),
            whale_transfer_count=0,  # 下方填入
            whale_net_flow_usd=None,
            raw=metrics,
        )
        async with AsyncSessionLocal() as session:
            try:
                session.add(snapshot)
                await session.commit()
                count_metrics = 1
            except Exception as exc:  # noqa: BLE001
                await session.rollback()
                logger.debug(
                    "[onchain] %s/%s 指标入库失败: %s", chain, symbol, exc
                )
    else:
        logger.debug(
            "[onchain] %s/%s 指标未获取(web3 不可用或无 RPC)", chain, symbol
        )

    # 2) 鲸鱼转账(当前 get_whale_transfers 为占位实现,返回空列表)
    whales = await get_whale_transfers(symbol, chain=chain)
    count_whales = 0
    if whales:
        async with AsyncSessionLocal() as session:
            for w in whales:
                tx_hash = w.get("tx_hash") or ""
                if not tx_hash:
                    continue
                stmt = pg_insert(WhaleTransfer).values(
                    chain=chain,
                    symbol=symbol,
                    tx_hash=tx_hash,
                    from_addr=w.get("from"),
                    to_addr=w.get("to"),
                    value=float(w.get("value") or 0.0),
                    value_usd=float(w.get("value_usd") or 0.0),
                    block_number=w.get("block_number"),
                    # timestamp 兼容 int(unix 秒)/datetime/None:
                    # onchain.py 返回 unix 秒(int),DB 字段是 TIMESTAMP WITH TIME ZONE,
                    # 必须转 datetime,否则 asyncpg 报 "expected datetime, got int"。
                    timestamp=_coerce_timestamp(w.get("timestamp")),
                )
                stmt = stmt.on_conflict_do_update(
                    constraint="uq_whale_chain_tx",
                    set_={
                        "value": stmt.excluded.value,
                        "value_usd": stmt.excluded.value_usd,
                        "from_addr": stmt.excluded.from_addr,
                        "to_addr": stmt.excluded.to_addr,
                    },
                )
                try:
                    await session.execute(stmt)
                    count_whales += 1
                except Exception as exc:  # noqa: BLE001
                    logger.debug("[onchain] 鲸鱼转账入库失败 %s: %s", tx_hash, exc)
            try:
                await session.commit()
            except Exception as exc:  # noqa: BLE001
                await session.rollback()
                logger.warning("[onchain] 鲸鱼转账批量提交失败: %s", exc)

    return {
        "symbol": symbol,
        "chain": chain,
        "count_metrics": count_metrics,
        "count_whales": count_whales,
    }


class OnChainPoller:
    """链上数据全量持久化采集器。

    周期性拉取主流币种跨链的链上指标 + 鲸鱼转账,upsert 到 DB。
    web3 不可用时降级为空,不阻断主链路。
    """

    def __init__(
        self,
        poll_interval_sec: float | None = None,
        symbol_chains: list[tuple[str, str]] | None = None,
    ) -> None:
        self._poll_interval = poll_interval_sec or _DEFAULT_POLL_INTERVAL_SEC
        self._symbol_chains = symbol_chains or list(_SYMBOL_CHAINS)
        self._task: asyncio.Task[None] | None = None
        self._running = False
        self._last_count = 0
        self._last_error: str | None = None
        self._last_run_at: datetime | None = None

    async def start(self) -> None:
        """启动后台采集 task。"""
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._poll_loop(), name="onchain-poller")
        logger.info(
            "[onchain] OnChainPoller 已启动,poll_interval=%.0fs,监控 %d 个 symbol+chain 组合",
            self._poll_interval,
            len(self._symbol_chains),
        )

    async def stop(self) -> None:
        """停止采集 task。"""
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None
        logger.info("[onchain] OnChainPoller 已停止")

    async def _poll_loop(self) -> None:
        """主循环:周期拉取链上数据 + 入库。"""
        while self._running:
            try:
                # 2026-07-25 修复:11 组 (symbol, chain) 并发采集(Semaphore 限并发),
                # 替代此前的串行 for 循环。web3 同步调用已在线程池里跑,这里并发调度
                # 让总耗时从 11×单组 降到 ceil(11/3)×单组。
                sem = asyncio.Semaphore(_MAX_CONCURRENT_FETCHES)

                async def _run_one(sym: str, ch: str) -> int:
                    async with sem:
                        if not self._running:
                            return 0
                        try:
                            result = await _fetch_and_persist_symbol_chain(sym, ch)
                            return result["count_metrics"] + result["count_whales"]
                        except Exception as exc:  # noqa: BLE001 - 单 symbol 失败不影响其他
                            logger.debug(
                                "[onchain] %s/%s 拉取失败: %s", ch, sym, exc
                            )
                            return 0

                results = await asyncio.gather(
                    *(_run_one(sym, ch) for sym, ch in self._symbol_chains),
                    return_exceptions=False,
                )
                total = sum(results)
                self._last_count = total
                self._last_error = None
                self._last_run_at = datetime.now(tz=timezone.utc)
                logger.info(
                    "[onchain] 采集完成:监控 %d 组,入库 %d 条",
                    len(self._symbol_chains),
                    total,
                )
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001
                self._last_error = str(exc)
                logger.warning("[onchain] 采集异常(下轮重试): %s", exc)

            try:
                await asyncio.sleep(self._poll_interval)
            except asyncio.CancelledError:
                break

    def status(self) -> dict[str, Any]:
        """返回采集器运行状态。"""
        return {
            "running": self._running,
            "poll_interval_sec": self._poll_interval,
            "symbol_chains_count": len(self._symbol_chains),
            "last_count": self._last_count,
            "last_error": self._last_error,
            "last_run_at": self._last_run_at.isoformat()
            if self._last_run_at
            else None,
        }


# 单例
_onchain_poller: OnChainPoller | None = None


def get_onchain_poller() -> OnChainPoller:
    """获取 OnChainPoller 单例(惰性创建)。"""
    global _onchain_poller
    if _onchain_poller is None:
        _onchain_poller = OnChainPoller()
    return _onchain_poller


__all__ = ["OnChainPoller", "get_onchain_poller"]
