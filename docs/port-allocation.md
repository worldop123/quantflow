# 端口分配规划(Port Allocation)

> 本平台所有服务的端口分配、容器内/宿主端口区分、CORS 与跨域 cookie、冲突排查、
> 生产暴露策略的**单一真相源**。任何端口变更须同步本表与「变更检查清单」。
>
> **用户 2026-07-25 强制约束**:前端固定 3000 / 后端固定 8000 / 自建服务用 3001-3005 范围
> (3001-3005 预留给未来自建服务,尚未分配)/ **omniroute 是第三方网关**(`diegosouzapw/omniroute`
> 镜像),**保持镜像默认端口 20128**(容器内=宿主=20128),**不属**「自建服务 3001-3005」范围 /
> 数据层保持标准端口(pg 5432 / redis 6379 / kafka 9092)。
> **端口被占用一律杀死占用进程,严禁换端口规避。**
>
> 配置文件对应:`docker-compose.yml` / `.env.example` / `backend/common/config.py` /
> `backend/Dockerfile` / `frontend/Dockerfile` / `scripts/deploy.ps1` / `scripts/deploy.sh`。

---

## 一、分配原则

1. **容器内端口固定,宿主端口可配**:容器内端口由镜像/框架决定(如 backend 8000、
   frontend 3000、postgres 5432),改动需同步 Dockerfile `EXPOSE` + healthcheck + 启动命令
   三处,风险高收益低,故**固定不调**。宿主端口通过 `${VAR:-default}` 参数化,在 `.env` 覆盖。
2. **一服务一端口**:每个服务占用独立端口,不混用。管理端鉴权用 Next.js middleware 服务端
   验签(见 `frontend/middleware.ts`)**而非**拆独立端口 —— 避免双前端构建/部署复杂度。
3. **内/外网分层**:数据层(postgres/redis/kafka)、AI 网关(omniroute)仅内网可达;
   对外只暴露前端(80/443 经反代),backend 走反代或内网。
4. **健康检查与业务端口同源**:`/health` `/ready` `/metrics` 复用 backend 8000,不另开端口。
5. **出站服务不留本地端口**:SMTP / 飞书 webhook / Telegram 出站消息是主动外连,不占本地端口;
   仅 Telegram/飞书**入站 webhook**(事件订阅)需公网可达,走反代 443。
6. **端口冲突硬约束**:固定端口被占用时,**杀死占用进程**而非换端口(用户 2026-07-25 强制)。
   排查命令见第六节。

---

## 二、全服务端口分配表

### 2.1 核心服务(docker-compose 必起)

| 服务 | 容器内端口 | 宿主端口(默认) | 环境变量 | 用途 | 网络层 | 可否改宿主 |
|---|---|---|---|---|---|---|
| **backend** (FastAPI) | 8000 | 8000 | `BACKEND_PORT` | REST API + WebSocket `/ws` + `/health` + `/ready` + `/metrics` | 内网/反代 | ✅ 宿主可改 |
| **frontend** (Next.js) | 3000 | 3000 | `FRONTEND_PORT` | Web 控制台(用户端 + 管理端同源,鉴权由 middleware 区分) | 对外 80/443 | ✅ 宿主可改 |
| **postgres** (TimescaleDB) | 5432 | 5432 | `POSTGRES_PORT` | 主数据库(含 TimescaleDB hypertable) | 内网 | ✅ 宿主可改 |
| **redis** | 6379 | 6379 | `REDIS_PORT` | 行情总线 / 缓存 / 限流 / pub-sub 持仓推送 | 内网 | ✅ 宿主可改 |
| **kafka** (KRaft 单节点) | 9092 (PLAINTEXT) / 9093 (CONTROLLER) | 9092 | `KAFKA_PORT` | 可选行情总线(默认 redis);**9093 仅容器内**,不映射 | 内网 | ✅ 宿主可改(9092) |
| **omniroute** (免费模型网关) | 20128(镜像固定) | 20128 | `OMNIROUTE_PORT` | OpenAI 兼容网关面板 + `/v1/*`(keyless 开箱即用) | 内网 | ✅ 宿主可改(但不建议,见下) |

