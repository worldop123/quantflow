# 部署指南(Deployment)

> Crypto AI Trading SaaS 平台部署手册(配置项与 `docker-compose.yml`、
> `.env.example`、`infra/k8s/` 真实清单逐项对应)

## 一、部署环境要求

### 1.1 软件依赖

| 组件 | 版本要求 | 说明 |
|---|---|---|
| Docker Engine | ≥ 24.0 | 容器运行时 |
| Docker Compose | ≥ v2.20 | 多服务编排(使用 `docker compose` v2 插件命令) |
| kubectl | ≥ 1.28 | Kubernetes 部署(生产) |
| Git | ≥ 2.40 | 拉取代码仓库 |

### 1.2 硬件建议

| 部署形态 | CPU | 内存 | 磁盘 | 说明 |
|---|---|---|---|---|
| 本地开发 / 单机 | 4 核 | 8 GB | 40 GB SSD | docker-compose 单机,含全部服务 |
| 生产单副本 | 8 核 | 16 GB | 200 GB SSD | backend + postgres + redis 独立 |
| 生产多副本 | 按租户规模横向扩展 | — | — | K8s HPA,postgres 主从 |

> 磁盘主要被 TimescaleDB `kline_records` hypertable 占用,建议 SSD + 按时间分区归档冷数据。

### 1.3 端口规划

| 服务 | 默认端口 | 环境变量 | 说明 |
|---|---|---|---|
| backend (FastAPI) | 8000 | `BACKEND_PORT` | REST API + WebSocket + `/health` + `/metrics`(host 端口;容器内 8000,用户 2026-07-25 强制统一) |
| frontend (Next.js) | 3000 | `FRONTEND_PORT` | Web 控制台(host 端口;容器内 3000,用户 2026-07-25 强制统一) |
| PostgreSQL | 5432 | `POSTGRES_PORT` | 含 TimescaleDB |
| Redis | 6379 | `REDIS_PORT` | 行情总线 / 缓存 / 限流 |
| Kafka | 9092 | `KAFKA_PORT` | 行情总线(可选,默认 redis);控制器端口 9093 仅容器内 |
| OmniRoute | 20128 | `OMNIROUTE_PORT` | 免费模型网关面板 + `/v1/*`(第三方网关 `diegosouzapw/omniroute`,镜像默认端口 20128,容器内=宿主=20128;不属「自建服务 3001-3005」范围) |

> 生产环境仅对外暴露 frontend(80/443 + Ingress),backend / postgres / redis / kafka / omniroute 走内网。
> 完整端口分配表(含容器内端口、CORS、跨域 cookie、冲突排查、生产暴露策略)见 [port-allocation.md](./port-allocation.md)。

---

## 二、Docker Compose 一键搭建(推荐起步)

### 2.1 服务组成

完整服务定义见 `docker-compose.yml`,共 5 个服务:

| 服务 | 镜像 | 健康检查 | 依赖 |
|---|---|---|---|
| postgres | `timescale/timescaledb:2.17.2-pg16` | `pg_isready` | — |
| redis | `redis:7-alpine`(`--appendonly yes`) | `redis-cli ping` | — |
| kafka | `bitnami/kafka:3.9`(KRaft 单节点) | `kafka-topics.sh --list` | — |
| backend | `python:3.12-slim`(`uv sync` + `uvicorn --reload`) | `GET /health` | postgres / redis / kafka 全 healthy |
| frontend | `node:20-alpine`(`pnpm dev`) | — | backend |

首次启动时,postgres 容器会自动执行 `infra/docker/init-db.sql` 启用 TimescaleDB 扩展。

### 2.2 一键脚本部署(推荐)

项目内置跨平台一键部署脚本,自动完成前置校验、`.env` 生成(随机安全密钥)、
镜像构建、服务启动与健康检查。**首次部署强烈推荐使用,无需手动逐条敲命令。**

#### Windows(PowerShell)

