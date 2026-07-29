# 最大持仓风控规则插件(示例)

> 教学用插件,演示 RiskRulePlugin 完整开发流程,覆盖多维度风控场景。

## 功能

3 维度风控校验(可单独配置阈值):

1. **单笔订单金额上限**:单笔超过 → `critical` 拦截;
2. **总持仓敞口上限**:下单后预估总敞口超过 → `critical` 拦截;
3. **单 symbol 集中度上限**:单 symbol 占总敞口比例超过 → `warning`(可配 critical)拦截。

## 文件结构

```
max_position_risk_rule/
├── main.py      ← 入口模块(含 MaxPositionRiskRulePlugin + metadata)
└── README.md    ← 本文档
```

## 配置参数

| 参数 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| max_single_order_usd | number | 50000 | 单笔订单金额上限(USD) |
| max_total_exposure_usd | number | 500000 | 总持仓敞口上限(USD) |
| max_single_symbol_pct | number | 30.0 | 单 symbol 集中度上限(%) |
| concentration_severity | enum | warning | 集中度超限严重级别(info/warning/critical) |

## 校验流程

```
order_request 进入
    ↓
[1] 单笔金额 > max_single_order_usd?  → 是: critical 拦截
    ↓ 否
[2] 当前总敞口 + 本笔 > max_total_exposure_usd?  → 是: critical 拦截
    ↓ 否
[3] symbol 集中度 > max_single_symbol_pct?  → 是: warning(或 critical)拦截
    ↓ 否
[✓] 全部通过: info, passed=True
```

## 风控规则串联

多个风控规则可串联执行,任一返回 `passed=False` 即拦截订单:

```python
# 伪代码(实际由 execution_orchestrator 调用)
for rule in risk_rules:
    result = await rule.check(order_request, positions, config)
    if not result.passed:
        if result.severity == "critical":
            return reject_order(order_request, result.reason)
        elif result.severity == "warning":
            # warning 可被更高权限(如 admin 手动确认)覆盖
            if not has_override(user):
                return reject_order(order_request, result.reason)
```

## 调用方式

### 通过插件总线调用

```python
from plugins.manager import get_plugin_manager

mgr = get_plugin_manager()
rule = mgr.get_plugin("max_position_risk_rule_example")

result = await rule.check(
    order_request={
        "symbol": "BTC/USDT",
        "side": "long",
        "amount": 2.0,
        "price": 50000.0,
    },
    positions=[
        # 现有持仓...
    ],
    config={
        "max_single_order_usd": 100000,
        "max_total_exposure_usd": 1000000,
    },
)
# result.passed = True / False
# result.severity = "info" / "warning" / "critical"
# result.reason = "..."
# result.details = {...}
```

## 学习要点

1. **RiskRulePlugin 接口**:`check(order_request, positions, config) -> RiskCheckResult`;
2. **RiskCheckResult 数据类**:`passed` / `reason` / `rule_name` / `severity` / `details`;
3. **严重级别**:info(通过)/ warning(可覆盖拦截)/ critical(硬拦截);
4. **配置运行期覆盖**:`check` 的 `config` 参数优先级 > `initialize` 注入;
5. **容错字段访问**:用 `getattr(obj, "x", None) or dict.get("x")` 兼容 pydantic 模型与 dict;
6. **H13 沙箱合规**:无危险导入,纯计算 + logging。

## 扩展方向

- **最大回撤熔断**:用历史净值序列计算 max_drawdown,超阈值 → critical;
- **黑名单交易对**:维护 symbol blacklist,命中 → critical;
- **频次限制**:同一 symbol 短时间内下单次数超限 → warning;
- **时间窗口风控**:非交易时段(周末/特定小时)→ critical 拦截;
- **AI 风控**:调用 `AIEnginePlugin.make_decision` 评估订单风险等级。