> **omniroute 端口特殊说明**:omniroute 是**第三方网关**(`diegosouzapw/omniroute:latest`),
> 容器内端口 20128 由镜像固定监听,**不可改**;宿主端口默认保持 **20128**(与容器内一致,
> 即 `"20128:20128"`)。**omniroute 不属「自建服务 3001-3005」范围**,3001-3005 预留给未来自建服务。
> 容器间通信用服务名 + 容器内端口(`http://omniroute:20128/v1`);宿主访问用 `http://localhost:20128`。

### 2.2 容器内固定端口(改动须同步三处,不建议调)

| 服务 | 容器内端口 | 同步点(改容器端口时必须一起改) |
|---|---|---|
| backend | 8000 | `backend/Dockerfile` `EXPOSE 8000` + `docker-compose.yml` `--port 8000` + `healthcheck` `localhost:8000/health` |
| frontend | 3000 | `frontend/Dockerfile` `EXPOSE 3000` + `PORT=3000` + `docker-compose.yml` 端口映射右侧 `:3000` |
| postgres | 5432 | 镜像默认;`DATABASE_URL` / `DATABASE_SYNC_URL` / `POSTGRES_PORT` 环境变量 |
| redis | 6379 | 镜像默认;`REDIS_URL` |
| kafka | 9092 / 9093 | `KAFKA_CFG_LISTENERS` / `KAFKA_CFG_ADVERTISED_LISTENERS` / `KAFKA_CFG_CONTROLLER_QUORUM_VOTERS` |
| omniroute | 20128 | 镜像默认(不可改);`OMNIROUTE_BASE_URL`(backend 容器间调用地址) |

### 2.3 出站外部服务(不占本地端口)

| 服务 | 端口 | 方向 | 说明 |
|---|---|---|---|
| SMTP(邮件) | 465 (SMTPS) / 587 (STARTTLS) | 出站 | `SMTP_HOST` / `SMTP_PORT` / `SMTP_USE_SSL`;留空 host 跳过 |
| 飞书开放平台 API | 443 | 出站 | `FEISHU_APP_ID`/`SECRET`;调 `open.feishu.cn` |
| 飞书群机器人 webhook | 443 | 出站 | `FEISHU_BOT_WEBHOOK`(用户提供的 incoming webhook URL) |
| Telegram Bot API | 443 | 出站 | `TELEGRAM_BOT_TOKEN`;调 `api.telegram.org` |
| 交易所 REST/WS | 443 | 出站 | CCXT;需 VPN(本地)/ 直连(海外服务器) |
| LLM API(DeepSeek/Qwen/...) | 443 | 出站 | 各 `*_BASE_URL`;DeepSeek 国内可直连 |

### 2.4 入站 webhook(需公网可达,走反代 443)

| 服务 | 路径 | 说明 |
|---|---|---|
| Telegram webhook | `${TELEGRAM_WEBHOOK_URL}`(用户填 HTTPS URL) | 留空则用长轮询(`TELEGRAM_POLL_MODE=true`),无需公网端口 |
| 飞书事件订阅 | `${FEISHU_EVENT_CALLBACK_URL}`(需反代到 backend) | 自建应用事件订阅;留空则机器人不收消息(降级仅群 webhook 推送) |

> **生产推荐**:反代(Nginx/Caddy)把 `https://example.com/bot/telegram/*` → `backend:8000/bot/telegram/*`,
> `https://example.com/bot/feishu/*` → `backend:8000/bot/feishu/*`。backend 不直接暴露公网。

### 2.5 端点路由(backend 8000 上的路径,非独立端口)

| 路径 | 方法 | 用途 |
|---|---|---|
| `/health` | GET | 存活探针(docker healthcheck / K8s liveness) |
| `/ready` | GET | 就绪探针(K8s readiness) |
| `/metrics` | GET | Prometheus 指标(进程 + LLM + 业务 + 行情) |
| `/ws` | WS | WebSocket(持仓实时推送) |
| `/api/auth/*` | — | 认证(登录双写 cookie / refresh / logout 双清) |
| `/api/v1/*` | — | 业务 API(traders / positions / ai / risk / ...) |
| `/api/admin/*` | — | 管理端 API(super_admin 鉴权) |
| `/bot/telegram/*` | — | Telegram webhook 回调(可选) |
| `/bot/feishu/*` | — | 飞书事件订阅回调(可选) |

