"""幽灵持仓巡检与接管(12.4 / 12.5)。

``GhostPatrol`` 定时(默认 60s,可配)巡检所有租户的交易所真实持仓,
与本地 ``Position`` 表比对,覆盖 3 种差异:

1. **未追踪**(交易所真实持仓,本地无):策略 / 外部开仓未同步到本地;
   → 接管:写 Position 表,按 (exchange, symbol) 推断关联交易员,无匹配则
   标记 external(trader_id=None);裸仓(无止盈止损)自动补挂原生条件单,
   不支持原生条件单的所降级本地监控;
2. **已平仓未同步**(本地有 open,交易所无):交易所已平仓但本地未同步;
   → 标记本地 closed,记录已实现盈亏(按最后已知未实现盈亏近似);
3. **数量 / 方向不一致**:本地与交易所都有但 amount / side 不符;
   → 以交易所为准更新本地,记录差异。

所有持仓来自交易所真实 ``fetch_positions``;接管写入与条件单挂单均为真实操作,
绝不 mock。通知事件经 ``notifications.emit_event``(logger 占位)。
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import select

from common.config import settings
from common.db import AsyncSessionLocal
from common.metrics import record_ghost_positions_detected
from common.models import (
    Exchange,
    Position as PositionORM,
    PositionStatus,
    ReconciliationLog,
    Trader,
    TraderStatus,
    TraderTradeType,
)
from execution.connection_manager import get_connection_manager
from execution.exchange_adapter import (
    ExchangeAuthError,
    ExchangeError,
    Position as ExchangePosition,
    TradeType,
)
from notifications import emit_event
from risk.conditional_orders import ConditionalOrderManager
from risk.local_stop_monitor import LocalStopEntry, LocalStopMonitor

logger = logging.getLogger(__name__)

# 默认巡检间隔(秒)—— 从配置读取,默认 30s(原 60s)
DEFAULT_PATROL_INTERVAL_SEC: float = getattr(
    settings, "ghost_patrol_interval_sec", 30.0
)
# 2026-07-28 修复:系统管理持仓(有 trader_id)的宽限期(秒)。
# 用户反馈"明明是自己下单的还检测到幽灵持仓这不是闹嘛" —— 根因:
# 策略高频开平仓(SOL 30-60s 一轮),position_monitor 尚未同步时 ghost_patrol
# 抢跑检测到"交易所已无持仓但本地仍 open",每轮都发 scary 通知。
# 修复:系统管理的持仓在宽限期内跳过(交给 position_monitor / local_stop_monitor
# 同步),仅宽限期后才接管;真正孤儿持仓(无 trader_id,手动在交易所开的)无宽限期立即接管。
GHOST_GRACE_PERIOD_SEC: float = getattr(
    settings, "ghost_patrol_grace_period_sec", 120.0
)
# 2026-07-28 修复:系统管理持仓"交易所无持仓"连续丢失阈值。
# 交易所 API 假阴性可能导致单次巡检"丢失"持仓,需连续多次确认才标记 closed。
# 默认 3 次 @ 30s 巡检 = ~90s,与宽限期 120s 叠加,确保止盈后重开有足够时间同步。
GHOST_MANAGED_MISS_THRESHOLD: int = getattr(
    settings, "ghost_patrol_managed_miss_threshold", 3
)
# 数量比对容差(相对量)
AMOUNT_TOLERANCE: float = 1e-6
# solo-019 S-3(2026-07-26):现货余额 dust 阈值,小于此值视为 0(交易所残留的极小余额)。
# 例:Binance 返回 BTC 总余额 3.75e-09 实际为 dust,本地 Position 行 0.0003 应判为 phantom。
# 与 backend/tools/reconcile_audit.py 的 _DUST_THRESHOLD 保持一致。
SPOT_DUST_THRESHOLD: float = 1e-6
# 稳定币资产表(USD 计价的稳定币不视为持仓资产,与 reconcile_audit._STABLECOIN_ASSETS 一致)
_STABLECOIN_ASSETS: frozenset[str] = frozenset({
    "USDT", "USDC", "BUSD", "DAI", "TUSD", "PAX", "USDP", "FDUSD",
    "GUSD", "USDD", "USDJ", "SUSDS", "USTC",
})

# 裸仓补挂条件单的默认参数(无策略时兜底;有策略时应由策略覆盖)。
# 2026-07-29 v16:同步主配置 SL 2.0% + TP 3.0%。
DEFAULT_STOP_LOSS_PCT: float = 0.02  # 距开仓价 2.0%
DEFAULT_TAKE_PROFIT_PCT: float = 0.03  # 距开仓价 3.0%

# 2026-07-25 修复:鉴权失败熔断。
# 此前 bybit API key 无效时,幽灵巡检每 30s 重试一次,每次走 ccxt 重试链最坏 48s,
# 持续产生 "API key is invalid" 噪声日志 + 浪费 ccxt 连接资源。
# 现连续 AUTH_FAIL_THRESHOLD 次 ExchangeAuthError 后,熔断该 (tenant, exchange, is_testnet)
# 组合 AUTH_COOLDOWN_SEC 秒,期间跳过巡检,到期自动放行重试。
AUTH_FAIL_THRESHOLD: int = 3
AUTH_COOLDOWN_SEC: float = 600.0  # 10 分钟


@dataclass
class GhostDiff:
    """单条巡检差异。"""

    kind: str  # untracked / closed_not_synced / mismatch
    tenant_id: str
    exchange: str
    is_testnet: bool
    symbol: str
    side: str
    remote_amount: float = 0.0
    local_amount: float = 0.0
    entry_price: float | None = None
    detail: str = ""
    # 接管动作结果
    taken_over: bool = False
    conditional_placed: str = ""  # native / unsupported / skipped / failed
    trader_id: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


class GhostPatrol:
    """幽灵持仓巡检器。

    单例语义:全局共享,由 ``main.py`` 在 lifespan 启动后台任务;
    亦可通过 ``run_once(tenant_id)`` 手动触发(供路由调用)。
    """

    _instance: GhostPatrol | None = None

    def __init__(
        self,
        patrol_interval: float = DEFAULT_PATROL_INTERVAL_SEC,
    ) -> None:
        self._patrol_interval = patrol_interval
        self._cm = get_connection_manager()
        self._conditional_mgr = ConditionalOrderManager()
        self._task: asyncio.Task[None] | None = None
        self._stopped = False
        # 2026-07-25 修复:鉴权失败熔断状态。
        # key = (tenant_id, exchange_id, is_testnet);value = (连续失败次数, 熔断到期时间戳, 0|1)。
        # 第 3 元素:0=计数中,1=已熔断。到期后清除条目自动放行。
        self._auth_fails: dict[tuple[str, str, bool], tuple[int, float, int]] = {}
        # 2026-07-28 修复:系统管理持仓"交易所无持仓"连续丢失计数器。
        # key = (tenant_id, exchange_id, symbol, is_testnet);value = 连续未在交易所找到的次数。
        # 交易所 API 可能假阴性( momentarily 不返回某持仓),单次"丢失"不可信。
        # 仅连续 GHOST_MANAGED_MISS_THRESHOLD 次(默认 3 次 = ~90s @ 30s 巡检)
        # 都未找到才标记 closed,避免止盈后重开被误标记 → ghost_patrol 接管 → 通知风暴。
        # 成功匹配时清零;标记 closed 时清除条目。
        # 2026-07-28 修复:key 加入 is_testnet,避免 testnet/mainnet 巡检互相重置。
        self._managed_misses: dict[tuple[str, str, str, bool], int] = {}

    @classmethod
    def get_instance(cls) -> GhostPatrol:
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        cls._instance = None

    # ---- 生命周期 ----

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stopped = False
        self._task = asyncio.create_task(self._loop(), name="ghost-patrol")

    async def stop(self) -> None:
        self._stopped = True
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _loop(self) -> None:
        while not self._stopped:
            try:
                await asyncio.sleep(self._patrol_interval)
                await self._patrol_all_tenants()
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001 - 保护后台任务
                logger.exception("幽灵巡检循环异常: %s", exc)

    async def _patrol_all_tenants(self) -> None:
        """巡检所有租户。"""
        from common.models import Tenant

        async with AsyncSessionLocal() as session:
            result = await session.execute(select(Tenant.id))
            tenant_ids = [row[0] for row in result.all()]
        for tenant_id in tenant_ids:
            try:
                await self.run_once(tenant_id)
            except Exception as exc:  # noqa: BLE001 - 单租户异常不影响其他
                logger.warning("幽灵巡检租户 %s 异常: %s", tenant_id, exc)

    # ---- 单租户巡检 ----

    async def run_once(self, tenant_id: uuid.UUID) -> list[GhostDiff]:
        """对单个租户执行一次巡检,返回差异列表(并完成接管)。"""
        diffs: list[GhostDiff] = []
        accounts = await self._list_exchange_accounts(tenant_id)
        for exchange, is_testnet in accounts:
            try:
                diffs.extend(await self._patrol_account(tenant_id, exchange, is_testnet))
            except ExchangeError as exc:
                logger.warning(
                    "幽灵巡检账户失败 tenant=%s exchange=%s: %s",
                    tenant_id, exchange.value, exc,
                )
        # 记录幽灵持仓检测指标(本次发现的不一致条数,供 GhostPositionDetected 告警)
        if diffs:
            record_ghost_positions_detected(len(diffs))
        return diffs

    async def _list_exchange_accounts(
        self, tenant_id: uuid.UUID
    ) -> list[tuple[Exchange, bool]]:
        from common.models import ApiKey

        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(ApiKey.exchange, ApiKey.is_testnet)
                .where(ApiKey.tenant_id == tenant_id)
                .distinct()
            )
            return [(row[0], row[1]) for row in result.all()]

    def _record_auth_failure(self, key: tuple[str, str, bool], detail: str) -> None:
        """记录一次鉴权失败,达到阈值后熔断该 (tenant, exchange, testnet) 组合。

        2026-07-25 修复:无效 API key 每 30s 重试一次的根因就是无熔断。
        现连续失败 AUTH_FAIL_THRESHOLD 次后熔断 AUTH_COOLDOWN_SEC 秒。
        """
        prev = self._auth_fails.get(key)
        fails = (prev[0] if prev else 0) + 1
        if fails >= AUTH_FAIL_THRESHOLD:
            cooldown_until = time.monotonic() + AUTH_COOLDOWN_SEC
            self._auth_fails[key] = (fails, cooldown_until, 1)
            logger.warning(
                "幽灵巡检鉴权熔断 %s/%s/testnet=%s:连续 %d 次失败,熔断 %.0f 秒。"
                "详情:%s",
                key[0], key[1], key[2], fails, AUTH_COOLDOWN_SEC, detail,
            )
        else:
            self._auth_fails[key] = (fails, 0.0, 0)
            logger.info(
                "幽灵巡检鉴权失败(计数 %d/%d) %s/%s/testnet=%s: %s",
                fails, AUTH_FAIL_THRESHOLD, key[0], key[1], key[2], detail,
            )

    async def _patrol_account(
        self,
        tenant_id: uuid.UUID,
        exchange: Exchange,
        is_testnet: bool,
    ) -> list[GhostDiff]:
        """巡检单个交易所账户:拉真实持仓 + 本地持仓,比对。"""
        exchange_id = exchange.value

        # 2026-07-25 修复:鉴权熔断检查。连续 AUTH_FAIL_THRESHOLD 次 auth 错误后
        # 跳过该账户 AUTH_COOLDOWN_SEC 秒,避免无效 key 每 30s 重试一次拖累巡检。
        key = (str(tenant_id), exchange_id, is_testnet)
        state = self._auth_fails.get(key)
        if state is not None:
            fails, cooldown_until, circuit = state
            now = time.monotonic()
            if circuit == 1 and now < cooldown_until:
                # 仍在熔断窗口内,跳过本轮
                return []
            # 熔断到期或仅计数中,清除旧状态准备重试
            if circuit == 1:
                self._auth_fails.pop(key, None)

        conn = await self._cm.get_connection(tenant_id, exchange, is_testnet)

        # 真实合约持仓(现货无持仓概念,不参与比对)
        try:
            remote_positions = await conn.adapter.get_positions(exchange_id, TradeType.futures)
        except ExchangeAuthError as exc:
            # 鉴权失败:计数 + 熔断(避免无效 key 每 30s 重试一次)
            self._record_auth_failure(key, str(exc))
            return []
        except ExchangeError as exc:
            # 非鉴权错误(网络/限流/所不支持):不熔断,仅记日志
            logger.warning("幽灵巡检拉取持仓失败 %s: %s", exchange_id, exc)
            return []

        # 持仓拉取成功 -> 清除熔断计数(若之前曾失败,现已恢复)
        self._auth_fails.pop(key, None)

        # 本地 open 合约持仓
        # 2026-07-28 修复:按 is_testnet 过滤本地持仓。此前 _fetch_local_futures
        # 不区分 testnet/mainnet,导致 testnet 巡检看到 mainnet 的 0G 持仓但
        # testnet 交易所没有 → 误判为 ghost → 计数器卡 1/3 振荡。
        local_positions = await self._fetch_local_futures(
            tenant_id, exchange, is_testnet
        )

        remote_by_symbol: dict[str, ExchangePosition] = {
            p.symbol: p for p in remote_positions if p.symbol
        }
        local_by_symbol: dict[str, PositionORM] = {
            p.symbol: p for p in local_positions
        }

        diffs: list[GhostDiff] = []
        trader_map = await self._trader_map(tenant_id, exchange_id, is_testnet)

        # 1. 未追踪:交易所有本地无
        for symbol, rp in remote_by_symbol.items():
            if symbol in local_by_symbol:
                continue
            diff = await self._takeover_untracked(
                tenant_id, exchange_id, is_testnet, rp, trader_map, conn
            )
            diffs.append(diff)
            # solo-019 S-3:写对账日志(missing_position,trade_type=futures)
            await self._log_reconciliation(
                tenant_id=tenant_id,
                exchange_id=exchange_id,
                is_testnet=is_testnet,
                trade_type=TraderTradeType.futures,
                kind="missing_position",
                symbol=symbol,
                side=(rp.side or "flat"),
                local_amount=0.0,
                remote_amount=float(rp.amount or 0),
                detail=f"未追踪持仓:交易所 {symbol} side={rp.side} amount={rp.amount},"
                       f"本地无记录,已接管(trader={'匹配' if diff.taken_over else '未匹配'})",
                resolution="taken_over" if diff.taken_over else "skipped",
                position_id=None,
                trader_id=uuid.UUID(diff.trader_id) if diff.trader_id else None,
            )

        # 2. 已平仓未同步:本地有交易所无
        for symbol, lp in local_by_symbol.items():
            if symbol in remote_by_symbol:
                # 交易所有此持仓 → 清除连续丢失计数(恢复正常)
                # 2026-07-28 修复:miss_key 加入 is_testnet,避免 testnet/mainnet
                # 巡检互相重置计数器导致振荡。
                self._managed_misses.pop(
                    (str(tenant_id), exchange_id, symbol, is_testnet), None
                )
                continue
            # 2026-07-28 修复:系统管理持仓(有 trader_id)双重防护 ——
            # (a) 宽限期跳过:position_monitor / local_stop_monitor 负责同步,
            #     ghost_patrol 是安全网不应抢跑;
            # (b) 连续丢失计数:宽限期后仍需连续 GHOST_MANAGED_MISS_THRESHOLD 次
            #     都未在交易所找到才标记 closed,避免 API 假阴性导致误标记 →
            #     止盈后重开被误关闭 → ghost_patrol 接管 → 通知风暴。
            # 真正孤儿持仓(无 trader_id)无宽限期和计数,立即接管。
            if lp.trader_id is not None and lp.opened_at is not None:
                age = (datetime.now(tz=timezone.utc) - lp.opened_at).total_seconds()
                if age < GHOST_GRACE_PERIOD_SEC:
                    logger.debug(
                        "幽灵巡检跳过(系统管理持仓宽限期内)tenant=%s exchange=%s "
                        "symbol=%s age=%.0fs < %.0fs,交给 position_monitor 同步",
                        tenant_id, exchange_id, symbol, age, GHOST_GRACE_PERIOD_SEC,
                    )
                    continue
                # 宽限期已过 → 连续丢失计数
                # 2026-07-28 修复:miss_key 加入 is_testnet,避免 testnet/mainnet
                # 巡检互相重置计数器导致振荡卡在 1/3。
                miss_key = (str(tenant_id), exchange_id, symbol, is_testnet)
                misses = self._managed_misses.get(miss_key, 0) + 1
                self._managed_misses[miss_key] = misses
                if misses < GHOST_MANAGED_MISS_THRESHOLD:
                    logger.debug(
                        "幽灵巡检跳过(系统管理持仓连续丢失计数 %d/%d)tenant=%s "
                        "exchange=%s symbol=%s,等待下次巡检确认(API 可能假阴性)",
                        misses, GHOST_MANAGED_MISS_THRESHOLD,
                        tenant_id, exchange_id, symbol,
                    )
                    continue
                # 达到阈值 → 确认已平仓,清除计数,标记 closed
                self._managed_misses.pop(miss_key, None)
                logger.info(
                    "系统管理持仓连续 %d 次未在交易所找到,确认已平仓 tenant=%s "
                    "exchange=%s symbol=%s",
                    misses, tenant_id, exchange_id, symbol,
                )
            diff = await self._handle_closed_not_synced(tenant_id, exchange_id, is_testnet, lp)
            diffs.append(diff)
            # solo-019 S-3:写对账日志(phantom_position,trade_type=futures)
            await self._log_reconciliation(
                tenant_id=tenant_id,
                exchange_id=exchange_id,
                is_testnet=is_testnet,
                trade_type=TraderTradeType.futures,
                kind="phantom_position",
                symbol=lp.symbol,
                side=lp.side or "flat",
                local_amount=float(lp.amount or 0),
                remote_amount=0.0,
                detail="本地 open 持仓但交易所已无,标记 closed(已平仓未同步)",
                resolution="marked_closed",
                position_id=lp.id,
                trader_id=lp.trader_id,
            )

        # 3. 数量 / 方向不一致
        for symbol, rp in remote_by_symbol.items():
            lp = local_by_symbol.get(symbol)
            if lp is None:
                continue
            diff = await self._handle_mismatch(
                tenant_id, exchange_id, is_testnet, lp, rp
            )
            if diff is not None:
                diffs.append(diff)
                # solo-019 S-3:写对账日志(amount_mismatch / side_mismatch,trade_type=futures)
                kind = "side_mismatch" if diff.detail.startswith("数量/方向不一致") else "amount_mismatch"
                await self._log_reconciliation(
                    tenant_id=tenant_id,
                    exchange_id=exchange_id,
                    is_testnet=is_testnet,
                    trade_type=TraderTradeType.futures,
                    kind=kind,
                    symbol=lp.symbol,
                    side=diff.side or lp.side or "flat",
                    local_amount=diff.local_amount,
                    remote_amount=diff.remote_amount,
                    detail=diff.detail,
                    resolution="amount_updated",
                    position_id=lp.id,
                    trader_id=lp.trader_id,
                )

        # 4. solo-019 S-3(2026-07-26):现货持仓巡检(此前 GhostPatrol 仅覆盖 futures,
        # spot 持仓永远不会被对账,导致用户报告"系统显示持仓但交易所无"的 phantom)。
        # 现货无 fetch_positions 概念,改用 fetch_balance 拉总余额,对比本地 spot
        # open Position 行的 amount;余额 < dust 视为已平仓,标记本地 closed。
        try:
            spot_diffs = await self._patrol_account_spot(
                tenant_id, exchange, is_testnet, conn
            )
            diffs.extend(spot_diffs)
        except ExchangeAuthError as exc:
            # spot 余额拉取鉴权失败:futures 拉取已成功(走到此处熔断已清除),
            # 但 spot 路径独立失败时不影响 futures 巡检,仅日志记录
            self._record_auth_failure(key, f"spot balance: {exc}")
        except ExchangeError as exc:
            logger.warning(
                "幽灵巡检 spot 余额拉取失败 tenant=%s exchange=%s: %s",
                tenant_id, exchange_id, exc,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "幽灵巡检 spot 异常 tenant=%s exchange=%s: %s",
                tenant_id, exchange_id, exc,
            )

        # solo-019 S-6(2026-07-27):巡检成功完成(无早退),写 last_patrol_at。
        # 早退场景(熔断/鉴权失败/网络错误)已在上方 return [],不会走到这里,
        # 故 last_patrol_at 仅在真正完成巡检时更新,语义与"从未巡检"区分清晰。
        # 多 ApiKey 同账户(同 tenant/exchange/is_testnet)一并更新。
        await self._mark_patrol_completed(tenant_id, exchange, is_testnet)

        return diffs

    async def _mark_patrol_completed(
        self,
        tenant_id: uuid.UUID,
        exchange: Exchange,
        is_testnet: bool,
    ) -> None:
        """solo-019 S-6:更新该账户下所有 ApiKey 的 last_patrol_at = now()。

        调用时机:`_patrol_account` 完整跑完(无早退)后,无论是否发现差异。
        用于对账中心前端区分"从未巡检"(NULL)与"巡检无差异"(有值 + 无 diff log)。

        失败不抛异常(不阻塞主巡检流程),仅 warning 日志。
        """
        from common.models import ApiKey
        from sqlalchemy import update

        try:
            async with AsyncSessionLocal() as session:
                result = await session.execute(
                    update(ApiKey)
                    .where(
                        ApiKey.tenant_id == tenant_id,
                        ApiKey.exchange == exchange,
                        ApiKey.is_testnet == is_testnet,
                    )
                    .values(last_patrol_at=datetime.now(tz=timezone.utc))
                )
                await session.commit()
                if result.rowcount > 0:
                    logger.debug(
                        "[ghost-patrol] 已更新 %d 个 ApiKey 的 last_patrol_at(tenant=%s exchange=%s testnet=%s)",
                        result.rowcount, tenant_id, exchange.value, is_testnet,
                    )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[ghost-patrol] 更新 last_patrol_at 失败 tenant=%s exchange=%s testnet=%s: %s",
                tenant_id, exchange.value, is_testnet, exc,
            )

    # ---- 本地数据 ----

    async def _fetch_local_futures(
        self, tenant_id: uuid.UUID, exchange: Exchange, is_testnet: bool = False
    ) -> list[PositionORM]:
        """查本地 futures 类型 open Position 行,按 trader 的 is_testnet 过滤。

        2026-07-28 修复:positions 表无 is_testnet 字段,此前不区分 testnet/mainnet
        持仓,导致 testnet 巡检看到 mainnet 持仓但 testnet 交易所没有 → 误判 ghost。
        现通过 LEFT JOIN Trader 按 ``config->>'is_testnet'`` 过滤:
        - is_testnet=True 巡检:只查 trader config is_testnet=true 的持仓
        - is_testnet=False 巡检:只查 trader config is_testnet=false 的持仓
        - trader_id=None 的孤儿持仓(无 trader)始终纳入(需被接管)
        """
        from sqlalchemy import and_, or_

        async with AsyncSessionLocal() as session:
            # config->>'is_testnet' = 'false' 或 'true';NULL trader 视为匹配任意
            testnet_str = "true" if is_testnet else "false"
            result = await session.execute(
                select(PositionORM)
                .outerjoin(Trader, PositionORM.trader_id == Trader.id)
                .where(
                    PositionORM.tenant_id == tenant_id,
                    PositionORM.exchange == exchange,
                    PositionORM.trade_type == TraderTradeType.futures,
                    PositionORM.status == PositionStatus.open,
                    or_(
                        PositionORM.trader_id.is_(None),  # 孤儿持仓始终纳入
                        Trader.config["is_testnet"].astext == testnet_str,
                    ),
                )
            )
            return list(result.scalars().all())

    async def _fetch_local_spot_positions(
        self, tenant_id: uuid.UUID, exchange: Exchange
    ) -> list[PositionORM]:
        """solo-019 S-3(2026-07-26):查本地 spot 类型 open Position 行。

        现货持仓的概念在 QuantFlow 中体现为交易员买入的"持有量",如本地记录
        0.0003 BTC/USDT long 表示该交易员在某所买入 0.0003 BTC。若交易所侧
        BTC 余额已为 0(用户已卖出 / 转出),则该行即为 phantom,需被巡检清理。
        """
        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(PositionORM).where(
                    PositionORM.tenant_id == tenant_id,
                    PositionORM.exchange == exchange,
                    PositionORM.trade_type == TraderTradeType.spot,
                    PositionORM.status == PositionStatus.open,
                )
            )
            return list(result.scalars().all())

    async def _log_reconciliation(
        self,
        *,
        tenant_id: uuid.UUID,
        exchange_id: str,
        is_testnet: bool,
        trade_type: TraderTradeType,
        kind: str,
        symbol: str,
        side: str,
        local_amount: float | None,
        remote_amount: float | None,
        detail: str,
        resolution: str | None,
        position_id: uuid.UUID | None,
        trader_id: uuid.UUID | None,
    ) -> None:
        """solo-019 S-3:统一写对账日志到 ReconciliationLog 表(S-5 admin 对账中心页消费)。

        幂等写入:每次发现差异都追加一条记录(不查重),resolved_at/resolution
        由调用方传入(已处理=null+resolution=null 表示仅记录未处理)。
        任何 DB 异常仅日志告警,不阻断巡检主流程(对账日志写入失败不影响持仓清理)。
        """
        try:
            async with AsyncSessionLocal() as session:
                log = ReconciliationLog(
                    tenant_id=tenant_id,
                    exchange=Exchange(exchange_id),
                    is_testnet=is_testnet,
                    trade_type=trade_type,
                    kind=kind,
                    symbol=symbol,
                    side=side,
                    local_amount=Decimal(str(local_amount)) if local_amount is not None else None,
                    remote_amount=Decimal(str(remote_amount)) if remote_amount is not None else None,
                    detail=detail[:4000],  # Text 字段防超长
                    resolution=resolution,
                    resolved_at=datetime.now(tz=timezone.utc) if resolution else None,
                    position_id=position_id,
                    trader_id=trader_id,
                )
                session.add(log)
                await session.commit()
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "写入对账日志失败 tenant=%s ex=%s symbol=%s kind=%s: %s",
                tenant_id, exchange_id, symbol, kind, exc,
            )

    async def _patrol_account_spot(
        self,
        tenant_id: uuid.UUID,
        exchange: Exchange,
        is_testnet: bool,
        conn: Any,
    ) -> list[GhostDiff]:
        """solo-019 S-3(2026-07-26):现货持仓巡检。

        现货无 ``fetch_positions`` 概念(余额即持仓),改用 ``fetch_balance``:
        1. 拉交易所 spot 余额(总余额 = free + used);
        2. 查本地 spot open Position 行(各交易员在该所买入的 BTC/ETH/...);
        3. 对每条本地 Position,提取 asset = symbol.split('/')[0](如 BTC/USDT -> BTC),
           找对应 asset 的 total balance;
           - balance < dust threshold → 视为交易所已无持仓 → 标 closed(phantom 清理);
           - 0 < balance < local amount → 部分平仓 → 更新本地 amount(mismatch);
           - balance >= local amount → 一致,跳过。

        稳定币(USDT/USDC/...)余额不视为持仓,跳过(避免与法币等价物混淆)。
        本地 spot Position 行的 side 通常为 'long'(买入持有),无 short(现货不可做空)。
        """
        exchange_id = exchange.value
        diffs: list[GhostDiff] = []

        # 1. 拉交易所现货余额
        try:
            balances = await conn.adapter.get_balance(exchange_id, TradeType.spot)
        except ExchangeAuthError:
            raise  # 由调用方处理(熔断计数)
        except ExchangeError as exc:
            logger.warning(
                "幽灵巡检 spot balance 拉取失败 tenant=%s exchange=%s: %s",
                tenant_id, exchange_id, exc,
            )
            return diffs

        # asset -> total balance 映射(过滤 dust 和稳定币)
        balance_by_asset: dict[str, float] = {}
        for b in balances:
            try:
                total = float(b.total or 0.0)
            except (TypeError, ValueError):
                continue
            asset_upper = (b.asset or "").upper()
            if not asset_upper or asset_upper in _STABLECOIN_ASSETS:
                continue
            if total > 0:
                balance_by_asset[asset_upper] = total

        # 2. 查本地 spot open Position 行
        local_spot_positions = await self._fetch_local_spot_positions(
            tenant_id, exchange
        )

        # 3. 对比
        for lp in local_spot_positions:
            # symbol 格式 "BTC/USDT" → asset "BTC";非标格式跳过
            parts = (lp.symbol or "").split("/")
            if not parts or not parts[0]:
                continue
            asset = parts[0].upper()
            local_amount = float(lp.amount or 0)
            if local_amount <= 0:
                continue  # 无效行

            remote_total = balance_by_asset.get(asset, 0.0)

            if remote_total < SPOT_DUST_THRESHOLD:
                # 交易所已无持仓 → phantom,标 closed
                # 2026-07-28 修复:与合约侧一致,系统管理持仓宽限期内跳过
                # (position_monitor 负责同步,ghost_patrol 不抢跑)
                if lp.trader_id is not None and lp.opened_at is not None:
                    age = (datetime.now(tz=timezone.utc) - lp.opened_at).total_seconds()
                    if age < GHOST_GRACE_PERIOD_SEC:
                        logger.debug(
                            "幽灵巡检跳过现货(系统管理持仓宽限期内)tenant=%s "
                            "exchange=%s symbol=%s age=%.0fs < %.0fs",
                            tenant_id, exchange_id, lp.symbol, age, GHOST_GRACE_PERIOD_SEC,
                        )
                        continue
                diff = await self._handle_closed_not_synced(
                    tenant_id, exchange_id, is_testnet, lp
                )
                # S-3:写对账日志(resolution=marked_closed,trade_type=spot)
                await self._log_reconciliation(
                    tenant_id=tenant_id,
                    exchange_id=exchange_id,
                    is_testnet=is_testnet,
                    trade_type=TraderTradeType.spot,
                    kind="phantom_position",
                    symbol=lp.symbol,
                    side=lp.side or "long",
                    local_amount=local_amount,
                    remote_amount=remote_total,
                    detail=f"现货余额 {asset}={remote_total} < dust {SPOT_DUST_THRESHOLD},"
                           "本地 Position 行标记 closed(交易所已平仓/转出,本地残留 phantom)",
                    resolution="marked_closed",
                    position_id=lp.id,
                    trader_id=lp.trader_id,
                )
                diffs.append(diff)
            elif remote_total < local_amount - AMOUNT_TOLERANCE:
                # 部分平仓 → 以交易所为准更新本地 amount(mismatch)
                async with AsyncSessionLocal() as session:
                    result = await session.execute(
                        select(PositionORM).where(PositionORM.id == lp.id)
                    )
                    row = result.scalar_one_or_none()
                    if row is not None:
                        row.amount = Decimal(str(remote_total))
                        row.updated_at = datetime.now(tz=timezone.utc)
                        await session.commit()
                diff = GhostDiff(
                    kind="mismatch",
                    tenant_id=str(tenant_id),
                    exchange=exchange_id,
                    is_testnet=is_testnet,
                    symbol=lp.symbol,
                    side=lp.side or "long",
                    local_amount=local_amount,
                    remote_amount=remote_total,
                    detail=f"现货 {asset} 余额 {remote_total} < 本地 {local_amount},"
                           "以交易所为准更新本地 amount(部分平仓未同步)",
                )
                logger.warning(
                    "幽灵巡检发现现货部分平仓 tenant=%s exchange=%s symbol=%s %s",
                    tenant_id, exchange_id, lp.symbol, diff.detail,
                )
                await self._log_reconciliation(
                    tenant_id=tenant_id,
                    exchange_id=exchange_id,
                    is_testnet=is_testnet,
                    trade_type=TraderTradeType.spot,
                    kind="amount_mismatch",
                    symbol=lp.symbol,
                    side=lp.side or "long",
                    local_amount=local_amount,
                    remote_amount=remote_total,
                    detail=diff.detail,
                    resolution="amount_updated",
                    position_id=lp.id,
                    trader_id=lp.trader_id,
                )
                diffs.append(diff)
            # else: balance >= local_amount → 一致,跳过(正常情况,无需 diff)

        return diffs

    async def _trader_map(
        self, tenant_id: uuid.UUID, exchange_id: str, is_testnet: bool,
    ) -> dict[str, uuid.UUID]:
        """(exchange, symbol) -> trader_id 映射(限定该交易所)。

        2026-07-28 修复:ALL 通配符交易员(symbols=["ALL"])此前无法匹配具体 symbol,
        导致 ghost_patrol 接管持仓时 trader_id=None → 持仓变成"孤儿",
        每轮都被误报"幽灵持仓"。现 ALL 交易员用特殊 key "*" 注册,
        _takeover_untracked 查不到具体 symbol 时回退到 "*"。

        2026-07-29 v21 修复:跨 testnet/real 映射 bug。
        此前 _trader_map 不按 is_testnet 过滤,导致实盘巡检时把模拟盘交易员
        也纳入映射,或模拟盘巡检时把实盘交易员纳入映射。
        当两个交易员都配置 symbols=["ALL"] 时,先查到的那个独占 "*" 通配符,
        导致另一边的持仓全被接管到错误交易员名下。
        现按 is_testnet 过滤,testnet 巡检只匹配 testnet 交易员,反之亦然。
        """
        mapping: dict[str, uuid.UUID] = {}
        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(Trader).where(
                    Trader.tenant_id == tenant_id,
                    Trader.exchange == Exchange(exchange_id),
                    # 2026-07-29 v12:仅匹配运行中的交易员,暂停/停止的跳过。
                    Trader.status == TraderStatus.running,
                )
            )
            traders = result.scalars().all()
            for t in traders:
                # 2026-07-29 v21:按 is_testnet 过滤,防止跨 testnet/real 映射
                cfg = t.config or {}
                t_is_testnet = cfg.get('is_testnet', False)
                if t_is_testnet != is_testnet:
                    continue
                syms = t.symbols or []
                is_all = any(str(s).upper() == "ALL" for s in syms)
                if is_all:
                    # ALL 通配符交易员:用 "*" 注册,接管任意 symbol 时回退到它
                    if "*" not in mapping:
                        mapping["*"] = t.id
                    continue
                for symbol in syms:
                    if symbol not in mapping:
                        mapping[symbol] = t.id
        # 2026-07-28 诊断日志:此前接管创建的 92 条持仓 trader_id 全为 NULL,
        # 但手动诊断 _trader_map 能返回 73e71cda。加日志确认运行时是否返回空
        # (可能 RLS / session 上下文 / 查询时机导致)。
        logger.info(
            "ghost_patrol _trader_map tenant=%s exchange=%s testnet=%s: 查到 %d 个 trader, "
            "mapping=%s (has_*=%s)",
            tenant_id, exchange_id, is_testnet, len(traders),
            {k: str(v) for k, v in mapping.items()}, "*" in mapping,
        )
        return mapping

    # ---- 差异处理 ----

    async def _takeover_untracked(
        self,
        tenant_id: uuid.UUID,
        exchange_id: str,
        is_testnet: bool,
        rp: ExchangePosition,
        trader_map: dict[str, uuid.UUID],
        conn: Any,
    ) -> GhostDiff:
        """接管未追踪持仓:写 Position + 关联交易员 + 裸仓补条件单。"""
        symbol = rp.symbol
        side = (rp.side or "flat").lower()
        amount = float(rp.amount or 0.0)
        entry = float(rp.entry_price) if rp.entry_price is not None else None
        # 2026-07-28 修复:ALL 通配符交易员用 "*" 注册,具体 symbol 查不到时回退。
        # 此前 ALL 交易员开的仓被接管时 trader_id=None → 持仓变孤儿 → 每轮误报幽灵。
        trader_id = trader_map.get(symbol) or trader_map.get("*")

        # 2026-07-29 v16 修复:跨租户重复创建持仓。
        # 多租户(288d9d30 / e2231d76)的 OKX Demo API Key 指向同一模拟账户,
        # GhostPatrol 为每个租户巡检时都看到相同持仓,没有运行中交易员的租户
        # 创建 trader_id=None 孤儿 Position → 与有交易员的租户创建的 Position 重复。
        # 修复:仅在该租户有运行中交易员时才接管;无交易员的租户静默跳过。
        if trader_id is None:
            logger.debug(
                "幽灵巡检跳过接管(无匹配运行中交易员)tenant=%s exchange=%s symbol=%s: "
                "该租户无运行中交易员,跳过接管(避免跨租户重复创建持仓)",
                tenant_id, exchange_id, symbol,
            )
            return GhostDiff(
                kind="untracked",
                tenant_id=str(tenant_id),
                exchange=exchange_id,
                is_testnet=is_testnet,
                symbol=symbol,
                side=side,
                remote_amount=amount,
                entry_price=entry,
                trader_id=None,
                detail="交易所真实持仓本地未追踪,但该租户无运行中交易员,跳过接管(避免跨租户重复)",
            )

        diff = GhostDiff(
            kind="untracked",
            tenant_id=str(tenant_id),
            exchange=exchange_id,
            is_testnet=is_testnet,
            symbol=symbol,
            side=side,
            remote_amount=amount,
            entry_price=entry,
            trader_id=str(trader_id) if trader_id else None,
            detail="交易所真实持仓本地未追踪",
        )

        # 写入本地 Position(接管)
        try:
            await self._write_takeover_position(
                tenant_id, exchange_id, rp, trader_id
            )
            diff.taken_over = True
        except Exception as exc:  # noqa: BLE001
            logger.exception("接管写入持仓失败 tenant=%s symbol=%s: %s", tenant_id, symbol, exc)
            diff.detail = f"接管写入失败: {exc}"

        # 裸仓补挂原生条件单
        # 2026-07-28 修复:此前接管后统一补挂默认 5% SL / 10% TP,在波动市场
        # (SOL/0G 30-60s 一轮)立即触发 → 平仓单(无 reduceOnly)开反向新仓 →
        # 交易所残留 → 下一轮再接管 → 死循环 + 通知风暴。
        # 现区分:
        # - 匹配到 trader_id(系统管理持仓):从 trader config 读取 SL/TP 百分比,
        #   注册到 local_stop_monitor(降级监控),不补挂原生条件单(避免波动触发)。
        #   此前仅 "交给trader监控" 但实际未注册 → 裸仓。现显式注册确保有保护。
        # - 孤儿持仓(trader_id=None):补挂默认宽 SL/TP 兜底。
        if diff.taken_over and entry is not None and entry > 0 and side in ("long", "short"):
            if trader_id is not None:
                # 从 trader config 读取 SL/TP 并注册 local_stop_monitor
                diff.conditional_placed = await self._register_managed_stop(
                    tenant_id, trader_id, exchange_id, is_testnet,
                    symbol, side, amount, entry,
                )
                logger.info(
                    "接管系统管理持仓注册本地SL/TP监控(%s)"
                    "tenant=%s trader=%s symbol=%s",
                    diff.conditional_placed, tenant_id, trader_id, symbol,
                )
            else:
                diff.conditional_placed = await self._attach_conditional_orders(
                    tenant_id, exchange_id, is_testnet, symbol, side, amount, entry, conn
                )

        # 2026-07-28 修复:系统管理持仓(trader_id 匹配到)静默接管,不发 scary 通知。
        # 用户反馈"明明是自己下单的还检测到幽灵持仓这不是闹嘛" —— 根因:
        # 止盈平仓后交易员立即开新仓,execution_orchestrator 创建本地 Position
        # 可能有延迟(或 ghost_patrol/aggregator 因 API 假阴性先标记 closed),
        # ghost_patrol 再巡检时发现"交易所有但本地无" → 接管 + 发 ghost.untracked
        # + ghost.takeover 通知 → 用户被"自己开的仓被报幽灵"刷屏。
        # 现区分:匹配到 trader_id(系统管理)→ 静默接管(debug 日志,不通知);
        # 孤儿持仓(trader_id=None)→ 保留 WARNING + emit_event 通知。
        if trader_id is not None:
            logger.debug(
                "系统管理持仓静默接管(不通知)tenant=%s exchange=%s symbol=%s "
                "side=%s amount=%s trader=%s(止盈/止损后重开,本地创建延迟)",
                tenant_id, exchange_id, symbol, side, amount, trader_id,
            )
        else:
            logger.warning(
                "幽灵巡检发现孤儿持仓(已接管)tenant=%s exchange=%s symbol=%s side=%s amount=%s",
                tenant_id, exchange_id, symbol, side, amount,
            )
            await emit_event(
                "ghost.untracked",
                {
                    "tenant_id": str(tenant_id),
                    "exchange": exchange_id,
                    "symbol": symbol,
                    "side": side,
                    "amount": amount,
                    "entry_price": entry,
                    "trader_id": str(trader_id) if trader_id else None,
                    "taken_over": diff.taken_over,
                    "conditional": diff.conditional_placed,
                },
            )
            await emit_event(
                "ghost.takeover",
                {
                    "tenant_id": str(tenant_id),
                    "exchange": exchange_id,
                    "symbol": symbol,
                    "side": side,
                    "amount": amount,
                    "trader_id": str(trader_id) if trader_id else None,
                },
            )
        return diff

    async def _write_takeover_position(
        self,
        tenant_id: uuid.UUID,
        exchange_id: str,
        rp: ExchangePosition,
        trader_id: uuid.UUID | None,
    ) -> None:
        """写入接管的 Position 行。"""
        side = (rp.side or "flat").lower()
        # 2026-07-28 修复:交易所(尤其 Binance)可能返回 leverage=None,
        # 此前默认填 1,导致系统管理持仓杠杆丢失(config=5 → 1)。
        # 现从 trader 配置回退获取正确杠杆;无 trader_id(孤儿)仍默认 1。
        fallback_leverage = 1
        if trader_id is not None:
            try:
                async with AsyncSessionLocal() as lev_session:
                    trader = await lev_session.scalar(
                        select(Trader).where(Trader.id == trader_id)
                    )
                    if trader and trader.config:
                        cfg_lev = trader.config.get("leverage")
                        if cfg_lev and int(cfg_lev) > 0:
                            fallback_leverage = int(cfg_lev)
            except Exception as exc:  # noqa: BLE001
                logger.warning("查询 trader 杠杆失败 trader=%s: %s", trader_id, exc)
        effective_leverage = int(rp.leverage) if rp.leverage and int(rp.leverage) > 0 else fallback_leverage
        logger.warning(
            "ghost_patrol 接管写入持仓 tenant=%s exchange=%s symbol=%s side=%s "
            "amount=%s entry=%s trader_id=%s rp_leverage=%s effective_leverage=%s",
            tenant_id, exchange_id, rp.symbol, side, rp.amount, rp.entry_price,
            trader_id, rp.leverage, effective_leverage,
        )
        async with AsyncSessionLocal() as session:
            # 防重复:已存在 open 则跳过(并发场景兜底)。
            # 2026-07-29 v16 修复:使用 scalars().all() 而非 scalar_one_or_none(),
            # 因为并发场景下执行器创建 Position 的事务可能已提交, GhostPatrol
            # 在另一 session 中查询时可能看到多行 → MultipleResultsFound 异常
            # 被上层 try/except 吞掉(日志噪音+跳过接管),但重复行已产生。
            # 现改为 scalars().all() 容忍多行,只要有一行 open 就跳过接管。
            existing_rows = (await session.execute(
                select(PositionORM).where(
                    PositionORM.tenant_id == tenant_id,
                    PositionORM.exchange == Exchange(exchange_id),
                    PositionORM.symbol == rp.symbol,
                    PositionORM.trade_type == TraderTradeType.futures,
                    PositionORM.status == PositionStatus.open,
                )
            )).scalars().all()
            if existing_rows:
                # 如果已有 trader_id 的持仓,且新接管的是孤儿(trader_id=None),
                # 不创建新行,而是更新已有行的 trader_id(如果之前是 None)。
                if trader_id is not None:
                    for row in existing_rows:
                        if row.trader_id is None:
                            row.trader_id = trader_id
                            row.is_ghost = False
                            logger.info(
                                "接管写入:更新孤儿持仓 trader_id=%s symbol=%s(避免重复创建)",
                                trader_id, rp.symbol,
                            )
                            await session.commit()
                            return
                logger.debug("接管写入跳过(已存在 open 持仓)symbol=%s count=%d", rp.symbol, len(existing_rows))
                return
            session.add(
                PositionORM(
                    tenant_id=tenant_id,
                    trader_id=trader_id,
                    exchange=Exchange(exchange_id),
                    symbol=rp.symbol,
                    trade_type=TraderTradeType.futures,
                    side=side,
                    amount=Decimal(str(rp.amount or 0)),
                    entry_price=Decimal(str(rp.entry_price)) if rp.entry_price is not None else Decimal("0"),
                    current_price=Decimal(str(rp.mark_price)) if rp.mark_price is not None else None,
                    unrealized_pnl=Decimal(str(rp.unrealized_pnl)) if rp.unrealized_pnl is not None else Decimal("0"),
                    realized_pnl=Decimal("0"),
                    leverage=effective_leverage,
                    margin=Decimal(str(rp.margin)) if rp.margin is not None else None,
                    liquidation_price=Decimal(str(rp.liquidation_price)) if rp.liquidation_price is not None else None,
                    status=PositionStatus.open,
                    # 2026-07-28:孤儿持仓(trader_id=None)标记 is_ghost=True,
                    # 便于后续静默处理与统计;匹配到交易员的标记 False(系统管理)。
                    is_ghost=(trader_id is None),
                )
            )
            await session.commit()

    async def _register_managed_stop(
        self,
        tenant_id: uuid.UUID,
        trader_id: uuid.UUID,
        exchange_id: str,
        is_testnet: bool,
        symbol: str,
        side: str,
        amount: float,
        entry: float,
    ) -> str:
        """为系统管理持仓注册 local_stop_monitor(降级监控)。

        2026-07-28 修复:ghost_patrol 接管系统管理持仓时此前仅 "交给trader监控",
        但 local_stop_monitor 不从 DB 自动加载 → 持仓成为裸仓。
        现从 trader config 读取 SL/TP 百分比,计算价格并注册到 local_stop_monitor,
        同时更新 DB 的 stop_loss_price / take_profit_price / protection_mode。

        Returns:
            "local_registered" 成功 / "failed" 失败 / "skipped_no_config" 无配置。
        """
        try:
            from risk.local_stop_monitor import LocalStopEntry, LocalStopMonitor

            # 从 trader config 读取 SL/TP 百分比
            async with AsyncSessionLocal() as session:
                trader = await session.scalar(
                    select(Trader).where(Trader.id == trader_id)
                )
                if trader is None or not trader.config:
                    return "skipped_no_config"
                config = trader.config
                # 2026-07-29 v11 修复:config 值可能是小数形式(0.0035=0.35%)或百分比形式(5.0=5%)。
                # 默认值 5.0/10.0 是百分比,需除以 100;若 config 已为小数(<1.0)则直接使用。
                _raw_sl = float(config.get("stop_loss_pct", 5.0))
                _raw_tp = float(config.get("take_profit_pct", 10.0))
                sl_pct = _raw_sl / 100.0 if _raw_sl >= 1.0 else _raw_sl
                tp_pct = _raw_tp / 100.0 if _raw_tp >= 1.0 else _raw_tp

            # 计算 SL/TP 价格
            if side == "long":
                sl_price = round(entry * (1 - sl_pct), 6)
                tp_price = round(entry * (1 + tp_pct), 6)
            else:
                sl_price = round(entry * (1 + sl_pct), 6)
                tp_price = round(entry * (1 - tp_pct), 6)

            # 更新 DB
            async with AsyncSessionLocal() as session:
                result = await session.execute(
                    select(PositionORM).where(
                        PositionORM.tenant_id == tenant_id,
                        PositionORM.exchange == Exchange(exchange_id),
                        PositionORM.symbol == symbol,
                        PositionORM.status == PositionStatus.open,
                    )
                )
                pos = result.scalar_one_or_none()
                if pos is not None:
                    pos.stop_loss_price = Decimal(str(sl_price))
                    pos.take_profit_price = Decimal(str(tp_price))
                    pos.protection_mode = "local_degraded"
                    pos.updated_at = datetime.now(tz=timezone.utc)
                    await session.commit()

            # 注册 local_stop_monitor
            monitor = LocalStopMonitor.get_instance()
            await monitor.register(
                LocalStopEntry(
                    tenant_id=tenant_id,
                    trader_id=trader_id,
                    exchange_id=exchange_id,
                    is_testnet=is_testnet,
                    symbol=symbol,
                    side=side,
                    amount=amount,
                    stop_loss=sl_price,
                    take_profit=tp_price,
                    trade_type="futures",
                    mode="local_degraded",
                )
            )
            logger.info(
                "注册系统管理持仓本地SL/TP tenant=%s trader=%s symbol=%s "
                "side=%s entry=%s SL=%s TP=%s(从 trader config 读取)",
                tenant_id, trader_id, symbol, side, entry, sl_price, tp_price,
            )
            return "local_registered"
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "注册系统管理持仓 SL/TP 失败 tenant=%s trader=%s symbol=%s: %s",
                tenant_id, trader_id, symbol, exc,
            )
            return "failed"

    async def _attach_conditional_orders(
        self,
        tenant_id: uuid.UUID,
        exchange_id: str,
        is_testnet: bool,
        symbol: str,
        side: str,
        amount: float,
        entry: float,
        conn: Any,
    ) -> str:
        """为裸仓补挂止盈止损条件单,返回模式标记。

        - 支持原生条件单:下 SL + TP(native);任一成功即记录;
        - 不支持:降级注册本地监控(local_degraded)。
        - 2026-07-29 v13 修复:无论如何都注册 local_stop_monitor(兜底),
          同时更新 DB 的 stop_loss_price / take_profit_price / protection_mode。
          此前孤儿持仓(trader_id=None)仅挂原生条件单,不更新 DB 也不注册本地监控,
          导致 ghost_patrol 接管后持仓无 SL/TP 保护 → 大额亏损。
        平仓方向:long -> sell,short -> buy。
        """
        close_side = "sell" if side == "long" else "buy"
        if side == "long":
            sl_price = entry * (1 - DEFAULT_STOP_LOSS_PCT)
            tp_price = entry * (1 + DEFAULT_TAKE_PROFIT_PCT)
        else:
            sl_price = entry * (1 + DEFAULT_STOP_LOSS_PCT)
            tp_price = entry * (1 - DEFAULT_TAKE_PROFIT_PCT)

        # v13:先更新 DB 的 SL/TP 字段(无论原生是否成功,DB 兜底)
        try:
            async with AsyncSessionLocal() as session:
                result = await session.execute(
                    select(PositionORM).where(
                        PositionORM.tenant_id == tenant_id,
                        PositionORM.exchange == Exchange(exchange_id),
                        PositionORM.symbol == symbol,
                        PositionORM.status == PositionStatus.open,
                    )
                )
                pos = result.scalar_one_or_none()
                if pos is not None:
                    pos.stop_loss_price = Decimal(str(round(sl_price, 6)))
                    pos.take_profit_price = Decimal(str(round(tp_price, 6)))
                    pos.protection_mode = "local_degraded"
                    pos.updated_at = datetime.now(tz=timezone.utc)
                    await session.commit()
                    logger.info(
                        "孤儿持仓 DB SL/TP 已更新 tenant=%s symbol=%s side=%s SL=%s TP=%s",
                        tenant_id, symbol, side, sl_price, tp_price,
                    )
        except Exception as exc:  # noqa: BLE001
            logger.warning("孤儿持仓 DB SL/TP 更新失败: %s", exc)

        # v13:始终注册 local_stop_monitor 作为兜底(不依赖原生条件单)
        try:
            monitor = LocalStopMonitor.get_instance()
            await monitor.register(
                LocalStopEntry(
                    tenant_id=tenant_id,
                    trader_id=None,
                    exchange_id=exchange_id,
                    is_testnet=is_testnet,
                    symbol=symbol,
                    side=side,
                    amount=amount,
                    stop_loss=sl_price,
                    take_profit=tp_price,
                    trade_type="futures",
                    mode="local_degraded",
                )
            )
            logger.info(
                "孤儿持仓已注册本地SL/TP监控 tenant=%s symbol=%s side=%s SL=%s TP=%s",
                tenant_id, symbol, side, sl_price, tp_price,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("孤儿持仓注册本地SL/TP监控失败: %s", exc)

        # 先尝试原生止损
        sl_result = await self._conditional_mgr.place_stop_loss(
            conn, symbol, amount, sl_price, close_side
        )
        tp_result = await self._conditional_mgr.place_take_profit(
            conn, symbol, amount, tp_price, close_side
        )

        if sl_result.unsupported and tp_result.unsupported:
            return "unsupported"

        if sl_result.placed or tp_result.placed:
            return "native"
        # 原生支持但下单失败 → 本地监控已注册,不返回 failed
        logger.warning(
            "裸仓补挂条件单失败(已降级本地监控) tenant=%s symbol=%s sl_err=%s tp_err=%s",
            tenant_id, symbol, sl_result.error, tp_result.error,
        )
        return "local_degraded"

    async def _handle_closed_not_synced(
        self,
        tenant_id: uuid.UUID,
        exchange_id: str,
        is_testnet: bool,
        lp: PositionORM,
    ) -> GhostDiff:
        """本地有 open 但交易所已无 -> 标记 closed。

        2026-07-28 修复:区分"系统管理持仓"与"孤儿持仓"。
        - 系统管理(lp.trader_id 非空):本系统开仓平仓,position_monitor 未及时同步,
          ghost_patrol 兜底标 closed。静默处理(debug 日志,不发 scary 通知),
          避免高频策略每轮都通知用户"幽灵持仓"。
        - 孤儿持仓(lp.trader_id 为空):用户手动在交易所开的仓,本地无记录,
          真正需要告警 → 保留 WARNING + emit_event 通知。
        """
        # 以本地最后已知未实现盈亏近似累计到已实现
        realized = float(lp.realized_pnl or 0) + float(lp.unrealized_pnl or 0)
        is_managed = lp.trader_id is not None
        async with AsyncSessionLocal() as session:
            # 重新加载到本 session 以更新
            result = await session.execute(
                select(PositionORM).where(PositionORM.id == lp.id)
            )
            row = result.scalar_one_or_none()
            if row is not None:
                row.status = PositionStatus.closed
                row.realized_pnl = Decimal(str(realized))
                row.unrealized_pnl = Decimal("0")
                row.closed_at = datetime.now(tz=timezone.utc)
                row.updated_at = datetime.now(tz=timezone.utc)
                await session.commit()

        diff = GhostDiff(
            kind="closed_not_synced",
            tenant_id=str(tenant_id),
            exchange=exchange_id,
            is_testnet=is_testnet,
            symbol=lp.symbol,
            side=lp.side,
            local_amount=float(lp.amount or 0),
            detail="交易所已无持仓,本地标记 closed",
        )
        if is_managed:
            # 系统管理持仓:静默同步,不发 scary 通知(避免高频策略每轮误报)
            logger.debug(
                "系统管理持仓同步关闭 tenant=%s exchange=%s symbol=%s "
                "trader=%s realized_pnl=%s(静默同步,不通知)",
                tenant_id, exchange_id, lp.symbol, lp.trader_id, realized,
            )
        else:
            # 孤儿持仓:真正需要告警
            logger.warning(
                "幽灵巡检发现孤儿持仓已平仓未同步 tenant=%s exchange=%s symbol=%s",
                tenant_id, exchange_id, lp.symbol,
            )
            await emit_event(
                "ghost.closed_not_synced",
                {
                    "tenant_id": str(tenant_id),
                    "exchange": exchange_id,
                    "symbol": lp.symbol,
                    "side": lp.side,
                    "amount": float(lp.amount or 0),
                    "realized_pnl": realized,
                },
            )
        return diff

    async def _handle_mismatch(
        self,
        tenant_id: uuid.UUID,
        exchange_id: str,
        is_testnet: bool,
        lp: PositionORM,
        rp: ExchangePosition,
    ) -> GhostDiff | None:
        """数量 / 方向不一致 -> 以交易所为准更新本地。"""
        remote_amount = float(rp.amount or 0.0)
        local_amount = float(lp.amount or 0.0)
        remote_side = (rp.side or "flat").lower()
        local_side = (lp.side or "flat").lower()
        amount_mismatch = abs(remote_amount - local_amount) > AMOUNT_TOLERANCE
        side_mismatch = remote_side != local_side
        if not amount_mismatch and not side_mismatch:
            return None

        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(PositionORM).where(PositionORM.id == lp.id)
            )
            row = result.scalar_one_or_none()
            if row is not None:
                row.amount = Decimal(str(remote_amount))
                row.side = remote_side
                if rp.mark_price is not None:
                    row.current_price = Decimal(str(rp.mark_price))
                if rp.unrealized_pnl is not None:
                    row.unrealized_pnl = Decimal(str(rp.unrealized_pnl))
                if rp.leverage is not None and int(rp.leverage) > 0:
                    row.leverage = int(rp.leverage)
                if rp.margin is not None:
                    row.margin = Decimal(str(rp.margin))
                if rp.liquidation_price is not None:
                    row.liquidation_price = Decimal(str(rp.liquidation_price))
                row.updated_at = datetime.now(tz=timezone.utc)
                await session.commit()

        diff = GhostDiff(
            kind="mismatch",
            tenant_id=str(tenant_id),
            exchange=exchange_id,
            is_testnet=is_testnet,
            symbol=lp.symbol,
            side=remote_side,
            remote_amount=remote_amount,
            local_amount=local_amount,
            detail=(
                f"数量/方向不一致:本地 amount={local_amount} side={local_side},"
                f"交易所 amount={remote_amount} side={remote_side}"
            ),
        )
        logger.warning(
            "幽灵巡检发现持仓不一致 tenant=%s exchange=%s symbol=%s %s",
            tenant_id, exchange_id, lp.symbol, diff.detail,
        )
        await emit_event(
            "ghost.mismatch",
            {
                "tenant_id": str(tenant_id),
                "exchange": exchange_id,
                "symbol": lp.symbol,
                "local_amount": local_amount,
                "local_side": local_side,
                "remote_amount": remote_amount,
                "remote_side": remote_side,
            },
        )
        return diff


__all__ = [
    "GhostPatrol",
    "GhostDiff",
    "DEFAULT_PATROL_INTERVAL_SEC",
    "DEFAULT_STOP_LOSS_PCT",
    "DEFAULT_TAKE_PROFIT_PCT",
]
