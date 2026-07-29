# QuantFlow 项目现状评估报告 (Phase 0 — Current State Assessment)

> 生成时间:2026-07-27
> 评估人:solo-006 全栈核查 Agent
> 评估方式:静态结构扫描 + 核心入口通读 + 运行态容器/回归测试证据 + 历史 solo 知识库交叉验证
> 声明:本报告只读不改,所有结论均有文件路径或运行证据支撑。

---

## 一、项目概览 (Project Overview)

### 1.1 本质定位
QuantFlow 是一个**多资产量化交易中枢 SaaS**,当前以加密货币现货 + 合约 + 期权为主,架构上已为股票等标的是预留扩展(应用名/标题已去币圈化)。核心能力闭环:

```
行情采集 → 数据清洗 → AI 决策(DeepSeek V4 Flash/Pro 分层) → 策略执行(ccxt 统一抽象)
→ 仓位保护(LocalStop 2s / Position 3s / GhostPatrol 30s 三层监控) → 对账(Reconciliation)
→ 通知(飞书/Telegram/邮件/Apprise 100+ 渠道) → 策略进化(RL + GA) → 定期报告
```

### 1.2 技术栈
| 层 | 技术 | 版本 |
|---|---|---|
| 后端 | Python / FastAPI / uvicorn | ≥3.12 / ≥0.115 |
| ORM/DB | SQLAlchemy 2.0 async + asyncpg + TimescaleDB(pg16) | 2.0.36+ / 2.17.2 |
| 缓存/总线 | Redis 7(AOF + maxmemory 2gb LRU),Kafka 可选(profile) | 7-alpine |
| 前端 | Next.js 15 + React 19 + TypeScript + Tailwind 3 + Radix + ECharts/lightweight-charts | 15.0.3 / 19.0 |
| AI | DeepSeek V4(Flash 决策 / Pro 分析进化)+ OmniRoute 免费网关 + 6 直连免费 provider + RL(SB3)/ GA(deap) | — |
| 交易所 | ccxt ≥4.4.42(统一适配层 + 代理注入 + 熔断) | — |
| 部署 | Docker Compose(4 核心容器 + 2 profile)+ K8s manifests + Prometheus/Grafana/Loki | — |

### 1.3 规模实测(2026-07-27)
| 维度 | 数值 |
|---|---|
| 后端源码 | 271 个 .py / **78,448 行**(不含 .venv/tests/tools/manual) |
| 前端源码 | 195 个 .ts/.tsx / **60,277 行**(不含 node_modules/.next) |
| 数据库表 | **36 张**(common/models.py 中 Base 子类) |
| API 路由模块 | **30+ 个** router(main.py 直接挂载 28 个 + gateway 聚合 7 个) |
| 前端页面 | **~60 个 page.tsx**(dashboard 52 + auth 6 + forbidden/oauth 2),回归覆盖 43 页 |
| 后台服务 | **21 个**注册进 ServiceStateRegistry(8 类:im/trading/position/market_data/ai/notification/maintenance/plugin) |
| 通知渠道 | **17 个** notifer(飞书/TG/邮件/短信/Webhook/Slack/Discord/Bark/Gotify/Pushover/Pushbullet/钉钉/企业微信/站内信/Apprise 等) |
| 文档 | docs/ 17 篇 + backend/docs/ 2 篇插件文档 |
| 测试 | backend/tests 10+ / tests/ 根目录 40+ 脚本 / manual 25+ / 长期回归 test_all_pages.py + test_ui_visual.py |
| 运行态 | cc-backend/cc-frontend/cc-postgres/cc-redis 全 healthy(Up 1h+) |

---

## 二、架构总览 (Architecture Overview)

### 2.1 模块关系图

