# 安全文档(Security)

> Crypto AI Trading SaaS 平台安全设计与实践(机制与代码均来自 `backend/security/`、`backend/saas/kms.py`、`backend/common/rls.py`、`backend/gateway/middleware.py` 真实实现)

## 一、安全总览(纵深防御)

资金安全是本系统第一优先级,采用多层纵深防御,任一层失效仍有兜底:

```
┌─ 接入层 ──────────────────────────────────────────────────────┐
│ CORS → TenantContext(JWT 解码注入上下文)→ RateLimit(Redis 滑窗)│
│       → Audit(越权早筛 + 写操作审计)→ 路由                     │
├─ 应用层 ──────────────────────────────────────────────────────┤
│ RBAC 依赖(require_role):角色校验(tenant_admin/trader/risk/viewer)│
│ AuthorizationChecker:跨租户越权检测 + 写操作审计落库            │
├─ 数据层 ──────────────────────────────────────────────────────┤
│ PostgreSQL RLS:USING (tenant_id = current_setting('app.tenant_id'))│
│ 零信任兜底:即使应用层漏检,数据层仍强制租户隔离                 │
├─ 密钥层 ──────────────────────────────────────────────────────┤
│ KMS(Fernet 信封加密):API Key 全程加密存储,内存最小化解密,日志脱敏│
└─ 审计层 ──────────────────────────────────────────────────────┘
   AuditLog(JSONB detail,level 编码在 detail["level"]):全量留存,可追溯
```

## 二、API Key 安全

### 2.1 加密存储(KMS)

- 实现:`backend/saas/kms.py`,Fernet 对称加密(`cryptography.fernet`)。
- `ApiKey` 表存储 `encrypted_key` / `encrypted_secret` / `encrypted_passphrase` 三字段密文,
  **绝不落明文**。合法 Fernet 密文以 `gAAAAA` 开头。
- 主密钥 `MASTER_ENCRYPTION_KEY`(Fernet urlsafe base64 32 字节);留空时开发环境基于
  `SECRET_KEY` 派生(**生产必须显式配置真实主密钥**)。
- 内存最小化:仅在执行 worker 下单时临时 `decrypt_api_key` 解密注入 ccxt 实例,用后不持久化。

### 2.2 日志脱敏

- `mask_api_key(key)`:长度 ≤ 8 返回 `***`;否则返回首 3 + 尾 3(如 `abc...ijk`)。
- 响应模型 `ApiKeyRead` 仅含 `masked_key`,绝不返回明文;`GET /api/keys` 列表同样脱敏。

### 2.3 权限最小化

- `ApiKeyCreate.permissions` 默认 `{"spot": True, "futures": False, "options": False, "withdraw": False}`。
- **`withdraw` 默认且必须为 `False`(禁提币)** —— 资金安全红线。
- 即使交易所侧误开提币权限,审计器会告警 CRITICAL(见 2.5)。

### 2.4 IP 白名单

- 建议在交易所侧为每把 API Key 绑定服务器出口 IP,降低 Key 泄露后的资金风险。
- 审计器查询交易所 API 限制中的 IP 绑定情况,未设白名单 → WARNING 告警。

### 2.5 API Key 安全审计器(`security/apikey_audit.py`)

`ApiKeyAuditor.audit_all_keys(session, tenant_id)` 对租户全部 Key 执行四项检查,**基于真实代码逻辑(非 mock)**:

| 检查 | 实现 | 不合规级别 |
|---|---|---|
| 加密检查 | 验证三字段为合法 Fernet 密文(`gAAAAA` 前缀)+ 可解密 | CRITICAL(明文 / 解密失败) |
| 脱敏检查 | 重新解密后验证 `mask_api_key` ≠ 明文(长 key)或 == `***`(短 key) | CRITICAL(脱敏失效) |
| 权限检查(DB) | `permissions.withdraw` 必须为 `False` | CRITICAL(开启提币) |
| 权限检查(交易所实测) | binance `private_get_account_apirestrictions`(`enableWithdrawals`/`ipRestrict`);okx `private_get_users_apikey`(`perm`);bybit `private_post_user_query_api` | CRITICAL(交易所侧确认开提币) |
| IP 白名单 | 交易所 API 限制中 IP 绑定情况 | WARNING(未设白名单) |

- 审计读取用 `bypass_rls`(读全部该租户 Key),写 AuditLog 用 `set_tenant_id`(RLS 要求 INSERT 通过 USING)。
- 报告落库 `AuditLog`(`action=security.apikey_audit`,`detail` 含 findings + 统计 + level)。
- 严重级别编码在 `detail["level"]`(`info` / `warning` / `critical`),因 AuditLog 无独立 level 列。

