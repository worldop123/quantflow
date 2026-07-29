"""策略自进化统一编排器:调度 RL 训练 / GA 寻优 / LLM 反思三条进化路径。

核心职责:
- ``run_rl_evolution``:拉真实历史 K 线 → RL 在线训练 → walk-forward + 蒙特卡洛
  验证 → 灰度晋升 → ``EvolutionLog`` 落库(闭环);
- ``run_ga_evolution``:DEAP 遗传算法寻优 → walk-forward 验证 → 灰度上线 →
  ``EvolutionLog`` 落库(闭环);
- ``run_reflection_evolution``:平仓后结果反馈 DeepSeek 反思模块(注入下次决策
  上下文),反思结论版本化落库(闭环);
- ``run_daily_evolution``:每日定时并发调度启用的进化路径(任一路径失败不阻断其他)。

设计要点:
- 三条路径相互独立,可并发执行(``asyncio.gather(return_exceptions=True)``);
- RL 训练与 GA 寻优的同步阻塞部分已由各自模块用 ``asyncio.to_thread`` 包装,
  编排器仅做 async 编排;
- 所有进化事件统一写 ``EvolutionLog``(rl / ga / reflection),含前后绩效指标、
  验证状态、是否推广上线,供审计与复盘;
- 灰度控制由 ``ModelValidator.validate_and_promote`` / ``GAOptimizer.optimize_and_promote``
  实现(canary 10% 起步),编排器记录最终决策。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select

from ai.evolution.ga_optimizer import GAOptimizer, ParamSpec
from ai.evolution.reflection import (
    DecisionContext,
    ReflectionEngine,
    TradeResult,
)
from ai.rl.gym_env import CryptoTradingEnv
from ai.rl.trainer import ALGO_PPO, ALGO_SAC, DEFAULT_TOTAL_TIMESTEPS, RLTrainer
from ai.rl.validator import ModelValidator
from ai.tradingagents_service.memory_adapter import (
    generate_reflection_from_pnl,
    save_strategy_memory,
)
from common.db import AsyncSessionLocal
from common.models import (
    DecisionLog,
    EvolutionLog,
    Position,
    PositionStatus,
    StrategyMemory,
    StrategyVersion,
)

logger = logging.getLogger(__name__)

# 默认 K 线回看长度(训练 + 验证用)
DEFAULT_KLINE_LIMIT: int = 1000
# 默认 RL 算法
DEFAULT_ALGORITHM: str = ALGO_PPO


@dataclass
class EvolutionOutcome:
    """单条进化路径的执行结果。

    Attributes:
        path: 进化路径(``rl`` / ``ga`` / ``reflection``)。
        status: 执行状态(``success`` / ``failed`` / ``skipped``)。
        approved: 是否通过验证并灰度上线(rl / ga);反思恒为 True。
        reason: 状态说明(含失败原因)。
        detail: 详细结果(训练指标 / 验证指标 / 反思结论等)。
        evolution_log_id: 对应 ``EvolutionLog`` 记录 ID(失败时可能为空)。
    """

    path: str
    status: str
    approved: bool = False
    reason: str = ""
    detail: dict[str, Any] = field(default_factory=dict)
    evolution_log_id: uuid.UUID | None = None


class EvolutionOrchestrator:
    """策略自进化统一编排器。

    Args:
        validator: RL 模型验证器;默认 ``None`` 时创建默认实例。
        ga_optimizer: GA 寻优器;默认 ``None`` 时创建默认实例。
        reflection: LLM 反思引擎;默认 ``None`` 时创建默认实例。
    """

    def __init__(
        self,
        *,
        validator: ModelValidator | None = None,
        ga_optimizer: GAOptimizer | None = None,
        reflection: ReflectionEngine | None = None,
    ) -> None:
        self._validator: ModelValidator = validator or ModelValidator()
        self._ga: GAOptimizer = ga_optimizer or GAOptimizer()
        self._reflection: ReflectionEngine = reflection or ReflectionEngine()

    # ---------------- RL 进化路径 ----------------

    async def run_rl_evolution(
        self,
        *,
        tenant_id: uuid.UUID,
        trader_id: str,
        strategy_id: str,
        exchange: str,
        symbol: str,
        timeframe: str = "1h",
        limit: int = DEFAULT_KLINE_LIMIT,
        algorithm: str = DEFAULT_ALGORITHM,
        total_timesteps: int = DEFAULT_TOTAL_TIMESTEPS,
        use_ccxt: bool = False,
        is_testnet: bool = False,
        env_kwargs: dict[str, Any] | None = None,
        seed: int | None = None,
    ) -> EvolutionOutcome:
        """RL 在线训练 + 验证 + 灰度晋升闭环。

        流程:
        1. ``CryptoTradingEnv.create`` 拉取真实历史 K 线(TimescaleDB / CCXT);
        2. ``RLTrainer.train`` 在线训练(或增量微调)PPO / SAC;
        3. 加载新模型,读取上一线上版本作为对比基准;
        4. ``ModelValidator.validate_and_promote`` walk-forward + 蒙特卡洛验证 + 灰度;
        5. ``EvolutionLog``(type=rl)落库。

        Args:
            tenant_id: 租户 ID。
            trader_id: 交易员 ID(字符串,用于隔离模型存盘目录)。
            strategy_id: 策略标识(如 ``rl_ppo_btc``)。
            exchange / symbol / timeframe: 行情来源。
            limit: K 线回看长度。
            algorithm: ``ppo`` / ``sac``(离散动作空间时强制 PPO)。
            total_timesteps: 训练步数。
            use_ccxt: 强制用 CCXT 拉取(忽略 DB)。
            is_testnet: CCXT testnet。
            env_kwargs: 传递给 ``CryptoTradingEnv`` 的参数(window / fee_rate 等)。
            seed: 随机种子。

        Returns:
            ``EvolutionOutcome`` 含训练与验证结果。
        """
        kwargs: dict[str, Any] = dict(env_kwargs or {})
        try:
            # 1) 拉取真实历史 K 线并构造环境
            env = await CryptoTradingEnv.create(
                exchange=exchange,
                symbol=symbol,
                timeframe=timeframe,
                limit=limit,
                use_ccxt=use_ccxt,
                is_testnet=is_testnet,
                **kwargs,
            )
        except Exception as exc:  # noqa: BLE001 - 行情拉取失败阻断该路径
            logger.exception("[evolution-rl] 拉取 K 线失败 %s %s: %s", exchange, symbol, exc)
            return EvolutionOutcome(
                path="rl", status="failed", reason=f"拉取 K 线失败: {exc}"
            )

        # 复用同一份 K 线做训练与验证(保证一致性)
        # CryptoTradingEnv 将真实 K 线存于 ``_klines``(np.ndarray),此处取回供验证
        klines: list[list[float]] = env._klines.tolist()  # noqa: SLF001 - 复用 env 已拉取的真实 K 线

        try:
            # 2) RL 在线训练
            trainer = RLTrainer(trader_id=trader_id, algorithm=algorithm)
            train_result = await trainer.train(
                env, total_timesteps=total_timesteps, seed=seed
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("[evolution-rl] 训练失败 trader=%s: %s", trader_id, exc)
            return EvolutionOutcome(
                path="rl", status="failed", reason=f"RL 训练失败: {exc}"
            )

        # 3) 加载新模型 + 读取上一线上版本基准
        try:
            new_model = self._load_sb3_model(
                train_result.model_path, train_result.algorithm
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("[evolution-rl] 加载新模型失败: %s", train_result.model_path)
            return EvolutionOutcome(
                path="rl", status="failed", reason=f"加载新模型失败: {exc}"
            )

        old_model_path, old_metrics = await self._current_production_model(
            tenant_id, strategy_id
        )

        # 4) walk-forward + 蒙特卡洛验证 + 灰度晋升
        try:
            promotion = await self._validator.validate_and_promote(
                tenant_id=tenant_id,
                strategy_id=strategy_id,
                new_model=new_model,
                klines=klines,
                old_model_path=old_model_path,
                old_metrics=old_metrics,
                **kwargs,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("[evolution-rl] 验证失败 trader=%s: %s", trader_id, exc)
            return EvolutionOutcome(
                path="rl",
                status="failed",
                reason=f"验证失败: {exc}",
                detail={"train_result": _train_result_dict(train_result)},
            )

        # 5) EvolutionLog 落库
        after_metrics = (
            promotion.new_metrics.to_dict() if promotion.new_metrics is not None else {}
        )
        log_id = await self._write_evolution_log(
            tenant_id=tenant_id,
            trader_id=_to_uuid(trader_id),
            type="rl",
            before_metrics=old_metrics or {},
            after_metrics=after_metrics,
            status="promoted" if promotion.approved else "rejected",
            approved=promotion.approved,
            detail={
                "algorithm": train_result.algorithm,
                "total_timesteps": train_result.total_timesteps,
                "is_incremental": train_result.is_incremental,
                "model_path": train_result.model_path,
                "train_metrics": train_result.train_metrics,
                "traffic_pct": promotion.traffic_pct,
                "reason": promotion.reason,
                "elapsed_sec": train_result.elapsed_sec,
            },
        )

        return EvolutionOutcome(
            path="rl",
            status="success",
            approved=promotion.approved,
            reason=promotion.reason,
            detail={
                "train_result": _train_result_dict(train_result),
                "validation": after_metrics,
                "traffic_pct": promotion.traffic_pct,
                "old_model_path": old_model_path,
            },
            evolution_log_id=log_id,
        )

    # ---------------- GA 进化路径 ----------------

    async def run_ga_evolution(
        self,
        *,
        tenant_id: uuid.UUID,
        strategy_id: str,
        param_specs: list[ParamSpec],
        backtest_fn,
        klines: list[list[float]],
        trader_id: str | None = None,
        seed: int | None = None,
    ) -> EvolutionOutcome:
        """GA 参数寻优 + walk-forward 验证 + 灰度上线闭环。

        ``GAOptimizer.optimize_and_promote`` 内部完成寻优、验证与灰度上线
        (写 ``StrategyVersion``);编排器补写 ``EvolutionLog``(type=ga)。

        Args:
            tenant_id: 租户 ID。
            strategy_id: 策略标识。
            param_specs: 参数规格列表。
            backtest_fn: 回测函数(同步,接收参数字典,返回含 sharpe / max_drawdown 的指标)。
            klines: walk-forward 验证用 K 线。
            trader_id: 交易员 ID(可选)。
            seed: 随机种子。

        Returns:
            ``EvolutionOutcome`` 含寻优与上线结果。
        """
        try:
            result = await self._ga.optimize_and_promote(
                tenant_id=tenant_id,
                strategy_id=strategy_id,
                param_specs=param_specs,
                backtest_fn=backtest_fn,
                klines=klines,
                seed=seed,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("[evolution-ga] 寻优失败 strategy=%s: %s", strategy_id, exc)
            return EvolutionOutcome(
                path="ga", status="failed", reason=f"GA 寻优失败: {exc}"
            )

        promoted = bool(result.get("promoted"))
        ga_result = result.get("ga_result", {})
        validated = result.get("validated_metrics", {})

        log_id = await self._write_evolution_log(
            tenant_id=tenant_id,
            trader_id=_to_uuid(trader_id),
            type="ga",
            before_metrics={},
            after_metrics=validated,
            status="promoted" if promoted else "rejected",
            approved=promoted,
            detail={
                "best_params": ga_result.get("best_params"),
                "best_fitness": ga_result.get("best_fitness"),
                "best_metrics": ga_result.get("best_metrics"),
                "generations": ga_result.get("generations"),
                "reason": result.get("reason"),
            },
        )

        return EvolutionOutcome(
            path="ga",
            status="success",
            approved=promoted,
            reason=str(result.get("reason", "")),
            detail={
                "best_params": ga_result.get("best_params"),
                "best_fitness": ga_result.get("best_fitness"),
                "validated_metrics": validated,
            },
            evolution_log_id=log_id,
        )

    # ---------------- LLM 反思进化路径 ----------------

    async def run_reflection_evolution(
        self,
        *,
        tenant_id: uuid.UUID,
        trade_result: TradeResult,
        decision_context: DecisionContext,
        trader_id: uuid.UUID | None = None,
    ) -> EvolutionOutcome:
        """平仓后结果反馈 DeepSeek 反思模块(注入下次决策上下文)。

        ``ReflectionEngine.reflect_on_trade`` 内部完成反思与 ``EvolutionLog`` 落库;
        编排器仅包装为统一的 ``EvolutionOutcome``。

        Args:
            tenant_id: 租户 ID。
            trade_result: 已平仓交易结果。
            decision_context: 开仓时的决策上下文。
            trader_id: 交易员 ID。

        Returns:
            ``EvolutionOutcome`` 含反思结论摘要。
        """
        try:
            reflection = await self._reflection.reflect_on_trade(
                trade_result,
                decision_context,
                tenant_id=tenant_id,
                trader_id=trader_id,
            )
        except Exception as exc:  # noqa: BLE001 - DeepSeek 调用失败不降级,上抛
            logger.exception(
                "[evolution-reflection] 反思失败 trade=%s: %s",
                trade_result.trade_id, exc,
            )
            return EvolutionOutcome(
                path="reflection",
                status="failed",
                reason=f"LLM 反思失败(DeepSeek 不降级): {exc}",
            )

        return EvolutionOutcome(
            path="reflection",
            status="success",
            approved=True,
            reason=f"反思完成({reflection.outcome}, pnl={reflection.pnl_pct:.2%})",
            detail={
                "trade_id": reflection.trade_id,
                "symbol": reflection.symbol,
                "outcome": reflection.outcome,
                "next_decision_hint": reflection.next_decision_hint,
                "lessons": reflection.lessons,
                "prompt_version": reflection.prompt_version,
                "model": reflection.model,
                "usage_tokens": reflection.usage_tokens,
            },
        )

    async def run_strategy_improvement(
        self,
        *,
        tenant_id: uuid.UUID,
        strategy_id: str,
        strategy_metrics: dict[str, Any],
        trader_id: uuid.UUID | None = None,
    ) -> EvolutionOutcome:
        """策略绩效归因 + LLM 自迭代提示词(18.2)。"""
        try:
            improvement = await self._reflection.generate_strategy_improvement(
                strategy_metrics,
                tenant_id=tenant_id,
                strategy_id=strategy_id,
                trader_id=trader_id,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception(
                "[evolution-reflection] 归因失败 strategy=%s: %s", strategy_id, exc
            )
            return EvolutionOutcome(
                path="reflection",
                status="failed",
                reason=f"LLM 归因失败(DeepSeek 不降级): {exc}",
            )
        return EvolutionOutcome(
            path="reflection",
            status="success",
            approved=bool(improvement.prompt_update),
            reason=f"归因完成,prompt v{improvement.prompt_version}",
            detail={
                "attribution": improvement.attribution,
                "improvement_suggestions": improvement.improvement_suggestions,
                "prompt_update": improvement.prompt_update,
                "prompt_version": improvement.prompt_version,
                "model": improvement.model,
                "usage_tokens": improvement.usage_tokens,
            },
        )

    # ---------------- 策略记忆反思扫描 ----------------

    async def trigger_strategy_reflection(
        self,
        tenant_id: uuid.UUID,
        symbol: str | None = None,
    ) -> int:
        """批量扫描近 24h 已平仓持仓,拉取 realized_pnl 落库策略记忆。

        遍历租户内近 24h 关闭的 ``Position``(status=closed),按品种定位平仓前最近一条
        ``DecisionLog``,读取 ``realized_pnl`` 调用 ``generate_reflection_from_pnl``
        生成反思,经 ``save_strategy_memory`` 落库(同 ``decision_id`` 去重)。``symbol``
        指定时仅扫描该品种。用于每日进化循环中沉淀实现收益反思,反哺后续决策。

        Args:
            tenant_id: 租户 ID。
            symbol: 可选品种过滤;None 时扫描租户全部品种。

        Returns:
            新落库的策略记忆条数。
        """
        cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
        try:
            async with AsyncSessionLocal() as session:
                stmt = (
                    select(Position)
                    .where(
                        Position.tenant_id == tenant_id,
                        Position.status == PositionStatus.closed,
                        Position.closed_at.isnot(None),
                        Position.closed_at >= cutoff,
                    )
                    .order_by(Position.closed_at.desc())
                )
                if symbol is not None:
                    stmt = stmt.where(Position.symbol == symbol)
                result = await session.execute(stmt)
                positions = list(result.scalars().all())
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[evolution-memory] 扫描已平仓持仓失败 tenant=%s: %s",
                tenant_id, exc,
            )
            return 0

        count = 0
        for pos in positions:
            dlog = await self._latest_decision_before(
                tenant_id, pos.symbol, pos.closed_at
            )
            if dlog is None:
                continue
            if await self._has_strategy_memory(dlog.id):
                continue  # 同 decision_id 已记录,跳过去重

            dj = getattr(dlog, "decision_json", {}) or {}
            rating = dj.get("rating") or dj.get("action") or "N/A"
            realized = getattr(pos, "realized_pnl", None)
            reflection = generate_reflection_from_pnl(rating, realized, None)
            if not reflection:
                continue
            exchange = pos.exchange.value if pos.exchange is not None else ""
            mem = await save_strategy_memory(
                tenant_id=tenant_id,
                trader_id=getattr(dlog, "trader_id", None),
                symbol=pos.symbol,
                exchange=exchange,
                decision_id=dlog.id,
                rating=str(rating),
                reflection=reflection,
                realized_pnl=realized,
            )
            if mem is not None:
                count += 1
        logger.info(
            "[evolution-memory] 策略记忆反思完成 tenant=%s symbol=%s 新增=%d",
            tenant_id, symbol, count,
        )
        return count

    # ---------------- 每日统一调度 ----------------

    async def run_daily_evolution(
        self,
        *,
        tenant_id: uuid.UUID,
        rl_config: dict[str, Any] | None = None,
        ga_config: dict[str, Any] | None = None,
        reflection_config: dict[str, Any] | None = None,
    ) -> list[EvolutionOutcome]:
        """每日定时并发调度启用的进化路径。

        每条路径的配置为 ``None`` 时跳过;三条路径并发执行,任一失败不阻断其他
        (``asyncio.gather(return_exceptions=True)``)。

        Args:
            tenant_id: 租户 ID。
            rl_config: ``run_rl_evolution`` 的关键字参数(不含 tenant_id)。
            ga_config: ``run_ga_evolution`` 的关键字参数(不含 tenant_id)。
            reflection_config: ``run_reflection_evolution`` 的关键字参数(不含 tenant_id)。

        Returns:
            各路径的 ``EvolutionOutcome`` 列表(按 rl / ga / reflection 顺序)。
        """
        # 策略记忆反思:扫描近 24h 已平仓持仓,沉淀实现收益反思(失败不阻断)
        try:
            await self.trigger_strategy_reflection(tenant_id=tenant_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[evolution-daily] 策略记忆反思异常: %s", exc)

        tasks: list[tuple[str, Any]] = []
        if rl_config:
            tasks.append(("rl", self.run_rl_evolution(tenant_id=tenant_id, **rl_config)))
        if ga_config:
            tasks.append(("ga", self.run_ga_evolution(tenant_id=tenant_id, **ga_config)))
        if reflection_config:
            tasks.append(
                ("reflection", self.run_reflection_evolution(
                    tenant_id=tenant_id, **reflection_config
                ))
            )

        if not tasks:
            logger.info("[evolution-daily] 无启用的进化路径,跳过")
            return []

        results = await asyncio.gather(
            *(coro for _, coro in tasks), return_exceptions=True
        )
        outcomes: list[EvolutionOutcome] = []
        for (name, _), res in zip(tasks, results):
            if isinstance(res, Exception):
                logger.exception(
                    "[evolution-daily] 路径 %s 异常: %s", name, res
                )
                outcomes.append(EvolutionOutcome(
                    path=name, status="failed", reason=f"路径异常: {res}"
                ))
            elif isinstance(res, EvolutionOutcome):
                outcomes.append(res)
            else:
                outcomes.append(EvolutionOutcome(
                    path=name, status="failed", reason=f"未知返回类型: {type(res)}"
                ))
        logger.info(
            "[evolution-daily] 调度完成: %s",
            {o.path: o.status for o in outcomes},
        )
        return outcomes

    # ---------------- 内部辅助 ----------------

    @staticmethod
    async def _latest_decision_before(
        tenant_id: uuid.UUID, symbol: str, closed_at: datetime
    ) -> DecisionLog | None:
        """定位该品种在 ``closed_at`` 之前最近一条 ``DecisionLog``(平仓对应的开仓决策)。

        按 ``decision_json.symbol`` 过滤;查询失败时返回 None。
        """
        try:
            async with AsyncSessionLocal() as session:
                result = await session.execute(
                    select(DecisionLog)
                    .where(
                        DecisionLog.tenant_id == tenant_id,
                        DecisionLog.decision_json["symbol"].astext == symbol,
                        DecisionLog.timestamp <= closed_at,
                    )
                    .order_by(DecisionLog.timestamp.desc())
                    .limit(1)
                )
                return result.scalars().first()
        except Exception as exc:  # noqa: BLE001
            logger.debug(
                "[evolution-memory] 定位决策日志失败 %s: %s", symbol, exc
            )
            return None

    @staticmethod
    async def _has_strategy_memory(decision_id: uuid.UUID) -> bool:
        """是否已存在关联该 decision_id 的策略记忆(去重用)。"""
        try:
            async with AsyncSessionLocal() as session:
                result = await session.execute(
                    select(StrategyMemory.id)
                    .where(StrategyMemory.decision_id == decision_id)
                    .limit(1)
                )
                return result.first() is not None
        except Exception:  # noqa: BLE001
            return False

    @staticmethod
    def _load_sb3_model(model_path: str, algorithm: str):
        """加载已训练的 SB3 模型(惰性导入,避免顶层依赖)。"""
        from stable_baselines3 import PPO, SAC

        cls = SAC if algorithm == ALGO_SAC else PPO
        return cls.load(model_path)

    @staticmethod
    async def _current_production_model(
        tenant_id: uuid.UUID, strategy_id: str
    ) -> tuple[str | None, dict[str, Any] | None]:
        """读取当前线上(canary / promoted)最新版本的模型路径与指标。

        Returns:
            ``(model_path, metrics)``;无线上版本时 ``(None, None)``。
        """
        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(StrategyVersion)
                .where(
                    StrategyVersion.tenant_id == tenant_id,
                    StrategyVersion.strategy_id == strategy_id,
                    StrategyVersion.status.in_(["canary", "promoted"]),
                )
                .order_by(StrategyVersion.version.desc())
                .limit(1)
            )
            sv = result.scalars().first()
        if sv is None:
            return None, None
        return sv.model_path, (dict(sv.metrics) if sv.metrics else None)

    @staticmethod
    async def _write_evolution_log(
        *,
        tenant_id: uuid.UUID,
        trader_id: uuid.UUID | None,
        type: str,
        before_metrics: dict[str, Any],
        after_metrics: dict[str, Any],
        status: str,
        approved: bool,
        detail: dict[str, Any],
    ) -> uuid.UUID:
        """统一写入 ``EvolutionLog`` 记录。"""
        async with AsyncSessionLocal() as session:
            log = EvolutionLog(
                tenant_id=tenant_id,
                trader_id=trader_id,
                type=type,
                before_metrics=before_metrics,
                after_metrics=after_metrics,
                status=status,
                approved=approved,
                detail=detail,
            )
            session.add(log)
            await session.commit()
            await session.refresh(log)
            return log.id


# ---------------- 工具函数 ----------------


def _train_result_dict(train_result) -> dict[str, Any]:
    """将 ``TrainResult`` 转为可序列化字典。"""
    return {
        "model_path": train_result.model_path,
        "algorithm": train_result.algorithm,
        "total_timesteps": train_result.total_timesteps,
        "is_incremental": train_result.is_incremental,
        "train_metrics": train_result.train_metrics,
        "elapsed_sec": train_result.elapsed_sec,
    }


def _to_uuid(value: str | uuid.UUID | None) -> uuid.UUID | None:
    """将字符串安全转为 UUID;失败返回 None。"""
    if value is None:
        return None
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError):
        return None


__all__ = [
    "EvolutionOrchestrator",
    "EvolutionOutcome",
]