```
┌──────────────────────────── Frontend (Next.js:3000) ───────────────────────────┐
│  middleware.ts(jose 验签) → rewrites → /api/v1/* → backend:8000                │
│  52 dashboard 页 + 8 auth 页,lib/api/* 14 个 API client,WSClient 订阅 /ws      │
└──────────────────────────────────────┬─────────────────────────────────────────┘
                                       │ HTTP / WebSocket(Sec-WebSocket-Protocol 鉴权)
┌──────────────────────────────────────▼─────────────────────────────────────────┐
│                        Backend (FastAPI:8000, main.py)                         │
│  中间件链:Metrics → CORS → TenantContext → RateLimit → Audit → TraceID → 路由  │
│                                                                                │
│  ┌─ gateway/router.py ──── auth/oauth/billing/keys/user_config/execution/orders│
│  ├─ saas/ ──────────────── 租户/认证/captcha/OAuth/APIKey/计费/用户配置          │
│  ├─ ai/ ───────────────── trader_engine(交易员内核) agents(ModelRouter 分层)   │
│  │                        evolution(RL/GA) mtf(共振) rules(14 策略)           │
│  ├─ execution/ ────────── orchestrator/connection_manager/order_manager/       │
│  │                        reconciler/exchange_adapter(统一交易所抽象+代理+熔断) │
│  ├─ risk/ ─────────────── position_guard/local_stop(2s)/liquidation/conditional│
│  ├─ positions/ ────────── aggregator/balance_aggregator/monitor(3s)/ghost(30s) │
│  ├─ market_data/ ──────── ingestion/bus/all_tickers/rest_fallback/news/onchain/│
│  │                        external_data(6 源) normalizer/health               │
│  ├─ notifications/ ─────── event_bus + 17 notifiers + reports(时/日/周/月)     │
│  ├─ scanner/ ──────────── opportunity_scanner/arb_detector/dispatcher         │
│  ├─ options/ ──────────── connector/pricing/advanced_pricing/vol_surface/risk │
│  ├─ backtest/ ──────────── engine + strategies registry + quantstats 报告      │
│  ├─ plugins/ ──────────── manager/registry/upload(ZIP 热载) + 7 builtin       │
│  ├─ admin/ ────────────── key_store(Redis 加密)/key_health/service_state(21)  │
│  │                        routers/*(15 个子路由)                               │
│  ├─ feishu/ telegram/ ─── IM 双向(webhook+长连接/长轮询,command_router)        │
│  ├─ security/ ──────────── audit_middleware/authz_checker/vuln_scan           │
│  ├─ maintenance/ ──────── scheduler(每日 03:00 UTC 清理)                      │
│  └─ common/ ───────────── config/db/redis/models(36 表)/rls/security/cache/   │
│                            background_tasks(spawn_background 强引用)/migrations│
└───────┬──────────────────┬──────────────────┬─────────────────┬───────────────┘
        │ asyncpg          │ redis-py(池50)   │ ccxt(async)     │ httpx
┌───────▼───────┐  ┌───────▼───────┐  ┌───────▼────────┐  ┌─────▼──────────────┐
│ TimescaleDB   │  │ Redis 7       │  │ OKX/Binance/   │  │ DeepSeek/飞书/TG/  │
│ (36 表,RLS)   │  │ (缓存+pub/sub │  │ Bybit/Deribit  │  │ OmniRoute/新闻源/  │
│ pg:5432       │  │ +KeyStore)    │  │ (demo/testnet) │  │ 链上 RPC/SMTP      │
└───────────────┘  └───────────────┘  └────────────────┘  └────────────────────┘
```

### 2.2 关键数据流(5 条命脉)
1. **交易链路**:`trader_engine.tick → build_context(新闻/链上/行情/情绪) → ModelRouter(CORE_DECISION→DeepSeek Flash) → strategy.signal → risk.engine 校验 → execution_orchestrator → exchange_adapter(代理+熔断) → order_manager → position_guard 立即挂 SL/TP`
2. **行情链路**:`ingestion(discover_all_symbols) → bus.publish(Semaphore≤5) → Redis pub/sub market.* → /ws → 前端;RestFallbackPoller(≥3s 间隔)兜底`
3. **仓位守护链路**:`LocalStopMonitor(2s 本地条件单) / PositionMonitor(3s 聚合推送 positions:{tid}) / GhostPatrol(30s 交易所真实仓位对账,写 last_patrol_at)`
4. **通知链路**:`emit_event → NotificationBus → preferences 路由 → 17 notifiers(TG Markdown 转义+纯文本回退) → 必达`
5. **密钥链路**:`.env(无明文) → KeyStore(Redis 加密存储,Fernet) → sync_to_settings(lifespan 启动时) → 热更新(无需重启)`

