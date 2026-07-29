"""风控规则引擎与全局熔断器(11.1 / 11.3)。

核心组件:
- ``RiskDecision``:校验结果状态枚举(approved / denied / adjusted);
- ``RiskCheckResult``:校验结果(本模块自定义,与 ``plugins.base.RiskCheckResult``
  区分;后者用于插件式规则,本结果供 ``ExecutionOrchestrator`` 直接消费);
- ``RiskContext``:规则校验上下文(当前持仓聚合指标 + 待执行决策);
- ``RiskRule``:规则抽象基类;内置 5 条规则:最大敞口 / 单仓亏损 / 总回撤 /
  杠杆上限 / 币种白名单;
- ``RiskEngine``:注册规则,从 DB 加载租户 / 交易员级配置,串联校验,
  返回 ``RiskCheckResult``。被 ``ExecutionOrchestrator`` 在下单前调用;
- ``CircuitBreaker``:租户级熔断状态机(closed -> open -> half_open -> closed),
  回撤 / 敞口超阈值触发熔断,冷却后 half_open 试探。

数据来源:持仓指标从本地 ``Position`` 表读取(由持仓聚合 / 监控模块刷新
``current_price`` / ``unrealized_pnl`` 等字段),无任何 mock。
"""

from __future__ import annotations

import asyncio
import enum
import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import select

from common.cache import DualLayerCache, stable_key
from common.converters import to_float as _to_float_shared
from common.db import AsyncSessionLocal
from common.latency import STAGE_RISK, monitor
from common.metrics import set_circuit_breaker_state, set_tenant_drawdown_pct
from common.models import Position, PositionStatus, RiskConfig
from common.redis_client import get_redis
from notifications import emit_event

logger = logging.getLogger(__name__)

# Redis 熔断状态 key 前缀
_CIRCUIT_BREAKER_KEY = "risk:cb:{tenant_id}"
# 熔断状态 TTL(秒),保证状态最终一致,避免永久卡死
_CIRCUIT_BREAKER_TTL_SEC = 86400


# ---------------- 默认配置 ----------------


DEFAULT_RISK_CONFIG: dict[str, Any] = {
    # 最大持仓敞口(USD):所有持仓按当前价折算的名义价值上限
    "max_exposure_usd": 100_000.0,
    # 单仓最大亏损(USD):单个持仓未实现亏损超过该值则禁止加仓
    "max_single_loss_usd": 5_000.0,
    # 最大总回撤百分比(%):相对分配资金的累计回撤上限
    "max_drawdown_pct": 20.0,
    # 杠杆上限(倍):新开仓杠杆不得超过该值
    "leverage_limit": 10,
    # 币种白名单:空列表表示不做白名单限制
    "symbol_whitelist": [],
    # 熔断阈值(超过任一即触发熔断)
    "circuit_breaker_drawdown_pct": 30.0,
    "circuit_breaker_exposure_usd": 200_000.0,
    # 熔断冷却时间(秒):冷却后进入 half_open 试探
    "circuit_breaker_cooldown_sec": 300,
}


def _merge_config(*layers: dict[str, Any]) -> dict[str, Any]:
    """合并多层配置(后者覆盖前者),空值跳过。"""
    merged = dict(DEFAULT_RISK_CONFIG)
    for layer in layers:
        if not layer:
            continue
        for k, v in layer.items():
            if v is None:
                continue
            merged[k] = v
    return merged


# ---------------- 结果 / 上下文 ----------------


class RiskDecision(str, enum.Enum):
    """风控校验结果状态。"""

    approved = "approved"  # 放行
    denied = "denied"  # 拒绝(阻断下单)
    adjusted = "adjusted"  # 调整后放行(如降低杠杆 / 缩减金额)