---

## 三、网络拓扑

```
                        ┌─────────────────────────────────────┐
                        │           公网 / 用户浏览器            │
                        └───────────────┬─────────────────────┘
                                        │ HTTPS (443)
                                        ▼
                        ┌─────────────────────────────────────┐
                        │   反代(Nginx/Caddy/K8s Ingress)     │
                        │   app.example.com → frontend:3000    │
                        │   api.example.com → backend:8000      │
                        │   bot.example.com → backend:8000/bot  │
                        └───┬───────────────┬─────────────┬───┘
                            │               │             │
                  :3000     ▼     :8000     ▼     :443    ▼ (出站)
              ┌──────────────┐  ┌──────────────────┐  ┌────────────┐
              │  frontend    │  │     backend       │──│ 交易所/LLM  │
              │  Next.js 15   │  │     FastAPI       │  │ /飞书/TG   │
              │  (用户+管理端) │  │  + middleware 鉴权 │  └────────────┘
              └──────┬───────┘  └──┬────┬────┬────┬──┘
                     │             │    │    │    │
        :8000 REST   │   :6379     │    │    │    │ :20128(容器内=宿主)
        (NEXT_PUBLIC │  ┌──────────▼─┐  │    │    │  ┌────────────▼───┐
        _API_URL)    │  │   redis     │  │    │    │  │   omniroute    │
                     │  │ 行情总线/缓存 │  │    │    │  │  免费模型网关   │
                     │  │             │  │    │    │  │ (第三方,20128) │
                     │  └─────────────┘  │    │    │  └────────────────┘
                     │                   │    │    │
                     │         :5432     │    │    │   :9092
                     │      ┌────────────▼─┐  │    │  ┌──────────────▼─┐
                     │      │  postgres     │  │    │  │    kafka       │
                     │      │  TimescaleDB  │  │    │  │ (可选行情总线)  │
                     │      └──────────────┘  │    │  └─────────────────┘
                     │                        │    │
                     └──── 内部 docker bridge ──┴────┘
                            (default network)
```

- **开发环境**(本地 `pnpm dev` + `uvicorn`):前端 3000、后端 8000 跨端口,经 Next.js rewrites
  同源代理 `/api/*` 到后端(避免跨域 cookie 问题);CORS 仅作兜底。
- **生产环境**:反代同源后 `SameSite=Lax` 更安全;backend/postgres/redis/kafka/omniroute 仅内网。

---

## 四、环境变量清单(端口相关)

| 变量 | 默认 | 作用 | 文件 |
|---|---|---|---|
| `BACKEND_PORT` | 8000 | backend 宿主端口 | `docker-compose.yml` ports |
| `FRONTEND_PORT` | 3000 | frontend 宿主端口 | `docker-compose.yml` ports |
| `POSTGRES_PORT` | 5432 | postgres 宿主端口 | `docker-compose.yml` ports |
| `REDIS_PORT` | 6379 | redis 宿主端口 | `docker-compose.yml` ports |
| `KAFKA_PORT` | 9092 | kafka PLAINTEXT 宿主端口 | `docker-compose.yml` ports |
| `OMNIROUTE_PORT` | 20128 | omniroute 宿主端口(第三方网关,默认与容器内一致 20128;面板 + `/v1/*`) | `docker-compose.yml` ports |
| `NEXT_PUBLIC_API_URL` | `http://localhost:8000` | 前端构建时内联的后端地址(浏览器侧;实际走 rewrites 同源代理) | `docker-compose.yml` env / `.env.local` |
| `BACKEND_CORS_ORIGINS` | `["http://localhost:3000","http://127.0.0.1:3000"]` | 后端 CORS 白名单(精确匹配前端访问地址) | `backend/common/config.py` |
| `AUTH_JWT_SECRET` | `${SECRET_KEY}` | 前端 middleware 验签密钥(**必须与后端 `SECRET_KEY` 同值**) | `docker-compose.yml` env / `frontend/.env.local` |
| `SMTP_PORT` | 465 | SMTP 端口(SMTPS=465 / STARTTLS=587) | `backend/common/config.py` |