## 三、RBAC 与鉴权

### 3.1 JWT 鉴权(`common/security.py`)

- access token(30min)+ refresh token(7d),HS256 签名。
- payload:`tid`(租户)/ `sub`(用户)/ `role` / `type`(access/refresh)。
- `TenantContextMiddleware` 解码 JWT,注入 `request.state.{tenant_id, user_id, role}`。
- 登录 `auth_service.login` 用 `bypass_rls` 跨租户按 email 查找用户(**仅此一处旁路 RLS**)。

### 3.2 RBAC 依赖(`saas/dependencies.py`)

- `get_current_user` / `get_current_tenant`:从 JWT 注入上下文。
- `require_role(*roles)`:角色校验,不在允许角色内 → 403。
- 角色:`tenant_admin`(租户管理员)/ `trader`(操盘手)/ `risk`(风控)/ `viewer`(只读)。

### 3.3 限流(`gateway/middleware.py`)

- `RateLimitMiddleware`:Redis 滑动窗口(zadd / zremrangebyscore / zcard),
  默认 `200` 次 / `60s`,按租户 + 路由键。
- `_RATE_FREE_PATHS`:健康检查 / 鉴权免限流。
- Redis 不可用时**降级放行**(不阻断业务,记日志)。

## 四、多租户隔离(RLS)

### 4.1 PostgreSQL 行级安全(`common/rls.py`)

- 所有租户表启用 RLS,策略:`USING (tenant_id = current_setting('app.tenant_id', true)::uuid)`。
- `set_tenant_id(session, tid)`:`SET LOCAL app.tenant_id = <uuid>`(每事务设置)。
- `bypass_rls(session)`:`SET LOCAL row_security = off`(仅审计 / 登录等少数场景旁路)。
- **零信任兜底**:即使应用层漏检租户过滤,数据层仍强制隔离,租户 A 无法读到租户 B 数据。

### 4.2 应用层越权早筛(`security/audit_middleware.py`)

`AuditMiddleware`(已挂载于 `main.py` 中间件链最内层):

- **越权早筛**:路径含 `tenant_id` 的租户级资源(`/api/v1/positions/{tid}`、
  `/api/v1/risk/config/{tid}`、`/api/v1/risk/circuit-breaker/{tid}`),校验 JWT `tid` ≠ 路径 `tid`
  → 直接 403 + 记录越权告警,降低无效请求触达数据层。
- **写操作审计**:POST / PUT / PATCH / DELETE 在响应后统一落库 AuditLog(含 user_id / tenant_id /
  action / resource / ip / user_agent / status_code),全量留存。
- 独立 `AsyncSessionLocal` 会话写审计,不干扰路由事务;审计落库失败仅告警不阻断业务响应。
- 免审计路径:`/health`、`/api/auth/login`、`/api/auth/register`、`/api/auth/refresh`。
- `_action_from_request`:UUID 替换为 `{id}`,避免审计日志泄露资源 id。

## 五、操作审计与越权检测

### 5.1 AuthorizationChecker(`security/authz_checker.py`)

- `check_tenant_access(...)`:校验请求方租户与资源租户一致;不一致记录 WARNING AuditLog
  (`action=security.cross_tenant_denied`)并拒绝。无可信租户上下文时保守拒绝。
- `record_write(...)`:写操作审计,`status_code` 5xx → critical,4xx → warning,余 info。
- `_record_cross_tenant`:优先用请求方租户上下文写告警;无则 `bypass_rls` 旁路写入,确保告警可落库。
- `WRITE_METHODS = frozenset({"POST","PUT","PATCH","DELETE"})`。
- 全局单例 `get_authz_checker()` 供中间件与路由复用。

### 5.2 AuditLog 模型(`common/models.py`)

字段:`id` / `tenant_id` / `user_id` / `action` / `resource_type` / `resource_id` /
`detail`(JSONB)/ `ip` / `created_at`。无独立 `level` 列 → 级别编码在 `detail["level"]`。

## 六、依赖漏洞扫描与 SAST

### 6.1 依赖漏洞扫描(`security/vuln_scan.py`)

- **pip-audit**(主):`subprocess` 调 `python -m pip_audit --format json --strict`,
  查询 PyPI Advisory DB。退出码 0=无漏洞 / 1=有漏洞 / 2=扫描错误。
