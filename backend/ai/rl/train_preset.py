"""RL 预置模型训练脚本(SD-3)。

为 ``rl_preset_symbols`` 中每个交易对训练一个 PPO 模型,保存到
``preset_models/{symbol_slug}_{timeframe}_ppo_v1.zip`` + 同名 ``.json``。

用法:
    # 训练全部缺失的预置模型(幂等)
    python -m ai.rl.train_preset

    # 强制重新训练全部
    python -m ai.rl.train_preset --force

    # 仅训练指定币种
    python -m ai.rl.train_preset --symbol BTC/USDT

训练流程:
1. 从 CCXT 拉取真实历史 K 线(默认 Binance,1h,1000 根 ≈ 42 天);
2. 构造 ``CryptoTradingEnv``(连续动作空间,window=20);
3. PPO 从零训练(默认 30,000 步,适中不过拟合);
4. 保存 zip + 元信息 JSON(``is_preset=True``,供插件回退识别)。

注意:SB3 训练为同步阻塞,本脚本在 CLI 环境直接运行(不在 asyncio 事件循环中),
K 线拉取用 ``asyncio.run`` 包装异步函数。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import time
from pathlib import Path
from typing import Any

# 确保以模块方式运行时能找到 backend 包
if __package__ is None or __package__ == "":
    _backend_root = Path(__file__).resolve().parent.parent.parent
    sys.path.insert(0, str(_backend_root))

from ai.rl.gym_env import (  # noqa: E402
    CryptoTradingEnv,
    DEFAULT_FEE_RATE,
    DEFAULT_INITIAL_BALANCE,
    DEFAULT_WINDOW,
    fetch_klines_from_ccxt,
)
from ai.rl.preset import (  # noqa: E402
    PRESET_VERSION,
    _preset_root,
    get_preset_model_path,
    preset_model_filename,
)
from common.config import settings  # noqa: E402

logger = logging.getLogger("ai.rl.train_preset")


async def _fetch_klines(symbol: str) -> list[list[float]]:
    """从 CCXT 拉取真实历史 K 线(异步)。"""
    limit = settings.rl_preset_train_klines + DEFAULT_WINDOW + 10  # 余量
    logger.info(
        "[train_preset] 拉取 K 线 %s %s %s limit=%d ...",
        settings.rl_preset_exchange,
        symbol,
        settings.rl_preset_timeframe,
        limit,
    )
    klines = await fetch_klines_from_ccxt(
        exchange_id=settings.rl_preset_exchange,
        symbol=symbol,
        timeframe=settings.rl_preset_timeframe,
        limit=limit,
    )
    if len(klines) < DEFAULT_WINDOW + 2:
        raise RuntimeError(
            f"K 线数据不足:需 >= {DEFAULT_WINDOW + 2} 根,实际 {len(klines)} 根 "
            f"(exchange={settings.rl_preset_exchange} symbol={symbol})"
        )
    logger.info("[train_preset] %s 获取 %d 根 K 线", symbol, len(klines))
    return klines


def _train_ppo_sync(klines: list[list[float]], symbol: str) -> tuple[Any, dict[str, Any]]:
    """同步训练 PPO 模型(SB3 阻塞调用)。

    Returns:
        ``(model, train_metrics)``
    """
    from stable_baselines3 import PPO
    from stable_baselines3.common.vec_env import DummyVecEnv

    env = CryptoTradingEnv(
        klines,
        window=DEFAULT_WINDOW,
        initial_balance=DEFAULT_INITIAL_BALANCE,
        fee_rate=DEFAULT_FEE_RATE,
        action_mode="continuous",
        symbol=symbol,
    )
    vec_env = DummyVecEnv([lambda: env])

    model = PPO(
        "MlpPolicy",
        env=vec_env,
        learning_rate=3e-4,
        gamma=0.99,
        n_steps=2048,
        batch_size=64,
        seed=42,
        verbose=0,
    )

    total_timesteps = settings.rl_preset_train_timesteps
    logger.info(
        "[train_preset] %s 开始 PPO 训练 timesteps=%d ...", symbol, total_timesteps
    )
    start = time.monotonic()
    model.learn(total_timesteps=total_timesteps)
    elapsed = time.monotonic() - start
    logger.info("[train_preset] %s 训练完成 耗时=%.1fs", symbol, elapsed)

    metrics: dict[str, Any] = {
        "num_timesteps": int(getattr(model, "num_timesteps", 0)),
        "elapsed_sec": round(elapsed, 1),
    }
    # 训练后跑一回合评估绩效(供前端展示参考)
    try:
        obs, _ = env.reset()
        done = False
        while not done:
            action, _ = model.predict(obs, deterministic=True)
            obs, _, done, _, _ = env.step(action)
        perf = env.performance_metrics()
        metrics["eval_performance"] = perf
        logger.info(
            "[train_preset] %s 评估绩效: return=%.2f%% sharpe=%.3f max_dd=%.2f%%",
            symbol,
            perf["total_return"] * 100,
            perf["sharpe"],
            perf["max_drawdown"] * 100,
        )
    except Exception as exc:  # noqa: BLE001 - 评估失败不影响保存
        logger.warning("[train_preset] %s 评估绩效失败: %s", symbol, exc)

    return model, metrics


def _save_preset(
    model: Any,
    symbol: str,
    train_metrics: dict[str, Any],
) -> Path:
    """保存预置模型 zip + 元信息 JSON,返回 zip 路径。"""
    root = _preset_root()
    root.mkdir(parents=True, exist_ok=True)

    filename = preset_model_filename(symbol, settings.rl_preset_timeframe)
    zip_path = root / f"{filename}.zip"
    model.save(str(zip_path))

    meta = {
        "algorithm": "ppo",
        "symbol": symbol,
        "timeframe": settings.rl_preset_timeframe,
        "exchange": settings.rl_preset_exchange,
        "version": PRESET_VERSION,
        "is_preset": True,
        "total_timesteps": settings.rl_preset_train_timesteps,
        "window": DEFAULT_WINDOW,
        "action_mode": "continuous",
        "initial_balance": DEFAULT_INITIAL_BALANCE,
        "fee_rate": DEFAULT_FEE_RATE,
        "train_metrics": train_metrics,
        "created_at": time.time(),
        "description": (
            f"预置通用 RL 模型({symbol} {settings.rl_preset_timeframe}),"
            f"基于 {settings.rl_preset_exchange} 历史数据训练,"
            f"非特定币种优化,建议基于自有时序微调"
        ),
    }
    meta_path = root / f"{filename}.json"
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    logger.info("[train_preset] 已保存: %s + %s", zip_path.name, meta_path.name)
    return zip_path


async def train_preset_symbol(symbol: str, force: bool = False) -> Path | None:
    """训练单个 symbol 的预置模型;已存在且非 force 时跳过。"""
    # 检查是否已存在
    existing = get_preset_model_path(symbol, settings.rl_preset_timeframe)
    if existing is not None and not force:
        logger.info("[train_preset] %s 预置模型已存在,跳过: %s", symbol, existing.name)
        return None

    # 拉取数据
    klines = await _fetch_klines(symbol)

    # 训练(同步,在默认线程中跑;CLI 脚本无事件循环冲突)
    model, metrics = _train_ppo_sync(klines, symbol)

    # 保存
    return _save_preset(model, symbol, metrics)


async def train_all(force: bool = False, symbol_filter: str | None = None) -> None:
    """训练全部(或指定)预置模型。"""
    symbols = settings.rl_preset_symbols
    if symbol_filter:
        symbols = [s for s in symbols if s.upper() == symbol_filter.upper()]
        if not symbols:
            logger.error("[train_preset] symbol %s 不在 rl_preset_symbols 配置中", symbol_filter)
            return

    logger.info(
        "[train_preset] 开始训练 预置模型 symbols=%s timeframe=%s timesteps=%d force=%s",
        symbols,
        settings.rl_preset_timeframe,
        settings.rl_preset_train_timesteps,
        force,
    )

    success = 0
    failed: list[tuple[str, str]] = []
    for sym in symbols:
        try:
            path = await train_preset_symbol(sym, force=force)
            if path is not None:
                success += 1
        except Exception as exc:  # noqa: BLE001 - 单币种失败不影响其他
            logger.exception("[train_preset] %s 训练失败: %s", sym, exc)
            failed.append((sym, str(exc)))

    logger.info(
        "[train_preset] 完成: 成功 %d, 跳过/已存在 %d, 失败 %d",
        success,
        len(symbols) - success - len(failed),
        len(failed),
    )
    if failed:
        for sym, err in failed:
            logger.error("[train_preset] 失败 %s: %s", sym, err)


def main() -> None:
    """CLI 入口。"""
    parser = argparse.ArgumentParser(
        description="训练 RL 预置模型(SD-3):为配置的 symbol 训练 PPO 模型供回退使用"
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="强制重新训练(即使预置模型已存在)",
    )
    parser.add_argument(
        "--symbol",
        type=str,
        default=None,
        help="仅训练指定 symbol(如 BTC/USDT);不指定则训练全部配置的 symbol",
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )

    asyncio.run(train_all(force=args.force, symbol_filter=args.symbol))


if __name__ == "__main__":
    main()