@dataclass
class RiskCheckResult:
    """风控校验结果。

    ``approved=False`` 时 ``status`` 为 denied,``reason`` 必填,调用方应阻断下单。
    ``adjusted`` 时 ``adjusted_decision`` 携带调整后的决策字段(供调用方覆盖)。
    """

    approved: bool
    status: RiskDecision
    reason: str = ""
    rule_name: str = ""  # 命中的风控规则名
    severity: str = "info"  # info / warning / critical
    adjusted_decision: dict[str, Any] | None = None  # 调整后的决策字段
    details: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def approve(cls) -> RiskCheckResult:
        return cls(approved=True, status=RiskDecision.approved)

    @classmethod
    def deny(
        cls, rule_name: str, reason: str, severity: str = "warning", **details: Any
    ) -> RiskCheckResult:
        return cls(
            approved=False,
            status=RiskDecision.denied,
            rule_name=rule_name,
            reason=reason,
            severity=severity,
            details=details,
        )

    @classmethod
    def adjust(
        cls,
        rule_name: str,
        reason: str,
        adjusted_decision: dict[str, Any],
        severity: str = "info",
        **details: Any,
    ) -> RiskCheckResult:
        return cls(
            approved=True,
            status=RiskDecision.adjusted,
            rule_name=rule_name,
            reason=reason,
            severity=severity,
            adjusted_decision=adjusted_decision,
            details=details,
        )


@dataclass
class RiskContext:
    """规则校验上下文:当前持仓聚合指标 + 待执行决策。

    由 ``RiskEngine._build_context`` 从本地 ``Position`` 表聚合构造。
    """

    tenant_id: uuid.UUID
    trader_id: uuid.UUID | None
    positions: list[Position]
    # 聚合指标
    exposure_usd: float  # 当前总敞口(名义价值)
    total_unrealized_pnl: float
    total_realized_pnl: float
    capital_usd: float  # 分配资金(交易员 capital_usd 之和,无交易员时回退敞口)
    drawdown_pct: float  # 当前回撤百分比(>=0)
    # 待执行决策(已归一化为 dict)
    decision: dict[str, Any]


def _decision_to_dict(decision: Any) -> dict[str, Any]:
    """将 Decision dataclass / dict / pydantic 模型归一化为 dict。"""
    if isinstance(decision, dict):
        return dict(decision)
    if hasattr(decision, "model_dump"):  # pydantic
        return decision.model_dump()
    if hasattr(decision, "__dict__"):
        return {k: v for k, v in vars(decision).items() if not k.startswith("_")}
    return {}


def _d_to_float(value: Any) -> float:
    """Decimal / None -> float。

    2026-07-26 DRY:统一走 common.converters.to_float(原语义:None→0.0)。
    共享版额外处理 NaN/inf + try/except,对 DB 脏数据更稳(Decimal 字段偶发为字符串)。
    """
    result = _to_float_shared(value, default=0.0)
    return result if result is not None else 0.0


# ---------------- 规则基类与内置规则 ----------------


class RiskRule:
    """风控规则抽象基类。

    子类实现 ``evaluate``,返回 ``RiskCheckResult``。规则应保持无状态
    (配置由 ``evaluate`` 入参传入),以便跨租户复用。
    """

    name: str = "base"

    async def evaluate(
        self, ctx: RiskContext, config: dict[str, Any]
    ) -> RiskCheckResult:
        raise NotImplementedError