```powershell
# 交互模式(推荐首次部署,会提示填入 DeepSeek/飞书/Telegram Key)
.\scripts\deploy.ps1

# 非交互模式(CI / .env 已配置好)
.\scripts\deploy.ps1 -NonInteractive

# 仅构建镜像不启动(排查构建问题)
.\scripts\deploy.ps1 -BuildOnly

# 危险:停止并删除全部容器+卷+本地镜像(清库,需输入 YES 确认)
.\scripts\deploy.ps1 -Reset
```

#### Linux / macOS(Bash)

```bash
# 交互模式
bash scripts/deploy.sh

# 非交互模式
bash scripts/deploy.sh --non-interactive

# 仅构建镜像
bash scripts/deploy.sh --build-only

# 危险:重置清库
bash scripts/deploy.sh --reset
```

> 脚本行为:
> 1. 校验 `docker` + `docker compose v2` + daemon 运行;
> 2. `.env` 不存在时从 `.env.example` 复制,并自动生成 `POSTGRES_PASSWORD`(24 字节 hex)、
>    `SECRET_KEY`(48 字节 hex)、`MASTER_ENCRYPTION_KEY`(Fernet urlsafe base64);
> 3. 交互模式下可选填入 `DEEPSEEK_API_KEY` / `FEISHU_BOT_WEBHOOK` / `TELEGRAM_BOT_TOKEN`;
> 4. `docker compose build --pull` 构建后端/前端镜像;
> 5. `docker compose up -d` 启动全部服务;
> 6. 轮询 `docker compose ps` 健康状态(最长 180s)+ `GET /health` 探活;
> 7. 输出前端/后端/OmniRoute 面板访问地址与默认管理员凭证。
>
> 安全:脚本绝不写入真实交易所/LLM 明文到 `.env`,仅生成随机占位;
> 其余敏感 Key 由用户事后编辑 `.env` 或经管理端「系统配置→密钥仓库」填写(支持热更新)。

### 2.3 手动快速启动(可选)

如需完全手动控制,可执行:

```bash
# 1. 克隆代码
git clone <repo-url> cc && cd cc

# 2. 复制环境变量模板并按需修改
cp .env.example .env
#   生产务必修改:
#   - POSTGRES_PASSWORD(数据库密码)
#   - JWT_SECRET_KEY(≥32 字符)
#   - MASTER_ENCRYPTION_KEY(Fernet 主密钥,见 3.3)
#   - DEEPSEEK_API_KEY(主 LLM 凭证)
#   - BACKEND_CORS_ORIGINS(前端域名 JSON 数组)
#   生成 Fernet 主密钥:
#   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"

# 3. 一键启动全部服务
docker compose up -d

# 4. 查看健康状态
docker compose ps

# 5. 跟踪后端日志
docker compose logs -f backend
```

### 2.4 后端启动命令

`backend` 服务启动命令(来自 `docker-compose.yml`):

```bash
pip install --no-cache-dir uv && \
uv sync && \
uv run uvicorn main:app --reload --host 0.0.0.0 --port 8000
```

> ⚠️ 本地裸跑(非 docker)时,`--port 8000` 必须与 `.env` 的 `BACKEND_PORT` 一致,
> 否则前端 `NEXT_PUBLIC_API_URL` 指向后端会连不上。完整端口规划见 [port-allocation.md](./port-allocation.md)。

`main.py` 的 `lifespan` 启动钩子会自动执行:
1. 数据库连接初始化;
2. Alembic 迁移(若 `APP_ENV=development` 自动 `alembic upgrade head`);
3. `ensure_default_admin()` 幂等引导默认管理员(见第五节);
4. 后台监控任务启动(LocalStopMonitor / GhostPatrol / PositionMonitor);
5. 插件管理器 `load_all()` 加载全部内置插件。

### 2.5 验证部署

```bash
# 健康检查
curl http://localhost:8000/health
# 期望: {"status":"ok"}

# 注册首个租户(或使用默认管理员登录,见第五节)
curl -X POST http://localhost:8000/api/auth/register \
  -H 'Content-Type: application/json' \
  -d '{"name":"test","slug":"test","plan":"free","admin_email":"a@b.test","admin_password":"12345678"}'

# 前端控制台
# 浏览器打开 http://localhost:3000
```

---

## 三、环境变量配置

