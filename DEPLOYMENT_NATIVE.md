# QuantFlow 原生部署指南（轻量级）

> 本文档介绍如何不使用 Docker，直接在操作系统上部署 QuantFlow。适用于内存有限的环境。

---

## 前置条件

- **Windows 10/11** 或 **Linux (Ubuntu 20.04+/CentOS 8+)**
- **Node.js** >= 18.x（推荐 20.x LTS）
- **pnpm** >= 8.x
- **Python** >= 3.11
- **PostgreSQL** >= 16.x
- **Redis** >= 7.x
- **PM2** >= 7.x（进程管理）
- 至少 2GB 可用内存

---

## ⚡ 一键安装脚本（Windows）

PowerShell 脚本会自动安装所有依赖：

```powershell
powershell -ExecutionPolicy Bypass -File deploy/native/install-deps.ps1
```

脚本会自动完成：
1. 安装 NSSM（Windows 服务管理）
2. 下载并配置 PostgreSQL 16
3. 下载并配置 Redis 7
4. 安装 Node.js 20（如未安装）
5. 安装 PM2 和 pm2-windows-startup
6. 创建必要的目录结构

---

## 手动安装步骤

### 1. 安装 Node.js 和 pnpm

```bash
# Windows
# 下载 Node.js 20 LTS: https://nodejs.org/
npm install -g pnpm

# Linux/Ubuntu
curl -fsSL https://deb.nodesource.com/setup_20.x | sudo -E bash -
sudo apt-get install -y nodejs
npm install -g pnpm
```

### 2. 安装 Python 3.11

```bash
# Windows
# 下载 Python 3.11: https://www.python.org/downloads/
# 安装时勾选 "Add to PATH"

# Linux/Ubuntu
sudo apt-get install -y python3.11 python3.11-venv python3.11-dev
```

### 3. 安装 PostgreSQL 16

```bash
# Windows
# 下载: https://www.postgresql.org/download/windows/
# 安装时记住设置的密码

# Linux/Ubuntu
sudo apt-get install -y postgresql-16 postgresql-client-16
sudo systemctl start postgresql@16-main
sudo systemctl enable postgresql@16-main

# 创建数据库用户
sudo -u postgres psql -c "CREATE USER quantflow WITH PASSWORD 'your_password';"
sudo -u postgres psql -c "CREATE DATABASE quantflow OWNER quantflow;"
sudo -u postgres psql -c "GRANT ALL PRIVILEGES ON DATABASE quantflow TO quantflow;"
```

### 4. 安装 Redis 7

```bash
# Windows (使用 Memurai 或原生 Redis)
# 推荐使用 WSL2 或者:
# 下载 Redis Windows 版本: https://github.com/tporadowski/redis/releases

# Linux/Ubuntu
curl -fsSL https://packages.redis.io/gpg | sudo gpg --dearmor -o /usr/share/keyrings/redis-archive-keyring.gpg
echo "deb [signed-by=/usr/share/keyrings/redis-archive-keyring.gpg] https://packages.redis.io/deb $(lsb_release -cs) main" | sudo tee /etc/apt/sources.list.d/redis.list
sudo apt-get update
sudo apt-get install -y redis-server

# 配置密码
sudo sed -i 's/# requirepass .*/requirepass your_redis_password/' /etc/redis/redis.conf
sudo systemctl restart redis-server
sudo systemctl enable redis-server
```

### 5. 安装 PM2

```bash
npm install -g pm2 pm2-logrotate

# Windows 开机自启
pm2 install pm2-windows-startup
pm2-startup install

# Linux 开机自启
pm2 startup systemd -u $USER --hp $HOME
pm2 save
```

---

## 配置

### 1. 克隆代码

```bash
git clone https://github.com/quantflow/quantflow.git
cd quantflow
```

### 2. 环境变量

```bash
# 根目录环境变量
cp .env.example .env

# 前端环境变量
cp frontend/.env.example frontend/.env.local
```

编辑两个文件，填入实际配置。**必须修改**：

```bash
# .env
SECRET_KEY=your_random_64char_key_here
POSTGRES_PASSWORD=your_db_password
REDIS_PASSWORD=your_redis_password
DATABASE_URL=postgresql+asyncpg://quantflow:your_db_password@localhost:5432/quantflow
DATABASE_SYNC_URL=postgresql://quantflow:your_db_password@localhost:5432/quantflow
REDIS_URL=redis://:your_redis_password@127.0.0.1:6379/0

# frontend/.env.local
NEXT_PUBLIC_API_BASE=http://localhost:8000
BACKEND_URL=http://localhost:8000
AUTH_JWT_SECRET=your_random_64char_key_here
```

### 3. 安装依赖

```bash
# 后端
cd backend
python -m venv .venv
.venv\Scripts\activate      # Linux: source .venv/bin/activate
pip install -r requirements.txt

# 前端
cd ../frontend
pnpm install
```

### 4. 数据库迁移

```bash
cd backend
.venv\Scripts\activate      # Linux: source .venv/bin/activate
python -m alembic upgrade head
```

---

## 启动服务

### 方式一：开发模式（推荐开发）

```bash
# 后端 (终端 1)
cd backend
.venv\Scripts\activate      # Linux: source .venv/bin/activate
uvicorn main:app --host 0.0.0.0 --port 8000 --reload

# 前端 (终端 2)
cd frontend
pnpm dev
```

### 方式二：PM2 生产模式（推荐生产）