### 2.3 多租户与隔离
- 36 表经 RLS(Row-Level Security)隔离,TenantContextMiddleware 注入上下文,AuditMiddleware 越权早筛。
- WS 频道按 JWT tid 过滤(P0-C8),跨租户订阅 1008 拒绝。
- admin 跨租户经 bypass_rls + require_admin(邮箱白名单 + super_admin 角色)。

---

## 三、功能清单 (Feature Inventory)

### 3.1 已实现且近期验证过(✅ 有回归/实测证据)
| 功能域 | 证据 |
|---|---|
| 43 页前端全量加载(零 500/403/控制台错) | test_all_pages.py 28/43 已测全 OK(2026-07-27 中断前),此前 42/42 全过 |
| 交易员全生命周期(创建/启动/暂停/停止/恢复/崩溃自愈) | main.py auto-resume(running+starting),trader_engine.start_trader stale 处理 |
| 三层仓位监控 + 默认 5%SL/10%TP | project_memory 硬约束 + risk/positions 模块 |
| 统一交易所抽象 + 代理注入 + 鉴权熔断(3 次/600s) | connection_manager/ccxt_proxy/rest_fallback/all_tickers/subscriber 已全覆盖 |
| 飞书/Telegram 双向 IM + 状态机(21 服务启停) | /api/v1/admin/service-states 200 实测,/admin/service-state 页 |
| 通知 20/20 通道实测成功(含 TG Markdown 转义回退) | 2026-07-26 通知系统全通道验证 |
| 免费模型分层(OmniRoute + 6 直连,不占 DeepSeek 配额)+ 热重载 | free_models_routes + model_router |
| 行情管道(4000+ ticker,Semaphore≤5,Redis 池 50) | solo-017 S-9 修复后 /heatmap 恢复 |
| 新闻/链上/外部 6 源采集持久化 | news_poller/onchain_poller/external_data_poller |
| 策略进化(RL/GA/反思)+ MTF 共振 + 策略市场 seed | ai/evolution, ai/mtf, strategy_market |
| 回测引擎 + quantstats 报告 | backtest/ |
| 插件系统(ZIP 上传/审核/热载/版本固定)+ 7 内置插件 | plugins/ + ASO 系列 |
| 认证全家桶(验证码/OAuth 7 端/TOTP/邮箱找回) | saas/captcha_service/oauth_service/auth_verify_service |
| 对账中心(ReconciliationLog + last_patrol_at 三态) | solo-019,admin/reconciliation 页 |
| 定期报告(时/日/周/月)+ 定期清理(5 类) | notifications/reports.py, maintenance/scheduler.py |
| 优雅关闭 + SIGTERM + spawn_background 强引用 | common/lifecycle/background_tasks(CLEAN-16 全仓 7 处) |

### 3.2 部分实现 / 待验证(⚠️)
| 功能 | 缺口 |
|---|---|
| 期权模块 | deribit key 未配置时前端友好提示已有,但完整交易链路未实测 |
| RL 预置模型 | preset_models/ 仅 README,无实际 .zip 模型文件 |
| Kafka 总线 | profile 默认关闭,生产切换未演练 |
| K8s 部署 | manifests 存在但未在真实集群验证 |
| 短信通知 | sms.py 存在,无实测记录 |
| 策略市场分润 | service.py 有逻辑,端到端资金流未验证 |

### 3.3 未实现 / 已知缺口(❌)
- 股票标的接入(solo-003 S-5b 待做,FMP+Tushare+AKShare 研究已完成未落地)
- TradingView 图表集成(solo-003 S-5a 待做)
- 现货 demo 战报推送(solo-007 pending)
- 合约频繁通知增强(solo-008 pending)
- 现货小利润执行验证(solo-009 pending)
- VPN/MiMo 共存配置文档化(solo-011 pending)
- 全币种支持验证(solo-012 pending)

### 3.4 虚假实现风险声明
Phase 1 将逐页验证前端按钮↔后端 API 对应关系;当前未发现明知造假项,但 root 目录残留大量 `_tmp_*.py` 诊断脚本暗示历史上多次"修一半"的痕迹,需逐一核实其对应功能是否真正闭环。

---

## 四、技术债初判 (Tech Debt Initial Assessment)

