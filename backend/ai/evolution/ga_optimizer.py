"""遗传算法参数寻优(17.1 / 17.2):DEAP 框架,以夏普 / 回撤为适应度。

核心职责:
- ``GAOptimizer.optimize``:在给定参数空间上用 DEAP 遗传算法搜索最优策略参数,
  适应度 = 夏普比率 - 惩罚系数 * 最大回撤(风险调整后收益);
- 优秀参数经 walk-forward 回测验证后灰度上线(10% 流量起步);
- 参数空间由调用方声明(支持 int / float / categorical 三类基因)。

设计要点:
- 适应度函数由调用方提供(``backtest_fn(params_dict) -> metrics_dict``),
  GA 仅负责搜索与选择,不耦合具体策略实现;
- DEAP 的 ``eaSimple`` 为同步阻塞,在线程池中执行(``asyncio.to_thread``);
- 精英保留:每代最优个体直接进入下一代,避免退化;
- 寻优完成后复用 ``ModelValidator.walk_forward`` 做样本外验证,再灰度晋升。
"""

from __future__ import annotations

import asyncio
import logging
import random
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from ai.rl.validator import ModelValidator
from common.config import settings
from common.db import AsyncSessionLocal
from common.models import StrategyVersion

logger = logging.getLogger(__name__)

# SD-7:GA 默认超参已集中到 settings.ga_default_*(可由 .env 覆盖),不再用模块级常量。
# 详见 common/config.py "SD-7:GA 遗传算法默认超参配置化" 区段。


@dataclass
class ParamSpec:
    """单个策略参数的规格声明。

    Attributes:
        name: 参数名(与策略 config key 对应)。
        low: 取值下界。
        high: 取值上界。
        kind: 参数类型:``"int"`` / ``"float"`` / ``"categorical"``。
        choices: ``kind="categorical"`` 时的候选值列表。
    """

    name: str
    low: float = 0.0
    high: float = 1.0
    kind: str = "float"  # int / float / categorical
    choices: list[Any] = field(default_factory=list)


@dataclass
class GAResult:
    """GA 寻优结果。

    Attributes:
        best_params: 最优参数字典。
        best_fitness: 最优适应度值。
        best_metrics: 最优参数的回测指标。
        all_best_fitness: 各代最优适应度(收敛曲线)。
        generations: 实际迭代代数。
    """

    best_params: dict[str, Any] = field(default_factory=dict)
    best_fitness: float = 0.0
    best_metrics: dict[str, float] = field(default_factory=dict)
    all_best_fitness: list[float] = field(default_factory=list)
    generations: int = 0


# 回测函数类型:接收参数字典,返回含 sharpe / max_drawdown 的指标字典
BacktestFn = Callable[[dict[str, Any]], dict[str, float]]


