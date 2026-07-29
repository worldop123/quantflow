# API Reference (后端 API 端点清单)

> **QuantFlow** 后端 API 完整端点清单,从 `backend/main.py` 与各模块 `routes.py` 静态提取,按模块分组。
> 后端服务地址:`http://localhost:8000`(本地开发)/ `https://api.example.com`(生产)
> OpenAPI 文档:`http://localhost:8000/docs`(Swagger UI)/ `http://localhost:8000/redoc`(ReDoc)
> 版本:v0.2.0(对齐 `config.app_version` 与 `frontend/package.json`)

---

## 通用约定

### 鉴权

- 除 `/health` / `/ready` / `/metrics` / `/api/auth/register` / `/api/auth/login` / `/api/auth/oauth/*` / `/api/auth/captcha*` / `/api/auth/forgot-password` / `/api/auth/reset-password` / `/api/auth/send-code` / `/api/auth/verify-email` 外,所有端点需 `Authorization: Bearer <access_token>` 头。
- access_token 通过 `POST /api/auth/login` 或 `POST /api/auth/refresh` 获取,有效期由 `AUTH_ACCESS_TOKEN_EXPIRE_MINUTES` 控制。
- WebSocket 端点 `/ws` 优先从 `Sec-WebSocket-Protocol` 头提取 token(避免 URL 泄露),回退到 `?token=xxx` query 参数。
- 跨租户访问:`super_admin` 通过 `bypass_rls()` 显式提权;普通用户受 PostgreSQL RLS 行级隔离,仅可见本租户数据。

### 租户上下文

- 中间件 `TenantContextMiddleware` 从 JWT 提取 `tid`(tenant_id)与 `role`,注入到 `request.state.tenant_id`。
- 所有业务端点默认 RLS 隔离;`/api/v1/admin/*` 端点用 `require_admin` 依赖跨租户访问。

### 限流

- `RateLimitMiddleware` 按租户 + IP 限流,默认 `RATE_LIMIT_MAX_REQUESTS=200` / `RATE_LIMIT_WINDOW_SECONDS=60`。
- 认证类端点独立限流:`AUTH_RATE_LIMIT_MAX_REQUESTS=10` / `AUTH_RATE_LIMIT_WINDOW_SECONDS=60`。
- 响应头 `X-RateLimit-Limit` / `X-RateLimit-Remaining` / `X-RateLimit-Reset` 暴露给前端。

### 分页

列表端点统一支持 `?page=1&page_size=20&search=&sort=&order=desc&filter=` query 参数,返回信封:

```json
{ "items": [...], "total": 100, "page": 1, "page_size": 20 }
```

响应头 `X-Total-Count` / `X-Page-Size` / `X-Page` 暴露给前端读取。

### Trace ID

每个请求由 `trace_id_middleware` 注入 `X-Trace-ID` 响应头(优先透传客户端 `X-Request-ID` header,缺失则生成 16 字符 uuid4 短 ID),写入 `AuditLog.detail.trace_id`,便于跨日志 / 审计 / 告警串联。

### CORS

- `allow_origins`:从 `.env` `BACKEND_CORS_ORIGINS` 读取(本地默认 `["http://localhost:3000","http://127.0.0.1:3000"]`)
- `allow_methods`:`GET` / `POST` / `PUT` / `PATCH` / `DELETE` / `OPTIONS`
- `max_age=600`(预检缓存 10 分钟)

---

