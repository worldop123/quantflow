# 运维手册(Operations)

> Crypto AI Trading SaaS 平台运维指南(配置项与 `.env.example` / `docker-compose.yml` 真实对应)

## 一、本地开发环境(docker-compose)

### 1.1 启动

```bash
cp .env.example .env          # 复制并按需修改
docker compose up -d          # 启动 postgres / redis / kafka / backend / frontend
docker compose ps             # 查看健康状态
docker compose logs -f backend
```

服务组成(来自 `docker-compose.yml`):

| 服务 | 镜像 | 端口 | 健康检查 |
|---|---|---|---|
| postgres | timescale/timescaledb:2.17.2-pg16 | 5432 | `pg_isready` |
| redis | redis:7-alpine(`--appendonly yes`) | 6379 | `redis-cli ping` |
| kafka | bitnami/kafka:3.9(KRaft 单节点) | 9092 | `kafka-topics.sh --list` |
| backend | python:3.12-slim(`uv sync` + `uvicorn --reload`) | 8000 | `GET /health` |
| frontend | node:20-alpine(`pnpm dev`) | 3000 | — |

backend 启动命令:`pip install uv && uv sync && uv run uvicorn main:app --reload --host 0.0.0.0 --port 8000`。
backend 依赖 postgres / redis / kafka 全部 healthy 后启动。

### 1.2 验证

```bash
curl http://localhost:8000/health        # {"status":"ok"}
curl -X POST http://localhost:8000/api/auth/register -H 'Content-Type: application/json' \
  -d '{"name":"test","slug":"test","plan":"free","admin_email":"a@b.test","admin_password":"12345678"}'
```

---

## 二、环境变量配置(`.env`)

完整模板见 `.env.example`。关键分组:

### 2.1 应用与数据库

| 变量 | 说明 | 默认 |
|---|---|---|
| `APP_ENV` / `APP_DEBUG` | 环境与调试 | development / true |
| `API_V1_PREFIX` | API 前缀 | /api/v1 |
| `POSTGRES_*` | PG 连接(用户/密码/库名/主机/端口) | cc / cc_secret_change_me / cc / postgres / 5432 |
| `DATABASE_URL` | 异步 PG(asyncpg) | `postgresql+asyncpg://...` |
| `DATABASE_SYNC_URL` | 同步 PG(alembic) | `postgresql://...` |
| `REDIS_*` / `REDIS_URL` | Redis 连接 | redis / 6379 / 0 |
| `KAFKA_BOOTSTRAP_SERVERS` | Kafka 引导 | kafka:9092 |

### 2.2 行情总线

| 变量 | 说明 | 默认 |
|---|---|---|
| `MARKET_DATA_BUS` | 总线实现 `redis` / `kafka` | redis |
| `MARKET_DATA_POLL_INTERVAL_SEC` | REST 兜底轮询间隔 | 1.0 |
| `MARKET_DATA_STALE_THRESHOLD_SEC` | 行情新鲜度阈值,超时告警 | 10.0 |

### 2.3 鉴权与加密(生产必改)

| 变量 | 说明 |
|---|---|
| `SECRET_KEY` | JWT 签名密钥(≥32 字符,生产强制替换) |
| `ALGORITHM` | JWT 算法(HS256) |
| `ACCESS_TOKEN_EXPIRE_MINUTES` / `REFRESH_TOKEN_EXPIRE_DAYS` | 30 / 7 |
| `MASTER_ENCRYPTION_KEY` | Fernet 主密钥(urlsafe base64 32 字节);留空时开发环境基于 `SECRET_KEY` 派生(**不可用于生产**) |

生成主密钥:
```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

### 2.4 限流

| 变量 | 默认 |
|---|---|
| `RATE_LIMIT_MAX_REQUESTS` | 200 |
| `RATE_LIMIT_WINDOW_SECONDS` | 60 |

### 2.5 LLM 与多模型路由

- 主模型 `DEEPSEEK_API_KEY` / `DEEPSEEK_BASE_URL`,`LLM_DEFAULT_MODEL=deepseek-v4-flash`(2026-07-24 起 deepseek-chat 别名硬性退役,迁移到 V4 显式模型 ID)。
- 免费模型(Agnes/Mimo/SiliconFlow/Kimi/Qwen/智谱)留空 `*_API_KEY` 即不启用(绝不 mock)。
- 每模型 `*_RPM` / `*_TPM` 限流;核心决策强制 DeepSeek,辅助任务路由免费模型。
- 语义缓存:`SEMANTIC_CACHE_ENABLED=true` / `SEMANTIC_CACHE_TTL_SEC=3600`;
  DeepSeek 核心决策缓存 `DEEPSEEK_CACHE_ENABLED=false`(实时性高)。

### 2.6 通知渠道

- 飞书:`FEISHU_APP_ID` / `FEISHU_APP_SECRET` / `FEISHU_VERIFICATION_TOKEN` /
  `FEISHU_ENCRYPT_KEY` / `FEISHU_BOT_WEBHOOK`(群 webhook 可单独用;自建应用凭证缺失时降级)。
- 邮件:`SMTP_HOST` / `SMTP_PORT` / `SMTP_USERNAME` / `SMTP_PASSWORD`(留空跳过)。
- Telegram:`TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID`(留空跳过)。

### 2.7 前端 / CORS / 端口

`BACKEND_CORS_ORIGINS`(JSON 数组)/ `BACKEND_PORT=8000` / `FRONTEND_PORT=3000` /
`NEXT_PUBLIC_API_URL=http://localhost:8000`。

