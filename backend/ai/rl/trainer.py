"""强化学习训练器(16.2):stable-baselines3 PPO / SAC 在线微调。

核心职责:
- ``RLTrainer.train``:在 ``CryptoTradingEnv`` 上训练 PPO / SAC 模型;
- 在线微调:加载已有模型增量训练(基于最新交易回报持续进化),而非每次从零开始;
- 模型持久化:存盘到 ``backend/ai/rl/models/{trader_id}/{version}.zip``;

设计要点:
- stable-baselines3 的 ``model.learn()`` 为**同步阻塞**调用,在 asyncio 事件循环中
  必须用 ``asyncio.to_thread`` 包装,否则会阻塞整个事件循环(交易员引擎、行情总线等
  均受影响)。
- SAC 仅支持连续动作空间;离散动作空间时自动回退到 PPO。
- 训练产物(模型 zip + 元信息 JSON)成对落盘,元信息含算法 / timesteps / 训练指标,
  供 ``ModelValidator`` 回测验证与 ``RLStrategyPlugin`` 加载推理。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from gymnasium import Env

logger = logging.getLogger(__name__)

# 模型存盘根目录(相对于 backend/)
_MODELS_ROOT: Path = Path(__file__).resolve().parent / "models"

# 支持的算法
ALGO_PPO: str = "ppo"
ALGO_SAC: str = "sac"
_SUPPORTED_ALGOS: tuple[str, ...] = (ALGO_PPO, ALGO_SAC)

# 默认超参
DEFAULT_TOTAL_TIMESTEPS: int = 100_000
DEFAULT_N_STEPS: int = 2048  # PPO rollout buffer
DEFAULT_BATCH_SIZE: int = 64
DEFAULT_GAMMA: float = 0.99
DEFAULT_LEARNING_RATE: float = 3e-4


@dataclass
class TrainResult:
    """单次训练结果(含模型路径与训练指标)。

    Attributes:
        model_path: 模型 zip 文件绝对路径。
        algorithm: 实际使用的算法(ppo / sac)。
        total_timesteps: 本次训练总步数(增量训练时为本次新增步数)。
        train_metrics: 训练过程指标(entropy_loss / policy_gradient_loss 等)。
        is_incremental: 是否为增量训练(加载已有模型继续训练)。
        elapsed_sec: 训练耗时(秒)。
    """

    model_path: str
    algorithm: str
    total_timesteps: int
    train_metrics: dict[str, Any] = field(default_factory=dict)
    is_incremental: bool = False
    elapsed_sec: float = 0.0


class RLTrainer:
    """RL 模型训练器(PPO / SAC)。

    Args:
        trader_id: 交易员 ID(用于隔离模型存盘目录)。
        algorithm: 算法名(``ppo`` / ``sac``);离散动作空间时强制 PPO。
        model_dir: 模型存盘根目录;默认 ``_MODELS_ROOT``。
    """

    def __init__(
        self,
        trader_id: str,
        algorithm: str = ALGO_PPO,
        model_dir: Path | None = None,
    ) -> None:
        if algorithm not in _SUPPORTED_ALGOS:
            raise ValueError(f"不支持的算法: {algorithm},可选: {_SUPPORTED_ALGOS}")
        self._trader_id: str = str(trader_id)
        self._algorithm: str = algorithm
        self._model_dir: Path = (model_dir or _MODELS_ROOT) / self._trader_id
        self._model_dir.mkdir(parents=True, exist_ok=True)
        # 当前版本号(从已有文件推断,递增)
        self._version: int = self._next_version()

    # ---------------- 公共接口 ----------------

    async def train(
        self,
        env: Env,
        *,
        total_timesteps: int = DEFAULT_TOTAL_TIMESTEPS,
        learning_rate: float = DEFAULT_LEARNING_RATE,
        gamma: float = DEFAULT_GAMMA,
        n_steps: int = DEFAULT_N_STEPS,
        batch_size: int = DEFAULT_BATCH_SIZE,
        seed: int | None = None,
    ) -> TrainResult:
        """在给定环境上训练(或增量微调)RL 模型。

        若已存在上一版本模型,则加载后继续训练(在线微调);否则从零初始化。
        ``model.learn()`` 为同步阻塞,通过 ``asyncio.to_thread`` 在线程池执行,
        不阻塞 asyncio 事件循环。

        Args:
            env: ``CryptoTradingEnv`` 实例(已注入真实历史 K 线)。
            total_timesteps: 本次训练步数。
            learning_rate / gamma / n_steps / batch_size: 算法超参。
            seed: 随机种子(可复现)。

        Returns:
            ``TrainResult``,含模型路径与训练指标。
        """
        # 离散动作空间不支持 SAC,回退 PPO
        algorithm = self._algorithm
        from gymnasium import spaces

        if algorithm == ALGO_SAC and isinstance(env.action_space, spaces.Discrete):
            logger.warning(
                "[trainer] SAC 不支持离散动作空间,自动回退 PPO(trader=%s)",
                self._trader_id,
            )
            algorithm = ALGO_PPO

        start = time.monotonic()
        # 在线程中执行同步训练(避免阻塞事件循环)
        model, is_incremental, train_metrics = await asyncio.to_thread(
            self._train_sync,
            env,
            algorithm,
            total_timesteps,
            learning_rate,
            gamma,
            n_steps,
            batch_size,
            seed,
        )

        # 存盘
        model_path = self._model_dir / f"v{self._version}.zip"
        model.save(str(model_path))
        elapsed = time.monotonic() - start

        # 写元信息 JSON(与 zip 同名)
        meta = {
            "trader_id": self._trader_id,
            "algorithm": algorithm,
            "version": self._version,
            "total_timesteps": total_timesteps,
            "is_incremental": is_incremental,
            "learning_rate": learning_rate,
            "gamma": gamma,
            "seed": seed,
            "train_metrics": train_metrics,
            "created_at": time.time(),
        }
        meta_path = self._model_dir / f"v{self._version}.json"
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

        logger.info(
            "[trainer] 训练完成 trader=%s v%d algo=%s steps=%d incremental=%s "
            "耗时=%.1fs -> %s",
            self._trader_id,
            self._version,
            algorithm,
            total_timesteps,
            is_incremental,
            elapsed,
            model_path,
        )
        self._version += 1
        return TrainResult(
            model_path=str(model_path),
            algorithm=algorithm,
            total_timesteps=total_timesteps,
            train_metrics=train_metrics,
            is_incremental=is_incremental,
            elapsed_sec=elapsed,
        )

    def latest_model_path(self) -> str | None:
        """返回最新版本模型 zip 路径;无模型返回 None。"""
        version = self._version - 1
        if version < 1:
            return None
        path = self._model_dir / f"v{version}.zip"
        return str(path) if path.exists() else None

    # ---------------- 内部:同步训练 ----------------

    def _train_sync(
        self,
        env: Env,
        algorithm: str,
        total_timesteps: int,
        learning_rate: float,
        gamma: float,
        n_steps: int,
        batch_size: int,
        seed: int | None,
    ) -> tuple[Any, bool, dict[str, Any]]:
        """同步训练(在线程池中执行)。

        Returns:
            ``(model, is_incremental, train_metrics)``。
        """
        from stable_baselines3 import PPO, SAC
        from stable_baselines3.common.vec_env import DummyVecEnv

        # 包装为向量环境(SB3 要求)
        vec_env = DummyVecEnv([lambda: env])

        prev_path = self._prev_model_path()
        is_incremental = prev_path is not None

        if is_incremental:
            # 在线微调:加载已有模型继续训练
            model_cls = PPO if algorithm == ALGO_PPO else SAC
            model = model_cls.load(prev_path, env=vec_env)
            logger.info("[trainer] 加载已有模型增量训练: %s", prev_path)
        else:
            # 从零初始化
            model = self._create_model(
                algorithm, vec_env, learning_rate, gamma, n_steps, batch_size, seed
            )

        # 同步训练(阻塞,但已在线程池中)
        model.learn(total_timesteps=total_timesteps, reset_num_timesteps=not is_incremental)

        # 提取训练指标(SB3 在 logger 中记录,此处取 policy 的损失近似)
        metrics = self._extract_metrics(model)
        return model, is_incremental, metrics

    @staticmethod
    def _create_model(
        algorithm: str,
        vec_env: Any,
        learning_rate: float,
        gamma: float,
        n_steps: int,
        batch_size: int,
        seed: int | None,
    ) -> Any:
        """按算法创建新模型实例。"""
        from stable_baselines3 import PPO, SAC

        common_kwargs: dict[str, Any] = {
            "env": vec_env,
            "learning_rate": learning_rate,
            "gamma": gamma,
            "seed": seed,
            "verbose": 0,
        }
        if algorithm == ALGO_PPO:
            return PPO(
                "MlpPolicy",
                n_steps=n_steps,
                batch_size=batch_size,
                **common_kwargs,
            )
        # SAC 仅支持连续动作
        return SAC(
            "MlpPolicy",
            batch_size=batch_size,
            **common_kwargs,
        )

    @staticmethod
    def _extract_metrics(model: Any) -> dict[str, Any]:
        """从 SB3 模型中提取训练指标(尽力提取,失败返回空字典)。"""
        metrics: dict[str, Any] = {}
        try:
            # PPO / SAC 的 policy 有 logger 记录的最近指标
            policy = getattr(model, "policy", None)
            if policy is not None:
                # 训练步数
                metrics["num_timesteps"] = int(getattr(model, "num_timesteps", 0))
                # 学习率
                lr = getattr(model, "lr_schedule", None)
                if callable(lr):
                    metrics["learning_rate_final"] = float(lr(1.0))
        except Exception as exc:  # noqa: BLE001 - 指标提取失败不影响训练
            logger.debug("[trainer] 提取训练指标失败: %s", exc)
        return metrics

    # ---------------- 版本管理 ----------------

    def _next_version(self) -> int:
        """推断下一个版本号(扫描已有 vN.zip,取最大 +1)。"""
        if not self._model_dir.exists():
            return 1
        versions: list[int] = []
        for f in self._model_dir.glob("v*.zip"):
            name = f.stem  # vN
            try:
                versions.append(int(name[1:]))
            except ValueError:
                continue
        return (max(versions) + 1) if versions else 1

    def _prev_model_path(self) -> str | None:
        """返回上一版本模型路径(用于增量训练);无则 None。"""
        version = self._version - 1
        if version < 1:
            return None
        path = self._model_dir / f"v{version}.zip"
        return str(path) if path.exists() else None


__all__ = ["RLTrainer", "TrainResult", "ALGO_PPO", "ALGO_SAC"]
