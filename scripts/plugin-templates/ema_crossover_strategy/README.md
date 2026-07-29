# EMA 交叉策略插件(示例)

> 教学用插件,演示 QuantFlow 策略插件开发完整流程。

## 功能

- 计算 EMA(fast) 与 EMA(slow);
- fast 上穿 slow(金叉)→ 买入开多;
- fast 下穿 slow(死叉)→ 卖出平仓;
- 其余情形持有。

## 文件结构

```
ema_crossover_strategy/
├── main.py      ← 入口模块(含 EMACrossoverStrategy + metadata)
└── README.md    ← 本文档
```

## 配置参数

| 参数 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| symbol | string | BTC/USDT | 交易对 |
| exchange | string | binance | 交易所 |
| timeframe | enum | 1h | K 线周期(1m/5m/15m/1h/4h/1d) |
| fast | integer | 12 | 快线周期 |
| slow | integer | 26 | 慢线周期 |
| amount | number | 0.0 | 每次开仓数量(基础币) |

## 安装方式

### 方式 1:热加载单文件

```bash
curl -X POST http://localhost:8000/api/v1/plugins/reload \
  -H "Authorization: Bearer <token>" \
  -H "Content-Type: application/json" \
  -d '{"plugin_path": "/app/plugins/external/ema_crossover_strategy/main.py"}'
```

### 方式 2:zip 上传

```bash
# 打包(在项目根目录)
python scripts/pack-plugin-templates.py --name ema_crossover_strategy

# 上传到 backend/plugins/external/ 后通过前端 /admin/plugins 页面 zip 上传
```

### 方式 3:内置(改代码后需重启容器)

把整个目录复制到 `backend/ai/rules/opensource/`,然后在 `backend/plugins/registry.py` 的 `_BUILTIN_PLUGINS` 列表追加:

```python
("ai.rules.opensource.ema_crossover_strategy", "EMACrossoverStrategy"),
```

## 验证

```bash
# 1. 查看插件已加载
curl http://localhost:8000/api/v1/plugins/ema_crossover_strategy_example

# 期望响应:{"state": "running", "enabled": true, ...}

# 2. 通过回测验证策略逻辑
curl -X POST http://localhost:8000/api/v1/backtest/run \
  -H "Authorization: Bearer <token>" \
  -d '{
    "strategy": "ema_crossover_strategy_example",
    "symbol": "BTC/USDT",
    "timeframe": "1h",
    "start": "2024-01-01",
    "end": "2024-06-01",
    "config": {"fast": 12, "slow": 26, "amount": 0.1}
  }'
```

## 学习要点

1. **metadata 必须是 frozen dataclass**:不可变,注册后不能修改;
2. **config_schema 用 JSON Schema 子集**:前端自动渲染表单;
3. **ui_manifest 声明自定义 UI**:信号列表 + 收益图表,前端通用渲染器渲染(无 XSS 风险);
4. **BaseStrategy 提供 15+ 内置技术指标**:SMA/EMA/RSI/MACD/BOLL/KDJ/OBV/CCI/WilliamsR/Stochastic/VWAP/ATR_percent/Ichimoku;
5. **_make_signal 自动填 source**:不要直接 `StrategySignal(...)`;
6. **confidence 自动 clamp 到 [0,1]**:可放心传任意浮点;
7. **H13 沙箱合规**:不导入 subprocess/ctypes/pickle 等,无 eval/exec,无 os.system。

## 扩展方向

- 加入 ATR 止损:用 `BaseStrategy.atr(highs, lows, closes, 14)` 计算止损价;
- 加入 RSI 过滤:用 `BaseStrategy.rsi(closes, 14)` 排除超买/超卖区域的信号;
- 加入仓位管理:用 `_position_exposure_usd(positions)` 控制总敞口;
- 加入多 symbol 支持:循环 `_get_klines` 处理多个交易对。
