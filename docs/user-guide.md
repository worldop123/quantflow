# 用户指南(User Guide)

> Crypto AI Trading SaaS 平台使用手册(面向租户管理员 / 操盘手 / 风控 / 只读用户)

## 一、系统简介

Crypto AI Trading SaaS 是一个**多租户、全自动**的加密货币 AI 交易平台:

- **全自动闭环**:AI 决策 → 风控审批 → 下单 → 回报 → 自动止盈止损,全程无人工干预。
- **全交易所对接**:基于 CCXT 统一现货 / 永续 / 交割 / 期权,实盘与官方 testnet 同链路切换。
- **全币种支持**:支持全部交易对(非仅主流币),自动发现并落库。
- **插件化扩展**:连接器 / 策略 / AI 引擎 / 风控规则 / 数据源 / 通知 / 指标 / 回测 / 优化器均为插件。
- **多租户隔离**:PostgreSQL 行级安全(RLS)+ 应用层越权早筛 + RBAC,纵深防御。
- **真实数据零 mock**:行情 / 账户 / 持仓 / 决策均来自真实交易所与真实 LLM,缺失凭证时降级跳过而非伪造。

## 二、快速开始

### 2.1 部署与启动

详见 [部署指南](./deployment.md)。本地开发一键启动:

```bash
cp .env.example .env          # 复制并按需修改
docker compose up -d           # 启动 postgres / redis / kafka / backend / frontend
```

- 后端:`http://localhost:8000`(健康检查 `GET /health`)
- 前端控制台:`http://localhost:3000`

### 2.2 注册租户与登录

首次使用需注册一个租户(组织),系统将自动创建管理员账号:

```bash
curl -X POST http://localhost:8000/api/auth/register \
  -H 'Content-Type: application/json' \
  -d '{"name":"我的团队","slug":"myteam","plan":"free",
       "admin_email":"admin@myteam.test","admin_password":"强密码123!"}'
```

登录获取 access / refresh token:

```bash
curl -X POST http://localhost:8000/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"admin@myteam.test","password":"强密码123!"}'
# 返回 {"access_token":"...","refresh_token":"...","token_type":"bearer"}
```

后续请求携带:`Authorization: Bearer <access_token>`。

> 也可直接在前端控制台 `http://localhost:3000` 注册与登录,图形化操作。

### 2.3 配置交易所 API Key

在控制台「API Keys」页面录入交易所 testnet / 实盘 Key:

- 字段:`key` / `secret` / `label` / `permissions`(JSON,如 `{"spot": true, "futures": false, "withdraw": false}`)。
- **安全红线**:`withdraw` 默认且必须为 `False`(禁提币)。Key 经 KMS(Fernet)信封加密存储,日志全程脱敏。
- 建议在交易所侧为每把 Key 绑定服务器出口 IP 白名单。

### 2.4 创建并启动首个 AI 交易员

```bash
curl -X POST http://localhost:8000/api/v1/traders \
  -H 'Authorization: Bearer <token>' -H 'Content-Type: application/json' \
  -d '{
    "name":"网格 BTC 交易员",
    "exchange":"binance",
    "trade_type":"spot",
    "symbols":["BTC/USDT"],
    "strategy_plugin":"grid",
    "risk_level":"medium",
    "capital_usd":1000,
    "config":{"grid_levels":10,"grid_spacing":0.5}
  }'

# 启动交易员(进入决策循环)
curl -X POST http://localhost:8000/api/v1/traders/<trader_id>/start \
  -H 'Authorization: Bearer <token>'
```

`symbols` 支持传 `"ALL"` 表示全部交易对(系统自动展开)。`strategy_plugin` 可选内置策略
(grid / dca / trend / mean_reversion / momentum / breakout / turtle / arbitrage / ai_adaptive),
详见 [策略开发指南](./strategy_development.md) 与 [插件开发指南](./plugin-development.md)。

## 三、核心功能

### 3.1 交易员管理

每个 AI 交易员拥有**独立 worker 协程 + 独立策略实例 + 独立行情上下文**,互不干扰:

| 生命周期 | 端点 | 说明 |
|---|---|---|
| 创建 | `POST /api/v1/traders` | 校验租户配额(对比订阅 `max_traders`) |
| 启动 | `POST /api/v1/traders/{id}/start` | 加载策略、订阅行情、进入决策循环 |
| 暂停 / 恢复 | `POST /api/v1/traders/{id}/pause` `/resume` | 不销毁 worker,仅暂停决策 |
| 停止 | `POST /api/v1/traders/{id}/stop` | 取消 worker,可选平仓 |
| 列表 / 详情 | `GET /api/v1/traders` | 查看运行态、最近错误 |

- worker 崩溃由 supervisor 自动重启(连续 5 次失败后暂停并告警)。
- 决策间隔由 `config.decision_interval_seconds` 控制(默认 60s)。

### 3.2 实时持仓与 WebSocket

- 聚合查询:`GET /api/v1/positions`(支持按交易员 / 交易所 / 符号过滤)。
- 实时推送:WebSocket `ws://localhost:8000/ws?token=<access_token>`,
  订阅频道 `position.update` / `pnl.update` / `order.update` / `risk.alert`。
- 幽灵巡检(`GhostPatrol`):定期比对交易所与本地持仓,自动接管未追踪持仓。

### 3.3 AI 决策机制

决策流(全自动闭环):

