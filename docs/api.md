# API 文档(API Reference)

> Crypto AI Trading SaaS 后端 API(端点与字段均来自 `backend/` 真实路由与 Pydantic 模型)
> 基址:开发环境 `http://localhost:8000`;鉴权:`Authorization: Bearer <access_token>`
> 全部租户级资源受 PostgreSQL RLS + `AuditMiddleware` 越权早筛双重保护。

## 通用约定

### 鉴权

- 登录返回 `access_token`(30min)+ `refresh_token`(7d),payload 含 `tid`(租户)/`sub`(用户)/`role`。
- 受保护端点需 `Authorization: Bearer <access_token>`;越权访问他租户资源返回 `403`。
- 健康检查 `/health`、`/api/auth/login`、`/api/auth/register`、`/api/auth/refresh` 免鉴权、免审计。

### 限流

- `RateLimitMiddleware`:Redis 滑动窗口,默认 `200` 次 / `60s`(按租户 + 路由键),超限 `429`。
- Redis 不可用时降级放行(不阻断业务)。

### 错误响应

| 状态码 | 含义 |
|---|---|
| 400 | 业务校验失败(无 API Key / 风控拦截 / 交易所错误) |
| 401 | 未认证或 token 失效 |
| 403 | 越权访问他租户资源 / 角色不足 |
| 404 | 资源不存在 |
| 422 | 请求体校验错误(pydantic) |
| 429 | 触发限流 |
| 502 | 交易所连接失败(穿透到交易所的端点) |

### 枚举值

- **Exchange**:`binance` / `okx` / `bybit` / `gate` / `bitget` / `deribit`
- **Plan**:`free` / `pro` / `enterprise`
- **Role**:`tenant_admin` / `trader` / `risk` / `viewer`

---

## 一、认证(Auth)

路由前缀 `/api/auth`,免鉴权(除 `/me`)。

### POST /api/auth/register — 注册租户

注册新租户 + 首个管理员账号,返回租户信息。

请求体(`TenantCreate`):
```json
{
  "name": "Acme Quant",
  "slug": "acme-quant",
  "plan": "free",
  "admin_email": "admin@acme.test",
  "admin_password": "P@ssw0rd123"
}
```
响应 `201`(`TenantRead`):
```json
{
  "id": "550e8400-e29b-41d4-a716-446655440000",
  "name": "Acme Quant",
  "slug": "acme-quant",
  "plan": "free",
  "created_at": "2026-07-23T10:00:00Z"
}
```
> `slug` 须匹配 `^[a-z0-9][a-z0-9-]*$`;`admin_password` 长度 8–128。

### POST /api/auth/login — 登录

请求体(`UserLogin`):`{"email": "...", "password": "..."}`

响应 `200`(`Token`):
```json
{
  "access_token": "eyJhbGciOiJIUzI1NiJ9...",
  "refresh_token": "eyJhbGciOiJIUzI1NiJ9...",
  "token_type": "bearer"
}
```
> 登录使用 `bypass_rls` 跨租户按 email 查找用户(仅此一处旁路 RLS)。

### POST /api/auth/refresh — 刷新令牌

请求体(`RefreshRequest`):`{"refresh_token": "..."}`

响应 `200`(`Token`):同登录,返回新的 access / refresh token。

### GET /api/auth/me — 当前用户

需鉴权。响应 `200`(`UserRead`):
```json
{
  "id": "user-uuid",
  "tenant_id": "tenant-uuid",
  "email": "admin@acme.test",
  "role": "tenant_admin",
  "is_active": true,
  "created_at": "2026-07-23T10:00:00Z"
}
```

---

## 二、计费与配额(Billing)

路由前缀 `/api/billing`,需鉴权。

### GET /api/billing/usage — 当前周期用量

响应 `200`(`UsageStats`):
```json
{
  "tenant_id": "tenant-uuid",
  "period": "202607",
  "llm_calls": 1234,
  "max_llm_calls_month": 10000,
  "active_traders": 3,
  "max_traders": 5,
  "position_usd": 5000,
  "max_position_usd": 50000
}
```
> 超配额时创建交易员 / 调用 LLM / 下单会被拒绝并提示升级。

---

## 三、API Key 托管(API Keys)

路由前缀 `/api/keys`,需鉴权。Key 经 KMS(Fernet 信封加密)存储,响应仅返回脱敏值。

### POST /api/keys — 录入 API Key