## 1. 基础端点(无鉴权)

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/health` | 存活探针,返回 `{"status": "ok"}` |
| GET | `/ready` | 就绪探针,返回 `{"status": "ready"}` |
| GET | `/metrics` | Prometheus 指标(进程默认 + LLM + 业务 + 行情) |
| WS | `/ws` | 通用 WebSocket 实时推送端点,订阅 `positions:{tid}` / `monitor:{tid}` / `market.*` 频道 |

---

## 2. 认证与账户(Auth)— `/api/auth`

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/auth/register` | 注册新租户 + 用户(返回 `TenantRead`,201) |
| GET | `/api/auth/captcha/config` | 获取 captcha 配置(hCaptcha / Turnstile) |
| GET | `/api/auth/captcha` | 生成 captcha challenge |
| POST | `/api/auth/login` | 邮箱 + 密码登录(返回 `Token`) |
| POST | `/api/auth/refresh` | 刷新 access_token |
| POST | `/api/auth/logout` | 登出(吊销 refresh_token) |
| GET | `/api/auth/me` | 获取当前用户信息(`UserRead`) |
| POST | `/api/auth/send-code` | 发送邮箱验证码(60s 频控锁 + 5min TTL + 防枚举) |
| POST | `/api/auth/verify-email` | 验证邮箱验证码 |
| POST | `/api/auth/forgot-password` | 忘记密码(发送重置链接) |
| POST | `/api/auth/reset-password` | 重置密码(凭 reset token) |
| POST | `/api/auth/totp/verify` | TOTP 二步登录验证(凭 challenge token) |

### OAuth 第三方登录 — `/api/auth/oauth`

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/auth/oauth/providers` | 列出已配置的 OAuth provider(Google / GitHub / 微信 / QQ / Apple) |
| GET | `/api/auth/oauth/{provider}/login` | 生成 state + 302 跳转授权页 |
| GET | `/api/auth/oauth/{provider}/callback` | OAuth 回调:换 token + userinfo + 登录 + 302 跳前端 |

---

## 3. 计费与配额(Billing)— `/api/billing`

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/billing/usage` | 获取当前租户的用量统计(`UsageStats`:API 调用 / LLM 调用 / 活跃交易员 / 持仓 USD) |

---

## 4. API Key 托管(Keys)— `/api/keys`

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/keys` | 创建租户 API Key(201) |
| GET | `/api/keys` | 列出租户全部 API Key |
| DELETE | `/api/keys/{key_id}` | 删除 API Key(204) |
| POST | `/api/keys/verify` | 验证 API Key 联通性(交易所 / 模型 / 通知渠道) |

---

## 5. 用户配置(User Config)— `/api/user`

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/user/config` | 获取用户自定义配置(模型 Key / 交易偏好 / 策略参数) |
| PUT | `/api/user/config` | 更新用户自定义配置 |
| POST | `/api/user/model-keys` | 设置模型 API Key |
| GET | `/api/user/model-keys` | 获取模型 API Key 列表 |
| GET | `/api/user/profile` | 获取个人资料(`ProfileRead`) |
| PUT | `/api/user/profile` | 更新个人资料 |
| PUT | `/api/user/password` | 修改密码 |
| POST | `/api/user/totp/setup` | 设置 TOTP(返回 secret + otpauth_uri + QR data URL) |
| POST | `/api/user/totp/confirm` | 确认启用 TOTP(凭动态码) |
| POST | `/api/user/totp/disable` | 禁用 TOTP(凭密码 + 动态码) |
| GET | `/api/user/totp/status` | 查询 TOTP 启用状态 |

---

## 6. 交易员管理(Traders)— `/api/v1/traders`

`trader_router` 提供 CRUD 与生命周期端点;`execution_router` 提供下单 / 订单 / 持仓 / 对账 / 状态端点(同前缀共存)。