> ⚠️ **切勿将真实交易所 API Key / LLM Key / 飞书凭证提交进仓库**,只填本地 `.env`。

---

## 三、数据库迁移(Alembic)

```bash
docker compose exec backend uv run alembic upgrade head     # 应用迁移
docker compose exec backend uv run alembic revision --autogenerate -m "msg"  # 生成迁移
docker compose exec backend uv run alembic current          # 当前版本
```

- RLS 策略与 TimescaleDB hypertable 在迁移中启用(`common/rls.py` 的 `enable_rls`)。
- 所有租户表启用 RLS,策略 `USING (tenant_id = current_setting('app.tenant_id', true)::uuid)`。

---

## 四、生产部署(Kubernetes)

### 4.1 清单(`infra/k8s/`)

- **backend**:Deployment 多副本 + HPA(CPU / 自定义 RPS 指标)+ PDB(`minAvailable`);
  liveness `/health`、readiness `/health`。
- **WebSocket sticky**:Ingress 注解按 `tenant_id` 路由哈希,避免滚动更新断连。
- **postgres**:StatefulSet 主从 + 定时备份 CronJob(`pg_dump`);只读副本分担查询。
- **redis**:哨兵或集群模式;Sentinel 保证高可用。
- **kafka**:多 broker + 副本因子 ≥2(生产);开发用 KRaft 单节点即可。
- **Secret**:JWT `SECRET_KEY` / `MASTER_ENCRYPTION_KEY` / 各 LLM Key 走 K8s Secret 或外部 KMS(Vault)。

### 4.2 滚动更新

```bash
kubectl set image deployment/cc-backend backend=cc-backend:<newsha>
kubectl rollout status deployment/cc-backend
kubectl rollout undo deployment/cc-backend      # 回滚
```

- PDB 保证滚动更新期间最少可用副本数;WS 连接因 sticky 路由在旧 pod 优雅退出后迁移。
- 数据库迁移作为 Job 在滚动更新前执行(`alembic upgrade head`)。

---

## 五、监控告警(Prometheus + Grafana + Loki)

### 5.1 指标

- backend 暴露 `/metrics`(prometheus-client):HTTP 请求延迟 / 错误率、各 LLM 模型调用量 /
  token 消耗 / 成功率 / 限流次数(`ai/agents/metrics.py`)、订单 / 持仓 / 风控业务指标。
- 基础设施:postgres / redis / kafka exporter 采容器指标。

### 5.2 Grafana 看板

- 系统看板:RPS / P95 / 错误率 / DB 连接池 / Redis 命中率 / Kafka 滞后。
- 业务看板:交易员运行数 / 下单成功率 / 持仓敞口 / 风控熔断次数 / DeepSeek token 消耗趋势。

### 5.3 告警规则

| 告警 | 条件 | 级别 |
|---|---|---|
| 接口错误率 | 5xx 比例 > 1% 持续 2min | P1 |
| 行情延迟 | `MARKET_DATA_STALE_THRESHOLD_SEC` 超时 | P1 |
| LLM 限流 | DeepSeek 限流次数突增 | P2 |
| 风控熔断 | 任一租户熔断触发 | P1 |
| 幽灵持仓 | 巡检发现未追踪持仓 | P2 |
| DB 连接池 | 使用率 > 90% | P2 |

### 5.4 日志(Loki)

- backend 日志结构化(JSON)输出到 stdout,由 Promtail 采到 Loki。
- 关键检索:`action=security.cross_tenant_denied`(越权)、`level=ERROR`、
  `ghost_patrol`(幽灵持仓)、`order_reconciler`(对账异常)。

---

## 六、备份与恢复

### 6.1 PostgreSQL 备份