> 容器间通信用服务名(如 `postgres:5432`、`redis:6379`、`kafka:9092`、`omniroute:20128`),
> 走 docker bridge 内网,**不经过宿主端口映射**。宿主端口仅用于本地调试访问。
> 注意:omniroute 容器间通信用 `omniroute:20128`,宿主访问也用 `http://localhost:20128`
> (第三方网关,容器内=宿主=20128,与「自建服务 3001-3005」无关)。

---

## 五、CORS 与跨域 cookie(管理端鉴权关键)

### 5.1 为什么跨域

- **开发**:前端 `pnpm dev` 默认 3000,后端 8000 —— 跨端口即跨域(浏览器同源策略)。
- **docker**:前端宿主 3000,后端宿主 8000 —— 同样跨域。
- **生产**:反代同源(如 `app.example.com` + `api.example.com` 仍跨子域,或全同源)。

### 5.2 跨域 cookie 三要素(缺一不可)

1. **后端 CORS 开 `allow_credentials=True`**:已开(见 `backend/main.py` `CORSMiddleware`)。
2. **后端 `Set-Cookie` 带 `SameSite=None; Secure`**:`.env` 配 `AUTH_COOKIE_SAMESITE=none` +
   `AUTH_COOKIE_SECURE=true`(开发环境 localhost 视为 secure context 例外,可存 secure cookie)。
   - ⚠️ `SameSite=None` 浏览器规范要求必须 `Secure`;否则 cookie 被拒存。
   - 生产反代同源后改 `AUTH_COOKIE_SAMESITE=lax` 更安全(防 CSRF)。
3. **前端 fetch 带 `credentials: "include"`**:`frontend/lib/api.ts` 的 `request()` 已加
   (跨域不带 cookie → Set-Cookie 存不进 → middleware 拿不到 `cc_auth` → 始终 redirect `/login`)。

> **SC-2/solo-003 架构**:实际部署中,前端 Next.js rewrites 把 `/api/*` 代理到后端 8000,
> 使浏览器看到的请求同源(3000),后端 Set-Cookie 经代理落到前端域,middleware 可读 `cc_auth` 验签。
> 此架构下 CORS 仅供直连后端场景兜底。

### 5.3 CORS 白名单须精确匹配

`BACKEND_CORS_ORIGINS` 必须包含前端**实际访问的 origin**(含端口),否则浏览器拒收响应:
- 本地 `pnpm dev`(3000)→ 白名单含 `http://localhost:3000`
- docker 宿主(3000)→ 白名单含 `http://localhost:3000`
- 生产 → 改为实际域名,如 `["https://app.example.com"]`

### 5.4 预检缓存与响应头暴露(QF-P4-4 性能优化)

后端 `CORSMiddleware` 已配置:
- `max_age=600`:预检结果缓存 10 分钟(浏览器默认 5s)。高频 API 调用场景下 OPTIONS 请求数
  从 ~50/min 降到 ~5/min,显著降低跨域延迟。
- `expose_headers`:显式暴露分页(`X-Total-Count` / `X-Page-Size` / `X-Page`)与限流
  (`X-RateLimit-Limit` / `X-RateLimit-Remaining` / `X-RateLimit-Reset`)响应头供前端 JS 读取,
  否则这些自定义响应头在跨域响应中会被浏览器屏蔽(同源无此问题)。

> 前端如需新增读取其他自定义响应头,须同步加入 `expose_headers` 列表。

### 5.5 鉴权 cookie 与 localStorage 双写

| 时机 | localStorage(access/refresh token) | httpOnly cookie(`cc_auth`) |
|---|---|---|
| 登录 `/api/auth/login` | ✅ setTokens | ✅ set_cookie(middleware 验签用) |
| 刷新 `/api/auth/refresh` | ✅ setTokens | ✅ set_cookie(同步,防割裂) |
| 登出 `/api/auth/logout` | ✅ clearTokens(前端) | ✅ delete_cookie(后端) |
| API 调用 | `Authorization: Bearer <token>` 头 | 不参与(前端 JS 读不到) |
| middleware 验签 `/admin/*` | 不参与(SSR 读不到 localStorage) | ✅ 读 cookie + jose 验签 |

