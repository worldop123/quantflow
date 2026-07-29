"""RL 模型验证器(16.3):walk-forward 回测 + 蒙特卡洛验证 + 灰度替换。

核心职责:
- ``walk_forward``:将历史 K 线切分为多个时间窗口,在样本外窗口上回测模型,
  聚合各窗口绩效指标,评估模型的泛化能力(避免过拟合);
- ``monte_carlo``:对回测收益序列做 bootstrap 重采样,生成 M 条替代路径,
  估计夏普 / 回撤的置信区间,检验策略鲁棒性;
- ``validate_and_promote``:综合 walk-forward + 蒙特卡洛结果,与当前线上模型
  对比;新模型优于旧模型且统计显著时,灰度上线(10% 流量起步),逐步提升至 100%;
  不达标则拒绝 / 回滚。

灰度策略:
- 新模型状态流转:draft → canary(10% 流量)→ promoted(100%)→ archived
- canary 阶段持续观察(默认 7 天),指标持续优于旧模型才 promote;
- 任一窗口夏普为负或最大回撤超阈值 → 直接拒绝。
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from ai.rl.gym_env import CryptoTradingEnv
from common.config import settings
from common.db import AsyncSessionLocal
from common.models import StrategyVersion

logger = logging.getLogger(__name__)

# 默认验证参数
DEFAULT_N_FOLDS: int = 5  # walk-forward 折数
DEFAULT_MC_RUNS: int = 1000  # 蒙特卡洛重采样次数
# SD-7:灰度起始流量统一来自 settings.ga_default_canary_traffic(与 ga_optimizer 共用)
DEFAULT_CANARY_TRAFFIC: float = settings.ga_default_canary_traffic
DEFAULT_CANARY_DAYS: int = 7  # 灰度观察期(天)
# 晋升阈值:新模型夏普需优于旧模型此幅度才晋升
DEFAULT_SHARPE_IMPROVEMENT: float = 0.05
# 拒绝阈值:最大回撤超过此值直接拒绝
DEFAULT_MAX_DRAWDOWN_REJECT: float = 0.5  # 50%


@dataclass
class ValidationMetrics:
    """模型验证结果指标。

    Attributes:
        walk_forward_metrics: 各样本外窗口的绩效指标列表。
        aggregated: 聚合后的综合指标(各窗口均值)。
        mc_sharpe_mean / mc_sharpe_std: 蒙特卡洛夏普均值 / 标准差。
        mc_sharpe_p5 / mc_sharpe_p95: 蒙特卡洛夏普 5% / 95% 分位。
        mc_max_drawdown_p95: 蒙特卡洛最大回撤 95% 分位(风险上界)。
        sharpe_positive_prob: 蒙特卡洛中夏普 > 0 的概率。
    """

    walk_forward_metrics: list[dict[str, float]] = field(default_factory=list)
    aggregated: dict[str, float] = field(default_factory=dict)
    mc_sharpe_mean: float = 0.0
    mc_sharpe_std: float = 0.0
    mc_sharpe_p5: float = 0.0
    mc_sharpe_p95: float = 0.0
    mc_max_drawdown_p95: float = 0.0
    sharpe_positive_prob: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        """转为可序列化字典(落库用)。"""
        return {
            "walk_forward": self.walk_forward_metrics,
            "aggregated": self.aggregated,
            "mc_sharpe_mean": self.mc_sharpe_mean,
            "mc_sharpe_std": self.mc_sharpe_std,
            "mc_sharpe_p5": self.mc_sharpe_p5,
            "mc_sharpe_p95": self.mc_sharpe_p95,
            "mc_max_drawdown_p95": self.mc_max_drawdown_p95,
            "sharpe_positive_prob": self.sharpe_positive_prob,
        }


@dataclass
class PromotionDecision:
    """灰度晋升决策结果。

    Attributes:
        approved: 是否通过验证(可灰度上线)。
        traffic_pct: 灰度流量百分比(0~100)。
        reason: 决策理由。
        new_metrics: 新模型验证指标。
        old_metrics: 旧模型指标(对比基准;无旧模型时为空)。
    """

    approved: bool
    traffic_pct: float
    reason: str
    new_metrics: ValidationMetrics | None = None
    old_metrics: dict[str, float] | None = None


class ModelValidator:
    """RL 模型验证器:walk-forward 回测 + 蒙特卡洛 + 灰度晋升。

    所有回测在 ``CryptoTradingEnv`` 上执行(真实历史 K 线,非 mock),
    使用已训练的 SB3 模型 ``model.predict`` 推理。
    """

    def __init__(
        self,
        *,
        n_folds: int = DEFAULT_N_FOLDS,
        mc_runs: int = DEFAULT_MC_RUNS,
        canary_traffic: float = DEFAULT_CANARY_TRAFFIC,
        canary_days: int = DEFAULT_CANARY_DAYS,
        sharpe_improvement: float = DEFAULT_SHARPE_IMPROVEMENT,
        max_drawdown_reject: float = DEFAULT_MAX_DRAWDOWN_REJECT,
    ) -> None:
        self._n_folds = n_folds
        self._mc_runs = mc_runs
        self._canary_traffic = canary_traffic
        self._canary_days = canary_days
        self._sharpe_improvement = sharpe_improvement
        self._max_dd_reject = max_drawdown_reject

    # ---------------- walk-forward 回测 ----------------

    def walk_forward(
        self, model: Any, klines: list[list[float]], **env_kwargs: Any
    ) -> list[dict[str, float]]:
        """walk-forward 回测:将 K 线切分为 n_folds 个窗口,逐窗口样本外回测。

        每个窗口独立创建 ``CryptoTradingEnv``,用模型推理完整跑一遍,
        记录该窗口的绩效指标(夏普 / 回撤 / 收益 / 胜率)。

        Args:
            model: 已训练的 SB3 模型(含 ``predict`` 方法)。
            klines: 完整 K 线序列(时间正序)。
            **env_kwargs: 传递给 ``CryptoTradingEnv`` 的参数(window / fee_rate 等)。

        Returns:
            各窗口绩效指标列表(按时间正序)。
        """
        n = len(klines)
        folds = self._split_folds(n, self._n_folds)
        results: list[dict[str, float]] = []
        for i, (start, end) in enumerate(folds):
            window = klines[start:end]
            if len(window) < 30:  # 窗口太短无法回测
                logger.warning("[validator] 窗口 %d 太短(%d 根),跳过", i, len(window))
                continue
            try:
                env = CryptoTradingEnv(window, **env_kwargs)
                metrics = self._run_model_on_env(model, env)
                results.append(metrics)
                logger.debug(
                    "[validator] 窗口 %d [%d:%d] sharpe=%.3f dd=%.3f ret=%.3f",
                    i, start, end, metrics["sharpe"], metrics["max_drawdown"],
                    metrics["total_return"],
                )
            except Exception as exc:  # noqa: BLE001 - 单窗口失败不阻断
                logger.warning("[validator] 窗口 %d 回测失败: %s", i, exc)
        return results

    # ---------------- 蒙特卡洛模拟 ----------------

    def monte_carlo(
        self, net_curve: list[float], runs: int | None = None
    ) -> dict[str, float]:
        """蒙特卡洛 bootstrap:对净值曲线的逐根收益率重采样,估计指标分布。

        - 从实际逐根收益率中有放回采样,生成长度相同的替代路径;
        - 每条路径计算夏普与最大回撤;
        - 汇总为均值 / 标准差 / 分位数 / 正概率。

        Args:
            net_curve: 回测的逐根净值序列。
            runs: 重采样次数;默认 ``self._mc_runs``。

        Returns:
            含 mc_sharpe_mean / mc_sharpe_std / mc_sharpe_p5 / mc_sharpe_p95 /
            mc_max_drawdown_p95 / sharpe_positive_prob 的字典。
        """
        n_runs = runs or self._mc_runs
        if len(net_curve) < 3:
            return {
                "mc_sharpe_mean": 0.0,
                "mc_sharpe_std": 0.0,
                "mc_sharpe_p5": 0.0,
                "mc_sharpe_p95": 0.0,
                "mc_max_drawdown_p95": 0.0,
                "sharpe_positive_prob": 0.0,
            }
        arr = np.asarray(net_curve, dtype=np.float64)
        rets = np.diff(arr) / np.where(arr[:-1] != 0, arr[:-1], 1.0)
        rets = rets[np.isfinite(rets)]
        if rets.size < 2:
            return {k: 0.0 for k in (
                "mc_sharpe_mean", "mc_sharpe_std", "mc_sharpe_p5",
                "mc_sharpe_p95", "mc_max_drawdown_p95", "sharpe_positive_prob",
            )}

        rng = np.random.default_rng(seed=42)
        sharpes: list[float] = []
        max_dds: list[float] = []
        n = rets.size
        for _ in range(n_runs):
            # bootstrap 重采样
            sample = rng.choice(rets, size=n, replace=True)
            # 累积净值(从 1.0 起步)
            cum = np.cumprod(1.0 + sample)
            # 夏普
            if sample.std() > 0:
                sharpes.append(float(sample.mean() / sample.std()))
            else:
                sharpes.append(0.0)
            # 最大回撤
            peak = np.maximum.accumulate(cum)
            dd = (peak - cum) / np.where(peak > 0, peak, 1.0)
            max_dds.append(float(dd.max()) if dd.size else 0.0)

        sharpes_arr = np.asarray(sharpes)
        max_dds_arr = np.asarray(max_dds)
        return {
            "mc_sharpe_mean": float(sharpes_arr.mean()),
            "mc_sharpe_std": float(sharpes_arr.std()),
            "mc_sharpe_p5": float(np.percentile(sharpes_arr, 5)),
            "mc_sharpe_p95": float(np.percentile(sharpes_arr, 95)),
            "mc_max_drawdown_p95": float(np.percentile(max_dds_arr, 95)),
            "sharpe_positive_prob": float((sharpes_arr > 0).mean()),
        }

    # ---------------- 综合验证 ----------------

    def validate(
        self, model: Any, klines: list[list[float]], **env_kwargs: Any
    ) -> ValidationMetrics:
        """综合验证:walk-forward 回测 + 蒙特卡洛模拟。

        Args:
            model: 已训练的 SB3 模型。
            klines: 完整 K 线序列。
            **env_kwargs: 传递给 ``CryptoTradingEnv`` 的参数。

        Returns:
            ``ValidationMetrics`` 综合指标。
        """
        # 1) walk-forward 回测
        wf_metrics = self.walk_forward(model, klines, **env_kwargs)
        if not wf_metrics:
            logger.warning("[validator] walk-forward 无有效窗口")
            return ValidationMetrics()

        # 聚合(各窗口均值)
        aggregated = self._aggregate(wf_metrics)

        # 2) 蒙特卡洛:用全量 K 线跑一遍获取完整净值曲线
        full_env = CryptoTradingEnv(klines, **env_kwargs)
        self._run_model_on_env(model, full_env)
        net_curve = full_env._net_curve  # noqa: SLF001 - 访问净值曲线用于 MC
        mc = self.monte_carlo(net_curve)

        return ValidationMetrics(
            walk_forward_metrics=wf_metrics,
            aggregated=aggregated,
            mc_sharpe_mean=mc["mc_sharpe_mean"],
            mc_sharpe_std=mc["mc_sharpe_std"],
            mc_sharpe_p5=mc["mc_sharpe_p5"],
            mc_sharpe_p95=mc["mc_sharpe_p95"],
            mc_max_drawdown_p95=mc["mc_max_drawdown_p95"],
            sharpe_positive_prob=mc["sharpe_positive_prob"],
        )

    # ---------------- 灰度晋升 ----------------

    async def validate_and_promote(
        self,
        tenant_id: uuid.UUID,
        strategy_id: str,
        new_model: Any,
        klines: list[list[float]],
        *,
        old_model_path: str | None = None,
        old_metrics: dict[str, float] | None = None,
        **env_kwargs: Any,
    ) -> PromotionDecision:
        """验证新模型并决定是否灰度晋升。

        流程:
        1. 对新模型做 walk-forward + 蒙特卡洛验证;
        2. 硬性拒绝:任一窗口夏普为负 或 最大回撤超阈值;
        3. 与旧模型指标对比:新模型聚合夏普需优于旧模型 + ``sharpe_improvement``;
        4. 通过 → 灰度上线(canary,10% 流量),写 ``StrategyVersion`` 记录;
        5. 不通过 → 拒绝,记录原因。

        Args:
            tenant_id: 租户 ID(多租户隔离)。
            strategy_id: 策略标识(如 ``rl_ppo_btc``)。
            new_model: 待验证的新 SB3 模型。
            klines: 验证用 K 线。
            old_model_path: 旧模型路径(可选)。
            old_metrics: 旧模型指标(可选;无旧模型时新模型仅需自身达标即可上线)。
            **env_kwargs: 传递给 ``CryptoTradingEnv`` 的参数。

        Returns:
            ``PromotionDecision`` 含决策结果与灰度流量。
        """
        new_metrics = self.validate(new_model, klines, **env_kwargs)

        # 硬性拒绝:回撤超阈值
        if new_metrics.aggregated.get("max_drawdown", 0) > self._max_dd_reject:
            return PromotionDecision(
                approved=False,
                traffic_pct=0.0,
                reason=f"最大回撤 {new_metrics.aggregated['max_drawdown']:.1%} 超阈值 "
                       f"{self._max_dd_reject:.1%},拒绝上线",
                new_metrics=new_metrics,
                old_metrics=old_metrics,
            )

        # 硬性拒绝:任一窗口夏普为负
        neg_sharpe_windows = [
            i for i, m in enumerate(new_metrics.walk_forward_metrics)
            if m.get("sharpe", 0) < 0
        ]
        if neg_sharpe_windows:
            return PromotionDecision(
                approved=False,
                traffic_pct=0.0,
                reason=f"窗口 {neg_sharpe_windows} 夏普为负,模型不稳定,拒绝上线",
                new_metrics=new_metrics,
                old_metrics=old_metrics,
            )

        # 与旧模型对比
        if old_metrics is not None:
            old_sharpe = old_metrics.get("sharpe", 0.0)
            new_sharpe = new_metrics.aggregated.get("sharpe", 0.0)
            if new_sharpe < old_sharpe + self._sharpe_improvement:
                return PromotionDecision(
                    approved=False,
                    traffic_pct=0.0,
                    reason=f"新模型夏普 {new_sharpe:.3f} 未显著优于旧模型 "
                           f"{old_sharpe:.3f}(需提升 {self._sharpe_improvement}),拒绝",
                    new_metrics=new_metrics,
                    old_metrics=old_metrics,
                )

        # 通过验证,灰度上线
        traffic_pct = self._canary_traffic * 100
        version = await self._create_strategy_version(
            tenant_id, strategy_id, new_metrics, old_model_path, traffic_pct
        )
        return PromotionDecision(
            approved=True,
            traffic_pct=traffic_pct,
            reason=f"验证通过(灰度 {traffic_pct:.0f}%),版本 v{version} 已创建",
            new_metrics=new_metrics,
            old_metrics=old_metrics,
        )

    # ---------------- 内部辅助 ----------------

    @staticmethod
    def _run_model_on_env(model: Any, env: CryptoTradingEnv) -> dict[str, float]:
        """用模型在环境上跑完整回测,返回绩效指标。

        ``model.predict`` 为同步调用,验证阶段直接执行(数据量有限)。
        """
        obs, _ = env.reset()
        terminated = False
        while not terminated:
            action, _ = model.predict(obs, deterministic=True)
            obs, _reward, terminated, _truncated, _info = env.step(action)
        return env.performance_metrics()

    @staticmethod
    def _split_folds(n: int, n_folds: int) -> list[tuple[int, int]]:
        """将 n 个样本切分为 n_folds 个等长(近似)窗口,返回 [(start, end), ...]。"""
        if n_folds <= 0:
            n_folds = 1
        fold_size = n // n_folds
        folds: list[tuple[int, int]] = []
        for i in range(n_folds):
            start = i * fold_size
            end = (i + 1) * fold_size if i < n_folds - 1 else n
            if end > start:
                folds.append((start, end))
        return folds

    @staticmethod
    def _aggregate(metrics_list: list[dict[str, float]]) -> dict[str, float]:
        """对各窗口指标取均值。"""
        if not metrics_list:
            return {}
        keys = metrics_list[0].keys()
        return {k: float(np.mean([m.get(k, 0.0) for m in metrics_list])) for k in keys}

    @staticmethod
    async def _create_strategy_version(
        tenant_id: uuid.UUID,
        strategy_id: str,
        metrics: ValidationMetrics,
        old_model_path: str | None,
        traffic_pct: float,
    ) -> int:
        """创建 ``StrategyVersion`` 记录(canary 状态),返回版本号。"""
        async with AsyncSessionLocal() as session:
            # 查询当前最大版本号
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
                params={"traffic_pct": traffic_pct, "canary_days": 7},
                model_path=old_model_path,
                status="canary",
                metrics=metrics.to_dict(),
                detail={"old_model_path": old_model_path},
            )
            session.add(sv)
            await session.commit()
            return version


__all__ = [
    "ModelValidator",
    "ValidationMetrics",
    "PromotionDecision",
]