### 交易员 CRUD(trader_router)

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/traders` | 列出当前租户全部交易员 |
| POST | `/api/v1/traders` | 创建交易员(绑定交易所 / 交易类型 / 策略 / 模型) |
| GET | `/api/v1/traders/{trader_id}` | 获取交易员详情 |
| PUT | `/api/v1/traders/{trader_id}` | 更新交易员配置 |
| DELETE | `/api/v1/traders/{trader_id}` | 删除交易员(204) |
| POST | `/api/v1/traders/{trader_id}/start` | 启动交易员 worker |
| POST | `/api/v1/traders/{trader_id}/stop` | 停止交易员 worker |
| POST | `/api/v1/traders/{trader_id}/pause` | 暂停交易员 |
| POST | `/api/v1/traders/{trader_id}/resume` | 恢复交易员 |

### 执行层(execution_router)

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/v1/traders/{trader_id}/testnet-trade` | testnet 下单(测试交易) |
| GET | `/api/v1/traders/{trader_id}/orders` | 列出该交易员的订单 |
| GET | `/api/v1/traders/{trader_id}/positions` | 列出该交易员的持仓 |
| POST | `/api/v1/traders/{trader_id}/reconcile` | 触发订单对账 |
| GET | `/api/v1/traders/{trader_id}/status` | 查询交易员运行状态 |

### 跨交易员订单聚合(orders_router)

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/orders` | 顶层订单聚合(跨交易员,租户级,供概览页) |

---

## 7. 持仓监控(Positions)— `/api/v1/positions`

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/positions` | 获取当前租户全部持仓(`PositionsResponse`) |
| GET | `/api/v1/positions/balances` | 跨所余额聚合(现货 + 合约,USDT 估值,15s Redis 缓存) |
| GET | `/api/v1/positions/{tenant_id}` | 按租户查持仓(仅 admin) |
| GET | `/api/v1/positions/heatmap/trading` | 交易热力图数据(`list[TradingHeatmapRow]`) |
| GET | `/api/v1/positions/heatmap/strategy` | 策略热力图数据(`list[StrategyHeatmapRow]`) |
| WS | `/api/v1/positions/{tenant_id}/stream` | 持仓实时推送 WebSocket |
| POST | `/api/v1/positions/ghost-patrol/run` | 手动触发 GhostPatrol 巡检 |
| GET | `/api/v1/positions/reconciliation/logs` | 对账日志列表 |
| GET | `/api/v1/positions/reconciliation/summary` | 对账汇总 |
| GET | `/api/v1/positions/{position_id}/protection` | 查询持仓保护(止盈止损)配置 |
| PUT | `/api/v1/positions/{position_id}/protection` | 更新持仓保护配置 |

---

## 8. 风控中台(Risk)— `/api/v1/risk`

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/risk/config/{tenant_id}` | 获取租户风控配置 |
| PUT | `/api/v1/risk/config/{tenant_id}` | 更新租户风控配置 |
| GET | `/api/v1/risk/audit` | 风控审计日志(`list[AuditLogRead]`) |
| POST | `/api/v1/risk/circuit-breaker/{tenant_id}/reset` | 重置熔断器 |
| GET | `/api/v1/risk/circuit-breaker/{tenant_id}` | 查询熔断器状态 |
| GET | `/api/v1/risk/profiles` | 列出三档预设配置(balanced / aggressive / conservative) |
| POST | `/api/v1/risk/config/{tenant_id}/apply-profile` | 一键应用预设配置 |

---

## 9. AI 决策(AI)— `/api/v1/ai`

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/v1/ai/analyze` | 触发 AI 多智能体分析(同步返回 `AnalyzeResponse`) |
| POST | `/api/v1/ai/analyze/stream` | SSE 流式分析(9 阶段实时推送:market_data → analysts → debate → research → trader → risk → reflection → portfolio → persist) |
| GET | `/api/v1/ai/agents/config` | 获取 agents 配置(`AgentConfig`:辩论轮数 / 模型选择 / 反思开关) |
| PUT | `/api/v1/ai/agents/config` | 更新 agents 配置 |
| GET | `/api/v1/ai/memory` | 查询策略记忆(`list[StrategyMemoryRead]`) |
| GET | `/api/v1/ai/decisions` | 查询历史决策列表(`list[DecisionRead]`) |
| GET | `/api/v1/ai/decisions/{decision_id}` | 获取决策详情(`DecisionDetail`:辩论上下文 + 市场数据快照 + 5 分析师报告) |
| GET | `/api/v1/ai/heatmap/memory` | 策略记忆热力图(`list[MemoryHeatmapRow]`) |

