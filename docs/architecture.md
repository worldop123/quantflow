# 系统架构文档(Architecture)

> Crypto AI Trading SaaS 平台(本文档与 `backend/` 真实代码逐项对应)

## 一、设计目标

- **多租户 SaaS**:共享库 + `tenant_id` + PostgreSQL RLS 强制隔离,单实例服务多租户。
- **全交易所对接**:基于 CCXT 统一现货 / 永续 / 交割 / 期权,实盘与官方 testnet 同链路切换。
- **全自动 0 人工**:AI 决策 → 风控审批 → 下单 → 回报 → 自动止盈止损,全程无人工干预。
- **插件化全可扩展**:连接器 / 策略 / AI 引擎 / 风控规则 / 数据源 / 通知 / 主题 均为插件。
- **真实数据零 mock**:行情 / 账户 / 持仓 / 决策均来自真实交易所与真实 LLM,验证用官方 testnet。

## 二、分层架构

```
┌──────────────────────────────────────────────────────────────────┐
│ 前端控制台(Next.js 15 + TypeScript + Tailwind + shadcn/ui)         │
│ 交易员管理 │ 实时持仓看板 │ 策略市场 │ 回测 │ 风控配置 │ 计费 │ 飞书 │
└──────────────────────────────┬───────────────────────────────────┘
                               │ HTTPS / WebSocket
┌──────────────────────────────┴───────────────────────────────────┐
│ 接入层(FastAPI 中间件链)                                          │
│ CORS → TenantContext(注入 JWT 上下文)→ RateLimit(Redis 滑窗)     │
│        → Audit(越权早筛 + 写操作审计)→ 路由                       │
└──────────────────────────────┬───────────────────────────────────┘
                               │
┌──────────────────────────────┴───────────────────────────────────┐
│ SaaS 中台(saas/)                                                 │
│ 租户/用户/RBAC │ 订阅计费/配额 │ API Key KMS(Fernet 信封加密)     │
└───────┬──────────────────┬───────────────────┬───────────────────┘
        │                  │                   │
┌───────┴────────┐  ┌──────┴─────────┐  ┌──────┴───────────────┐
│ 行情层          │  │ AI 决策层       │  │ 风控层(risk/)         │
│ market_data/   │  │ ai/agents/      │  │ 规则引擎 / 熔断       │
│ CCXT ws 聚合   │  │ TradingAgents   │  │ 交易所原生条件单       │
│ Redis/Kafka 总线│  │(DeepSeek 多智能体)│  │ 本地条件单降级监控    │
│ TimescaleDB    │  │ RL(Gym+SB3)     │  │                      │
└───────┬────────┘  └──────┬─────────┘  └──────┬───────────────┘
        └──────────────────┼───────────────────┘
                           │
┌──────────────────────────┴───────────────────────────────────────┐
│ 执行层(execution/)                                               │
│ TraderEngine(每交易员隔离 worker + supervisor 自愈)              │
│ ConnectionManager(ccxt 实例复用)→ 下单 → 回报 → 对账             │
│ options/:期权对接 / Greek / 波动率曲面 / 期权策略                 │
└──────────────────────────────┬───────────────────────────────────┘
                               │
┌──────────────────────────────┴───────────────────────────────────┐
│ 交易所(Binance/OKX/Bybit/Gate/Bitget/Deribit 实盘 + testnet)      │
└──────────────────────────────────────────────────────────────────┘
```

## 三、技术栈(与 `backend/pyproject.toml` 一致)

| 层 | 技术 | 说明 |
|---|---|---|
| 后端主服务 | Python 3.12 + FastAPI + Uvicorn | 异步,与 CCXT / TradingAgents / SB3 同语言 |
| ORM | SQLAlchemy 2.0(async)+ asyncpg | 异步会话,`AsyncSessionLocal` 全局工厂 |
| 数据库 | PostgreSQL 16 + TimescaleDB | 多租户 + RLS;K 线 hypertable 时序存储 |
| 缓存 / 消息 | Redis 7 + Kafka 3.9(KRaft) | 限流滑窗 / 行情总线 / pub/sub 持仓推送 |
| 鉴权 | python-jose(JWT HS256)+ passlib[bcrypt] | access / refresh 双 token,payload `tid/sub/role` |
| 加密 | cryptography(Fernet) | API Key 信封加密,KMS 主密钥派生 |
| 交易所对接 | CCXT>=4.4.42 | 统一 REST / 下单,104+ 交易所 |
| AI 编排 | TradingAgents(LangGraph)+ DeepSeek | 多智能体辩论 + 反思,多模型智能路由 |
| RL 训练 | stable-baselines3 + gymnasium | PPO/SAC 在线进化 |
| GA 寻优 | DEAP | 策略参数遗传寻优 |
| 前端 | Next.js 15 + shadcn/ui | SSR + WebSocket 实时,避免 AI 生成感 |
| 容器 | Docker Compose(开发)/ Kubernetes(生产) | 多副本 / HPA / PDB |
| 监控 | Prometheus + Grafana + Loki | 指标 / 日志 / 告警 |
| CI/CD | GitHub Actions | lint / test / build / 安全扫描 |