```bash
cd backend
.venv\Scripts\activate      # Linux: source .venv/bin/activate

# 启动所有服务
cd ../
pm2 start deploy/native/ecosystem.config.js

# 保存进程列表（重启后恢复）
pm2 save

# 查看状态
pm2 list
pm2 logs
```

ecosystem.config.js 定义了以下服务：

| PM2 进程名 | 服务 | 端口 | 说明 |
|-----------|------|------|------|
| `qf-backend` | FastAPI 后端 | 8000 | API 服务 |
| `qf-frontend` | Next.js 前端 | 3000 | Web 界面 |
| `qf-redis` | Redis 服务 | 6379 | 缓存/消息 |
| `qf-postgres` | PostgreSQL | 5432 | 数据库 |

### 方式三：Windows 服务（NSSM）

```powershell
# 将后端注册为 Windows 服务
nssm install QuantFlowBackend "C:\Users\you\quantflow\backend\.venv\Scripts\python.exe"
nssm set QuantFlowBackend AppParameters "-m uvicorn main:app --host 0.0.0.0 --port 8000 --workers 4"
nssm set QuantFlowBackend AppDirectory "C:\Users\you\quantflow\backend"
nssm set QuantFlowBackend Start SERVICE_AUTO_START
nssm start QuantFlowBackend

# 将前端注册为 Windows 服务
nssm install QuantFlowFrontend "C:\Program Files\nodejs\node.exe"
nssm set QuantFlowFrontend AppParameters "node_modules/.bin/next start -p 3000"
nssm set QuantFlowFrontend AppDirectory "C:\Users\you\quantflow\frontend"
nssm set QuantFlowFrontend Start SERVICE_AUTO_START
nssm start QuantFlowFrontend
```

### 默认登录信息

所有服务启动后（约 30 秒），使用默认管理员账号登录：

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
3. 点击登录按钮
4. 进入 **账户设置 → 修改密码** 设置强密码

> 查看完整首次登录指南和配置步骤，请参考 [README.md#默认管理员账号](README.md)

---

## 内存优化

### 推荐配置（2GB 内存）

```bash
# ecosystem.config.js 中的 worker 配置
# 后端：减少 worker 数量
WORKERS=2 --max-workers 2

# 前端：Node.js 堆内存
--max-old-space-size=1024
```

### 推荐配置（4GB 内存）

```bash
# 后端
WORKERS=4 --max-workers 4

# 前端
--max-old-space-size=2048
```

### 释放内存技巧

```bash
# 清理 Python 缓存
find . -type d -name __pycache__ -exec rm -rf {} +

# 清理 Next.js 缓存
cd frontend && rm -rf .next/cache

# 清理 npm/pnpm 缓存
pnpm store prune
```

---

## 常用命令

### PM2 操作

```bash
# 查看所有服务状态
pm2 list

# 查看日志
pm2 logs qf-backend
pm2 logs qf-frontend
pm2 logs --lines 100

# 停止/重启服务
pm2 stop qf-backend
pm2 restart qf-backend
pm2 restart all

# 监控面板
pm2 monit

# 删除并重新添加
pm2 delete qf-backend
pm2 start deploy/native/ecosystem.config.js --only qf-backend
```

### 数据库

```bash
# 连接数据库
psql -U quantflow -d quantflow -h localhost -p 5432

# 数据库备份
pg_dump -U quantflow quantflow > backup_$(date +%Y%m%d).sql

# 数据库恢复
psql -U quantflow quantflow < backup_20240101.sql
```

### Redis

```bash
# 连接 Redis
redis-cli -a your_redis_password

# 查看状态
redis-cli -a your_redis_password INFO

# 清理缓存
redis-cli -a your_redis_password FLUSHALL
```

---

## Windows 特定问题

### 端口占用

```powershell
# 查找占用端口的进程
netstat -ano | findstr :3000
netstat -ano | findstr :8000

# 结束进程
taskkill /PID <PID> /F
```

### PostgreSQL 服务注册

```powershell
# 未注册为服务时
pg_ctl register -N PostgreSQL -D "C:\Program Files\PostgreSQL\16\data"
net start PostgreSQL
```

### Redis 后台运行

```powershell
# 创建 Redis 配置文件
# 在 redis.conf 中设置：
#   bind 127.0.0.1
#   port 6379
#   requirepass your_password
#   daemonize yes

# 或使用 PM2 管理 Redis
pm2 start "redis-server.exe redis.windows.conf" --name qf-redis
```

---

## 升级

```bash
# 拉取最新代码
git pull origin main

# 重新安装依赖
cd backend && pip install -r requirements.txt
cd ../frontend && pnpm install

# 数据库迁移
cd backend && python -m alembic upgrade head

# 重启服务
pm2 restart all
```

---

## 与 Docker 部署对比

| 特性 | 原生部署 | Docker 部署 |
|-----|---------|------------|
| 内存占用 | ~1.5GB | ~3-4GB |
| 启动速度 | ~10s | ~30s |
| 隔离性 | 共享系统资源 | 完全隔离 |
| 可移植性 | 需逐台配置 | 一次配置到处运行 |
| 调试便利 | 直接访问文件 | 需进入容器 |
| 适合场景 | 个人开发/测试 | 生产环境 |

**选择建议**：
- 个人开发、测试：原生部署（省内存、快启动）
- 多人协作、生产环境：Docker 部署（隔离、可移植）