### 策略自进化(Evolution)— `/api/v1/evolution`

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/v1/evolution/rl/train` | 触发 RL 训练(PPO / SAC) |
| POST | `/api/v1/evolution/ga/optimize` | 触发 GA 参数寻优(DEAP) |
| GET | `/api/v1/evolution/logs` | 进化日志列表(`list[EvolutionLogRead]`) |
| POST | `/api/v1/evolution/promote` | 灰度晋升策略(回测通过后上线) |

### 多周期共振分析(MTF)— `/api/v1/mtf`

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/mtf/analyze` | MTF 共振分析(趋势 / 动量 / 结构 / 波动率四维评分) |
| GET | `/api/v1/mtf/analyze-symbol` | 单币种 MTF 分析 |
| GET | `/api/v1/mtf/presets` | 列出周期预设 |
| POST | `/api/v1/mtf/presets` | 创建周期预设 |
| DELETE | `/api/v1/mtf/presets/{name}` | 删除周期预设 |

### RL 预置模型 — `/api/v1/rl`

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/rl/preset-models` | 列出可用的预置 RL 模型(BTC/ETH 1h PPO) |

### 免费模型网关 — `/api/v1/free-models`

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/free-models` | 列出全部免费模型与启用状态 |
| GET | `/api/v1/free-models/gateway` | OmniRoute 网关状态 |
| POST | `/api/v1/free-models/{provider}/test` | 测试某 provider 联通性 |
| PATCH | `/api/v1/free-models/{provider}/enabled` | 启用 / 禁用某 provider |

### Token 用量(Tokens)— `/api/v1/tokens`

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/tokens/usage` | LLM 用量总览(本租户) |
| GET | `/api/v1/tokens/trend` | LLM 用量趋势(时间序列) |
| GET | `/api/v1/tokens/models` | 各模型用量明细 |

---

## 10. 回测(Backtest)— `/api/v1/backtest`

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/backtest/strategies` | 列出可用回测策略(bollinger / rsi / sma_cross + 系统策略) |
| GET | `/api/v1/backtest/meta` | 回测元数据(交易所 / 时间周期 / 参数 schema) |
| POST | `/api/v1/backtest/run` | 执行单次回测(事件驱动,基于 vectorbt) |
| POST | `/api/v1/backtest/sweep` | 参数扫描(网格搜索) |
| POST | `/api/v1/backtest/walk-forward` | Walk-forward 回测 |
| GET | `/api/v1/backtest/history` | 回测历史列表 |
| POST | `/api/v1/backtest/report` | 生成 quantstats 报告 |

---

## 11. 期权(Options)— `/api/v1/options`

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/options/chain/{exchange}/{underlying}` | 期权链(到期日 + strike + IV + Greeks) |
| GET | `/api/v1/options/positions` | 期权持仓(含 Greeks) |
| GET | `/api/v1/options/vol-surface/{exchange}/{underlying}` | 波动率曲面 |
| GET | `/api/v1/options/pricing-models` | 列出支持的定价模型(BS / Heston / SABR) |
| POST | `/api/v1/options/price` | 期权定价(指定模型 + 参数) |
| POST | `/api/v1/options/sabr-calibrate` | SABR 模型校准(least_squares) |

---

## 12. 机会扫描(Scanner)— `/api/v1/scanner`

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/scanner/opportunities` | 机会列表(套利 / 趋势 / 做市 / 期权波动率) |
| GET | `/api/v1/scanner/opportunities/{opportunity_id}` | 机会详情 |
| POST | `/api/v1/scanner/opportunities/{opportunity_id}/dispatch` | 手动派发机会到匹配交易员 |
| GET | `/api/v1/scanner/logs` | 扫描调度日志 |

---

