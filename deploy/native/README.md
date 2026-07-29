# QuantFlow 去 Docker 轻量化原生部署(Windows)

目标:删除 Docker Desktop(释放 WSL2 数 GB 内存),改为 Windows 原生进程持久运行。

## 架构对比

| 组件 | Docker 方案(现状) | 原生方案(目标) | 内存对比 |
|------|------|------|------|
| 前端 | Next.js dev(编译峰值 8GB) | `next start` 生产模式 | ~300MB(vs 1-8GB) |
| 后端 | 容器 uvicorn(限额 3GB) | 原生 uvicorn(backend/.venv) | ~1GB(不变) |
| PostgreSQL | timescaledb 容器(512MB) | PostgreSQL 16 原生 + TimescaleDB | ~200MB |
| Redis | redis 容器(限额 2GB) | Memurai 原生服务(maxmemory 1GB) | ~100MB |
| 进程守护 | Docker restart policy | PM2 + 开机自启 | - |
| WSL2/Docker Desktop | 常驻 1-2GB | **删除** | **省 1-2GB** |

## 迁移步骤(按序执行)

```powershell
# 1. 安装原生依赖(PostgreSQL16+TimescaleDB / Memurai / PM2)— 需管理员
.\install-deps.ps1

# 2. 迁移数据库(Docker PG → 原生 PG)
.\migrate-data.ps1

# 3. 构建前端生产产物
cd ..\frontend; pnpm build; cd ..\deploy\native

# 4. 切换到原生运行(停 Docker → PM2 启动 → 验证)
.\switch-to-native.ps1

# 5. 验证全部正常后,设置开机自启
pm2 save
pm2-startup install   # 需先 npm i -g pm2-windows-startup

# 6. 确认无回退需求后,卸载 Docker Desktop 并删除镜像/卷
```

## 回退

Docker 卷在迁移后不删除,随时可 `docker compose up -d` 回退;
确认原生稳定运行一周后再清理 Docker。