## 四、目录结构(真实)

```
cc/
├── backend/
│   ├── main.py                # FastAPI 入口 + 中间件链 + lifespan 后台任务
│   ├── pyproject.toml         # uv 依赖管理(含 dev: locust/pip-audit/bandit)
│   ├── gateway/               # api_router 聚合 + 中间件(TenantContext/RateLimit)
│   ├── saas/                  # 租户/用户/RBAC/计费/API Key KMS/auth_service
│   ├── common/                # models/db/rls/security/config/redis_client
│   ├── market_data/           # subscriber/bus/consumer/normalizer/rest_fallback/health
│   ├── ai/
│   │   ├── agents/            # model_router/llm_provider/orchestrator/semantic_cache/metrics
│   │   ├── rules/             # grid/dca/trend/arbitrage 策略插件
│   │   ├── rl/                # gym_env 加密交易环境
│   │   └── evolution/         # RL/GA/反思 进化编排(预留)
│   ├── execution/             # connection_manager/exchange_adapter/order_manager/reconciler
│   ├── options/               # connector/pricing/vol_surface/strategies/risk
│   ├── risk/                  # engine/conditional_orders/local_stop_monitor/futures_risk
│   ├── positions/             # aggregator/ghost_patrol/monitor/routes
│   ├── notifications/         # event_bus/templates/preferences + notifiers/(feishu/email/...)
│   ├── feishu/                # bot_client/command_router/session/webhook/binding
│   ├── plugins/               # base/manager/registry + builtin/(ccxt_connector/market_data_source)
│   ├── strategy_market/       # 策略市场模型/服务/路由
│   └── security/              # apikey_audit/authz_checker/audit_middleware/vuln_scan
├── frontend/                  # Next.js 控制台
├── infra/                     # docker/k8s/terraform
├── tests/load/                # locustfile.py + benchmark_report.md
├── scripts/                   # penetration_test.py
├── docs/                      # 架构/API/运维/策略/安全 文档
└── .github/workflows/         # ci.yml + security.yml
```

## 五、关键数据流

### 5.1 行情数据流(实时)

```
交易所 WebSocket ──→ market_data/subscriber(CCXT ws 聚合)
                          │ normalize(NormalizedFeed)
                          ▼
                  market_data/bus(Redis Streams / Kafka 发布)
                          │
          ┌───────────────┼───────────────┬─────────────────┐
          ▼               ▼               ▼                 ▼
    ai/agents/        risk/          positions/        TimescaleDB
    (决策输入)        (风控研判)      (持仓聚合)        (K线 hypertable 落盘)
```

- 断连自动重连 + REST 兜底(`rest_fallback.py`)+ 行情新鲜度告警(`health.py`,
  `MARKET_DATA_STALE_THRESHOLD_SEC`)。

### 5.2 下单决策流(全自动闭环)

```
行情/链上/新闻触发 ──→ ai/rules 策略信号 ──→ ai/agents TradingAgents(DeepSeek 多智能体)
   分析师 → 多空辩论 → 交易员 → 风控   ──→ Decision(币种/方向/仓位/止盈止损/置信度)
                          │
                          ▼
                  risk/engine 风控审批(敞口/回撤/杠杆/白名单)
                          │ 通过
                          ▼
                  execution/order_manager ──→ CCXT 下单(clientOrderId 幂等)
                          │
                          ▼
                  回报监控 + order_reconciler 对账(不重复不漏单)
                          │
                          ▼
                  risk/conditional_orders 交易所原生条件单(止盈止损/OCO/trailing)
                          │
                          ▼
                  positions/aggregator 持仓更新 ──→ Redis pub/sub ──→ WS 推送前端
```

- 异常自愈:worker 崩溃由 `TraderEngine` supervisor 重启(连续 5 次暂停 + 告警);
  断连重连;订单状态对账补单 / 撤单。