---

## 六、端口冲突排查

启动报 `bind: address already in use` 时,**杀死占用进程**(用户 2026-07-25 强制约束:
严禁换端口规避,固定端口被占用一律杀进程)。

### 6.1 Windows(PowerShell)

```powershell
# 查 8000 占用(返回 PID)
netstat -ano | findstr :8000
# 查 PID 对应进程
tasklist /FI "PID eq <PID>"
# 终止(谨慎)
taskkill /PID <PID> /F

# 一次性查全部核心端口
foreach ($p in 8000,3000,20128,5432,6379,9092) {
  $r = netstat -ano | findstr ":$p "
  if ($r) { Write-Host "端口 $p 被占用:" -ForegroundColor Yellow; $r }
}
```

### 6.2 Linux / macOS

```bash
# 查 8000 占用
lsof -i:8000
# 或
ss -tlnp | grep :8000
# 终止
kill -9 <PID>

# 一次性查全部
for p in 8000 3000 20128 5432 6379 9092; do
  echo "=== :$p ==="; lsof -i:$p 2>/dev/null
done
```

### 6.3 常见冲突源

| 端口 | 常见占用 | 处理 |
|---|---|---|
| 3000 | 本地其他 Node 应用 / 旧 Next.js 进程 | 杀冲突进程(`taskkill` / `kill`),不改端口 |
| 20128 | 旧 omniroute 容器 / 其他服务 | `docker compose down` 或杀进程(omniroute 第三方网关默认端口) |
| 5432 | 本地装的 PostgreSQL | 停本地 PG 服务(数据层标准端口不改) |
| 6379 | 本地装的 Redis | 停本地 Redis 服务 |
| 8000 | 旧后端进程 / 本地其他服务 | `taskkill` / `kill` |
| 9092 | 本地 Kafka | 停本地 Kafka |

---

## 七、生产部署端口暴露策略

### 7.1 对外暴露(防火墙 / 安全组放行)

| 端口 | 服务 | 暴露方式 |
|---|---|---|
| 80 / 443 | 反代(Nginx/Caddy/Ingress) | 公网开放;HTTP→HTTPS 重定向 |
| — | frontend | 经反代,不直接公网 |
| — | backend | 经反代(`/api/*` `/ws` `/bot/*`),不直接公网 |

### 7.2 内网 only(防火墙拒绝公网)

| 端口 | 服务 | 理由 |
|---|---|---|
| 5432 | postgres | 数据库绝不对公网 |
| 6379 | redis | 缓存/总线绝不对公网 |
| 9092 | kafka | 消息队列绝不对公网 |
| 20128 | omniroute | 第三方网关,容器内=宿主=20128;网关面板含模型路由配置,不对公网(或加 master key + IP 白名单) |
| 8000 | backend(直连) | 仅反代可达;公网直连会绕过反代的 HTTPS/限流/WAF |

### 7.3 K8s 部署