class MaxExposureRule(RiskRule):
    """最大敞口规则:开仓后总敞口不得超过 ``max_exposure_usd``。

    仅对开仓类决策(buy / sell 开新仓)生效;若超限则尝试缩减 ``amount``
    至刚好不超限(adjusted);若缩减后仍为 0 则拒绝。
    """

    name = "MaxExposure"

    async def evaluate(
        self, ctx: RiskContext, config: dict[str, Any]
    ) -> RiskCheckResult:
        max_exposure = float(config.get("max_exposure_usd", 0) or 0)
        if max_exposure <= 0:
            return RiskCheckResult.approve()
        action = str(ctx.decision.get("action", "")).lower()
        if action in ("hold", "close", ""):
            return RiskCheckResult.approve()

        price = ctx.decision.get("price")
        amount = float(ctx.decision.get("amount", 0) or 0)
        # 无显式价格时用现有持仓的最近价近似(无法估算则按 0 处理,不阻断)
        if price is None:
            for p in ctx.positions:
                if p.symbol == ctx.decision.get("symbol"):
                    price = _d_to_float(p.current_price or p.entry_price)
                    break
        price = float(price) if price is not None else 0.0
        new_value = price * amount
        projected = ctx.exposure_usd + new_value
        if projected <= max_exposure:
            return RiskCheckResult.approve()

        # 尝试调整金额
        remaining = max_exposure - ctx.exposure_usd
        if remaining > 0 and price > 0:
            adj_amount = remaining / price
            if adj_amount > 0:
                adj_decision = dict(ctx.decision)
                adj_decision["amount"] = adj_amount
                return RiskCheckResult.adjust(
                    self.name,
                    f"敞口超限,金额由 {amount} 缩减至 {adj_amount:.6f}",
                    adj_decision,
                    warning=True,
                    max_exposure_usd=max_exposure,
                    projected_exposure_usd=projected,
                )
        return RiskCheckResult.deny(
            self.name,
            f"开仓后敞口 {projected:.2f} 超过上限 {max_exposure:.2f}",
            severity="critical",
            max_exposure_usd=max_exposure,
            projected_exposure_usd=projected,
        )


class MaxSingleLossRule(RiskRule):
    """单仓最大亏损规则:目标 symbol 现有持仓未实现亏损超过阈值则禁止加仓。"""

    name = "MaxSingleLoss"

    async def evaluate(
        self, ctx: RiskContext, config: dict[str, Any]
    ) -> RiskCheckResult:
        max_loss = float(config.get("max_single_loss_usd", 0) or 0)
        if max_loss <= 0:
            return RiskCheckResult.approve()
        symbol = ctx.decision.get("symbol")
        action = str(ctx.decision.get("action", "")).lower()
        # 仅开仓 / 加仓方向需校验;平仓(hold/close)放行
        if action in ("hold", "close", ""):
            return RiskCheckResult.approve()
        for p in ctx.positions:
            if p.symbol != symbol:
                continue
            unrealized = _d_to_float(p.unrealized_pnl)
            if unrealized < 0 and abs(unrealized) > max_loss:
                return RiskCheckResult.deny(
                    self.name,
                    f"{symbol} 当前亏损 {unrealized:.2f} 超过单仓上限 {max_loss:.2f}",
                    severity="warning",
                    symbol=symbol,
                    unrealized_pnl=unrealized,
                    max_single_loss_usd=max_loss,
                )
        return RiskCheckResult.approve()


class MaxDrawdownRule(RiskRule):
    """最大总回撤规则:当前回撤百分比超过 ``max_drawdown_pct`` 则禁止开仓。"""

    name = "MaxDrawdown"

    async def evaluate(
        self, ctx: RiskContext, config: dict[str, Any]
    ) -> RiskCheckResult:
        max_dd = float(config.get("max_drawdown_pct", 0) or 0)
        if max_dd <= 0:
            return RiskCheckResult.approve()
        action = str(ctx.decision.get("action", "")).lower()
        if action in ("hold", "close", ""):
            return RiskCheckResult.approve()
        if ctx.drawdown_pct > max_dd:
            return RiskCheckResult.deny(
                self.name,
                f"当前回撤 {ctx.drawdown_pct:.2f}% 超过上限 {max_dd:.2f}%",
                severity="critical",
                drawdown_pct=ctx.drawdown_pct,
                max_drawdown_pct=max_dd,
            )
        return RiskCheckResult.approve()


class LeverageLimitRule(RiskRule):
    """杠杆上限规则:新开仓杠杆超过 ``leverage_limit`` 则下调至上限(adjusted)。"""

    name = "LeverageLimit"

    async def evaluate(
        self, ctx: RiskContext, config: dict[str, Any]
    ) -> RiskCheckResult:
        limit = int(config.get("leverage_limit", 0) or 0)
        if limit <= 0:
            return RiskCheckResult.approve()
        lev = ctx.decision.get("leverage")
        if lev is None:
            return RiskCheckResult.approve()
        try:
            lev_int = int(lev)
        except (TypeError, ValueError):
            return RiskCheckResult.approve()
        if lev_int <= limit:
            return RiskCheckResult.approve()
        adj_decision = dict(ctx.decision)
        adj_decision["leverage"] = limit
        return RiskCheckResult.adjust(
            self.name,
            f"杠杆 {lev_int} 超过上限,下调至 {limit}",
            adj_decision,
            warning=True,
            original_leverage=lev_int,
            leverage_limit=limit,
        )