完整模板见 `.env.example`,以下为关键分组。

### 3.1 应用与数据库

| 变量 | 说明 | 默认 |
|---|---|---|
| `APP_ENV` / `APP_DEBUG` | 环境与调试 | development / true |
| `API_V1_PREFIX` | API 前缀 | /api/v1 |
| `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_DB` | PG 凭证 | cc / cc_secret_change_me / cc |
| `POSTGRES_HOST` / `POSTGRES_PORT` | PG 地址 | postgres / 5432(docker-compose 注入) |
| `DATABASE_URL` | 异步 PG(asyncpg) | `postgresql+asyncpg://...` |
| `DATABASE_SYNC_URL` | 同步 PG(Alembic) | `postgresql://...` |
| `REDIS_HOST` / `REDIS_PORT` / `REDIS_URL` | Redis 连接 | redis / 6379 / `redis://redis:6379/0` |
| `KAFKA_BOOTSTRAP_SERVERS` | Kafka 引导 | kafka:9092 |

### 3.2 行情总线

| 变量 | 说明 | 默认 |
|---|---|---|
| `MARKET_DATA_BUS` | 总线实现 `redis` / `kafka` | redis |
| `MARKET_DATA_POLL_INTERVAL_SEC` | REST 兜底轮询间隔 | 1.0 |
| `MARKET_DATA_STALE_THRESHOLD_SEC` | 行情新鲜度阈值,超时告警 | 10.0 |

### 3.3 鉴权与加密(生产必改)

| 变量 | 说明 |
|---|---|
| `JWT_SECRET_KEY` | JWT 签名密钥(≥32 字符,生产强制替换) |
| `JWT_ALGORITHM` | JWT 算法(HS256) |
| `ACCESS_TOKEN_EXPIRE_MINUTES` / `REFRESH_TOKEN_EXPIRE_DAYS` | 30 / 7 |
| `MASTER_ENCRYPTION_KEY` | Fernet 主密钥(urlsafe base64 32 字节);留空时开发环境基于 `JWT_SECRET_KEY` 派生(**不可用于生产**) |

生成 Fernet 主密钥:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
# 输出示例:gAAAAABm... (填入 MASTER_ENCRYPTION_KEY)
```

### 3.4 限流

| 变量 | 默认 |
|---|---|
| `RATE_LIMIT_MAX_REQUESTS` | 200 |
| `RATE_LIMIT_WINDOW_SECONDS` | 60 |

### 3.5 LLM 与多模型路由

- 主模型:`DEEPSEEK_API_KEY` / `DEEPSEEK_BASE_URL`,`LLM_DEFAULT_MODEL=deepseek-v4-flash`(2026-07-24 起 deepseek-chat 别名硬性退役,迁移到 V4 显式模型 ID)。
- 双模型:`DEEPSEEK_PRO_API_KEY` / `DEEPSEEK_PRO_BASE_URL`(推理 / 进化用 Pro),
  `DEEPSEEK_FLASH_API_KEY` / `DEEPSEEK_FLASH_BASE_URL`(核心决策用 Flash)。
- 免费模型(Agnes / Mimo / SiliconFlow / Kimi / Qwen / 智谱)留空 `*_API_KEY` 即不启用(绝不 mock)。
- 每模型 `*_RPM` / `*_TPM` 限流;核心决策强制 DeepSeek,辅助任务路由免费模型。
- 语义缓存:`SEMANTIC_CACHE_ENABLED=true` / `SEMANTIC_CACHE_TTL_SEC=3600`;
  DeepSeek 核心决策缓存 `DEEPSEEK_CACHE_ENABLED=false`(实时性高)。

### 3.6 通知渠道

- 飞书:`FEISHU_APP_ID` / `FEISHU_APP_SECRET` / `FEISHU_VERIFICATION_TOKEN` /
  `FEISHU_ENCRYPT_KEY` / `FEISHU_BOT_WEBHOOK`(群 webhook 可单独用;自建应用凭证缺失时降级)。
- 邮件:`SMTP_HOST` / `SMTP_PORT` / `SMTP_USERNAME` / `SMTP_PASSWORD`(留空跳过)。
- Telegram:`TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID`(留空跳过)。

### 3.7 前端 / CORS

| 变量 | 默认 |
|---|---|
| `BACKEND_CORS_ORIGINS` | JSON 数组,如 `["http://localhost:3000"]` |
| `BACKEND_PORT` / `FRONTEND_PORT` | 8000 / 3000 |
| `NEXT_PUBLIC_API_URL` | `http://localhost:8000` |

