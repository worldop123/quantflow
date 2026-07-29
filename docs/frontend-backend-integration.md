# 前后端集成矩阵(Frontend-Backend Integration)

> 后端模块 × 前端页面对应关系、数据来源、API 路径,与已识别缺口(重点:
> **TradingAgents 后端深度集成但前端仅有触发按钮**)的单一真相源。
>
> 用于:新增前端页面前先查本表确认是否已有后端;排查「数据没显示」时定位 API 缺口;
> 规划菜单时避免重复造轮子。
>
> 端口/网络配置见 [port-allocation.md](./port-allocation.md);部署见 [deployment.md](./deployment.md)。

---

## 一、后端模块清单

挂在 `backend/main.py` 的 FastAPI 路由(前缀 `/api/v1/*` 除非另注):

| 模块 | 挂载前缀 | 一句话职责 |
|---|---|---|
| `saas` | `/api/auth/*` `/api/billing/*` `/api/keys/*` `/api/user/*` | 认证 / 计费配额 / 交易所 Key 托管 / 用户配置与个人资料 |
| `ai` | `/api/v1/ai` | 多智能体决策(TradingAgents)+ 历史决策 + 记忆热图 |
| `ai.evolution` | `/api/v1/evolution` | 策略进化(GA 寻优 / 灰度上线) |
| `ai.mtf` | `/api/v1/mtf` | 多周期共振分析 |
| `ai.rl` | `/api/v1/rl` | 强化学习预置模型 / 训练 |
| `ai.free_models_routes` | `/api/v1/free-models` | 免费模型目录 / 网关状态 / 启停 |
| `usage` | `/api/v1/tokens` | LLM token 用量记录与趋势 |
| `backtest` | `/api/v1/backtest` | 回测 / 参数寻优 / 前推验证 |
| `strategy_market` | `/api/v1/strategy-market` | 策略市场(上架 / 检索 / 安装) |
| `risk` | `/api/v1/risk` | 风控规则 / 熔断 /敞口 |
| `market_data` | `/api/v1/market-data` `/api/v1/instruments` `/market` | 行情 / 标的 / K线 / WS 推送 |
| `scanner` | `/api/v1/scanner` | 机会扫描(全币种低买高卖) |
| `positions` | `/api/v1/positions` | 持仓监控 / 止盈止损 / 幽灵巡检 |
| `notifications` | `/api/v1/notifications` | 通知事件 / 渠道 / 偏好 |
| `options` | `/api/v1/options` | 期权定价(Black-Scholes/Heston/SABR) |
| `plugins` | `/api/v1/plugins` | 插件注册 / 查询 |
| `admin` | `/api/v1/admin` | 后台管理(用户/租户/审计/密钥仓库/系统配置) |
| `data_quality` | `/api/v1/data-quality` | 数据质量监控 / 清洗日志 |
| `telegram` | `/api/v1/telegram` | Telegram 机器人双向控制 |
| `feishu` | `/api/v1/feishu` | 飞书机器人双向控制 + 事件订阅 |
| `gateway` | (中间件) | 限流 / 租户上下文 / 审计 |
| `security` | (中间件) | 审计日志 / RLS |

---

## 二、前端页面清单(28 页)

`frontend/app/` 路由组:`(auth)` 认证组、`(dashboard)` 控制台组(含 `(dashboard)/admin/*` 管理端)。

| 路由 | 页面职责 | 主调后端 API |
|---|---|---|
| `/login` `/register` | 登录 / 注册租户 | `/api/auth/login` `/api/auth/register` |
| `/` (dashboard) | 概览首页 | `/api/billing/usage` `/api/v1/positions` |
| `/traders` `/traders/create` | 交易员列表 / 创建 | `/api/v1/traders` |
| `/positions` | 持仓监控(WS 实时) | `/api/v1/positions` + WS `/ws` |
| `/market` | 行情 / 标的 | `/api/v1/market-data` `/market` |
| `/backtest` | 回测 / 寻优 / 前推 | `/api/v1/backtest/*` |
| `/options` | 期权定价 | `/api/v1/options` |
| `/strategies` | 策略市场 | `/api/v1/strategy-market` |
| `/ai` | AI 决策(TradingAgents 触发) | `/api/v1/ai/analyze` `/api/v1/ai/decisions` |
| `/heatmap` | 记忆热图 | `/api/v1/ai/heatmap/memory` |
| `/mtf` | 多周期共振 | `/api/v1/mtf` |
| `/risk` | 风控 | `/api/v1/risk` |
| `/billing` | 用量配额 | `/api/billing/usage` |
| `/tokens` | LLM token 趋势 | `/api/v1/tokens` |
| `/profile` | 个人资料 / 改密 | `/api/user/profile` `/api/user/password` |
| `/settings` | 用户设置(模型Key/交易偏好/通知/语言/主题) | `/api/user/config` `/api/user/model-keys` |
| `/api-keys` | 交易所 Key 托管 | `/api/keys` `/api/keys/verify` |
| `/free-models` | 免费模型网关状态 | `/api/v1/free-models` `/gateway` |
| `/plugins` | 插件市场 | `/api/v1/plugins` |
| `/notifications` | 通知事件 / 渠道 | `/api/v1/notifications` |
| `/admin` | 管理端首页 | `/api/v1/admin/*` |
| `/admin/users` `/admin/tenants` | 用户 / 租户管理 | `/api/v1/admin/users` `/tenants` |
| `/admin/traders` `/admin/strategies` | 全局交易员 / 策略 | `/api/v1/admin/traders` `/strategies` |
| `/admin/plugins` `/admin/config` | 插件 / 系统配置(密钥仓库) | `/api/v1/admin/plugins` `/config` |
| `/admin/audit` | 审计日志 | `/api/v1/admin/audit` |

