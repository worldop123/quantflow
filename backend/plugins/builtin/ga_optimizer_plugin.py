"""基于 DEAP 的 GA 优化器适配器插件(OptimizerPlugin 实现)。

复用 ``ai.evolution.ga_optimizer.GAOptimizer``(DEAP 遗传算法,以夏普 - 回撤
惩罚为适应度),适配为 ``OptimizerPlugin.optimize`` 接口。

参数空间 ``param_space`` 约定:list[dict],每项含:
- ``name``:参数名;
- ``low`` / ``high``:数值型参数的下 / 上界;
- ``kind``:``"int"`` / ``"float"`` / ``"categorical"``;
- ``choices``:``kind="categorical"`` 时的候选值列表。

目标函数 ``objective`` 约定:
- ``f(params: dict) -> dict[str, float]``:返回含 ``sharpe`` / ``max_drawdown``
  的指标字典(优先,与 GAOptimizer 内置适应度一致);
- ``f(params: dict) -> float``:直接返回标量适应度(降级,跳过夏普 - 回撤组合)。

设计要点:
- 适配器不重新实现 GA,仅做参数转换与结果封装,保证与 ``ai.evolution.routes`` 的
  GA 寻优能力完全一致(便于灰度晋升复用);
- ``strategy`` 参数透传给 objective(由调用方决定如何用 strategy + params 跑回测);
- DEAP / numpy 缺失时返回空 ``OptResult`` 并日志告警(降级,不阻断)。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from plugins.base import (
    OptResult,
    OptimizerPlugin,
    PluginMetadata,
    PluginState,
    PluginType,
)

logger = logging.getLogger(__name__)


class GAOptimizerAdapterPlugin(OptimizerPlugin):
    """基于 DEAP 的 GA 优化器适配器插件。

    依赖 ``deap`` + ``numpy``(均在 pyproject.toml 中声明)。依赖缺失时
    ``optimize`` 返回空 ``OptResult`` 并日志告警(降级)。
    """

    metadata = PluginMetadata(
        name="ga_optimizer",
        version="0.1.0",
        type=PluginType.optimizer,
        description="基于 DEAP 的遗传算法参数优化器(夏普 - 回撤惩罚适应度)",
        author="cc",
        dependencies=[],
        config_schema={
            "type": "object",
            "properties": {
                "population": {"type": "integer", "default": 50},
                "generations": {"type": "integer", "default": 30},
                "cxpb": {"type": "number", "default": 0.7},
                "mutpb": {"type": "number", "default": 0.2},
                "dd_penalty": {"type": "number", "default": 1.0},
                "seed": {"type": "integer", "default": 42},
            },
        },
    )

    def __init__(self) -> None:
        super().__init__()
        self._deap_available: bool = False

    # ---- 生命周期 ----

    async def initialize(self, config: dict[str, Any]) -> None:
        """初始化:注入配置,探测 deap / numpy 是否可用。"""
        self._config = dict(config)
        try:
            import deap  # noqa: F401
            import numpy  # noqa: F401

            self._deap_available = True
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "deap / numpy 不可用,GAOptimizerAdapterPlugin 将降级返回空结果: %s", exc
            )
            self._deap_available = False

    async def start(self) -> None:
        self._set_state(PluginState.running)

    async def stop(self) -> None:
        self._set_state(PluginState.stopped)

    async def health_check(self) -> bool:
        return self._state == PluginState.running

    # ---- OptimizerPlugin 接口 ----

    async def optimize(
        self,
        strategy: Any,
        param_space: list[dict[str, Any]],
        objective: Any,
    ) -> OptResult:
        """在参数空间上执行 GA 寻优。

        Args:
            strategy: 策略对象(透传给 objective,由调用方决定如何回测)。
            param_space: 参数空间(list[dict],每项含 name / low / high / kind / choices)。
            objective: 目标函数 ``f(params) -> dict`` 或 ``f(params) -> float``。

        Returns:
            ``OptResult`` 含最优参数、最优适应度、寻优轨迹。
            依赖缺失或寻优失败返回空 ``OptResult``。
        """
        if not self._deap_available:
            logger.warning("deap 不可用,GAOptimizerAdapterPlugin.optimize 返回空结果")
            return OptResult()

        # 惰性导入(避免插件加载时强依赖 ai.evolution 链路)
        try:
            from ai.evolution.ga_optimizer import GAOptimizer
        except Exception as exc:  # noqa: BLE001
            logger.exception("导入 GAOptimizer 失败,返回空结果: %s", exc)
            return OptResult()

        # 转换参数空间:dict -> ParamSpec
        try:
            specs = [self._dict_to_spec(p) for p in param_space]
        except Exception as exc:  # noqa: BLE001
            logger.exception("参数空间转换失败: %s", exc)
            return OptResult()

        # 包装 objective:统一返回 dict[str, float](GAOptimizer 期望的回测函数签名)
        backtest_fn = self._wrap_objective(objective, strategy)

        # 构造 GAOptimizer(用 config 中的超参)
        optimizer = GAOptimizer(
            population=int(self._config.get("population", 50)),
            generations=int(self._config.get("generations", 30)),
            cxpb=float(self._config.get("cxpb", 0.7)),
            mutpb=float(self._config.get("mutpb", 0.2)),
            dd_penalty=float(self._config.get("dd_penalty", 1.0)),
        )
        seed = self._config.get("seed")
        seed_int = int(seed) if seed is not None else None

        try:
            ga_result = await optimizer.optimize(specs, backtest_fn, seed=seed_int)
        except Exception as exc:  # noqa: BLE001 - 寻优失败隔离
            logger.exception("GA 寻优失败(已隔离): %s", exc)
            return OptResult(
                detail={"error": "GA 寻优失败,请检查参数或稍后重试", "generations": optimizer._generations},
            )

        return OptResult(
            best_params=ga_result.best_params,
            best_score=ga_result.best_fitness,
            best_metrics=ga_result.best_metrics,
            history=ga_result.all_best_fitness,
            iterations=ga_result.generations,
            detail={
                "type": "ga",
                "population": optimizer._population,
                "cxpb": optimizer._cxpb,
                "mutpb": optimizer._mutpb,
                "dd_penalty": optimizer._dd_penalty,
                "seed": seed_int,
            },
        )

    # ---- 辅助 ----

    @staticmethod
    def _dict_to_spec(p: dict[str, Any]) -> Any:
        """dict 参数规格 -> ParamSpec 实例。"""
        from ai.evolution.ga_optimizer import ParamSpec

        return ParamSpec(
            name=str(p["name"]),
            low=float(p.get("low", 0.0)),
            high=float(p.get("high", 1.0)),
            kind=str(p.get("kind", "float")),
            choices=list(p.get("choices", [])),
        )

    @staticmethod
    def _wrap_objective(objective: Any, strategy: Any) -> Any:
        """包装 objective 为 GAOptimizer 期望的 backtest_fn(params) -> metrics_dict。

        - 若 objective 返回 dict(含 sharpe / max_drawdown):直接透传;
        - 若 objective 返回 float:包装为 {"sharpe": <float>, "max_drawdown": 0};
        - objective 可能是同步函数(优先)或协程函数(降级用 asyncio.run)。
        ``strategy`` 透传给 objective 的第二个参数(若 objective 接受两参),
        否则只传 params。
        """
        import inspect

        # 探测 objective 签名:是否接受 strategy 参数
        try:
            sig = inspect.signature(objective)
            n_params = len(
                [
                    p
                    for p in sig.parameters.values()
                    if p.kind
                    in (
                        inspect.Parameter.POSITIONAL_ONLY,
                        inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    )
                ]
            )
        except (TypeError, ValueError):
            n_params = 1
        accepts_strategy = n_params >= 2

        def backtest_fn(params: dict[str, Any]) -> dict[str, float]:
            """同步回测函数(GAOptimizer 在线程池中调用)。"""
            try:
                # 协程函数:用 asyncio.run 阻塞执行(GA 已在线程池,不影响主循环)
                if inspect.iscoroutinefunction(objective):
                    async def _call() -> Any:
                        if accepts_strategy:
                            return await objective(params, strategy)
                        return await objective(params)

                    result = asyncio.run(_call())
                else:
                    if accepts_strategy:
                        result = objective(params, strategy)
                    else:
                        result = objective(params)
            except Exception as exc:  # noqa: BLE001 - 单次回测失败给极低适应度
                logger.debug("GA objective 异常(给极低适应度): %s", exc)
                return {"sharpe": -10.0, "max_drawdown": 0.0}

            # 标量 → dict 包装
            if isinstance(result, dict):
                return result
            if isinstance(result, (int, float)):
                return {"sharpe": float(result), "max_drawdown": 0.0}
            logger.warning("GA objective 返回未识别类型 %s,给极低适应度", type(result))
            return {"sharpe": -10.0, "max_drawdown": 0.0}

        return backtest_fn


__all__ = ["GAOptimizerAdapterPlugin"]