- `Service` 类型:`ClusterIP`(默认,仅集群内),不逐个映射宿主端口。
- `Ingress` 把 `app.example.com` → `frontend:3000`、`api.example.com` → `backend:8000`。
- `postgres`/`redis`/`kafka`/`omniroute` 用 `ClusterIP` 或 `Headless`(StatefulSet)。
- 见 [deployment.md 第六节](./deployment.md#六kubernetes-生产部署)。

### 7.4 HTTPS 与 cookie 安全

- 生产 `APP_ENV=production` 时,`AUTH_COOKIE_SECURE` 强制 `True`(见 `config.py` validator)。
- 反代须透传 `X-Forwarded-Proto: https`,否则后端误判为 http。
- 全站 HTTPS 后,`AUTH_COOKIE_SAMESITE=lax` 比 `none` 更安全(防 CSRF)。

---

## 八、端口变更检查清单

改某服务端口时,逐项确认(避免「改了一处,其他连不上」):

### 8.1 改 backend 宿主端口(`BACKEND_PORT`)

- [ ] `.env` 改 `BACKEND_PORT=新值`
- [ ] `.env` 改 `NEXT_PUBLIC_API_URL=http://localhost:新值`(前端构建时内联)
- [ ] `.env` 改 `BACKEND_CORS_ORIGINS`(若前端端口也变)
- [ ] `frontend/.env.local` 改 `NEXT_PUBLIC_API_URL`(本地 dev)
- [ ] `docs/deployment.md` 示例命令 `curl http://localhost:新值/health`
- [ ] `README.md` 健康检查地址
- [ ] **不改**容器内 8000(uvicorn `--port` / Dockerfile `EXPOSE` / healthcheck 三处不动)

### 8.2 改 frontend 宿主端口(`FRONTEND_PORT`)

- [ ] `.env` 改 `FRONTEND_PORT=新值`
- [ ] `.env` 改 `BACKEND_CORS_ORIGINS`(加 `http://localhost:新值`)
- [ ] `docs/deployment.md` 前端访问地址
- [ ] **不改**容器内 3000

### 8.3 改数据库端口(`POSTGRES_PORT` / `REDIS_PORT` / `KAFKA_PORT`)

- [ ] `.env` 改宿主端口
- [ ] `.env` 改 `DATABASE_URL` / `DATABASE_SYNC_URL` / `REDIS_URL`(若用宿主地址)
- [ ] ⚠️ 容器间通信仍用服务名 + 容器内端口(`postgres:5432`),**不随宿主端口变**

### 8.4 改 omniroute 宿主端口(`OMNIROUTE_PORT`)

> 默认 20128(与容器内一致,第三方网关默认端口),**不建议修改**;若确需改才走下列清单。

- [ ] `.env` 改 `OMNIROUTE_PORT=新值`
- [ ] **不改** `OMNIROUTE_BASE_URL`(容器间通信仍用 `omniroute:20128`,容器内端口固定)
- [ ] `backend/admin/key_store.py` 的 `apply_url`(宿主面板地址)
- [ ] `backend/ai/agents/free_model_catalog.py` 的 `apply_url`(宿主面板地址)
- [ ] `scripts/deploy.sh` / `deploy.ps1` 面板输出地址
- [ ] **不改**容器内 20128(镜像固定)

### 8.5 改容器内端口(不建议)

- [ ] `Dockerfile` `EXPOSE`
- [ ] `docker-compose.yml` `command` 启动参数(`--port` / `PORT=`)
- [ ] `docker-compose.yml` `healthcheck` URL
- [ ] `docker-compose.yml` 端口映射右侧 `:容器内`
- [ ] 容器间调用地址(`OMNIROUTE_BASE_URL` / `DATABASE_URL` 等)

---

## 九、未来扩展端口预留

自建服务端口范围 **3001-3005**(用户 2026-07-25 强制约束):
- **omniroute 用 20128**(第三方网关 `diegosouzapw/omniroute`,镜像默认端口,
  容器内=宿主=20128),**不属此 3001-3005 范围**
- 3001-3005:全部预留给未来自建服务(尚未分配,递增使用)

监控栈(`infra/monitoring/`,见 deployment.md 第七节)预留(未在 docker-compose 默认起):

| 服务 | 预留端口 | 用途 |
|---|---|---|
| Prometheus | 9090 | 指标抓取与查询 |
| Grafana | 3000(容器内)→ 宿主避让 3000 和 20128,建议 3002 或 9080 | 看板可视化 |
| Loki | 3100 | 日志聚合 |
| AlertManager | 9093 | 告警路由(注意与 kafka controller 9093 冲突,仅容器内不映射则无碍) |

> 监控栈默认不随主 `docker-compose.yml` 启动,单独 `docker compose -f infra/monitoring/monitoring.yml up`。

---

## 十、相关文档

- [deployment.md](./deployment.md):部署手册(含本表的简化版 1.3 节)
- [sc2-admin-middleware-and-port-planning.md](../.trae/documents/sc2-admin-middleware-and-port-planning.md):管理端鉴权 + 本端口规划的设计依据
- `frontend/middleware.ts`:管理端服务端鉴权实现(依赖 `AUTH_JWT_SECRET`)
- `backend/common/config.py`:端口与 cookie 配置的 Python 定义(`Settings` 类)
- `docker-compose.yml`:端口映射与容器间通信的真实定义