请求体(`ApiKeyCreate`):
```json
{
  "exchange": "binance",
  "label": "binance-testnet",
  "key": "xxxxxx",
  "secret": "yyyyyy",
  "passphrase": null,
  "permissions": {"spot": true, "futures": false, "options": false, "withdraw": false},
  "is_testnet": true
}
```
响应 `201`(`ApiKeyRead`):
```json
{
  "id": "key-uuid",
  "tenant_id": "tenant-uuid",
  "user_id": "user-uuid",
  "exchange": "binance",
  "label": "binance-testnet",
  "masked_key": "abc...ijk",
  "permissions": {"spot": true, "futures": false, "options": false, "withdraw": false},
  "is_testnet": true,
  "created_at": "2026-07-23T10:00:00Z"
}
```
> `withdraw` 默认且应为 `false`(禁提币)。`masked_key` 由 `kms.mask_api_key` 生成。

### GET /api/keys — 列出本租户 Key

响应 `200`(`list[ApiKeyRead]`):仅含脱敏值,无明文。

### DELETE /api/keys/{key_id} — 删除 Key

响应 `204 No Content`。

---

## 四、交易员与执行(Traders / Execution)

路由前缀 `/api/v1/traders`(执行层),需鉴权。下单链路:决策 → 风控 → CCXT 下单 → 回报。

### POST /api/v1/traders/{trader_id}/testnet-trade — testnet 下单

触发真实 testnet 下单链路(全程真实数据,非 mock)。

请求体(示例):
```json
{
  "action": "buy",
  "symbol": "BTC/USDT",
  "side": "long",
  "amount": 0.01,
  "reason": "技术面看多"
}
```
响应 `200`(`dict`):订单与回报信息;`400` 表示无 API Key / 风控拦截;`429` 限流。

### GET /api/v1/traders/{trader_id}/orders — 订单列表

响应 `200`(`list[OrderRead]`):该交易员历史订单。

### GET /api/v1/traders/{trader_id}/positions — 交易员持仓

响应 `200`(`list[PositionRead]`):该交易员聚合持仓。

### POST /api/v1/traders/{trader_id}/reconcile — 订单对账

手动触发订单状态对账(补单 / 撤单 / 不重复不漏单)。响应 `200`(`dict`):对账结果。

### GET /api/v1/traders/{trader_id}/status — 交易员状态

响应 `200`(`dict`):运行状态 / worker 健康 / 最近决策摘要。

---

## 五、持仓监控(Positions)

路由前缀 `/api/v1/positions`,需鉴权。路径含 `tenant_id`,受 `AuditMiddleware` 越权早筛。

### GET /api/v1/positions/{tenant_id} — 聚合持仓

返回该租户跨交易所跨账户聚合持仓(现货 / 合约 / 期权)。

响应 `200`(`PositionsResponse`):含未实现 / 已实现盈亏、保证金、强平价、杠杆。
> JWT `tid` ≠ 路径 `tenant_id` → `403`(越权早筛)。

### WS /api/v1/positions/{tenant_id}/stream?token=<access_token> — 持仓实时流

WebSocket 推送:连接时以 query 参数 `token` 传 access token,校验 `tid` 一致。
推送持仓快照(经 Redis pub/sub 扇出),前端实时更新盈亏 / 仓位。

### POST /api/v1/positions/ghost-patrol/run — 触发幽灵持仓巡检

手动触发幽灵持仓巡检:比对交易所真实持仓与本地,检测未追踪 / 已平仓未同步 / 数量方向不一致。

响应 `200`(`GhostPatrolRunResponse`):巡检结果与接管动作。

---

## 六、风控中台(Risk)

路由前缀 `/api/v1/risk`,需鉴权(部分需 `tenant_admin` / `risk` 角色)。

### GET /api/v1/risk/config/{tenant_id} — 风控配置列表

响应 `200`(`list[RiskConfigRead]`):租户级 / 交易员级风控规则配置。

### PUT /api/v1/risk/config/{tenant_id} — 更新风控配置

请求体:风控规则配置(最大敞口 / 单仓亏损 / 总回撤 / 杠杆上限 / 币种白名单)。
响应 `200`(`RiskConfigRead`)。

### GET /api/v1/risk/audit — 风控审计日志

需 `tenant_admin` / `risk` / `viewer` 角色。响应 `200`(`list[AuditLogRead]`)。

### GET /api/v1/risk/circuit-breaker/{tenant_id} — 熔断状态