## 13. 策略市场(Strategy Market)— `/api/v1/market`

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/market/strategies` | 浏览策略市场(分页 + 筛选 + 排序) |
| GET | `/api/v1/market/strategies/{listing_id}` | 策略详情 |
| GET | `/api/v1/market/strategies/{listing_id}/performance` | 策略绩效曲线(`list[PerformancePoint]`) |
| POST | `/api/v1/market/strategies/compare` | 多策略对比(`list[CompareItem]`) |
| POST | `/api/v1/market/subscribe/{listing_id}` | 订阅策略(系统示范策略免分润,201) |
| DELETE | `/api/v1/market/subscribe/{listing_id}` | 取消订阅 |
| POST | `/api/v1/market/strategies/generate` | AI 生成策略(LLM 生成代码 → AST 校验 → 回测验证 → 注册) |
| POST | `/api/v1/market/list` | 上架策略(201) |
| GET | `/api/v1/market/my-listings` | 我的上架策略列表 |

---

## 14. 行情数据(Market Data)

### 交易对(Instruments)— `/api/v1/instruments`

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/instruments` | 全币种交易对列表(自动发现落库) |
| GET | `/api/v1/instruments/klines` | K 线历史数据(支持交易所 / 交易对 / 周期 / 时间范围) |
| GET | `/api/v1/instruments/orderbook` | 实时盘口(ccxt `fetch_order_book`,15 档) |

### 市场热力图 — `/api/v1/market`

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/market/heatmap` | 市场涨跌热力图(从最新日 K 聚合,`list[MarketHeatmapItem]`) |
| GET | `/api/v1/market/tickers` | 全币种 ticker 列表(`TickerListResponse`) |

### 新闻 — `/api/v1/news`

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/news` | 新闻列表(CryptoCompare + CryptoPanic 聚合) |
| GET | `/api/v1/news/status` | 新闻采集器状态 |

### 链上数据 — `/api/v1/onchain`

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/onchain/snapshots` | 链上指标快照列表 |
| GET | `/api/v1/onchain/whales` | 鲸鱼转账列表 |
| GET | `/api/v1/onchain/status` | 链上数据采集器状态 |

### 外部数据源 — `/api/v1/external-data`

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/external-data` | 外部数据快照列表(CoinGecko / CoinMarketCap / Coinglass / FRED / Alpha Vantage / Finnhub) |
| GET | `/api/v1/external-data/sources` | 列出全部数据源与状态 |
| GET | `/api/v1/external-data/status` | 采集器整体状态 |
| GET | `/api/v1/external-data/{source}/latest` | 某数据源最新快照 |
| POST | `/api/v1/external-data/{snapshot_id}/generate-llm-summary` | LLM 生成快照摘要 |

### 数据质量 — `/api/v1/data-quality`

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/data-quality/logs` | 数据清洗日志(pandera schema + PyOD 异常检测) |

---

## 15. 通知系统(Notifications)— `/api/v1/notifications`

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/notifications/preferences` | 获取通知偏好(14 渠道开关) |
| PUT | `/api/v1/notifications/preferences` | 更新通知偏好 |
| GET | `/api/v1/notifications/in-app` | 站内信列表(`NotificationList`) |
| PUT | `/api/v1/notifications/in-app/{notif_id}/read` | 标记站内信已读 |
| POST | `/api/v1/notifications/alerts` | 发送告警通知 |
| GET | `/api/v1/notifications/channels` | 列出全部通知渠道(15 渠道) |
| GET | `/api/v1/notifications/config` | 获取通知系统配置 |
| PUT | `/api/v1/notifications/config` | 更新通知系统配置 |
| GET | `/api/v1/notifications/history` | 通知投递历史 |

---

## 16. 插件系统(Plugins)— `/api/v1/plugins`