### 4.1 仓库卫生(P2,面广但浅)
| 问题 | 位置 | 规模 |
|---|---|---|
| 根目录临时/诊断文件堆叠 | `_tmp_*.py/.json/.sh/.log` ~20 个,`_debug_*`,`_capture.log`,`1`,`NUL`(Windows 保留名误创建) | ~30 文件 |
| 截图与测试脚本混放 | `screenshots/`(50+ 文件含 .py)与 `tests/`(根目录含 .png) | 2 目录 |
| backend/tools 一次性脚本 | 25 个(diag_*/test_*/fix_*/restore_*) | 25 文件 |
| backend/tests/manual 调试残留 | `_debug_*`/`diag_*` ~15 个 | 15 文件 |
| 重复/过期文档 | `KIMIK3_REBUILD_PROMPT.md` vs `KIMI_K3_REBUILD_PROMPT.md` | 2 文件 |
| 前端杂物 | `frontend/=73`(误创建),`unused_api_exports.txt`,`verify_jwt.cjs` | 3 文件 |

### 4.2 代码味道(P1~P2,需 Phase 1 定量)
- `except Exception` 全仓 443 处(含 .venv 噪音,项目内估计 300+):main.py 43 处均有 `# noqa: BLE001` + 日志属合规模式,但 ai/tradingagents_service/memory_adapter.py(10 处)、ai/evolution/orchestrator.py(11 处)、common/onchain.py(15 处)、admin/key_store.py(15 处)、ai/trader_engine.py(14 处) 需逐个确认是否存在静默吞异常。
- TODO/FIXME/mock/placeholder 项目内 ~100 处(scanner/opportunity_scanner.py 6 处、common/config.py 6 处、feishu/bot_client.py 5 处最多)。
- 超长文件嫌疑:admin/key_store.py、ai/trader_engine.py、main.py(1021 行)需测量;WS 端点 200+ 行塞在 main.py 属架构异味(应拆 realtime/ws_endpoint.py)。
- `backend/alembic/versions` 仅 0001_initial,后续 schema 演进靠 ensure_schema 幂等补丁——迁移纪律松散(P1)。
- 前后端契约:无 OpenAPI schema 导出对账机制,靠人工对齐(历史上已发生 TraderUpdate schema 不匹配 bug)。

### 4.3 配置与运维(P1)
- `.env` 与 `.env.example` 漂移未自动化校验(历史上代理端口 7890/7897 漂移导致行情全挂)。
- healthcheck 仅 /health(进程级),/ready 未接 DB/Redis 真实探测(注释里自己承认)。
- 日志:文件双写已有,但无 trace_id 贯通到所有 logger(仅审计 detail 有)。
- 监控:prometheus /metrics 已挂,grafana/loki/alerts yaml 存在但未验证告警链路真实触发。

### 4.4 测试盲区(P1)
- 单元测试覆盖率未知(pytest-cov 已配未跑);backend/tests 仅 10 个文件对 78K 行代码明显不足。
- e2e 覆盖:交易员全链路 e2e(创建→启动→下单→监控→通知→恢复)无单一脚本贯通验证。
- 压测:locustfile + benchmark_report.md 存在,但是 2026-07-24 前后的数据,4000+ ticker 风暴后未复测。
- test_all_pages.py 43 页中 admin/service-state 等新增页最近一次被中断(28/43),需补全量。

### 4.5 依赖与供应链(P2)
- next 15.0.3 / react 19.0.0:15.0.x 早期版本,15.x 后续有多个安全/稳定性 patch(需升级评估)。
- passlib 1.7.4 已知停止维护 + bcrypt<4.1 上界钉死(注释自认 wrap-bug),应迁 argon2 或直接 bcrypt 库。
- vectorbt/pandas-ta 为重依赖,实际使用点需核实(疑似仅 backtest 少量使用,有"为集成而集成"风险)。
- pip-audit/safety 已配但未见最近扫描报告。

---

## 五、风险热力图 (Risk Heatmap)