> ⚠️ **安全红线**:切勿将真实交易所 API Key / LLM Key / 飞书凭证提交进仓库,只填入本地 `.env`。

---

## 四、数据库初始化

### 4.1 TimescaleDB 扩展

首次启动 postgres 容器时,`infra/docker/init-db.sql` 自动执行:

```sql
CREATE EXTENSION IF NOT EXISTS timescaledb;
```

### 4.2 Alembic 迁移

```bash
# 应用迁移到最新版本
docker compose exec backend uv run alembic upgrade head

# 生成新迁移(模型变更后)
docker compose exec backend uv run alembic revision --autogenerate -m "描述本次变更"

# 查看当前迁移版本
docker compose exec backend uv run alembic current
```

迁移内容覆盖:
- 全部租户表(带 `tenant_id`)与索引;
- PostgreSQL 行级安全(RLS)策略启用(`common/rls.py` 的 `enable_rls`),策略
  `USING (tenant_id = current_setting('app.tenant_id', true)::uuid)`;
- TimescaleDB hypertable(`kline_records` 按时间分区);
- `AuditLog`、`DataQualityLog`、`DecisionLog`、`EvolutionLog`、`StrategyMemory` 等业务表。

> 生产环境迁移作为独立 Job 在滚动更新前执行(见第七节)。

---

## 五、默认管理员引导

`backend/common/bootstrap.py` 的 `ensure_default_admin()` 在应用启动时幂等执行:

- 创建 `system` 租户(若不存在);
- 创建 `super_admin` 角色用户(邮箱 / 密码取自 `default_admin_email` / `default_admin_password`,
  默认 `admin@admin.com` / `adminAdmin123`,**生产部署后立即修改密码**);
- 将历史 `admin_emails` 白名单用户迁移为 `super_admin` 角色。

首次部署后,使用默认管理员登录前端 `http://localhost:3000`:
- 邮箱:`admin@admin.com`
- 密码:`adminAdmin123`

> 首次登录后请前往「设置 → 账户」修改默认密码。

---

## 六、Kubernetes 生产部署

### 6.1 清单(`infra/k8s/`)

| 文件 | 资源 | 说明 |
|---|---|---|
| `namespace.yaml` | Namespace `cc` | 隔离命名空间 |
| `configmap-secret.yaml` | ConfigMap / Secret | 非敏感配置 / 敏感凭证(JWT / 主密钥 / LLM Key 走 K8s Secret 或外部 Vault) |
| `postgres.yaml` | StatefulSet + Service | 主从 + 定时备份 CronJob(`pg_dump`);只读副本分担查询 |
| `redis.yaml` | StatefulSet + Service | 哨兵或集群模式;Sentinel 保证高可用 |
| `kafka.yaml` | StatefulSet + Service | 多 broker + 副本因子 ≥2(生产);开发用 KRaft 单节点 |
| `backend.yaml` | Deployment + HPA + PDB | 多副本 + HPA(CPU / 自定义 RPS)+ PDB(`minAvailable`);liveness / readiness 均 `GET /health` |
| `frontend.yaml` | Deployment + Service | Next.js 静态导出或 SSR |
| `ingress.yaml` | Ingress | **WebSocket sticky**:注解按 `tenant_id` 路由哈希,避免滚动更新断连 |

### 6.2 部署步骤

