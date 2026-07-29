# QuantFlow - 量化交易平台

[![Version](https://img.shields.io/badge/version-1.0.0-blue)](https://github.com/worldop123/quantflow)
[![License](https://img.shields.io/badge/license-MIT-green)](https://github.com/worldop123/quantflow/blob/main/LICENSE)
[![Python](https://img.shields.io/badge/python-3.11+-blue)](https://www.python.org/)
[![Next.js](https://img.shields.io/badge/next.js-15-black)](https://nextjs.org/)
[![PostgreSQL](https://img.shields.io/badge/postgresql-16-blue)](https://www.postgresql.org/)
[![Redis](https://img.shields.io/badge/redis-7-red)](https://redis.io/)
[![Docker](https://img.shields.io/badge/docker-ready-blue)](https://www.docker.com/)
[![PM2](https://img.shields.io/badge/PM2-native-green)](https://pm2.keymetrics.io/)

**QuantFlow** 是一个企业级的量化交易平台，支持多交易所、多策略、AI 驱动的自动化交易系统。

---

## 🔑 默认管理员账号 / Default Admin Account

### 首次登录信息

系统首次启动后，会自动创建一个超级管理员账号：

| 字段 | 值 |
|------|------|
| **邮箱 / Email** | `admin@quantflow.local` |
| **密码 / Password** | `Admin@123456` |
| **角色 / Role** | `super_admin` |
| **权限 / Permissions** | 全部权限（含后台管理） |

### 登录步骤

1. 打开浏览器访问系统地址：`http://localhost:3000`
2. 在登录页面输入邮箱和密码
3. 点击 **"登录 / Sign In"** 按钮
4. 登录成功后立即进入 **"账户设置 / Account"** 修改默认密码

### ⚠️ 安全警告

> **请务必在首次登录后立即修改默认密码！**
> 
> 步骤：点击右上角头像 → 账户设置 → 修改密码
> 
> 建议使用至少 12 位的强密码，包含大小写字母、数字和特殊符号。

### 创建其他管理员

```bash
# 通过 API 创建新管理员（替换 YOUR_TOKEN 为你的 JWT token）
curl -X POST http://localhost:8000/api/v1/auth/register \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer YOUR_TOKEN" \
  -d '{
    "email": "your_email@example.com",
    "password": "YourStrongPassword123!",
    "full_name": "Your Name",
    "role": "admin"
  }'
```

---

## 🌟 功能特性

### 核心功能
- **多交易所聚合**: 统一接入 Binance、OKX、Bybit、Gate、Bitget 等主流交易所
- **AI 智能决策**: 基于 DeepSeek 大模型的交易决策引擎，支持多智能体辩论
- **实时行情推送**: WebSocket 实时行情总线，毫秒级数据更新
- **持仓聚合管理**: 跨交易所持仓统一视图，实时盈亏监控
- **风险管理**: 全局风控规则引擎，止损止盈自动执行
- **回测引擎**: 历史数据回测验证策略有效性

### 系统特性
- **多租户架构**: 完整的 SaaS 多租户隔离（PostgreSQL RLS）
- **服务状态机**: 后台管理实时监控各服务运行状态
- **双向 IM 通知**: 飞书/Lark 和 Telegram 机器人双向通信
- **实时科幻 UI**: 终端风格界面，流畅动效，响应式设计

---

## 📸 界面预览 / Screenshots

### 桌面端 Desktop (1440px)

| 交易终端 Trading | 持仓监控 Positions | 行情看板 Market |
|:---:|:---:|:---:|
| ![Trading](https://raw.githubusercontent.com/worldop123/quantflow/main/docs/screenshots/desktop/trading.png) | ![Positions](https://raw.githubusercontent.com/worldop123/quantflow/main/docs/screenshots/desktop/positions.png) | ![Market](https://raw.githubusercontent.com/worldop123/quantflow/main/docs/screenshots/desktop/market.png) |

| 后台管理 Admin | 服务状态机 Service State | AI 决策 AI Decisions |
|:---:|:---:|:---:|
| ![Admin](https://raw.githubusercontent.com/worldop123/quantflow/main/docs/screenshots/desktop/admin.png) | ![Service State](https://raw.githubusercontent.com/worldop123/quantflow/main/docs/screenshots/desktop/admin_service-state.png) | ![AI Decisions](https://raw.githubusercontent.com/worldop123/quantflow/main/docs/screenshots/desktop/ai_decisions.png) |

| 风险控制 Risk | 进化系统 Evolution | 期权市场 Options |
|:---:|:---:|:---:|
| ![Risk](https://raw.githubusercontent.com/worldop123/quantflow/main/docs/screenshots/desktop/risk.png) | ![Evolution](https://raw.githubusercontent.com/worldop123/quantflow/main/docs/screenshots/desktop/evolution.png) | ![Options](https://raw.githubusercontent.com/worldop123/quantflow/main/docs/screenshots/desktop/options.png) |

### 移动端 Mobile (390px)

| 首页 Home | 持仓 Positions | 交易 Trading |
|:---:|:---:|:---:|
| ![Mobile Home](https://raw.githubusercontent.com/worldop123/quantflow/main/docs/screenshots/mobile/home.png) | ![Mobile Positions](https://raw.githubusercontent.com/worldop123/quantflow/main/docs/screenshots/mobile/positions.png) | ![Mobile Trading](https://raw.githubusercontent.com/worldop123/quantflow/main/docs/screenshots/mobile/trading.png) |

| 后台 Admin | 服务状态 Service State | AI 决策 AI Decisions |
|:---:|:---:|:---:|
| ![Mobile Admin](https://raw.githubusercontent.com/worldop123/quantflow/main/docs/screenshots/mobile/admin.png) | ![Mobile Service State](https://raw.githubusercontent.com/worldop123/quantflow/main/docs/screenshots/mobile/admin_service-state.png) | ![Mobile AI](https://raw.githubusercontent.com/worldop123/quantflow/main/docs/screenshots/mobile/ai_decisions.png) |

更多截图请查看 [docs/screenshots/README.md](https://github.com/worldop123/quantflow/blob/main/docs/screenshots/README.md)

---

## 🏗️ 系统架构

```
┌─────────────────────────────────────────────────────────────┐
│                      客户端 (Browser / Mobile)               │
│                    Next.js 15 (React 19)                     │
│         Tailwind CSS + shadcn/ui + Framer Motion             │
└────────────────────────┬────────────────────────────────────┘
                         │ HTTP REST / WebSocket
┌────────────────────────▼────────────────────────────────────┐
│                    后端 API (FastAPI)                         │
│  ┌──────────┐ ┌──────────┐ ┌──────────┐ ┌──────────────┐    │
│  │ 交易所   │ │ AI 决策   │ │ 风控引擎  │ │  服务状态机   │    │
│  │ 聚合器   │ │ 引擎     │ │          │ │  (StateMachine)│   │
│  └──────────┘ └──────────┘ └──────────┘ └──────────────┘    │
│  ┌──────────┐ ┌──────────┐ ┌──────────┐ ┌──────────────┐    │
│  │ 回测引擎  │ │ 持仓聚合  │ │ IM 通知   │ │  多租户认证   │    │
│  │          │ │ (SWR)    │ │ 飞书/TG  │ │  (JWT+RLS)   │    │
│  └──────────┘ └──────────┘ └──────────┘ └──────────────┘    │
└────┬─────────────┬─────────────┬─────────────┬──────────────┘
     │             │             │             │
┌────▼────┐ ┌──────▼────┐ ┌─────▼─────┐ ┌─────▼──────┐
│PostgreSQL│ │  Redis    │ │  ccxt    │ │ 外部 API   │
│ (Timescale)│ │(流/缓存) │ │(交易所)  │ │(新闻/链上) │
└─────────┘ └───────────┘ └───────────┘ └────────────┘
```

### 技术栈

| 层级 | 技术 | 版本 | 说明 |
|-----|------|------|------|
| 前端框架 | Next.js | 15.x | App Router + Server Components |
| 前端语言 | React + TypeScript | 19.x / 5.x | 函数组件 + Hooks |
| 样式 | Tailwind CSS + shadcn/ui | 3.x | 原子化 CSS + 组件库 |
| 动画 | Framer Motion | 11.x | 实时科幻动效 |
| 后端框架 | FastAPI | 0.115.x | 异步 Web 框架 |
| 后端语言 | Python | 3.11+ | asyncio 异步 |
| 数据库 | PostgreSQL + TimescaleDB | 16.x | 关系型 + 时序扩展 |
| 缓存/消息 | Redis | 7.x | Stream + 分布式缓存 |
| 交易所 SDK | ccxt / ccxt.pro | 4.x | 多交易所统一接口 |
| AI 模型 | DeepSeek V4 / Kimi | - | 多模型支持 |
| 进程管理 | PM2 | 7.x | 原生部署进程管理 |
| 容器化 | Docker + Docker Compose | 24.x | 一键部署 |

---

## 🚀 快速开始

### 方式一：Docker 一键部署（推荐生产）⭐

```bash
# 1. 克隆仓库
git clone https://github.com/worldop123/quantflow.git
cd quantflow

# 2. 配置环境变量
cp .env.example .env
# 编辑 .env，修改 SECRET_KEY、POSTGRES_PASSWORD、REDIS_PASSWORD 等

# 3. 一键启动
docker compose up -d

# 4. 等待就绪（约 30 秒）
docker compose logs -f

# 5. 访问系统
# 前端:   http://localhost:3000
# 后端:   http://localhost:8000
# API文档: http://localhost:8000/docs

# 6. 使用默认管理员账号登录
# 邮箱: admin@quantflow.local
# 密码: Admin@123456
```

👉 详细步骤见 [DEPLOYMENT_DOCKER.md](DEPLOYMENT_DOCKER.md)

### 方式二：原生部署（轻量级，省内存）

```powershell
# 1. 克隆仓库
git clone https://github.com/worldop123/quantflow.git
cd quantflow

# 2. 配置环境变量
cp .env.example .env
cp frontend/.env.example frontend/.env.local
# 编辑两个文件

# 3. 一键安装依赖（PowerShell 管理员运行）
powershell -ExecutionPolicy Bypass -File deploy/native/install-deps.ps1

# 4. 启动所有服务
pm2 start deploy/native/ecosystem.config.js
pm2 save

# 5. 访问系统
# 前端: http://localhost:3000
# 后端: http://localhost:8000
```

👉 详细步骤见 [DEPLOYMENT_NATIVE.md](DEPLOYMENT_NATIVE.md)

### 方式三：开发模式

```bash
# 后端 (终端 1)
cd backend
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt
uvicorn main:app --host 0.0.0.0 --port 8000 --reload

# 前端 (终端 2)
cd frontend
pnpm install
pnpm dev

# 浏览器访问
# http://localhost:3000
# 默认账号: admin@quantflow.local / Admin@123456
```

---

## 📁 项目结构

```
quantflow/
├── backend/                     # FastAPI 后端
│   ├── api/                    # API 路由层
│   │   ├── routes/             # 各功能模块路由
│   │   └── deps.py             # 依赖注入（认证等）
│   ├── core/                   # 核心配置
│   │   ├── config.py           # 全局配置
│   │   ├── database.py         # 数据库连接
│   │   └── security.py         # 安全/JWT
│   ├── services/               # 业务逻辑服务
│   │   ├── market_data/        # 行情数据总线
│   │   ├── positions/          # 持仓聚合(SWR)
│   │   ├── ai/                 # AI 决策引擎
│   │   ├── risk/               # 风控引擎
│   │   └── notifications/      # IM 通知(飞书/TG)
│   ├── models/                 # SQLAlchemy 模型
│   ├── schemas/                # Pydantic Schema
│   ├── admin/                  # 后台管理功能
│   │   └── service_state.py    # 服务状态机
│   └── main.py                 # 应用入口
├── frontend/                   # Next.js 前端
│   ├── src/
│   │   ├── app/                # App Router 页面
│   │   │   ├── page.tsx        # 首页仪表盘
│   │   │   ├── market/         # 行情看板
│   │   │   ├── trading/        # 交易终端
│   │   │   ├── positions/      # 持仓管理
│   │   │   ├── admin/          # 后台管理
│   │   │   └── ...             # 更多页面
│   │   ├── components/         # React 组件
│   │   │   ├── ui/             # 基础 UI 组件 (shadcn)
│   │   │   ├── features/       # 功能组件
│   │   │   │   ├── trading/    # 交易相关
│   │   │   │   ├── position/   # 持仓相关
│   │   │   │   ├── layout/     # 布局组件
│   │   │   │   └── sci-fi/     # 科幻动效组件
│   │   │   └── charts/         # 图表组件
│   │   ├── lib/                # 工具函数
│   │   ├── i18n/               # 国际化 (zh/en)
│   │   └── types/              # TypeScript 类型
│   └── public/                 # 静态资源
├── deploy/
│   ├── docker/                 # Docker 配置
│   └── native/                 # 原生部署配置
│       ├── ecosystem.config.js # PM2 配置
│       └── install-deps.ps1    # 一键安装脚本
├── docs/
│   └── screenshots/            # 全页面截图
│       ├── mobile/             # 移动端截图
│       └── desktop/            # 桌面端截图
├── docker-compose.yml          # Docker Compose 配置
├── .env.example                # 环境变量模板
├── DEPLOYMENT_DOCKER.md        # Docker 部署文档
├── DEPLOYMENT_NATIVE.md        # 原生部署文档
├── MOBILE_UI_KNOWN_ISSUES.md   # 移动端已知问题
├── CONTRIBUTING.md             # 贡献指南
└── LICENSE                     # MIT 许可证
```

---

## 📖 文档导航

| 文档 | 语言 | 说明 |
|-----|------|------|
| [README.md](README.md) | 中/英 | 项目总览（本文件） |
| [DEPLOYMENT_DOCKER.md](DEPLOYMENT_DOCKER.md) | 中/英 | Docker 一键部署指南 |
| [DEPLOYMENT_NATIVE.md](DEPLOYMENT_NATIVE.md) | 中/英 | 原生部署指南（轻量） |
| [MOBILE_UI_KNOWN_ISSUES.md](MOBILE_UI_KNOWN_ISSUES.md) | 中/英 | 移动端已知问题与修复方案 |
| [CONTRIBUTING.md](CONTRIBUTING.md) | 中/英 | 开发者贡献指南 |
| [docs/screenshots/README.md](docs/screenshots/README.md) | 中/英 | 全部页面截图浏览 |
| [LICENSE](LICENSE) | - | MIT 开源许可证 |

---

## 🔑 默认账号信息

首次部署后系统自动创建以下账号：

| 项目 | 值 |
|-----|------|
| **登录地址** | `http://localhost:3000` |
| **邮箱** | `admin@quantflow.local` |
| **密码** | `Admin@123456` |
| **角色** | `super_admin`（超级管理员） |
| **权限** | 全部权限，包括后台管理 |

### 登录后必做

1. **立即修改密码**：账户设置 → 修改密码
2. **配置交易所 API**：后台管理 → 交易所配置
3. **配置 AI 模型**：环境变量 `DEEPSEEK_API_KEY`
4. **配置 IM 通知**：飞书/Telegram 机器人

### 创建新用户

```bash
# 注册新用户
POST /api/v1/auth/register
{
  "email": "user@example.com",
  "password": "StrongPass123!",
  "full_name": "User Name"
}
```

---

## 📱 移动端支持

QuantFlow 提供完整的移动端支持：

- ✅ **响应式布局**: 适配 iPhone SE (375px) 到 Pro Max (430px)
- ✅ **底部导航**: 1×4 紧凑网格，触摸友好
- ✅ **单列表格**: 避免双列挤压
- ✅ **安全区域**: 支持刘海屏/灵动岛
- ✅ **触摸目标**: ≥44×44px (Apple HIG 标准)

⚠️ **已知移动端问题**: 请查看 [MOBILE_UI_KNOWN_ISSUES.md](MOBILE_UI_KNOWN_ISSUES.md)

---

## 🌍 国际化

- 🇨🇳 **中文** - 简体中文
- 🇺🇸 **English** - 英文

界面右上角可切换语言。

---

## 📄 许可证

本项目基于 [MIT License](LICENSE) 开源。

---

## 🤝 致谢

- [DeepSeek](https://www.deepseek.com/) - AI 模型
- [ccxt](https://github.com/ccxt/ccxt) - 交易所 SDK
- [shadcn/ui](https://ui.shadcn.com/) - UI 组件
- [Next.js](https://nextjs.org/) - 前端框架
- [FastAPI](https://fastapi.tiangolo.com/) - 后端框架
- [TimescaleDB](https://www.timescale.com/) - 时序数据库

---

## ⚠️ 免责声明

**加密货币交易存在极高风险，可能导致全部资金损失。**

本项目仅供学习和研究用途。作者和贡献者不对任何交易损失承担责任。请在充分了解风险的前提下使用本系统。

> Cryptocurrency trading involves extremely high risk and may result in the loss of all funds. This project is for educational and research purposes only. The authors and contributors are not responsible for any trading losses.