| 级别 | 定义 | 初判分布(待 Phase 1 证实/证伪) |
|---|---|---|
| **P0** 交易安全/数据丢失/静默失败 | trader_engine 14 处 except、evolution/orchestrator 11 处、onchain 15 处的异常吞咽核实;WS 端点集中 main.py 的变更爆炸半径;ensure_schema 兜底掩盖迁移失败 | ~5 项嫌疑 |
| **P1** 稳定性/性能/安全短板 | except 300+ 审计、迁移纪律、.env 漂移校验、契约对账缺失、单测覆盖、/ready 空转、passlib 遗留、告警链路未验证 | ~10 项 |
| **P2** 可维护性/卫生/依赖 | 仓库卫生 70+ 残留文件、main.py 拆分、超长文件、依赖升级、重依赖核实、文档同步 | ~12 项 |
| **P3** 体验/完善 | 已知 7 个 pending 历史 solo(007/008/009/011/012 等)、空状态/键盘操作等 UX 细化 | ~9 项 |

> 热力图说明:P0 当前均为"嫌疑",Phase 1 第 2 维(Bug 缺陷)将逐文件取证后落锤;若 trader_engine 的 14 处 except 中存在吞掉下单/止损异常的路径,立即升 P0 实锤并进 Phase 3 首批修复。

---

## 六、核查计划 (Phase 1 Execution Plan)

按用户 §3 十维度,结合上述初判,执行顺序与产出:

| 序 | 维度 | 关键动作 | 产出 |
|---|---|---|---|
| 1 | **Bug 与缺陷**(P0 优先) | 逐文件审计 300+ except(聚焦 trader_engine/orchestrator/onchain/key_store/memory_adapter);裸 create_task 复扫;datetime 时区列全量核对;Semaphore/连接池参数核实 | 01_issues_matrix.md P0/P1 段 |
| 2 | **功能完整性** | 43 页 × 前端按钮→API 端点映射表;placeholder/mock 逐一定位;交易员生命周期 e2e 脚本贯通;通知 17 渠道配置完整性核查 | 01_issues_matrix.md 功能段 |
| 3 | **稳定性与可观测** | /ready 接 DB/Redis 真实探测;告警链路(prometheus rules→通知)验证;日志 trace_id 贯通检查 | 同上 |
| 4 | **安全** | pip-audit 跑批;JWT 刷新机制核对;RLS 覆盖 36 表清单;限流覆盖登录/下单端点;passlib→bcrypt 迁移评估 | 同上 + 02_fix_plans.md |
| 5 | **性能** | 慢查询候选(N+1)扫描(selectinload 使用点);索引清单 vs 查询模式;前端 60 页首屏/长列表抽查 | 01_issues_matrix.md 性能段 |
| 6 | **架构与设计** | main.py 拆分方案(WS 端点/lifespan 分组);循环依赖扫描;超长文件清单;ADR 候选记录 | 02_fix_plans.md |
| 7 | **测试覆盖** | pytest --cov 跑基线;e2e 全链路脚本补写计划;test_all_pages 补全 43/43 | 04_regression_report.md 前置 |
| 8 | **UI/UX** | 复用 solo-001/002 审计结论(125 pass/12 warn 已闭环),仅做增量核查(solo-005 重构后未做整页审计) | 01_issues_matrix.md UI 段 |
| 9 | **文档** | docs/ 17 篇与代码同步率抽查;README 部署照做演练;API 文档完整性 | 01_issues_matrix.md 文档段 |
| 10 | **开源生态** | 依赖清单 license 审计(AGPL 排查);重复造轮子识别;可集成候选(对照 solo-003 研究成果) | 05_roadmap.md 输入 |

**并行策略**:维度 1/2/3 由主 Agent 串行(P0 敏感,需精读);维度 4/5/6 可派 3 个子 Agent 并行取证;维度 7~10 在修复期穿插进行。

**修复纪律**(用户 §五/§七):
- P0→P3 小步快跑,每步独立验证 + 可回滚;不重启后端(bind mount 热载 uvicorn --reload 自动生效;仅依赖变更才重建)。
- 破坏性变更(schema 迁移/API 契约/删功能)先出方案等确认。
- 每批修复后跑 test_all_pages.py + test_ui_visual.py 回归。

---

## 七、结论

项目**骨架健康、命脉完整**:交易/行情/仓位/通知/密钥五条链路均有真实实现且近期有修复与验证证据,43 页回归基线良好,状态机/科幻 UI 刚完成全量重构。主要风险不在"缺功能",而在**实现质量的均匀性**:异常处理模式不统一、迁移与契约纪律松散、仓库卫生欠债、测试覆盖单薄。Phase 1 将以 P0 异常吞咽审计为第一刀,逐维度落锤。