### 插件管理(plugins_router)

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/plugins/types` | 列出全部插件类型(8 类:strategy / ai_engine / risk_rule / data_source / notifier / data_cleaner / indicator / theme / ui_component) |
| GET | `/api/v1/plugins/registry` | 插件注册表(全量元数据) |
| POST | `/api/v1/plugins/reload` | 全局热重载 |
| GET | `/api/v1/plugins` | 列出已加载插件(合并租户安装态) |
| GET | `/api/v1/plugins/strategies` | 策略插件选择器(9 策略 + default_params) |
| GET | `/api/v1/plugins/connectors` | 连接器选择器(13 交易所 + 能力矩阵) |
| GET | `/api/v1/plugins/ai-engines` | AI 引擎选择器(trading_agents + llm_models) |
| GET | `/api/v1/plugins/{name}` | 插件详情 |
| POST | `/api/v1/plugins/{name}/reload` | 热重载指定插件 |
| POST | `/api/v1/plugins/{name}/enable` | 启用插件 |
| POST | `/api/v1/plugins/{name}/disable` | 禁用插件 |
| DELETE | `/api/v1/plugins/{name}` | 卸载插件 |
| POST | `/api/v1/plugins/{name}/install` | 安装插件(持久化 + 应用配置,支持 version) |
| DELETE | `/api/v1/plugins/{name}/install` | 卸载安装记录 |
| PATCH | `/api/v1/plugins/{name}/enabled` | 切换启用状态(持久化) |
| PUT | `/api/v1/plugins/{name}/config` | 更新插件配置(持久化 + reload) |
| GET | `/api/v1/plugins/{name}/config` | 获取插件配置 + schema |

### 插件上传与审核(upload_router,需 `require_admin_or_developer`)

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/v1/plugins/upload` | 上传插件(AST 静态扫描 + SHA256 + 隔离 REVIEW_DIR) |
| GET | `/api/v1/plugins/submissions` | 提交列表(分页 + 状态筛选,developer 仅可见本人) |
| GET | `/api/v1/plugins/submissions/{submission_id}` | 提交详情 |
| POST | `/api/v1/plugins/submissions/{submission_id}/review` | 认领审核(仅 admin) |
| POST | `/api/v1/plugins/submissions/{submission_id}/approve` | 审核通过(复制到 PUBLISHED_DIR + hot_reload,仅 admin) |
| POST | `/api/v1/plugins/submissions/{submission_id}/reject` | 审核拒绝(附 reason,仅 admin) |
| POST | `/api/v1/plugins/submissions/{submission_id}/revoke` | 撤回已发布(仅 admin) |

---

## 17. IM 机器人

### 飞书 — `/api/v1/feishu`

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/v1/feishu/webhook` | 飞书 webhook 回调(消息事件 + 卡片回调) |
| POST | `/api/v1/feishu/bind` | 绑定飞书账号到租户 |
| POST | `/api/v1/feishu/unbind` | 解绑飞书账号 |

### Telegram — `/api/v1/telegram`

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/v1/telegram/webhook` | Telegram webhook 回调 |
| POST | `/api/v1/telegram/bind` | 绑定 Telegram 账号 |
| POST | `/api/v1/telegram/unbind` | 解绑 Telegram 账号 |
| POST | `/api/v1/telegram/poll/start` | 启动长轮询模式 |
| POST | `/api/v1/telegram/poll/stop` | 停止长轮询模式 |
| GET | `/api/v1/telegram/poll/status` | 查询长轮询状态 |

---

## 18. 后台管理端(Admin)— `/api/v1/admin`

> 全部端点需 `require_admin` 鉴权(super_admin 邮箱白名单),跨租户访问通过 `bypass_rls()`。所有写操作落库审计日志(含 `trace_id` / before / after 快照)。