响应 `200`(`CircuitBreakerStateRead`):当前熔断状态与触发原因。

### POST /api/v1/risk/circuit-breaker/{tenant_id}/reset — 重置熔断

需 `tenant_admin` / `risk` 角色。响应 `200`(`CircuitBreakerStateRead`)。

---

## 七、期权(Options)

路由前缀 `/api/v1/options`,需鉴权。期权模块自研(全行业空白)。

### GET /api/v1/options/chain/{exchange}/{underlying} — 期权链

查询指定交易所(如 `deribit`)与标的(`BTC`/`ETH`)的期权链。
Query:`?is_testnet=true`。响应 `200`:期权合约列表;`502` 交易所连接失败。

### GET /api/v1/options/positions — 期权持仓

响应 `200`:期权持仓(含 Greeks:Delta/Gamma/Theta/Vega/Rho)。

### GET /api/v1/options/vol-surface/{exchange}/{underlying} — 波动率曲面

响应 `200`:隐含波动率曲面(按到期日 / 行权价网格)。

---

## 八、通知(Notifications)

路由前缀 `/api/v1/notifications`,需鉴权。中英文双语,多通道分发。

### GET /api/v1/notifications/preferences — 通知偏好

响应 `200`(`PreferenceRead`):语言偏好(zh/en)+ 各通道开关。

### PUT /api/v1/notifications/preferences — 更新偏好

请求体:`PreferenceRead`(语言 + 通道开关)。响应 `200`(`PreferenceRead`)。

### GET /api/v1/notifications/in-app — 站内信列表

响应 `200`(`NotificationList`):站内通知分页列表。

### PUT /api/v1/notifications/in-app/{notif_id}/read — 标记已读

响应 `200`(`NotificationRead`)。

---

## 九、飞书机器人(Feishu)

路由挂载于根路径(无前缀),`/webhook` 免鉴权(飞书签名校验),`/bind`/`/unbind` 需鉴权。

### POST /webhook — 飞书事件回调

接收飞书事件订阅消息(用户消息 / 卡片回调),路由到 `command_router` 执行指令。

### POST /bind — 绑定飞书 open_id ↔ 租户/用户

请求体:`open_id` + 租户凭证。响应 `200`:绑定结果。

### POST /unbind — 解绑

响应 `200`:解绑结果。

> 飞书机器人支持菜单式 / 指令式 / 自然语言模糊匹配,覆盖新增/修改/删除/启停交易员、
> 切换模型、改策略、调风控、查持仓/盈亏/决策日志/系统状态(详见 `feishu/command_router.py`)。

---

## 十、策略市场(Strategy Market)

> 模块已实现并已在 `main.py` 挂载(`app.include_router(strategy_market_router)`),
> 路由前缀 `/api/v1/market`,含浏览 / 详情 / 绩效 / 对比 / 订阅 / 上架。
> 浏览 / 详情 / 绩效 / 对比:任意已认证角色可读(市场公开);
> 订阅 / 取消订阅 / 上架 / 我的上架:`trader` / `tenant_admin`。

端点列表(均需鉴权):
- `GET /api/v1/market/strategies` — 浏览上架策略(分页 / 筛选 / 排序)
- `GET /api/v1/market/strategies/{listing_id}` — 策略详情(不含私有策略参数)
- `GET /api/v1/market/strategies/{listing_id}/performance` — 绩效曲线
- `POST /api/v1/market/strategies/compare` — 多策略对比(上限 10 个)
- `POST /api/v1/market/subscribe/{listing_id}` — 订阅(分润 + 复制跟单交易员)
- `DELETE /api/v1/market/subscribe/{listing_id}` — 取消订阅
- `POST /api/v1/market/list` — 上架自己的策略(需运行 >30 天且夏普 >0.5)
- `GET /api/v1/market/my-listings` — 我的上架(含私有参数,仅作者可见)

---

## 十一、健康检查

### GET /health — 健康检查

免鉴权、免审计、免限流。响应 `200`:`{"status": "ok"}`。

---

## 附:WebSocket 鉴权说明

持仓流 `WS /api/v1/positions/{tenant_id}/stream?token=<access_token>`:
- `token` 为 access token;服务端解码后校验 `payload.tid == tenant_id`,不一致拒绝建连。
- WS 连接不走 HTTP 中间件链(含 `AuditMiddleware`),鉴权在端点内独立完成。
- 推送数据经 Redis pub/sub 扇出,单连接一个长驻订阅协程。