---

## 三、前后端对应矩阵

| 后端模块 | 前端页面 | API 路径 | 数据来源 | 状态 |
|---|---|---|---|---|
| saas.auth | /login /register | `/api/auth/*` | DB | ✅ |
| saas.billing | /billing | `/api/billing/usage` | DB | ✅ |
| saas.keys | /api-keys | `/api/keys` `/verify` | DB+交易所 | ✅ |
| saas.user_config | /settings /profile | `/api/user/*` | DB | ✅ |
| ai | /ai /heatmap | `/api/v1/ai/*` | DB+LLM | ⚠️ 缺口(见四) |
| ai.evolution | — | `/api/v1/evolution` | DB+GA | ❌ 无前端 |
| ai.mtf | /mtf | `/api/v1/mtf` | DB | ✅ |
| ai.rl | — | `/api/v1/rl` | DB+RL | ❌ 无前端 |
| ai.free_models | /free-models | `/api/v1/free-models` | 网关 | ✅ |
| usage | /tokens | `/api/v1/tokens` | DB | ✅ |
| backtest | /backtest | `/api/v1/backtest` | DB | ✅ |
| strategy_market | /strategies /admin/strategies | `/api/v1/strategy-market` | DB | ✅ |
| risk | /risk | `/api/v1/risk` | DB | ✅ |
| market_data | /market | `/api/v1/market-data` `/market` | 交易所 | ✅ |
| scanner | — | `/api/v1/scanner` | 交易所 | ❌ 无前端(可并入 /market) |
| positions | /positions | `/api/v1/positions` + `/ws` | DB+交易所 | ✅ |
| notifications | /notifications | `/api/v1/notifications` | DB | ✅ |
| options | /options | `/api/v1/options` | DB | ✅ |
| plugins | /plugins /admin/plugins | `/api/v1/plugins` | DB | ✅ |
| admin | /admin/* | `/api/v1/admin/*` | DB | ✅ |
| data_quality | — | `/api/v1/data-quality` | DB | ❌ 无前端(可并入 /admin) |
| telegram | (settings 内) | `/api/v1/telegram` | DB+TG | ⚠️ 仅配置无独立页 |
| feishu | (settings 内) | `/api/v1/feishu` | DB+飞书 | ⚠️ 仅配置无独立页 |

---

## 四、TradingAgents 缺口详细分析(用户重点反馈)

用户反馈:"trading 集成了但没看见相对应的操作前端"。核查后确认:**后端深度集成,前端仅触发按钮**。

### 4.1 后端能力(`backend/ai/tradingagents_service/`,8 文件 ~63KB)

| 文件 | 大小 | 职责 |
|---|---|---|
| `agents.py` | 20.1 KB | 多角色 Agent(Analyst / Bull Researcher / Bear Researcher / Research Manager / Trader / Risk Mgmt / Portfolio Manager) |
| `memory_adapter.py` | 22.6 KB | 决策记忆持久化(历史决策 / 反思 / 跨周期记忆) |
| `service.py` | 8.5 KB | `TradingAgentsService.run_analysis()` 主编排流程 |
| `tool_adapter.py` | 7.7 KB | 工具适配(市场数据 / 新闻 / 情绪) |
| `schemas.py` | 2.3 KB | `PortfolioDecision` / `ResearchPlan` / `TraderProposal` 等结构 |
| `config.py` | 1.8 KB | 角色配置 / 辩论轮数(`settings.agent_debate_rounds`) |
| `trading_agents_plugin.py` | — | AIEnginePlugin 注册,落库 `DecisionLog` |

**端点**(`backend/ai/routes.py`):
- `POST /api/v1/ai/analyze` — 触发一次完整多智能体辩论 → 返回最终决策
- `GET /api/v1/ai/decisions` — 历史决策列表
- `GET /api/v1/ai/heatmap/memory` — 记忆热图

### 4.2 前端现状(`/ai` 页)

- 触发分析按钮(调 `/analyze`,同步等待最终结果)
- 历史决策列表(调 `/decisions`)
- 仅此而已 —— **用户看不到**:多角色辩论过程、各角色观点、辩论轮次、工具调用、记忆增删。

### 4.3 缺口清单

| 缺口 | 影响 | 后端是否就绪 |
|---|---|---|
| 多智能体配置面板(角色开关 / 辩论轮数 / 模型分配) | 无法调参 | ⚠️ `agent_debate_rounds` 已在 settings,缺端点暴露 |
| 辩论实时输出(SSE/WS 流式推送各角色发言) | 看不到决策过程 | ❌ 无流式端点(当前 `/analyze` 同步阻塞) |
| 角色管理(启用/禁用 Bull/Bear/Trader 等) | 无法裁剪流程 | ❌ 缺端点 |
| 历史决策深挖(单次决策的完整辩论回放) | 无法复盘 | ⚠️ `memory_adapter` 有数据,缺查询端点 |
| 工具调用透明度(展示 Agent 调了哪些行情/新闻接口) | 黑盒 | ❌ 缺端点 |

### 4.4 实施路径(分 3 阶段,优先级递减)

**Phase 1:配置面板(低成本,高价值)**
- `/ai` 页加「配置」抽屉:辩论轮数(`AGENT_DEBATE_ROUNDS`)、各角色模型选择、角色启用开关
- 后端新增 `GET/PUT /api/v1/ai/config`(super_admin)读写 `settings.agent_debate_rounds` + 角色配置
- 落库到 `user_config.strategy_overrides` 或独立 `ai_config` 表

**Phase 2:历史深挖(中等成本)**
- `/ai/decisions/[id]` 详情页:展示该次决策的各角色发言、工具调用、最终决策、记忆增删
- 后端新增 `GET /api/v1/ai/decisions/{id}/trace`(读 `memory_adapter` 持久化的中间产物)
- 前端用时间轴 / 卡片堆叠展示辩论流程

**Phase 3:实时辩论流(高成本,需后端新增端点)**
- 后端新增 `GET /api/v1/ai/analyze/stream`(SSE),`run_analysis` 改为 yield 各阶段产物
- 前端 `/ai` 触发后接 EventSource,逐角色卡片流式渲染(类似 ChatGPT 打字效果)
- 完成后同步落库(与现有 `/analyze` 一致)
- 风险:SSE 长连接 + LLM 长耗时,需反代超时调优(`proxy_read_timeout 600s`)

---

## 五、其他缺口与建议

### 5.1 无前端页面的后端模块

| 模块 | 建议 |
|---|---|
| `ai.evolution` | 新增 `/evolution` 页:GA 寻优进度 / 灰度上线审批;或并入 `/strategies` tab |
| `ai.rl` | 新增 `/rl` 页:预置模型管理 / 训练任务;或并入 `/strategies` tab |
| `scanner` | 并入 `/market` tab(机会扫描结果区),不单开菜单(避免菜单堆叠) |
| `data_quality` | 并入 `/admin` tab(运维监控),不单开菜单 |

### 5.2 仅配置无独立页(符合菜单约束)

- `telegram` / `feishu`:双向机器人配置并入 `/settings` tab(已有),无需独立页 —— 符合
  「新功能优先 tab/block 抽屉,新增菜单项是最后手段」的菜单约束。

### 5.3 数据不显示的常见根因(用户反馈「数据没显示」)

1. **API 返回 401/403**:token 过期或角色不足 → 查 `useAdminGuard` / middleware
2. **跨域 cookie 未存**:`credentials:"include"` 缺失(已在 `api.ts` 修复)
3. **CORS 白名单不含实际 origin**:`BACKEND_CORS_ORIGINS` 须含前端访问地址(含端口)
4. **租户隔离**:RLS 策略 `tenant_id` 不匹配 → 查 JWT `tid` claim
5. **API Key 未配**:交易所/LLM Key 留空 → 调用抛错(绝不 mock)→ 前端拿不到数据

---

## 六、相关文档

- [port-allocation.md](./port-allocation.md):端口与跨域 cookie(数据不显示的 1/2/3 根因)
- [deployment.md](./deployment.md):部署与端到端验证
- [sc2-admin-middleware-and-port-planning.md](../.trae/documents/sc2-admin-middleware-and-port-planning.md):本矩阵的设计依据
- `backend/main.py`:路由挂载真实定义
- `frontend/lib/api.ts`:前端 API 客户端与类型定义