### 全局看板

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/admin/dashboard` | 全局看板(租户 / 交易员 / 交易量 / LLM 调用 / 告警) |

### 租户管理

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/admin/tenants` | 租户列表(分页 + 筛选) |
| PUT | `/api/v1/admin/tenants/{tenant_id}` | 更新租户配置 |
| POST | `/api/v1/admin/tenants/{tenant_id}/disable` | 禁用租户 |
| POST | `/api/v1/admin/tenants/{tenant_id}/enable` | 启用租户 |
| DELETE | `/api/v1/admin/tenants/{tenant_id}` | 删除租户(需 `?confirm=true`) |

### 用户管理

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/admin/users` | 用户列表 |
| PUT | `/api/v1/admin/users/{user_id}` | 更新用户 |
| GET | `/api/v1/admin/real-trading-authorization` | 查询真实交易授权状态 |
| PUT | `/api/v1/admin/real-trading-authorization` | 切换真实交易授权 |
| POST | `/api/v1/admin/users/{user_id}/real-trading-authorize` | 授权用户真实交易 |

### 交易员管理(跨租户)

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/admin/traders` | 全租户交易员列表 |
| POST | `/api/v1/admin/traders/{trader_id}/stop` | 强制停止交易员 |
| POST | `/api/v1/admin/traders/{trader_id}/start` | 强制启动交易员 |
| POST | `/api/v1/admin/traders/{trader_id}/pause` | 强制暂停交易员 |
| DELETE | `/api/v1/admin/traders/{trader_id}` | 删除交易员 |

### 策略与插件管理

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/admin/strategies` | 策略列表 |
| POST | `/api/v1/admin/strategies/{strategy_id}/enable` | 启用策略 |
| POST | `/api/v1/admin/strategies/{strategy_id}/disable` | 禁用策略 |
| GET | `/api/v1/admin/plugins` | 插件列表 |

### 通知模板

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/admin/notifications/templates` | 通知模板列表(15 类,中英双语) |
| PUT | `/api/v1/admin/notifications/templates/{template_id}` | 更新通知模板 |

### 风控规则

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/admin/risk/rules` | 风控规则列表(5 规则) |
| PUT | `/api/v1/admin/risk/rules/{rule_id}` | 更新风控规则 |

### 系统配置

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/admin/models/config` | 模型配置 |
| PUT | `/api/v1/admin/models/config` | 更新模型配置 |
| GET | `/api/v1/admin/exchanges/config` | 交易所配置 |
| PUT | `/api/v1/admin/exchanges/config` | 更新交易所配置 |
| GET | `/api/v1/admin/system/config` | 系统参数配置 |
| PUT | `/api/v1/admin/system/config` | 更新系统参数 |
| GET | `/api/v1/admin/telegram/config` | Telegram 配置 |
| PUT | `/api/v1/admin/telegram/config` | 更新 Telegram 配置 |
| GET | `/api/v1/admin/config/im` | IM 配置(飞书 + Telegram) |
| PUT | `/api/v1/admin/config/im` | 更新 IM 配置 |
| GET | `/api/v1/admin/config/export` | 导出全量配置包(7 段,敏感字段脱敏) |
| POST | `/api/v1/admin/config/import/preview` | 导入预览(返回 Diff,不落库) |
| POST | `/api/v1/admin/config/import` | 导入配置(需 `?confirm=true`) |
| GET | `/api/v1/admin/config/history` | 配置变更审计历史(支持 section / 时间筛选) |

### API Key 管理(38 项,8 大类)

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/admin/keys` | 全量 Key 清单 |
| GET | `/api/v1/admin/keys/config` | Key 配置 schema |
| GET | `/api/v1/admin/keys/health` | Key 健康度总览 |
| GET | `/api/v1/admin/keys/health/export` | 导出 Key 健康度报告 |
| POST | `/api/v1/admin/keys/health/scan` | 手动扫描 Key 健康度 |
| GET | `/api/v1/admin/keys/{category}` | 按分类列出 Key(8 大类:exchange / llm / news / onchain / notification / im / oauth / custom) |
| PUT | `/api/v1/admin/keys/{category}/{provider}/{field}` | 更新指定 Key 字段 |
| POST | `/api/v1/admin/keys/{category}/{provider}/{field}/test` | 测试指定 Key 联通性 |
| POST | `/api/v1/admin/keys/{category}/{provider}/{field}/enable` | 启用 Key |
| POST | `/api/v1/admin/keys/{category}/{provider}/{field}/disable` | 禁用 Key |
| DELETE | `/api/v1/admin/keys/{category}/{provider}/{field}` | 删除 Key |

### 审计日志

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/admin/audit-logs` | 审计日志列表(分页 + 筛选 + 搜索) |