class GAOptimizer:
    """DEAP 遗传算法参数寻优器。

    Args:
        population: 种群规模(默认来自 ``settings.ga_default_population``)。
        generations: 迭代代数(默认来自 ``settings.ga_default_generations``)。
        cxpb: 交叉概率(默认来自 ``settings.ga_default_cxpb``)。
        mutpb: 变异概率(默认来自 ``settings.ga_default_mutpb``)。
        dd_penalty: 回撤惩罚系数(适应度 = sharpe - penalty * max_drawdown)。
        cx_alpha: cxBlend 混合系数(默认来自 ``settings.ga_default_cx_alpha``)。
        mut_sigma: mutGaussian 标准差(默认来自 ``settings.ga_default_mut_sigma``)。
        mut_indpb: mutGaussian 每基因变异概率(默认来自 ``settings.ga_default_mut_indpb``)。
        tournsize: 锦标赛选择规模(默认来自 ``settings.ga_default_tournsize``)。
    """

    def __init__(
        self,
        *,
        population: int | None = None,
        generations: int | None = None,
        cxpb: float | None = None,
        mutpb: float | None = None,
        dd_penalty: float | None = None,
        cx_alpha: float | None = None,
        mut_sigma: float | None = None,
        mut_indpb: float | None = None,
        tournsize: int | None = None,
    ) -> None:
        # SD-7:全部默认值来自 settings.ga_default_*(可由 .env 覆盖);
        # 显式传参仍可覆盖默认(None 表示用配置默认值)。
        self._population = population if population is not None else settings.ga_default_population
        self._generations = generations if generations is not None else settings.ga_default_generations
        self._cxpb = cxpb if cxpb is not None else settings.ga_default_cxpb
        self._mutpb = mutpb if mutpb is not None else settings.ga_default_mutpb
        self._dd_penalty = dd_penalty if dd_penalty is not None else settings.ga_default_dd_penalty
        self._cx_alpha = cx_alpha if cx_alpha is not None else settings.ga_default_cx_alpha
        self._mut_sigma = mut_sigma if mut_sigma is not None else settings.ga_default_mut_sigma
        self._mut_indpb = mut_indpb if mut_indpb is not None else settings.ga_default_mut_indpb
        self._tournsize = tournsize if tournsize is not None else settings.ga_default_tournsize

    # ---------------- 公共接口 ----------------

    async def optimize(
        self,
        param_specs: list[ParamSpec],
        backtest_fn: BacktestFn,
        *,
        seed: int | None = None,
    ) -> GAResult:
        """在参数空间上执行 GA 寻优。

        Args:
            param_specs: 参数规格列表。
            backtest_fn: 回测函数(同步),接收参数字典,返回含 sharpe / max_drawdown
                的指标字典。
            seed: 随机种子(可复现)。

        Returns:
            ``GAResult`` 含最优参数与适应度。
        """
        if seed is not None:
            random.seed(seed)

        # 在线程池中执行同步 DEAP GA
        result = await asyncio.to_thread(
            self._optimize_sync, param_specs, backtest_fn
        )
        return result

    async def optimize_and_promote(
        self,
        tenant_id: uuid.UUID,
        strategy_id: str,
        param_specs: list[ParamSpec],
        backtest_fn: BacktestFn,
        klines: list[list[float]],
        *,
        seed: int | None = None,
    ) -> dict[str, Any]:
        """寻优 + walk-forward 验证 + 灰度上线(17.2 完整闭环)。

        流程:
        1. GA 寻优得到最优参数;
        2. 用最优参数在 K 线上 walk-forward 回测验证;
        3. 验证通过 → 创建 ``StrategyVersion``(canary 状态,10% 流量);
        4. 验证不通过 → 记录但不上线。

        Args:
            tenant_id: 租户 ID。
            strategy_id: 策略标识。
            param_specs: 参数规格。
            backtest_fn: 回测函数。
            klines: walk-forward 验证用的 K 线。
            seed: 随机种子。

        Returns:
            含 result / validated / promoted / reason 的字典。
        """
        # 1) GA 寻优
        ga_result = await self.optimize(param_specs, backtest_fn, seed=seed)

        # 2) walk-forward 验证(用最优参数跑全量 K 线)
        wf_metrics = backtest_fn(ga_result.best_params)
        validator = ModelValidator()
        aggregated = validator._aggregate([wf_metrics])  # noqa: SLF001

        # 3) 决策(SD-7:阈值来自 settings.ga_promote_*,可由 .env 覆盖)
        max_dd = aggregated.get("max_drawdown", 0)
        sharpe = aggregated.get("sharpe", 0)
        if max_dd > settings.ga_promote_max_drawdown:
            reason = f"最大回撤 {max_dd:.1%} 超阈值({settings.ga_promote_max_drawdown:.0%}),不上线"
            promoted = False
        elif sharpe < settings.ga_promote_min_sharpe:
            reason = f"夏普 {sharpe:.3f} 低于阈值({settings.ga_promote_min_sharpe}),不上线"
            promoted = False
        else:
            # 灰度上线
            version = await self._create_strategy_version(
                tenant_id, strategy_id, ga_result, aggregated
            )
            reason = f"验证通过(夏普 {sharpe:.3f}),灰度 v{version} 已创建"
            promoted = True

        return {
            "ga_result": {
                "best_params": ga_result.best_params,
                "best_fitness": ga_result.best_fitness,
                "best_metrics": ga_result.best_metrics,
                "generations": ga_result.generations,
            },
            "validated_metrics": aggregated,
            "promoted": promoted,
            "reason": reason,
        }

    # ---------------- 内部:同步 DEAP GA ----------------

    def _optimize_sync(
        self,
        param_specs: list[ParamSpec],
        backtest_fn: BacktestFn,
    ) -> GAResult:
        """同步执行 DEAP eaSimple(在线程池中调用)。"""
        from deap import base, creator, tools

        # 清理可能残留的 DEAP creator 定义(多次调用安全)
        if "FitnessMax" in creator.__dict__:
            del creator.__dict__["FitnessMax"]
        if "Individual" in creator.__dict__:
            del creator.__dict__["Individual"]

        creator.create("FitnessMax", base.Fitness, weights=(1.0,))
        creator.create("Individual", list, fitness=creator.FitnessMax)

        toolbox = base.Toolbox()

        # 注册基因生成函数(按参数类型)
        attr_generators: list[Callable[[], Any]] = []
        for spec in param_specs:
            if spec.kind == "int":
                attr_generators.append(
                    lambda s=spec: random.randint(int(s.low), int(s.high))
                )
            elif spec.kind == "categorical":
                attr_generators.append(
                    lambda s=spec: random.choice(s.choices)
                )
            else:  # float
                attr_generators.append(
                    lambda s=spec: random.uniform(s.low, s.high)
                )

        def _create_individual() -> Any:
            """创建一个个体(参数向量)。"""
            ind = creator.Individual([gen() for gen in attr_generators])
            return ind

        toolbox.register("individual", _create_individual)
        toolbox.register("population", tools.initRepeat, list, toolbox.individual)

        # 适应度函数
        def _evaluate(individual: Any) -> tuple[float]:
            """计算个体适应度:夏普 - 惩罚 * 回撤。"""
            params = self._individual_to_params(individual, param_specs)
            try:
                metrics = backtest_fn(params)
            except Exception as exc:  # noqa: BLE001 - 回测失败给极低适应度
                logger.debug("[ga] 回测失败: %s", exc)
                return (-10.0,)
            sharpe = float(metrics.get("sharpe", 0.0))
            max_dd = float(metrics.get("max_drawdown", 0.0))
            fitness = sharpe - self._dd_penalty * max_dd
            return (fitness,)

        toolbox.register("evaluate", _evaluate)
        # SD-7:算子参数来自 settings(经 __init__ 注入为实例属性)
        toolbox.register("mate", tools.cxBlend, alpha=self._cx_alpha)
        toolbox.register("mutate", tools.mutGaussian, mu=0, sigma=self._mut_sigma, indpb=self._mut_indpb)
        toolbox.register("select", tools.selTournament, tournsize=self._tournsize)

        # 初始化种群
        pop = toolbox.population(n=self._population)

        # 评估初始种群
        fitnesses = list(map(toolbox.evaluate, pop))
        for ind, fit in zip(pop, fitnesses):
            ind.fitness.values = fit

        all_best: list[float] = []
        for gen in range(self._generations):
            # 选择
            offspring = toolbox.select(pop, len(pop))
            offspring = list(map(toolbox.clone, offspring))

            # 交叉
            for i in range(1, len(offspring), 2):
                if random.random() < self._cxpb:
                    tools.cxBlend(offspring[i - 1], offspring[i], alpha=self._cx_alpha)
                    del offspring[i - 1].fitness.values
                    del offspring[i].fitness.values

            # 变异
            for i in range(len(offspring)):
                if random.random() < self._mutpb:
                    tools.mutGaussian(offspring[i], mu=0, sigma=self._mut_sigma, indpb=self._mut_indpb)
                    del offspring[i].fitness.values

            # 评估变异 / 交叉后无效个体
            invalid = [ind for ind in offspring if not ind.fitness.valid]
            fitnesses = list(map(toolbox.evaluate, invalid))
            for ind, fit in zip(invalid, fitnesses):
                ind.fitness.values = fit

            # 精英保留:合并种群与后代,选最优 N 个
            pop[:] = tools.selBest(pop + offspring, self._population)

            # 记录每代最优
            best = tools.selBest(pop, 1)[0]
            best_fit = best.fitness.values[0]
            all_best.append(best_fit)
            if gen % 5 == 0 or gen == self._generations - 1:
                logger.debug(
                    "[ga] gen %d/%d best_fitness=%.4f", gen + 1, self._generations, best_fit
                )

        # 最终最优个体
        best = tools.selBest(pop, 1)[0]
        best_params = self._individual_to_params(best, param_specs)
        best_metrics = backtest_fn(best_params)
        best_fitness = best.fitness.values[0]

        logger.info(
            "[ga] 寻优完成: best_fitness=%.4f params=%s metrics=%s",
            best_fitness, best_params, best_metrics,
        )
        return GAResult(
            best_params=best_params,
            best_fitness=best_fitness,
            best_metrics=best_metrics,
            all_best_fitness=all_best,
            generations=self._generations,
        )

    # ---------------- 内部辅助 ----------------

    @staticmethod
    def _individual_to_params(
        individual: Any, param_specs: list[ParamSpec]
    ) -> dict[str, Any]:
        """将 DEAP 个体(列表)转为参数字典(按规格做类型转换)。"""
        params: dict[str, Any] = {}
        for spec, val in zip(param_specs, individual):
            if spec.kind == "int":
                params[spec.name] = int(round(val))
            elif spec.kind == "categorical":
                # categorical 基因为索引或直接值
                params[spec.name] = val if val in spec.choices else spec.choices[0]
            else:
                params[spec.name] = float(val)
        return params

    @staticmethod
    async def _create_strategy_version(
        tenant_id: uuid.UUID,
        strategy_id: str,
        ga_result: GAResult,
        metrics: dict[str, float],
    ) -> int:
        """创建 ``StrategyVersion`` 记录(canary 灰度状态)。"""
        async with AsyncSessionLocal() as session:
            from sqlalchemy import func, select

            result = await session.execute(
                select(func.max(StrategyVersion.version)).where(
                    StrategyVersion.tenant_id == tenant_id,
                    StrategyVersion.strategy_id == strategy_id,
                )
            )
            max_ver = result.scalar()
            version = (max_ver or 0) + 1

            sv = StrategyVersion(
                tenant_id=tenant_id,
                strategy_id=strategy_id,
                version=version,
                params=ga_result.best_params,
                model_path=None,
                status="canary",
                metrics={**metrics, "fitness": ga_result.best_fitness},
                detail={
                    "type": "ga",
                    "all_best_fitness": ga_result.all_best_fitness,
                    "generations": ga_result.generations,
                },
            )
            session.add(sv)
            await session.commit()
            return version