```
策略信号 ──→ AI 引擎(TradingAgents + DeepSeek 多智能体辩论)
   分析师 → 多空辩论 → 交易员 → 风控   ──→ Decision(币种/方向/仓位/止盈止损/置信度)
```

- **主模型 DeepSeek**:核心决策 / 分析始终由 DeepSeek 承担(`CORE_DECISION` 用 Flash,
  `CORE_ANALYSIS` / `EVOLUTION` 用 Pro,可在 `.env` 分别配置)。
- **多模型智能路由**:辅助任务(摘要 / 翻译 / 情感初筛 / Embedding)路由到免费模型
  (Agnes / Mimo / SiliconFlow / Kimi / Qwen / 智谱),优化 token 成本。
- **策略自进化**:RL(PPO/SAC 在线训练)+ GA(参数遗传寻优)+ LLM 反思闭环,
  灰度晋升表现稳定的策略变体。
- 语义缓存(Redis):缓存分析师 / 辩论响应,降低重复 token 消耗;核心决策默认不缓存。

### 3.4 风控中台

- **规则引擎**(`risk/engine`):下单前串联校验(单笔金额 / 持仓敞口 / 最大回撤 / 杠杆 / 白名单),任一失败即拦截。
- **交易所原生条件单**:止盈止损 / OCO / trailing 优先走交易所原生条件单,不依赖本地轮询;
  不支持时降级为本地监控(`LocalStopMonitor`,2s 间隔)。
- **持仓监控**(`PositionMonitor`,3s)+ **幽灵巡检**(`GhostPatrol`,30s):三层对账,
  保证持仓一致与止盈止损不失效。
- **熔断**:任一租户熔断触发即全局告警。
- 默认止盈止损:未显式指定时 5% 止损 / 10% 止盈。

### 3.5 回测

- `POST /api/v1/backtest`:在历史 K 线上跑策略,产出收益 / 夏普 / 最大回撤 / 胜率 / 交易明细 / 净值曲线。
- 可生成 quantstats 报告。回测引擎为插件(`BacktestEnginePlugin`),可替换实现。

### 3.6 策略市场

- 策略上架 / 浏览 / 对比 / 订阅 / 分润 / 绩效曲线。
- 优秀策略可灰度晋升为生产策略。

### 3.7 插件管理

- `GET /api/v1/plugins`:列出已加载插件(类型 / 状态 / 版本)。
- 支持热加载(`hot_reload`)/ 热卸载(`hot_unload`)/ 启用 / 禁用,无需重启服务。
- 目录监听:放入 `plugins/builtin` 或 `plugins/external` 的 `.py` 文件自动热加载。

### 3.8 通知与远程控制

提供**国内 + 国际**双通知渠道,并支持通过消息远程控制系统:

- **飞书**(国内):群 webhook 推送 + 自建应用(接收指令 / 点对点消息)。详见 [飞书使用文档](./feishu-usage.md)。
- **Telegram**(国际):bot webhook / 长轮询。详见 [Telegram 使用文档](./telegram-usage.md)。
- 其他:邮件(SMTP)、Bark、DingTalk、Discord、Slack、Gotify、Pushover、SMS、Webhook、站内信。
- 通过飞书 / Telegram 消息可:添加交易员、切换策略、修改设置、查询持仓与盈亏等。

凭证缺失时各渠道**降级跳过**(不 mock),仅日志告警,不阻断系统启动。

## 四、多周期与全币种分析

- **多周期 MTF 共振分析**(`GET /api/v1/mtf`):共振评分 / 热力图 / 周期预设管理,支持自定义 K 线周期。
- **市场涨跌热力图**(`/heatmap`):品种方块网格,从最新日 K 聚合涨跌幅。
- **机会扫描**(`GET /api/v1/scanner`):机会列表 / 详情 / 手动触发 / 调度日志。
- **全币种交易对**(`/tokens`):自动发现落库后的交易对列表查询,支持全部币种。

## 五、后台管理(管理员)

系统管理员(`cc-admin` 企业租户)可访问 `/admin`:

- 全局看板、租户管理、用户管理、交易员管理、审计日志、系统配置。
- 全部接口需系统管理员鉴权,跨租户访问经 `bypass_rls`。

## 六、常见问题(FAQ)

| 问题 | 解答 |
|---|---|
| 启动报 `MASTER_ENCRYPTION_KEY` 错 | 生产未设主密钥;生成 Fernet key 填入 `.env` |
| 下单 400「无 API Key」 | 租户未录入 testnet Key 或 Key 解密失败;跑 `ApiKeyAuditor` 审计 |
| 登录 500 | `auth_service` 用 `bypass_rls` 跨租户查 email;查日志确认 RLS 旁路函数权限 |
| 飞书机器人不响应 | `FEISHU_APP_*` 凭证缺失(降级跳过);群 webhook 可单独用 |
| WS 持仓流断 | access token 过期(30min);Redis pub/sub 连接;刷新 token |
| 行情不更新 | `MARKET_DATA_BUS` 配置;查 `market_data/health` 新鲜度;REST 兜底是否生效 |
| LLM 决策失败 | `DEEPSEEK_API_KEY` 未配;免费模型限流降级;查 `ai/agents/metrics` 限流计数 |

更多排障见 [运维手册](./operations.md)。

## 七、相关文档

- [系统架构](./architecture.md)
- [API 参考](./api.md)
- [部署指南](./deployment.md)
- [策略开发指南](./strategy_development.md)
- [插件开发指南](./plugin-development.md)
- [运维手册](./operations.md)
- [安全设计](./security.md)