```bash
# 1. 创建命名空间
kubectl apply -f infra/k8s/namespace.yaml

# 2. 创建 Secret(生产推荐外部 KMS / Vault 注入)
kubectl create secret generic cc-secret -n cc \
  --from-literal=JWT_SECRET_KEY='<≥32字符>' \
  --from-literal=MASTER_ENCRYPTION_KEY='<Fernet密钥>' \
  --from-literal=DEEPSEEK_API_KEY='<sk-...>'

# 3. 部署有状态服务(postgres / redis / kafka)
kubectl apply -f infra/k8s/postgres.yaml
kubectl apply -f infra/k8s/redis.yaml
kubectl apply -f infra/k8s/kafka.yaml

# 4. 执行数据库迁移(独立 Job)
kubectl apply -f infra/k8s/migration-job.yaml  # 若无则手动:
kubectl exec -n cc cc-postgres-0 -- \
  psql -U cc cc -c "SELECT 1"  # 确认 PG 就绪

# 5. 部署 backend / frontend
kubectl apply -f infra/k8s/backend.yaml
kubectl apply -f infra/k8s/frontend.yaml

# 6. 部署 Ingress
kubectl apply -f infra/k8s/ingress.yaml

# 7. 查看状态
kubectl get pods -n cc
```

### 6.3 滚动更新与回滚

```bash
# 更新镜像
kubectl set image deployment/cc-backend -n cc backend=cc-backend:<newsha>
kubectl rollout status deployment/cc-backend -n cc

# 回滚
kubectl rollout undo deployment/cc-backend -n cc
```

- PDB 保证滚动更新期间最少可用副本数;
- WS 连接因 sticky 路由在旧 pod 优雅退出后迁移;
- 数据库迁移作为 Job 在滚动更新前执行(`alembic upgrade head`);
- 升级期间交易员 worker 由 supervisor 自愈,断连重连 + 订单对账保证不重复不漏单。

---

## 七、监控与告警

### 7.1 监控栈(`infra/monitoring/`)

| 文件 | 资源 | 说明 |
|---|---|---|
| `prometheus.yaml` | Prometheus | 抓取 backend `/metrics` 与各 exporter |
| `grafana.yaml` | Grafana | 看板可视化 |
| `loki.yaml` | Loki + Promtail | 结构化日志聚合 |
| `alertmanager.yaml` | AlertManager | 告警路由 |
| `alerts.yaml` | PrometheusRule | 告警规则 |
| `dashboards/` | 4 份看板 | system / trading / business / risk |

### 7.2 backend 暴露的指标(`/metrics`)

- HTTP 请求延迟 / 错误率;
- 各 LLM 模型调用量 / token 消耗 / 成功率 / 限流次数(`ai/agents/metrics.py`);
- 订单 / 持仓 / 风控业务指标;
- 基础设施:postgres / redis / kafka exporter 采容器指标。

### 7.3 告警规则

| 告警 | 条件 | 级别 |
|---|---|---|
| 接口错误率 | 5xx 比例 > 1% 持续 2min | P1 |
| 行情延迟 | `MARKET_DATA_STALE_THRESHOLD_SEC` 超时 | P1 |
| LLM 限流 | DeepSeek 限流次数突增 | P2 |
| 风控熔断 | 任一租户熔断触发 | P1 |
| 幽灵持仓 | 巡检发现未追踪持仓 | P2 |
| DB 连接池 | 使用率 > 90% | P2 |

### 7.4 日志检索(Loki)

backend 日志结构化(JSON)输出到 stdout,由 Promtail 采到 Loki。关键检索:

```bash
# 越权告警
{k8s_namespace="cc"} |= "cross_tenant"
# 幽灵持仓
{k8s_namespace="cc"} |= "ghost_patrol"
# 错误
{k8s_namespace="cc"} |= "ERROR"
```

---

## 八、备份与恢复

### 8.1 PostgreSQL 备份

```bash
# 定时备份(CronJob,建议每日全量 + WAL 归档实现点在时间恢复)
kubectl exec cc-postgres-0 -- pg_dump -U cc cc | gzip > pg-$(date +%F).sql.gz

# TimescaleDB 压缩备份(推荐,异机 / 对象存储)
kubectl exec cc-postgres-0 -- pg_dump -U cc cc --format=custom -f /tmp/cc.dump
```

- `kline_records` hypertable 数据量大,可按时间分区单独归档冷数据。

### 8.2 恢复