class SymbolWhitelistRule(RiskRule):
    """币种白名单规则:决策 symbol 不在白名单则拒绝。空白名单表示不限制。"""

    name = "SymbolWhitelist"

    async def evaluate(
        self, ctx: RiskContext, config: dict[str, Any]
    ) -> RiskCheckResult:
        whitelist = config.get("symbol_whitelist") or []
        if not whitelist:
            return RiskCheckResult.approve()
        symbol = ctx.decision.get("symbol")
        if symbol is None:
            return RiskCheckResult.approve()
        if symbol not in whitelist:
            return RiskCheckResult.deny(
                self.name,
                f"{symbol} 不在币种白名单内",
                severity="warning",
                symbol=symbol,
                whitelist=list(whitelist),
            )
        return RiskCheckResult.approve()


# ---------------- 熔断器 ----------------


class CircuitBreakerState(str, enum.Enum):
    """熔断状态机。"""

    closed = "closed"  # 正常放行
    open = "open"  # 熔断中,拒绝开仓
    half_open = "half_open"  # 冷却后试探,放行一笔探测


@dataclass
class CircuitBreakerSnapshot:
    """熔断状态快照。"""

    state: CircuitBreakerState
    tripped_at: float | None  # unix 时间戳
    reason: str
    cooldown_sec: int

    def is_blocking(self) -> bool:
        """open 状态阻断开仓(half_open 放行探测)。"""
        return self.state == CircuitBreakerState.open


