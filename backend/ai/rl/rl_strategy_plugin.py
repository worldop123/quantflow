"""RL 策略插件:加载训练好的 SB3 模型,在实时行情上产出交易信号。

将 ``RLTrainer`` 训练的 PPO / SAC 模型接入插件总线,作为 ``StrategyPlugin``
被 ``TraderEngine`` 调度。每次 ``generate_signal`` 时:
1. 从 ``market_data`` 提取最新 K 线(需覆盖 env 的 window 长度);
2. 构造 ``CryptoTradingEnv`` 并将内部状态对齐到当前实际持仓 / 净值;
3. 调用 ``model.predict`` 得到目标仓位权重;
4. 与当前持仓对比,产出 buy / sell / hold 信号。

设计要点:
- 模型路径在 ``initialize`` 时注入(``model_path`` 配置项);路径不存在时降级
  为 hold 信号并告警(绝不 mock 决策);
- 观察向量构造复用 ``CryptoTradingEnv._observe``,保证训练 / 推理特征一致;
- 目标权重与当前权重偏差超阈值才产出动作,避免频繁交易。
"""

from __future__ import annotations

import logging
from typing import Any

import numpy as np

from ai.rl.gym_env import CryptoTradingEnv, DEFAULT_WINDOW, DEFAULT_FEE_RATE
from ai.rl.preset import get_preset_model_path
from ai.rules.base_strategy import BaseStrategy, StrategySignal
from common.config import settings
from plugins.base import PluginMetadata, PluginType

logger = logging.getLogger(__name__)

# 目标权重与当前权重偏差阈值(超过才触发交易)
DEFAULT_WEIGHT_THRESHOLD: float = 0.05