```bash
# 从 SQL 文本恢复
gunzip -c pg-2026-07-23.sql.gz | kubectl exec -i cc-postgres-0 -- psql -U cc cc

# 从 custom 格式恢复
kubectl cp cc.dump cc-postgres-0:/tmp/cc.dump
kubectl exec cc-postgres-0 -- pg_restore -U cc -d cc /tmp/cc.dump
```

### 8.3 Redis

- `--appendonly yes` 已开(AOF 持久化);定期 `BGSAVE` 生成 RDB 快照。
- 限流 / 缓存数据可丢(可重建);持仓 pub/sub 为瞬态,不依赖持久化。

### 8.4 Kafka

- 行情总线数据为瞬态(消费后即用),无需长期持久;按保留策略自动清理。
- 生产建议 `replication.factor >= 2` + `min.insync.replicas >= 1`。

---

## 九、升级流程

1. **备份**:数据库(`pg_dump`)+ Redis(RDB)。
2. **拉取代码**:`git pull` + 阅读迁移文件确认无破坏性变更。
3. **CI 通过**:lint / test / 安全扫描(dependency-scan / bandit / gitleaks)。
4. **预发环境**:`alembic upgrade head` + 滚动更新 backend,观察 `/metrics` 与日志。
5. **灰度**:按租户路由部分流量到新版本(Ingress 权重),观察交易 / 风控正常。
6. **全量滚动更新**:PDB 保证可用性。
7. **回滚预案**:`kubectl rollout undo` + `alembic downgrade -1`(若迁移不兼容需额外脚本)。

> 升级期间交易员 worker 由 supervisor 自愈,断连重连 + 订单对账保证不重复不漏单。

---

## 十、故障排查

| 现象 | 排查方向 |
|---|---|
| 启动报 `MASTER_ENCRYPTION_KEY` 错 | 生产未设主密钥;生成 Fernet key 填入(见 3.3) |
| 登录 500 | `auth_service` 用 `bypass_rls` 查 email,确认 RLS 旁路函数权限;查日志 |
| 越权 403 频发 | `audit_logs` 查 `security.cross_tenant_denied`;确认 JWT `tid` 与路径租户一致 |
| 下单 400「无 API Key」 | 租户未录入 testnet Key 或 Key 加密解密失败;跑 `ApiKeyAuditor.audit_all_keys` |
| 行情不更新 | `MARKET_DATA_BUS` 配置;`market_data/health.py` 查新鲜度;REST 兜底是否生效 |
| WS 持仓流断 | token 过期(access 30min);Redis pub/sub 连接;uvicorn worker 重启 |
| 限流 429 | `RATE_LIMIT_MAX_REQUESTS` 过低;确认 Redis 滑窗键;Redis 不可用时降级放行 |
| LLM 决策失败 | `DEEPSEEK_API_KEY` 未配;免费模型限流降级;查 `ai/agents/metrics` 限流计数 |
| 飞书机器人不响应 | `FEISHU_APP_*` 凭证缺失(降级跳过);群 webhook 可单独用 |

### 日志检索示例

```bash
# 查越权告警计数
kubectl exec cc-postgres-0 -- psql -U cc cc -c \
  "SELECT action, count(*) FROM audit_logs WHERE action='security.cross_tenant_denied' GROUP BY action;"

# 实时跟踪后端日志
kubectl logs -f deployment/cc-backend -n cc | grep -E "cross_tenant|ghost_patrol|ERROR"
```

---

## 十一、相关文档

- [用户指南](./user-guide.md):功能使用与日常操作
- [插件开发指南](./plugin-development.md):插件系统架构与开发方法
- [策略开发手册](./strategy_development.md):策略插件开发与回测验证
- [运维手册](./operations.md):配置项、监控、备份、故障排查详解
- [架构设计](./architecture.md):系统架构与模块划分
- [API 文档](./api.md):REST / WebSocket 接口定义
- [安全文档](./security.md):安全设计与纵深防御实践
- [飞书使用](./feishu-usage.md):飞书机器人远程控制
- [Telegram 使用](./telegram-usage.md):Telegram 机器人远程控制
