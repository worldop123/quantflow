# Changelog

本项目所有显著变更均记录于此文件。格式遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/),
版本号遵循 [Semantic Versioning](https://semver.org/lang/zh-CN/)。

每次迭代变更需同步三处:`config.py app_version` / `frontend/package.json version` / `sidebar 版本号`。

---

## [0.3.0] — 2026-07-28

### 前端全量重构:设计系统 v2 "Mission Control"(solo-20260728-001)
- **设计系统**:新增 `components/terminal/` 统一组件族(PageShell / Section / KpiStrip 一体指标带 / DataTable / LiveBadge / AnimatedNumber / Price / EmptyState),替代 dashboard/*+sci-fi/* 双族割裂;`globals.css` token 升级(新增 surface-1/2/3 三级表面层级制造视觉层次、muted-foreground 56%→65% 达 WCAG AA 对比度、border 17%→21% 区域分隔可见)
- **43+ 页面全部重写**:G1 交易核心 8 页 / G2 行情分析 9 页 / G3 策略与 AI 5 页 / G4 账户 9 页 / G5 管理后台 13 页 / G6 开发者 7 页,全部基于设计系统 v2 重建;布局骨架(sidebar/topbar/bottom-nav/(dashboard)/layout)同步重构
- **服务状态机**:`/admin/service-state` 重设计,飞书/Telegram 双向 IM 机器人启停状态可视化监控与设置,覆盖 19 运行/21 总服务;修复后端 `service_state.py` 读错属性名导致详情串显示"间隔 Nones"/"并发 None"(改读 `_push_interval`,轮询器改报轮询间隔+任务数)
- **实时动效(科幻感靠动效非颜色)**:价格变动 flash、数字滚动 AnimatedNumber、行情 TickerTape 无缝滚动、LIVE 呼吸状态灯、骨架 shimmer、监控面板 scan-line;分区克制使用(实时页 flash/LIVE/ticker,氛围区才用数据流)
- **响应式**:桌面 43+ 页 + 移动端 390px 51 页全量回归 PASS;删除旧全局规则"小屏 grid 强制 2 列"(误伤响应式类导致 /market K线盘口 390px 被压 2 列);移动端表单/数据网格一律单列;LiveBadge 加 whitespace-nowrap 防换行
- **顺带修复**:evolution 页 i18n 缺失 4 key(kpiTotal/kpiSucceeded/kpiRunning/kpiApproved,zh+en);回测 /history 500(BacktestHistoryItem.id UUID→str 前置校验器);/market K线日期解析(带时区 open_time 再拼 "Z" 致 NaN 全量过滤)与 WS 订阅(改订频道族前缀);ws.ts Windows+VPN 下 localhost 优先解析 ::1 改 127.0.0.1;登录页遗留"加密货币交易平台"文案改多资产定位
- **死代码清理**:删除零引用组件 sci-fi 族 9 个(GlowCard/HolographicPanel/DataStream/StatusGrid/ParticleBg/live-value/Sparkline/MetricCard/TerminalPanel)+ dashboard 族 4 个(stat-card/page-header/coming-soon/data-source-badge),sci-fi 仅保留 TickerTape/EmptyState 两个仍被消费组件,全仓 import 扫描实证零引用
- **版本同步**:`config.py app_version` / `frontend/package.json version` / `sidebar 版本号` 三处 0.2.0 → 0.3.0

### 文档体系完善(QF-P4-2)
- 建立 5 份核心文档,形成完整文档体系:
  - **README.md** 重写:项目简介(12 核心特性)+ 技术栈表 + 一键 / 手动 / Docker 三种启动方式 + 默认管理员 + 端口分配表 + 访问入口表 + 完整目录结构 + 文档导航 + 常用命令
  - **CONTRIBUTING.md** 新建:开发环境搭建(前置依赖 + 一键 / 手动启动)+ 默认管理员 + 端口分配 + 后端 / 前端代码规范(ruff / mypy / eslint / tsc / vitest)+ Conventional Commits 提交规范 + 测试命令(单测 / 浏览器全量)+ PR 流程(分支策略 + 提交清单 + Review 要点)
  - **LICENSE** 新建:MIT 许可证(2026 QuantFlow)
  - **docs/api-reference.md** 新建:后端 API 端点完整清单(从 `backend/main.py` 与各模块 `routes.py` 静态提取,按 19 模块分组 + WebSocket 频道附录 + 通用约定:鉴权 / 租户上下文 / 限流 / 分页 / Trace ID / CORS)
  - **CHANGELOG.md** 补充本次条目

### 约束
- QF-P4-2 仅创建 / 修改文档,未触及任何代码文件;文档内容全部从代码静态提取,无编造
- 默认管理员凭据:`xloin888@163.com` / `QuantFlow2026!`(super_admin)
- 端口对齐 SC-15 约束:前端 3000 / 后端 8000 / omniroute 宿主 3001 / pg 5432 / redis 6379

---

## [0.2.0] — 2026-07-25

### 品牌与版本
- 品牌统一为 **QuantFlow**(原 Crypto AI Trading SaaS),副标题"综合量化交易 + 多资产"
  - `config.py` 新增 `app_version` / `app_tagline` 字段,后端 FastAPI title/version/description 改读 settings
  - 前端 `layout.tsx` metadata 更新为"QuantFlow — 综合量化交易 + 多资产控制台"
  - sidebar 品牌区副标题改用 i18n `topbar.brand`(locale-aware),版本号 v0.1.0 → v0.2.0
  - `package.json` version 0.1.0 → 0.2.0
- 新增 `CHANGELOG.md` 建立版本管理规范

### 配置补全(QF-P3-4)
- `.env.example` 补全 40+ 字段,全部与 `config.py` Settings 一一对齐
  - 取消注释 RL_PRESET_*(6)/GA_DEFAULT_*+GA_PROMOTE_*(12)/DEFAULT_*_TIMEFRAME(2)
  - 新增 MARKET_DATA_* 采集管道 6 项 + 修正 POLL_INTERVAL_SEC 默认值 1.0→3.0
  - 新增 GI-1 开源项目集成配置 13 项(supported_exchanges/timeframes/backtest_default_*/rsi_default_*/vectorbt/pandas_ta/options_pricing/symbols_cache_ttl)
  - 新增 GI-2 回测扩展 6 项 + SC-12 用量追踪 2 项