### 批量操作

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/v1/admin/batch/{entity}` | 批量启停 / 删除(支持 tenants / users / traders / strategies) |

### 套餐模板(PlanTemplate)

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/admin/plans` | 套餐模板列表 |
| POST | `/api/v1/admin/plans` | 创建套餐模板(201) |
| GET | `/api/v1/admin/plans/{plan_id}` | 套餐详情 |
| PUT | `/api/v1/admin/plans/{plan_id}` | 更新套餐 |
| POST | `/api/v1/admin/plans/{plan_id}/disable` | 禁用套餐 |
| POST | `/api/v1/admin/plans/{plan_id}/enable` | 启用套餐 |
| DELETE | `/api/v1/admin/plans/{plan_id}` | 删除套餐 |

### 维护与对账 — `/api/v1/admin/maintenance`

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/admin/maintenance/config` | 维护调度配置 |
| GET | `/api/v1/admin/maintenance/status` | 维护任务状态 |
| POST | `/api/v1/admin/maintenance/run` | 立即执行维护(清理 K 线 / 订单 / 通知 / 审计 / Redis 缓存) |
| POST | `/api/v1/admin/maintenance/reports/{report_type}/trigger` | 触发定期报告(时报 / 日报 / 周报 / 月报) |

### 对账管理 — `/api/v1/admin`

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/admin/overview` | 对账总览 |
| POST | `/api/v1/admin/run` | 立即执行对账 |
| GET | `/api/v1/admin/logs` | 对账日志列表 |
| POST | `/api/v1/admin/logs/{log_id}/resolve` | 标记对账日志已处理 |

---

## 19. 开发者端(Dev)— `/api/v1/dev`

> 仅在非生产环境(`APP_ENV != production`)挂载。需 `require_admin_or_developer` 鉴权:super_admin 跨租户全量,developer 仅本租户 / 本人提交。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/dev/audit` | 审计日志(只读) |
| GET | `/api/v1/dev/decisions` | AI 决策日志(按 trader_id 过滤) |
| GET | `/api/v1/dev/plugins/my` | 我的插件提交 |

---

## 附录:WebSocket 频道

`/ws` 端点订阅 Redis pub/sub 频道,按 JWT `tid` 过滤:

| 频道模式 | 类型 | 说明 |
|---|---|---|
| `market.*` | 公开 | 行情推送(ticker / kline / order_book / trade) |
| `system.*` | 公开 | 系统广播 |
| `broadcast.*` | 公开 | 全局广播 |
| `positions:{tid}` | 租户作用域 | 持仓更新(本租户) |
| `orders:{tid}` | 租户作用域 | 订单更新 |
| `pnl:{tid}` | 租户作用域 | 盈亏更新 |
| `trades:{tid}` | 租户作用域 | 成交更新 |
| `risk:{tid}` | 租户作用域 | 风控告警 |
| `monitor:{tid}` | 租户作用域 | 实时监控事件(trader.start/stop/pause/error + ai.decision + risk.* + ghost.*) |

跨租户订阅会被拒绝并记录 warning 日志(详见 `main.py` P0-C8 安全修复)。

---

<!-- 本清单从 `backend/main.py` 与各模块 `routes.py` 静态提取,新增端点请同步更新本文件与 OpenAPI 文档(`/docs`)。 -->