```bash
# 定时备份(CronJob)
kubectl exec cc-postgres-0 -- pg_dump -U cc cc | gzip > pg-$(date +%F).sql.gz

# TimescaleDB 压缩备份(推荐)
kubectl exec cc-postgres-0 -- pg_dump -U cc cc --format=custom -f /tmp/cc.dump
```

- 建议:每日全量 + WAL 归档(点在时间恢复);备份异机 / 对象存储。
- `kline_records` hypertable 数据量大,可按时间分区单独归档冷数据。

### 6.2 恢复

```bash
gunzip -c pg-2026-07-23.sql.gz | kubectl exec -i cc-postgres-0 -- psql -U cc cc
# 或
kubectl cp cc.dump cc-postgres-0:/tmp/cc.dump
kubectl exec cc-postgres-0 -- pg_restore -U cc -d cc /tmp/cc.dump
```

### 6.3 Redis

- `--appendonly yes` 已开(AOF 持久化);定期 `BGSAVE` 生成 RDB 快照。
- 限流 / 缓存数据可丢(可重建);持仓 pub/sub 为瞬态,不依赖持久化。

### 6.4 Kafka

- 行情总线数据为瞬态(消费后即用),无需长期持久;按保留策略自动清理。
- 生产建议 `replication.factor >= 2` + `min.insync.replicas >= 1`。

---

## 七、故障排查(Troubleshooting)

| 现象 | 排查方向 |
|---|---|
| 启动报 `MASTER_ENCRYPTION_KEY` 错 | 生产未设主密钥;生成 Fernet key 填入,或确认派生逻辑仅开发用 |
| 登录 500 | `auth_service` 用 `bypass_rls` 查 email,确认 RLS 旁路函数权限;查日志 |
| 越权 403 频发 | `audit_logs` 查 `security.cross_tenant_denied`;确认 JWT `tid` 与路径租户一致 |
| 下单 400「无 API Key」 | 租户未录入 testnet Key 或 Key 加密解密失败;跑 `ApiKeyAuditor.audit_all_keys` |
| 行情不更新 | `MARKET_DATA_BUS` 配置;`market_data/health.py` 查新鲜度;REST 兜底是否生效 |
| WS 持仓流断 | token 过期(access 30min);Redis pub/sub 连接;uvicorn worker 重启 |
| 限流 429 | `RATE_LIMIT_MAX_REQUESTS` 过低;确认 Redis 滑窗键;Redis 不可用时降级放行 |
| LLM 决策失败 | `DEEPSEEK_API_KEY` 未配;免费模型限流降级;查 `ai/agents/metrics` 限流计数 |
| 飞书机器人不响应 | `FEISHU_APP_*` 凭证缺失(降级跳过);群 webhook 可单独用 |

### 日志检索示例(Loki / kubectl)

```bash
kubectl logs -f deployment/cc-backend | grep -E "cross_tenant|ghost_patrol|ERROR"
# 查越权告警计数
kubectl exec cc-postgres-0 -- psql -U cc cc -c \
  "SELECT action, count(*) FROM audit_logs WHERE action='security.cross_tenant_denied' GROUP BY action;"
```

---

## 八、安全运维例行任务

- **API Key 审计**:定期跑 `ApiKeyAuditor.audit_all_keys(session, tenant_id)`,
  结果落 `audit_logs`(`action=security.apikey_audit`),处理 CRITICAL(提币权限 / 明文)。
- **依赖漏洞扫描**:`uv run python -m security.vuln_scan --pyproject backend/pyproject.toml`
  (pip-audit 主,safety 降级);CI 每日 cron 跑(`.github/workflows/security.yml`)。
- **渗透测试**:`python scripts/penetration_test.py --base-url http://localhost:8000`
  (SQL 注入 / XSS / 越权 / JWT 篡改 / 限流)。
- **审计日志留存**:写操作由 `AuditMiddleware` 全量落库,定期归档 `audit_logs`。

---

## 九、升级流程

1. 备份数据库(`pg_dump`)与 Redis(RDB)。
2. `git pull` + 阅读迁移文件确认无破坏性变更。
3. CI 通过(lint / test / 安全扫描)。
4. 预发环境:`alembic upgrade head` + 滚动更新 backend,观察 `/metrics` 与日志。
5. 灰度:按租户路由部分流量到新版本(通过 Ingress 权重),观察交易 / 风控正常。
6. 全量滚动更新;PDB 保证可用性。
7. 回滚预案:`kubectl rollout undo` + `alembic downgrade -1`(若迁移不兼容需额外脚本)。

> 升级期间交易员 worker 由 supervisor 自愈,断连重连 + 订单对账保证不重复不漏单。