### 5.3 多租户隔离流

```
请求 ──→ TenantContextMiddleware:解码 JWT,注入 request.state.{tenant_id,user_id,role}
        │
        ▼
   AuditMiddleware:路径含 tenant_id 时越权早筛(JWT tid ≠ 路径 tid → 403 + 告警)
        │
        ▼
   路由依赖(get_current_user/require_role):RBAC 校验
        │
        ▼
   DB 会话:rls.set_tenant_id(session, tid) → SET LOCAL app.tenant_id
        │
        ▼
   PostgreSQL RLS 策略:USING (tenant_id = current_setting('app.tenant_id', true)::uuid)
        │
        ▼
   仅返回该租户数据(数据层零信任兜底)
```

## 六、插件架构(全系统可扩展)

插件总线位于 `backend/plugins/`,六类插件统一抽象(`plugins/base.py`):

| 插件类型 | 基类 | 内置实现 | 扩展场景 |
|---|---|---|---|
| connector | `ConnectorPlugin` | `CCXTConnectorPlugin` | 新增交易所连接器 |
| strategy | `StrategyPlugin` | grid/dca/trend/arbitrage | 新增规则策略 |
| ai_engine | `AIEnginePlugin` | `TradingAgentsPlugin` | 新增 AI 决策引擎(RL/规则智能体) |
| risk_rule | `RiskRulePlugin` | risk/ 内置规则 | 新增风控规则 |
| data_source | `DataSourcePlugin` | `MarketDataSourcePlugin` | 链上 / 新闻 / 社媒数据源 |
| notifier | `NotifierPlugin` | `FeishuNotifierPlugin` | 邮件 / Telegram / Webhook |

- 生命周期:`pending → initializing → running → stopped / error`(`PluginBase` 状态机)。
- 注册:`register_builtins(manager)` 惰性导入 + 容错(单插件失败不影响其他);外部插件
  通过 `cc.plugins` entry_points 注册。
- 依赖排序:元数据 `dependencies` 字段供 `PluginManager` 拓扑排序,先加载依赖。

## 七、部署拓扑

### 7.1 开发环境(`docker-compose.yml`)

```
postgres(timescaledb:2.17.2-pg16) ── redis:7-alpine ── kafka:3.9(KRaft)
        │
   backend(python:3.12-slim, uv sync + uvicorn --reload)
        │
   frontend(node:20-alpine, pnpm dev)
```

- 健康检查:postgres `pg_isready` / redis `redis-cli ping` / kafka `kafka-topics.sh --list`。
- backend 依赖三者 healthy 后启动。

### 7.2 生产环境(Kubernetes)

- backend 多副本 + HPA(CPU / 自定义指标)+ PDB(滚动更新不断流量)。
- WS 长连接用 sticky Session / Ingress 注解,避免漂移断连。
- PostgreSQL 主从 + 定时备份;Redis 哨兵 / 集群;Kafka 多 broker。
- 监控:Prometheus 采 backend `/metrics` + Grafana 看板 + Loki 日志聚合。

## 八、扩展点

| 欲扩展 | 实现方式 | 入口 |
|---|---|---|
| 新交易所 | 实现 `ConnectorPlugin` | `plugins/builtin/` + `registry.register_builtins` |
| 新策略 | 实现 `StrategyPlugin` | `ai/rules/` + 注册 |
| 新 AI 模型 | 配置 `*_API_KEY`/`*_BASE_URL` + `model_router` | `ai/agents/model_router.py` |
| 新风控规则 | 实现 `RiskRulePlugin` | `risk/` + 规则引擎注册 |
| 新通知渠道 | 实现 `NotifierPlugin` | `notifications/notifiers/` |
| 新交易类型(期权变体) | `options/` 内扩展 | `options/strategies.py` |
| 前端主题 / UI 包 | 前端插件注册表 | `frontend/` 主题包 |

## 九、非功能性约束

- **资金安全**:API Key KMS 加密 + 禁提币权限 + 风控熔断 + 操作审计 + 下单幂等对账。
- **可靠性**:worker supervisor 自愈 + 订单对账 + 幽灵持仓巡检 + 行情 REST 兜底。
- **隔离**:RLS 数据层 + AuditMiddleware 应用层 + RBAC 权限层,纵深防御。
- **零 mock**:所有外部调用(交易所 / LLM)真实,缺失凭证时降级跳过而非伪造。
