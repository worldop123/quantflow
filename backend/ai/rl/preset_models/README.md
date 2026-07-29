# RL 预置模型目录 (Preset RL Models / 預置 RL 模型目錄)

> SD-3 产出:用户未自训练模型时,`RLStrategyPlugin` 回退到此目录的通用预置模型。
> 来源依据:`.trae/knowledge-base/系统默认内容研究与补充规划.md` 第三节 SD-3。

## 模型清单 (Model Catalog)

| 文件 File | 交易对 Symbol | 周期 Timeframe | 算法 Algo | 训练步数 Steps | 说明 |
|---|---|---|---|---|---|
| `btc_usdt_1h_ppo_v1.zip` + `.json` | BTC/USDT | 1h | PPO | 30,000 | 基于 Binance 真实历史 K 线训练 |
| `eth_usdt_1h_ppo_v1.zip` + `.json` | ETH/USDT | 1h | PPO | 30,000 | 基于 Binance 真实历史 K 线训练 |

## 重要声明 (Important Disclaimer)

- **通用模型,非特定币种优化**:预置模型基于有限历史数据训练,适用于"开箱体验 RL 决策",
  **不保证盈利**。生产环境强烈建议基于自有时序数据微调(`RLTrainer.train` 增量训练)。
- **回退触发条件**:`RLStrategyPlugin` 配置的 `model_path` 不存在或未提供时,自动回退到
  匹配 `symbol + timeframe` 的预置模型,并日志告警"使用预置通用模型,建议微调"。
- **元信息格式**:每个 `.zip` 同名 `.json` 含 `algorithm` / `symbol` / `timeframe` /
  `is_preset` / `total_timesteps` / `train_metrics` / `created_at` 字段,
  供 `rl_strategy_plugin._read_algo_from_meta` 读取算法类型。

## 重新训练 (Retrain)

```bash
cd backend
# 使用 .venv 的 Python(含 stable_baselines3 2.9.0)
.venv\Scripts\python.exe -m ai.rl.train_preset            # 仅训练缺失的
.venv\Scripts\python.exe -m ai.rl.train_preset --force    # 强制重新训练全部
.venv\Scripts\python.exe -m ai.rl.train_preset --symbol BTC/USDT  # 仅训练指定币种
```

训练参数由 `common/config.py` 的 `rl_preset_*` 配置项控制,可通过 `.env` 覆盖。