class RLStrategyPlugin(BaseStrategy):
    """RL 强化学习策略插件。

    加载训练好的 stable-baselines3 模型,将实时行情转为观察向量后预测目标仓位,
    与当前持仓对比产出交易信号。

    配置项(config_schema):
        - ``symbol``: 目标交易对(必填);
        - ``timeframe``: K 线周期(默认 ``1h``);
        - ``model_path``: 模型 zip 文件路径(可选;SD-3:留空时自动回退到匹配
          symbol+timeframe 的预置通用模型);
        - ``window``: 观察回看窗口(需与训练时一致,默认 20);
        - ``initial_balance``: 初始资金(用于净值归一化,默认 10000);
        - ``fee_rate``: 手续费率(默认 0.0006);
        - ``weight_threshold``: 权重偏差阈值(默认 0.05);
        - ``amount``: 每次开仓数量(基础币种)。
    """

    metadata = PluginMetadata(
        name="rl_strategy",
        version="0.2.0",
        type=PluginType.strategy,
        description="RL 强化学习策略:加载 PPO/SAC 模型预测目标仓位(无自有模型时回退预置通用模型)",
        author="cc",
        dependencies=[],
        config_schema={
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "description": "目标交易对"},
                "timeframe": {"type": "string", "default": "1h"},
                "model_path": {
                    "type": "string",
                    "description": "SB3 模型 zip 路径(可选;留空时回退到预置通用模型)",
                },
                "window": {"type": "integer", "minimum": 5, "default": 20},
                "initial_balance": {"type": "number", "minimum": 0, "default": 10000},
                "fee_rate": {"type": "number", "minimum": 0, "default": 0.0006},
                "weight_threshold": {"type": "number", "minimum": 0, "default": 0.05},
                "amount": {"type": "number", "minimum": 0, "description": "每次开仓数量"},
            },
            "required": ["symbol", "amount"],
        },
    )

    def __init__(self) -> None:
        super().__init__()
        self._symbol: str = ""
        self._timeframe: str = settings.default_analysis_timeframe
        self._model_path: str = ""
        self._window: int = DEFAULT_WINDOW
        self._initial_balance: float = 10_000.0
        self._fee_rate: float = DEFAULT_FEE_RATE
        self._weight_threshold: float = DEFAULT_WEIGHT_THRESHOLD
        self._amount: float = 0.0
        # 延迟加载的 SB3 模型(首次 generate_signal 时加载)
        self._model: Any = None
        self._model_loaded: bool = False
        self._model_load_failed: bool = False
        # SD-3:是否正在使用预置通用模型(用户未提供自有模型时回退)
        self._using_preset: bool = False
        # 实际加载的模型路径(自有或预置)
        self._loaded_model_path: str = ""

    async def initialize(self, config: dict[str, Any]) -> None:
        """注入配置,不在此加载模型(延迟到首次推理,避免启动期阻塞)。"""
        await super().initialize(config)
        self._symbol = config["symbol"]
        self._timeframe = config.get("timeframe", settings.default_analysis_timeframe)
        self._model_path = config.get("model_path", "")  # SD-3:可选,留空时回退预置模型
        self._window = int(config.get("window", DEFAULT_WINDOW))
        self._initial_balance = float(config.get("initial_balance", 10_000.0))
        self._fee_rate = float(config.get("fee_rate", DEFAULT_FEE_RATE))
        self._weight_threshold = float(config.get("weight_threshold", DEFAULT_WEIGHT_THRESHOLD))
        self._amount = float(config["amount"])

    def get_config_schema(self) -> dict[str, Any]:
        """返回策略配置 schema。"""
        return dict(self.metadata.config_schema)

    @property
    def is_using_preset(self) -> bool:
        """是否正在使用预置通用模型(SD-3,供前端展示"预置/自训练"状态)。"""
        return self._using_preset

    @property
    def loaded_model_path(self) -> str:
        """实际加载的模型路径(自有模型或预置模型)。"""
        return self._loaded_model_path

    async def generate_signal(
        self, market_data: dict[str, Any], positions: Any
    ) -> StrategySignal:
        """加载模型 → 构造观察 → 预测目标仓位 → 产出交易信号。"""
        # 延迟加载模型
        if not self._model_loaded and not self._model_load_failed:
            self._load_model()
        if self._model is None:
            return self.hold_signal(
                self._symbol, f"RL 模型未加载(path={self._model_path})"
            )

        # 提取 K 线
        klines = self._get_klines(market_data, self._symbol, self._timeframe)
        min_len = self._window + 2
        if len(klines) < min_len:
            return self.hold_signal(
                self._symbol, f"K 线数据不足({len(klines)}/{min_len})"
            )

        # 当前价格
        price = self._get_last_price(market_data, self._symbol) or float(klines[-1][4])
        if price <= 0:
            return self.hold_signal(self._symbol, "无法获取当前价格")

        # 构造观察向量:复用 CryptoTradingEnv 的 _observe 逻辑
        try:
            obs = self._build_observation(klines, positions, price)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[rl_strategy] 构造观察向量失败: %s", exc)
            return self.hold_signal(self._symbol, f"观察构造失败: {exc}")

        # 模型推理
        try:
            action, _ = self._model.predict(obs, deterministic=True)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[rl_strategy] 模型推理失败: %s", exc)
            return self.hold_signal(self._symbol, f"模型推理失败: {exc}")

        # 解析目标仓位权重
        target_weight = self._action_to_weight(action)

        # 当前仓位权重
        pos = self._get_position(positions, self._symbol)
        current_weight = self._current_weight(pos, price)

        # 权重偏差不足阈值 → hold
        delta = target_weight - current_weight
        if abs(delta) < self._weight_threshold:
            return self.hold_signal(
                self._symbol,
                f"目标权重 {target_weight:.2f} 与当前 {current_weight:.2f} 偏差不足",
            )

        # 产出交易信号
        return self._weight_to_signal(target_weight, current_weight, pos, price)

    # ---------------- 内部:模型加载 ----------------

    def _load_model(self) -> None:
        """延迟加载 SB3 模型(zip 文件)。

        SD-3 回退机制:用户未提供自有模型(``model_path`` 为空或文件不存在)时,
        自动回退到匹配 ``symbol + timeframe`` 的预置通用模型,并日志告警
        "使用预置通用模型,建议基于自有时序微调"。无预置可用时标记失败。
        """
        self._model_loaded = True
        try:
            from pathlib import Path

            # 1. 优先使用用户自有模型
            actual_path: str = ""
            if self._model_path and Path(self._model_path).exists():
                actual_path = self._model_path
                self._using_preset = False
            else:
                # 2. SD-3 回退:查找匹配 symbol + timeframe 的预置模型
                preset_path = get_preset_model_path(self._symbol, self._timeframe)
                if preset_path is not None:
                    actual_path = str(preset_path)
                    self._using_preset = True
                    logger.warning(
                        "[rl_strategy] 用户模型不存在(%s),回退到预置通用模型: %s "
                        "(symbol=%s timeframe=%s)。建议基于自有时序微调。",
                        self._model_path or "<未配置>",
                        preset_path.name,
                        self._symbol,
                        self._timeframe,
                    )
                else:
                    # 3. 无预置可用,标记失败
                    self._model_load_failed = True
                    logger.warning(
                        "[rl_strategy] 模型文件不存在且无匹配预置模型: %s "
                        "(symbol=%s timeframe=%s)",
                        self._model_path or "<未配置>",
                        self._symbol,
                        self._timeframe,
                    )
                    return

            self._loaded_model_path = actual_path
            # 判断算法(从元信息 JSON 读取,回退 PPO)
            algo = self._read_algo_from_meta()
            from stable_baselines3 import PPO, SAC

            model_cls = PPO if algo != "sac" else SAC
            self._model = model_cls.load(actual_path)
            logger.info(
                "[rl_strategy] 模型已加载: %s (algo=%s preset=%s)",
                actual_path,
                algo,
                self._using_preset,
            )
        except Exception as exc:  # noqa: BLE001
            self._model_load_failed = True
            logger.exception("[rl_strategy] 模型加载失败: %s", exc)

    def _read_algo_from_meta(self) -> str:
        """从模型同名 JSON 元信息文件读取算法名;失败回退 ``ppo``。

        读取 ``self._loaded_model_path``(可能是用户自有模型或预置模型)的同名
        ``.json`` 元信息文件,兼容 ``trainer.py`` 与 ``train_preset.py`` 两种产出格式。
        """
        from pathlib import Path

        if not self._loaded_model_path:
            return "ppo"
        meta_path = Path(self._loaded_model_path).with_suffix(".json")
        if not meta_path.exists():
            return "ppo"
        try:
            import json

            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            return str(meta.get("algorithm", "ppo"))
        except Exception:  # noqa: BLE001
            return "ppo"

    # ---------------- 内部:观察构造 ----------------

    def _build_observation(
        self,
        klines: list[list[float]],
        positions: Any,
        price: float,
    ) -> np.ndarray:
        """构造与训练时一致的观察向量。

        复用 ``CryptoTradingEnv`` 的 ``_observe`` 逻辑:创建临时 env,将内部状态
        对齐到当前实际持仓 / 净值,取最新步的观察。
        """
        env = CryptoTradingEnv(
            klines,
            window=self._window,
            initial_balance=self._initial_balance,
            fee_rate=self._fee_rate,
            symbol=self._symbol,
        )
        # reset 初始化内部状态
        env.reset()

        # 对齐到最新 K 线步
        env._t = env._n - 1  # noqa: SLF001 - 设置到最后一根 K 线

        # 对齐当前实际持仓
        pos = self._get_position(positions, self._symbol)
        if pos is not None:
            pos_amount = float(getattr(pos, "amount", 0) or 0)
            # 简化:按当前价估算净值(现金 + 持仓市值)
            env._position = pos_amount  # noqa: SLF001
            entry = float(getattr(pos, "entry_price", 0) or 0)
            # 净值 ≈ 初始资金 + 持仓盈亏(简化)
            unrealized = (price - entry) * pos_amount if entry > 0 else 0.0
            env._net_value = self._initial_balance + unrealized  # noqa: SLF001
            env._peak = max(env._net_value, self._initial_balance)  # noqa: SLF001

        return env._observe()  # noqa: SLF001 - 复用观察构造逻辑

    # ---------------- 内部:动作 / 信号转换 ----------------

    def _action_to_weight(self, action: Any) -> float:
        """将模型输出动作解析为目标仓位权重(带符号,[-1, 1])。"""
        from gymnasium import spaces

        if isinstance(self._model.action_space, spaces.Discrete):
            a = int(action)
            if a == 1:
                return 1.0  # 做多
            if a == 2:
                return -1.0  # 做空
            return 0.0  # 平仓
        # 连续动作
        a = float(np.asarray(action).flatten()[0])
        return float(np.clip(a, -1.0, 1.0))

    def _current_weight(self, pos: Any, price: float) -> float:
        """计算当前持仓的仓位权重(带符号)。"""
        if pos is None:
            return 0.0
        amount = float(getattr(pos, "amount", 0) or 0)
        side = getattr(getattr(pos, "side", None), "value", getattr(pos, "side", "long"))
        signed_amount = amount if str(side) == "long" else -amount
        pos_value = signed_amount * price
        net_value = self._initial_balance  # 简化:用配置的初始资金
        return float(np.clip(pos_value / net_value, -2.0, 2.0)) if net_value > 0 else 0.0

    def _weight_to_signal(
        self,
        target_weight: float,
        current_weight: float,
        pos: Any,
        price: float,
    ) -> StrategySignal:
        """将目标权重与当前权重的偏差转为交易信号。"""
        delta = target_weight - current_weight

        if delta > 0:
            # 增加仓位:买入
            side = "long" if target_weight >= 0 else "short"
            return self._make_signal(
                action="buy",
                symbol=self._symbol,
                side=side,
                amount=self._amount,
                price=None,  # 市价跟进
                confidence=min(1.0, abs(delta)),
                reason=f"RL 目标权重 {target_weight:.2f}(当前 {current_weight:.2f}),加仓",
                extra={"target_weight": target_weight, "current_weight": current_weight},
            )

        # 减少仓位:卖出
        pos_amount = float(getattr(pos, "amount", 0) or 0) if pos else 0.0
        sell_amount = min(pos_amount, self._amount) if pos_amount > 0 else self._amount
        action = "sell" if pos is not None else "sell"
        return self._make_signal(
            action=action,
            symbol=self._symbol,
            side="flat" if abs(target_weight) < self._weight_threshold else "short",
            amount=sell_amount,
            price=None,
            confidence=min(1.0, abs(delta)),
            reason=f"RL 目标权重 {target_weight:.2f}(当前 {current_weight:.2f}),减仓",
            extra={"target_weight": target_weight, "current_weight": current_weight},
        )


__all__ = ["RLStrategyPlugin"]