### i18n 国际化(QF-P1-8)
- 全工程硬编码中文迁移到 `messages/zh.json` + `en.json`
  - 5 文件迁移(mtf/settings/trader-form/options/notifications)+ 18 新 i18n key
  - 补全 8 个后端 PluginType key(risk_rule/data_source/notifier/data_cleaner/indicator/backtest_engine/theme/ui_component)
  - 修复 /plugins 页 22 个 MISSING_MESSAGE 运行时错误

### 浏览器测试
- 33 页全量浏览器测试零控制台错误 / 零网络错误 / 零前后端缺口

---

## [0.1.0] — 2026-07-24

### 初始版本
- 主体建设 M1-M8 完成(34 Task 100%)
- 终验 + 部署就绪(9 Task 100%)
- GitHub 开源项目集成 GI-1 ~ GI-4(4 阶段完成)
- 系统默认内容补充 SD-1 ~ SD-10
- Docker 一键部署 + 全量浏览器测试(SC-14 27 页 + 16 交互)
- 紧急修复与部署验证 EMR-1 ~ EMR-7
- 代码清理与 Bug 修复 CLEAN-1 ~ CLEAN-5
- QuantFlow 综合重建 P0 紧急修复(QF-P0-1 ~ QF-P0-5)
- QuantFlow 综合重建 P1 核心功能(QF-P1-1 ~ QF-P1-9:控制台面板/缺失页面/交易终端/余额总览/自定义模型/KeyStore Redis/默认配置/i18n/设置响应)