class CircuitBreaker:
    r"""租户级熔断器:基于 Redis 持久化状态。

    状态流转:
        closed  --trip--> open --cooldown--> half_open --probe_ok--> closed
                                          \--probe_fail--> open
    ``trip`` 由 ``RiskEngine`` 在回撤 / 敞口超阈值时调用;
    ``probe`` 在 half_open 状态下放行一笔订单,据结果 close 或重新 trip。
    """

    def __init__(self, tenant_id: uuid.UUID, cooldown_sec: int = 300) -> None:
        self.tenant_id = tenant_id
        self.cooldown_sec = cooldown_sec
        self._key = _CIRCUIT_BREAKER_KEY.format(tenant_id=tenant_id)

    # per-tenant 锁,防止 half_open 竞态
    # (两个并发 check 同时通过 half_open,导致两笔探测单同时放行)
    _half_open_locks: dict[uuid.UUID, asyncio.Lock] = {}
    _locks_guard = asyncio.Lock()

    @classmethod
    async def _get_half_open_lock(cls, tenant_id: uuid.UUID) -> asyncio.Lock:
        """获取(或创建)租户级 half_open 锁。"""
        async with cls._locks_guard:
            lock = cls._half_open_locks.get(tenant_id)
            if lock is None:
                lock = asyncio.Lock()
                cls._half_open_locks[tenant_id] = lock
            return lock

    def _record_state(self, snap: CircuitBreakerSnapshot) -> None:
        """同步熔断状态到 Prometheus 指标(0=closed 0.5=half_open 1=open)。

        供风控看板与 CircuitBreakerOpen 告警消费;指标记录失败不阻断主流程。
        """
        try:
            set_circuit_breaker_state(
                tenant_id=str(self.tenant_id), state=snap.state.value
            )
        except Exception:  # noqa: BLE001
            pass

    async def get_state(self) -> CircuitBreakerSnapshot:
        """读取当前熔断状态;Redis 故障时返回 closed(故障开放,不阻断)。"""
        try:
            redis = get_redis()
            raw = await redis.get(self._key)
        except Exception as exc:  # noqa: BLE001
            logger.warning("读取熔断状态失败 tenant=%s err=%s", self.tenant_id, exc)
            return CircuitBreakerSnapshot(
                CircuitBreakerState.closed, None, "", self.cooldown_sec
            )
        if not raw:
            return CircuitBreakerSnapshot(
                CircuitBreakerState.closed, None, "", self.cooldown_sec
            )
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return CircuitBreakerSnapshot(
                CircuitBreakerState.closed, None, "", self.cooldown_sec
            )
        snap = CircuitBreakerSnapshot(
            state=CircuitBreakerState(data.get("state", "closed")),
            tripped_at=data.get("tripped_at"),
            reason=data.get("reason", ""),
            cooldown_sec=int(data.get("cooldown_sec", self.cooldown_sec)),
        )
        self._record_state(snap)
        return snap

    async def _save(self, snap: CircuitBreakerSnapshot) -> None:
        try:
            redis = get_redis()
            await redis.set(
                self._key,
                json.dumps(
                    {
                        "state": snap.state.value,
                        "tripped_at": snap.tripped_at,
                        "reason": snap.reason,
                        "cooldown_sec": snap.cooldown_sec,
                    }
                ),
                ex=_CIRCUIT_BREAKER_TTL_SEC,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("保存熔断状态失败 tenant=%s err=%s", self.tenant_id, exc)

    async def trip(self, reason: str, cooldown_sec: int | None = None) -> None:
        """触发熔断(进入 open),并发送通知事件。"""
        cd = cooldown_sec or self.cooldown_sec
        snap = CircuitBreakerSnapshot(
            CircuitBreakerState.open,
            datetime.now(tz=timezone.utc).timestamp(),
            reason,
            cd,
        )
        await self._save(snap)
        self._record_state(snap)
        logger.warning("熔断触发 tenant=%s reason=%s", self.tenant_id, reason)
        await emit_event(
            "risk.circuit_breaker.trip",
            {
                "tenant_id": str(self.tenant_id),
                "reason": reason,
                "cooldown_sec": cd,
            },
        )

    async def try_half_open(self) -> bool:
        """若已过冷却期,迁移到 half_open 并返回 True(允许探测)。

        加 per-tenant 锁防止竞态——两个并发 check 同时读到 open 状态,
        都通过冷却检查并写入 half_open,导致两笔探测单同时放行。锁确保只有一个
        调用完成 open→half_open 迁移,第二个调用看到 half_open(非 open)后返回 False。
        """
        lock = await self._get_half_open_lock(self.tenant_id)
        async with lock:
            snap = await self.get_state()
            if snap.state != CircuitBreakerState.open:
                return False
            if snap.tripped_at is None:
                return False
            now = datetime.now(tz=timezone.utc).timestamp()
            if now - snap.tripped_at < snap.cooldown_sec:
                return False
            half_snap = CircuitBreakerSnapshot(
                CircuitBreakerState.half_open, snap.tripped_at, snap.reason, snap.cooldown_sec
            )
            await self._save(half_snap)
            self._record_state(half_snap)
            logger.info("熔断进入 half_open tenant=%s", self.tenant_id)
            return True

    async def close(self) -> None:
        """恢复正常(closed)。"""
        snap = await self.get_state()
        if snap.state == CircuitBreakerState.closed:
            return
        closed_snap = CircuitBreakerSnapshot(
            CircuitBreakerState.closed, None, "", self.cooldown_sec
        )
        await self._save(closed_snap)
        self._record_state(closed_snap)
        logger.info("熔断恢复 closed tenant=%s", self.tenant_id)

    async def reset(self) -> None:
        """手动重置熔断(管理接口调用)。"""
        await self._save(
            CircuitBreakerSnapshot(CircuitBreakerState.closed, None, "", self.cooldown_sec)
        )
        logger.info("熔断手动重置 tenant=%s", self.tenant_id)


# ---------------- 风控引擎 ----------------


class RiskEngine:
    """风控规则引擎:注册规则、加载配置、串联校验、触发熔断。

    被 ``ExecutionOrchestrator`` 在下单前调用:
        result = await risk_engine.check(tenant_id, trader_id, decision)
        if not result.approved: 阻断下单
        if result.adjusted_decision: 用调整后的决策下单
    """

    _instance: RiskEngine | None = None

    def __init__(self) -> None:
        self._rules: list[RiskRule] = []
        # 注册内置规则(顺序即校验顺序)
        self.register(MaxExposureRule())
        self.register(MaxSingleLossRule())
        self.register(MaxDrawdownRule())
        self.register(LeverageLimitRule())
        self.register(SymbolWhitelistRule())
        # 风控配置双层缓存(L1 本地 15s + L2 Redis 60s)
        # 避免每次 check 都查 DB,热点路径不触碰数据库
        self._config_cache = DualLayerCache(
            prefix="risk:config",
            local_ttl_sec=15.0,
            redis_ttl_sec=60,
        )

    @classmethod
    def get_instance(cls) -> RiskEngine:
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        cls._instance = None

    def register(self, rule: RiskRule) -> None:
        """注册规则(追加到校验链尾部)。"""
        self._rules.append(rule)

    # ---- 配置加载 ----

    async def _load_config(
        self, tenant_id: uuid.UUID, trader_id: uuid.UUID | None
    ) -> dict[str, Any]:
        """加载风控配置(优先双层缓存,未命中查 DB 并回填)。

        缓存策略:L1 本地 15s + L2 Redis 60s。风控配置变更频率低,
        短暂不一致可接受(最多 15s 本地 / 60s Redis 后刷新)。
        缓存失败时透明降级到直接查 DB。
        """
        cache_key = stable_key(str(tenant_id), str(trader_id) if trader_id else "none")
        # 尝试缓存命中
        cached = await self._config_cache.get(cache_key)
        if cached is not None:
            try:
                return json.loads(cached) if isinstance(cached, str) else cached
            except (json.JSONDecodeError, TypeError):
                logger.debug("[risk] 配置缓存反序列化失败,回退 DB")

        # 缓存未命中,从 DB 加载
        config = await self._load_config_from_db(tenant_id, trader_id)
        # 写入缓存(JSON 序列化,兼容 Redis 存储)
        try:
            await self._config_cache.set(cache_key, json.dumps(config, default=str))
        except Exception as exc:  # noqa: BLE001 - 缓存写入失败不阻断
            logger.debug("[risk] 配置缓存写入失败: %s", exc)
        return config

    async def _load_config_from_db(
        self, tenant_id: uuid.UUID, trader_id: uuid.UUID | None
    ) -> dict[str, Any]:
        """从 DB 加载配置:租户级 + 交易员级覆盖。"""
        tenant_layer: dict[str, Any] = {}
        trader_layer: dict[str, Any] = {}
        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(RiskConfig).where(
                    RiskConfig.tenant_id == tenant_id,
                    RiskConfig.is_active.is_(True),
                )
            )
            for cfg in result.scalars().all():
                if cfg.trader_id is None:
                    tenant_layer = cfg.config or {}
                elif cfg.trader_id == trader_id:
                    trader_layer = cfg.config or {}
        return _merge_config(tenant_layer, trader_layer)

    # ---- 上下文构建 ----

    async def _fetch_positions(
        self, tenant_id: uuid.UUID, trader_id: uuid.UUID | None
    ) -> list[Position]:
        """从本地 Position 表读取 open 持仓(交易员级或租户级)。"""
        async with AsyncSessionLocal() as session:
            stmt = select(Position).where(
                Position.tenant_id == tenant_id,
                Position.status == PositionStatus.open,
            )
            if trader_id is not None:
                stmt = stmt.where(Position.trader_id == trader_id)
            result = await session.execute(stmt)
            return list(result.scalars().all())

    async def _fetch_capital(
        self, tenant_id: uuid.UUID, trader_id: uuid.UUID | None
    ) -> float:
        """读取分配资金(交易员 capital_usd);无交易员时取租户全部交易员之和。"""
        from common.models import Trader

        async with AsyncSessionLocal() as session:
            stmt = select(Trader).where(Trader.tenant_id == tenant_id)
            if trader_id is not None:
                stmt = stmt.where(Trader.id == trader_id)
            result = await session.execute(stmt)
            total = Decimal("0")
            for t in result.scalars().all():
                total += t.capital_usd or Decimal("0")
        return float(total)

    def _aggregate(self, positions: list[Position], capital: float) -> tuple[float, float, float, float]:
        """聚合敞口 / 未实现 / 已实现 / 回撤。

        优化:用 Decimal 累加避免浮点误差(Position 字段本就是 Numeric/Decimal),
        最终转 float 返回以保持 RiskContext API 向后兼容。
        """
        exposure = Decimal("0")
        unrealized = Decimal("0")
        realized = Decimal("0")
        for p in positions:
            price = p.current_price or p.entry_price or Decimal("0")
            amount = p.amount or Decimal("0")
            exposure += abs(amount) * price
            unrealized += p.unrealized_pnl or Decimal("0")
            realized += p.realized_pnl or Decimal("0")
        total_pnl = realized + unrealized
        # 回撤:亏损部分相对资金的百分比(无资金时回退 0,避免除零)
        if capital > 0 and total_pnl < 0:
            drawdown_pct = float(abs(total_pnl)) / capital * 100.0
        else:
            drawdown_pct = 0.0
        return float(exposure), float(unrealized), float(realized), drawdown_pct

    async def _build_context(
        self,
        tenant_id: uuid.UUID,
        trader_id: uuid.UUID | None,
        decision: Any,
    ) -> RiskContext:
        positions = await self._fetch_positions(tenant_id, trader_id)
        capital = await self._fetch_capital(tenant_id, trader_id)
        exposure, unrealized, realized, drawdown = self._aggregate(positions, capital)
        return RiskContext(
            tenant_id=tenant_id,
            trader_id=trader_id,
            positions=positions,
            exposure_usd=exposure,
            total_unrealized_pnl=unrealized,
            total_realized_pnl=realized,
            capital_usd=capital,
            drawdown_pct=drawdown,
            decision=_decision_to_dict(decision),
        )

    # ---- 主入口 ----

    async def check(
        self,
        tenant_id: uuid.UUID,
        trader_id: uuid.UUID | None,
        decision: Any,
    ) -> RiskCheckResult:
        """对决策执行风控校验,返回 ``RiskCheckResult``。

        流程:
        1. 加载配置(租户 + 交易员级);
        2. 检查熔断状态(open -> 尝试 half_open -> 否则拒绝);
        3. 构建上下文,熔断阈值检查(回撤 / 敞口超阈值 -> trip + 拒绝);
        4. 串联执行规则,首个 denial 即返回;adjust 累积到调整后的决策;
        5. half_open 探测成功 -> 关闭熔断。

        全程延迟通过 ``monitor.track(STAGE_RISK)`` 记录,
        供 ``trading_latency_seconds`` 直方图与 200ms 阈值告警消费。
        """
        async with monitor.track(STAGE_RISK):
            return await self._check_impl(tenant_id, trader_id, decision)

    async def _check_impl(
        self,
        tenant_id: uuid.UUID,
        trader_id: uuid.UUID | None,
        decision: Any,
    ) -> RiskCheckResult:
        """``check`` 的实际实现(分离以包裹延迟监控,逻辑不变)。"""
        config = await self._load_config(tenant_id, trader_id)
        cooldown = int(config.get("circuit_breaker_cooldown_sec", 300))
        cb = CircuitBreaker(tenant_id, cooldown_sec=cooldown)

        # 1. 熔断状态检查
        snap = await cb.get_state()
        if snap.state == CircuitBreakerState.open:
            if await cb.try_half_open():
                snap = await cb.get_state()
            else:
                result = RiskCheckResult.deny(
                    "CircuitBreaker",
                    f"熔断中(剩余冷却),原因: {snap.reason or '未知'}",
                    severity="critical",
                    circuit_breaker_state=snap.state.value,
                    tripped_at=snap.tripped_at,
                )
                await emit_event(
                    "risk.order.denied",
                    {
                        "tenant_id": str(tenant_id),
                        "trader_id": str(trader_id) if trader_id else None,
                        "rule": "CircuitBreaker",
                        "reason": result.reason,
                    },
                )
                return result

        # 2. 上下文 + 熔断阈值
        ctx = await self._build_context(tenant_id, trader_id, decision)
        # 记录租户回撤指标(供 HighDrawdown 告警与风控看板)
        try:
            set_tenant_drawdown_pct(
                tenant_id=str(tenant_id), drawdown_pct=ctx.drawdown_pct
            )
        except Exception:  # noqa: BLE001
            pass
        cb_dd = float(config.get("circuit_breaker_drawdown_pct", 0) or 0)
        cb_exp = float(config.get("circuit_breaker_exposure_usd", 0) or 0)
        trip_reason = ""
        if cb_dd > 0 and ctx.drawdown_pct >= cb_dd:
            trip_reason = f"回撤 {ctx.drawdown_pct:.2f}% >= 阈值 {cb_dd:.2f}%"
        elif cb_exp > 0 and ctx.exposure_usd >= cb_exp:
            trip_reason = f"敞口 {ctx.exposure_usd:.2f} >= 阈值 {cb_exp:.2f}"
        if trip_reason:
            await cb.trip(trip_reason, cooldown_sec=cooldown)
            result = RiskCheckResult.deny(
                "CircuitBreaker",
                f"触发熔断: {trip_reason}",
                severity="critical",
                drawdown_pct=ctx.drawdown_pct,
                exposure_usd=ctx.exposure_usd,
            )
            await emit_event(
                "risk.order.denied",
                {
                    "tenant_id": str(tenant_id),
                    "trader_id": str(trader_id) if trader_id else None,
                    "rule": "CircuitBreaker",
                    "reason": result.reason,
                },
            )
            return result

        # 3. 串联规则
        adjusted_decision: dict[str, Any] | None = None
        for rule in self._rules:
            # 调整后的决策需传递给后续规则(以调整后的 amount / leverage 再校验)
            if adjusted_decision is not None:
                ctx.decision = adjusted_decision
            try:
                r = await rule.evaluate(ctx, config)
            except Exception as exc:  # noqa: BLE001 - 单规则异常视为拒绝
                logger.exception("风控规则 %s 异常: %s", rule.name, exc)
                return RiskCheckResult.deny(
                    rule.name,
                    f"规则执行异常: {exc}",
                    severity="critical",
                )
            if r.status == RiskDecision.denied:
                await emit_event(
                    "risk.order.denied",
                    {
                        "tenant_id": str(tenant_id),
                        "trader_id": str(trader_id) if trader_id else None,
                        "rule": rule.name,
                        "reason": r.reason,
                    },
                )
                return r
            if r.status == RiskDecision.adjusted and r.adjusted_decision is not None:
                if adjusted_decision is None:
                    adjusted_decision = dict(ctx.decision)
                adjusted_decision.update(r.adjusted_decision)
                logger.info(
                    "风控调整 tenant=%s rule=%s reason=%s",
                    tenant_id,
                    rule.name,
                    r.reason,
                )
                await emit_event(
                    "risk.order.adjusted",
                    {
                        "tenant_id": str(tenant_id),
                        "trader_id": str(trader_id) if trader_id else None,
                        "rule": rule.name,
                        "reason": r.reason,
                    },
                )

        # 4. half_open 探测成功 -> 恢复
        if snap.state == CircuitBreakerState.half_open:
            await cb.close()

        if adjusted_decision is not None:
            return RiskCheckResult.adjust(
                "Composite",
                "决策经风控调整后放行",
                adjusted_decision,
                severity="info",
            )
        return RiskCheckResult.approve()


__all__ = [
    "DEFAULT_RISK_CONFIG",
    "RiskDecision",
    "RiskCheckResult",
    "RiskContext",
    "RiskRule",
    "MaxExposureRule",
    "MaxSingleLossRule",
    "MaxDrawdownRule",
    "LeverageLimitRule",
    "SymbolWhitelistRule",
    "CircuitBreakerState",
    "CircuitBreakerSnapshot",
    "CircuitBreaker",
    "RiskEngine",
]