- **safety**(降级):pip-audit 不可用时回退 `python -m safety check --json`。
- 解析 `pyproject.toml` 依赖(`tomllib`,py311+;`tomli` 兜底)。
- CLI:`uv run python -m security.vuln_scan --pyproject backend/pyproject.toml`,
  输出文本 + JSON,有漏洞返回退出码 1。

### 6.2 SAST 与密钥扫描(`.github/workflows/security.yml`)

CI 四 Job,每日 cron `0 3 * * *`:

| Job | 工具 | 说明 |
|---|---|---|
| dependency-scan | pip-audit | `uv sync` + `uv pip install pip-audit`,解析 JSON |
| sast-bandit | bandit | `bandit -r . -lll -x ./tests,./alembic -f json`,仅 HIGH 失败 |
| secret-scan | gitleaks-action@v2 | `fetch-depth: 0` 全历史密钥扫描 |
| project-vuln-scan | `security.vuln_scan` | `uv run python -m security.vuln_scan --pyproject pyproject.toml` |

## 七、渗透测试

`scripts/penetration_test.py` 对运行中的后端执行五类测试,输出文本 + JSON 报告:

| 测试 | 方法 | 通过判据 |
|---|---|---|
| SQL 注入 | 对 slug / email 注入 `' OR 1=1 --` 等 | 无 500、无 SQL 错误泄露(SQLAlchemy 参数化 + pydantic 校验兜底) |
| XSS | 对 label 注入 `<script>...</script>` | 无 500,JSON API 以字符串处理 |
| 越权 | 租户 A token 访问 B 租户资源 | 403 / 404(拒绝) |
| JWT 篡改 | 篡改签名 / payload / 无效 token | 401(非 200) |
| 速率限制 | 250 次突发请求 | 至少 1 次 429 |

```bash
python scripts/penetration_test.py --base-url http://localhost:8000
```

> 全部通过返回 0,有失败返回 1。报告含每用例 evidence(状态码 / 响应片段)。

## 八、资金安全专项

| 风险 | 对策(真实实现) |
|---|---|
| API Key 泄露 | KMS 加密 + 日志脱敏 + IP 白名单建议 + 禁提币 + 定期审计 |
| 提币权限误开 | `withdraw=False` 默认 + 审计器交易所实测 + CRITICAL 告警 |
| LLM 幻觉越权下单 | 风控硬门(敞口/杠杆/白名单),决策必过 `risk/engine` |
| 下单重复 / 漏单 | `clientOrderId` 幂等 + `order_reconciler` 订单对账 |
| 止盈止损失效 | 交易所原生条件单(stop-loss/OCO/trailing)优先,不依赖本地轮询 |
| 持仓不一致 | 幽灵持仓巡检(ghost_patrol)定期比对交易所与本地,自动接管 |
| 跨租户数据泄露 | RLS 数据层 + AuditMiddleware 应用层 + RBAC 权限层 |

## 九、安全运维例行

- **定期 API Key 审计**:跑 `ApiKeyAuditor.audit_all_keys`,处理所有 CRITICAL。
- **依赖漏洞扫描**:CI 每日 cron + 本地 `python -m security.vuln_scan`。
- **渗透测试**:版本发布前跑 `scripts/penetration_test.py`。
- **审计日志巡检**:`audit_logs` 查 `security.cross_tenant_denied` 越权告警计数与分布。
- **密钥轮换**:生产 `SECRET_KEY` / `MASTER_ENCRYPTION_KEY` 定期轮换(K8s Secret / Vault)。

## 十、安全最佳实践(部署 Checklist)

- [ ] 生产 `SECRET_KEY` ≥ 32 字符且未硬编码
- [ ] 生产 `MASTER_ENCRYPTION_KEY` 为真实 Fernet 密钥(非派生)
- [ ] 所有 API Key `withdraw=False` + 交易所侧绑定 IP 白名单
- [ ] PostgreSQL RLS 已启用并通过隔离测试(租户 A 读不到 B)
- [ ] `AuditMiddleware` 已挂载,写操作审计落库
- [ ] 限流生效(`RATE_LIMIT_MAX_REQUESTS` 合理,Redis 可用)
- [ ] CI 安全流水线通过(dependency-scan / bandit / gitleaks / vuln_scan)
- [ ] 渗透测试五项全通过
- [ ] 真实交易所 / LLM 凭证仅在本地 `.env`,未提交仓库
- [ ] 审计日志定期归档,越权告警有告警通道触达