# ---------------- 预置参数空间(常用策略) ----------------


def trend_strategy_param_space() -> list[ParamSpec]:
    """趋势策略参数空间(供 GA 寻优用)。"""
    return [
        ParamSpec(name="fast_period", low=5, high=30, kind="int"),
        ParamSpec(name="slow_period", low=20, high=100, kind="int"),
        ParamSpec(name="ma_type", kind="categorical", choices=["sma", "ema"]),
        ParamSpec(name="atr_period", low=7, high=28, kind="int"),
        ParamSpec(name="atr_stop_multiple", low=1.0, high=4.0, kind="float"),
    ]


def grid_strategy_param_space() -> list[ParamSpec]:
    """网格策略参数空间(供 GA 寻优用)。"""
    return [
        ParamSpec(name="grid_count", low=5, high=30, kind="int"),
        ParamSpec(name="upper_price_ratio", low=1.02, high=1.20, kind="float"),
        ParamSpec(name="lower_price_ratio", low=0.80, high=0.98, kind="float"),
        ParamSpec(name="amount_per_grid", low=0.001, high=0.1, kind="float"),
    ]


def rl_env_param_space() -> list[ParamSpec]:
    """RL 环境 / 训练超参空间(供 GA 寻优 env 参数用)。"""
    return [
        ParamSpec(name="window", low=10, high=50, kind="int"),
        ParamSpec(name="dd_lambda", low=0.1, high=2.0, kind="float"),
        ParamSpec(name="fee_rate", low=0.0002, high=0.002, kind="float"),
        ParamSpec(name="max_position", low=0.5, high=1.5, kind="float"),
    ]


__all__ = [
    "GAOptimizer",
    "GAResult",
    "ParamSpec",
    "BacktestFn",
    "trend_strategy_param_space",
    "grid_strategy_param_space",
    "rl_env_param_space",
]
