# QuantFlow Docker 部署指南

> 本文档介绍如何使用 Docker Compose 一键部署 QuantFlow 系统。

---

## 前置条件

- [Docker](https://docs.docker.com/engine/install/) 20.10+
- [Docker Compose](https://docs.docker.com/compose/install/) 2.20+
- 至少 4GB 可用内存
- 至少 20GB 可用磁盘空间

---

## 快速开始

### 1. 克隆仓库

```bash
git clone https://github.com/quantflow/quantflow.git
cd quantflow
```

### 2. 配置环境变量

```bash
cp .env.example .env
```

编辑 `.env` 文件，**必须修改以下配置**：

```bash
# 应用密钥（至少 32 字符）
SECRET_KEY=your_random_secret_key_here

# 数据库密码
POSTGRES_PASSWORD=your_strong_db_password
DATABASE_URL=postgresql+asyncpg://quantflow:your_strong_db_password@postgres:5432/quantflow
DATABASE_SYNC_URL=postgresql://quantflow:your_strong_db_password@postgres:5432/quantflow

# Redis 密码
REDIS_PASSWORD=your_redis_password
REDIS_URL=redis://:your_redis_password@redis:6379/0

# 前端 API 地址
NEXT_PUBLIC_API_BASE=http://localhost:8000
```

**可选配置**：
- 交易所 API Key（用于实际交易）
- AI API Key（用于 AI 决策功能）
- IM 机器人配置（飞书/Telegram 通知）

### 3. 启动服务

```bash
# 后台启动所有服务
docker compose up -d

# 查看启动日志
docker compose logs -f
```

启动成功后，访问以下地址：
- **前端**: http://localhost:3000
- **后端 API**: http://localhost:8000
- **API 文档**: http://localhost:8000/docs

### 4. 首次登录

系统启动后，使用默认管理员账号登录：

| 项目 | 值 |
|-----|------|
| **登录地址** | `http://localhost:3000` |
| **邮箱** | `admin@quantflow.local` |
| **密码** | `Admin@123456` |
| **角色** | `super_admin` |

> ⚠️ **请务必在首次登录后立即修改默认密码！**

**登录步骤**：
1. 打开浏览器访问 `http://localhost:3000`
2. 输入邮箱 `admin@quantflow.local` 和密码 `Admin@123456`
3. 点击登录
4. 进入 **账户设置 → 修改密码** 设置强密码

**登录后配置向导**：
- 配置交易所 API Key（后台管理 → 交易所配置）
- 配置 AI 模型 API Key（修改 `.env` 中的 `DEEPSEEK_API_KEY`）
- 配置 IM 机器人通知（飞书/Telegram）

### 5. 验证部署

```bash
# 检查容器状态
docker compose ps

# 健康检查
curl http://localhost:8000/api/v1/health
```

---

## 服务组成

```
                    ┌─────────────┐
                    │   Nginx     │
                    │  (反向代理)  │
                    └──────┬──────┘
                           │
              ┌────────────┼────────────┐
              │            │            │
     ┌────────▼───┐  ┌────▼────┐  ┌───▼────────┐
     │  Frontend  │  │ Backend │  │ PostgreSQL  │
     │  (Next.js) │  │(FastAPI)│  │  (Timescale)│
     └────────────┘  └────┬────┘  └────────────┘
                          │
                   ┌──────▼──────┐
                   │    Redis    │
                   │(Stream/Cache)│
                   └─────────────┘
```

### 容器列表

| 服务 | 镜像 | 端口 | 内存占用 | 说明 |
|-----|------|------|---------|------|
| `nginx` | nginx:alpine | 80 | ~50MB | 反向代理 |
| `frontend` | node:20-alpine | 3000 | ~500MB | Next.js 前端 |
| `backend` | python:3.11-slim | 8000 | ~500MB | FastAPI 后端 |
| `postgres` | timescale/timescaledb | 5432 | ~500MB | PostgreSQL + TimescaleDB |
| `redis` | redis:7-alpine | 6379 | ~100MB | Redis 缓存/消息队列 |

---

## 常用命令

### 服务管理

```bash
# 启动/停止/重启
docker compose up -d          # 启动所有服务
docker compose down            # 停止所有服务
docker compose restart         # 重启所有服务

# 单独操作
docker compose up -d backend   # 只启动后端
docker compose restart frontend # 只重启前端

# 查看日志
docker compose logs -f backend  # 后端日志
docker compose logs -f frontend # 前端日志
docker compose logs -f redis    # Redis 日志
```

### 数据库管理

```bash
# 数据库备份
docker compose exec postgres pg_dump -U quantflow quantflow > backup.sql

# 数据库恢复
cat backup.sql | docker compose exec -T postgres psql -U quantflow quantflow

# 进入 PostgreSQL
docker compose exec -it postgres psql -U quantflow -d quantflow
```

### Redis 管理

```bash
# 进入 Redis CLI
docker compose exec -it redis redis-cli -a $REDIS_PASSWORD

# 查看内存使用
docker compose exec redis redis-cli -a $REDIS_PASSWORD INFO memory
```

### 日志和监控

```bash
# 查看资源使用
docker stats

# 清理未使用镜像
docker image prune -f

# 清理所有未使用资源（谨慎使用）
docker system prune
```

---

## 数据持久化

所有数据通过 Docker Volumes 持久化：

```yaml
volumes:
  postgres_data:    # PostgreSQL 数据
  redis_data:       # Redis 数据
  backend_data:     # 后端上传文件
```

数据存储位置（默认在 Docker 卷中）：
- `quantflow_postgres_data`: 数据库文件
- `quantflow_redis_data`: Redis AOF/RDB 文件

### 手动备份

```bash
# 完整数据备份脚本
#!/bin/bash
BACKUP_DIR="./backups"
DATE=$(date +%Y%m%d_%H%M%S)

# PostgreSQL 备份
docker compose exec -T postgres pg_dump -U quantflow quantflow | gzip > "$BACKUP_DIR/db_$DATE.sql.gz"

# Redis 备份
docker compose exec redis redis-cli -a $REDIS_PASSWORD BGSAVE
docker cp quantflow-redis-1:/data/dump.rdb "$BACKUP_DIR/redis_$DATE.rdb"

echo "Backup completed: $DATE"
```

---

## 性能优化

### 资源限制

在 `docker-compose.yml` 中设置资源限制：

```yaml
backend:
  deploy:
    resources:
      limits:
        memory: 1G
        cpus: '2'
  environment:
    - PYTHONUNBUFFERED=1
    - MAX_WORKERS=4
```

### 生产环境建议

- 至少 4GB 内存（推荐 8GB+）
- SSD 存储（数据库性能关键）
- 使用 HTTPS（配置 Nginx SSL）
- 设置定期备份计划（cron + 备份脚本）
- 配置日志轮转（避免磁盘写满）

---

## 故障排查

### 容器无法启动

```bash
# 查看详细错误日志
docker compose logs --tail 100

# 检查端口占用
netstat -ano | grep 3000
netstat -ano | grep 8000

# 清理并重建
docker compose down -v
docker compose up -d
```

### 数据库连接失败

```bash
# 检查 PostgreSQL 状态
docker compose exec postgres pg_isready -U quantflow

# 重置数据库（⚠️ 会清空所有数据）
docker compose down -v
docker compose up -d postgres
# 等待 30 秒后启动其他服务
docker compose up -d
```

### Redis 连接失败

```bash
# 检查 Redis 状态
docker compose exec redis redis-cli -a $REDIS_PASSWORD PING

# 重置 Redis（⚠️ 会清空缓存数据）
docker compose exec redis redis-cli -a $REDIS_PASSWORD FLUSHALL
```

### 前端页面空白

```bash
# 检查后端 API 是否正常
curl http://localhost:8000/api/v1/health

# 重建前端
docker compose build frontend --no-cache
docker compose up -d frontend
```

---

## 升级

```bash
# 拉取最新代码
git pull origin main

# 重新构建并启动
docker compose build --no-cache
docker compose up -d

# 数据库迁移（如需要）
docker compose exec backend python -m alembic upgrade head
```

---

## 端口映射说明

| 宿主机端口 | 容器端口 | 服务 | 用途 |
|-----------|---------|------|------|
| 80 | 80 | Nginx | 主入口（可映射到外部域名） |
| 3000 | 3000 | Frontend | Next.js 前端开发模式 |
| 8000 | 8000 | Backend | FastAPI 后端（API） |
| 5432 | 5432 | PostgreSQL | 数据库（通常不暴露） |
| 6379 | 6379 | Redis | 缓存（通常不暴露） |

⚠️ **生产环境建议**：不要将 PostgreSQL 和 Redis 端口暴露到公网。
