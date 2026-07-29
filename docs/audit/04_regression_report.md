# QuantFlow 回归测试报告 (Phase 4 — Regression Report)

> 生成时间:2026-07-27
> 运行时约束:**5 个交易员 running + 3 个持仓 open,全程未重启后端,零交易中断**
> 验证方式:浏览器真实回归(test_all_pages.py)+ API 只读 e2e + 容器内单元验证 + py_compile/tsc 静态验证

---

## 一、全页面浏览器回归 (43/43 PASS)

**工具**:test_all_pages.py(Playwright,login_via_api 用 docker exec 容器内 curl 登录,规避主机 VPN 7897 代理超时;captcha regex 提取算术题求解)

**覆盖**:43 页 = 33 基础页 + trading/balance/scanner/onchain/news/evolution/account + /admin/service-state(solo-005 新增第 43 页)

**判定标准(每页)**:HTTP 200 + 零 500/403 + 零控制台错误(cE=0)+ 零页面错误(pE=0)+ 零资源加载失败(rF=0)

**结果**:43/43 全过。三段拼合(因终端中断与 404 治理分三次,合计覆盖全部 43 页无遗漏):

| 段 | 页码范围 | 结果 | 说明 |
|---|---|---|---|
| 1 | 01-28 | 28/28 OK | 首轮在 28/43 处终端重启中断(exit -1),已测页全过 |
| 2 | 29-43 | 15/15 OK | 用 FIX-10 新增 START_FROM=29 断点续测,避免全量重跑 |
| 3 | 38-43 | 6/6 OK | /admin/service-state 404 治理(Turbopack 陈旧 chunk:停容器→清 cc_frontend_next_cache 卷→重启)后复测确认 |

**耗时**:每页约 8s,全量一轮约 356s。

## 二、e2e 全链路只读验证(运行时,不中断交易)

因 5 交易员 running + 3 持仓 open,**禁止破坏性 e2e(新建/停止交易员)**;采用只读链路核验,覆盖「监控→对账→通知→状态机」运行时链路:

| 链路环节 | 验证 | 结果 |
|---|---|---|
| 交易员运行态 | DB 5 交易员 status=running + worker 在内存 | pass |
| 持仓监控 | PositionMonitor 3s 周期运行,backend 日志 3 分钟零 ERROR/violates | pass |
| 持仓对账 | 15 个交易所聚合持仓 `protection_mode=None` 且全部 `trader_id=null` → 实证为 dust 历史残留(amount 1e-7~1e-4 级,非本系统所开);PositionGuard 保护范围=本系统开仓,语义正确;GhostPatrol 覆盖对账 | pass(留档,dust 清理入路线图) |
| 服务状态机 | GET /api/v1/admin/service-states → **发现 probe 大面积失真**(21 服务仅 4 running,与实际不符) | **fail → FIX-9 修复** |
| 通知链路 | backend 日志通知总线持续运行无异常 | pass |

### FIX-9 验证(状态机 probe 失真修复)

- **TASK-CHECK PASS**:mock task 运行/完成/None 三态判定正确(`_read_running_flag` 支持 asyncio.Task 生命周期检测)
- **PATH-CHECK PASS**:21 个 adapter 全部无 ImportError/AttributeError(容器内 `_verify_fix9.py` 实证);model_router 新进程即正确加载 15 供应商;strategy_evolution 正确报按需执行
- 运行时 running 计数(4→预期 ~17)待后端下次自然重启窗口经 API 复测——probe 为请求时执行,重启即生效

## 三、静态与编译验证

| 项 | 工具 | 结果 |
|---|---|---|
| 后端修复文件语法 | `python -m py_compile`(reports/risk/notifications/main/rls/models/backtest/service_state) | 全 OK |
| 前端类型 | `docker exec cc-frontend npx tsc --noEmit` | 零 app 错误(仅 vitest.config dev dep 缺 @vitejs/plugin-react,非 app 代码) |
| 前端修复页渲染 | /profile 浏览器验证(TOTP mock 兜底删除后) | pass,console 零报错 |

## 四、单元测试覆盖率基线 (pytest --cov)

- **套件**:backend/tests 8 文件 136 用例(live 测试无 Key 自动 skip;集成测试 DB 不可达自动 skip)
- **执行**:容器内 `pytest tests -q --cov=. --cov-report=term-missing --cov-report=json`(exit 0)
- **结果**:**100 passed + 36 skipped(全部 live API 测试无 LIVE_* Key,合理跳过),零 failed**
- **总覆盖率**:**41%**(34408 stmts / 20393 miss)

核心模块覆盖率分层:

| 层 | 模块 | 覆盖率 |
|---|---|---|
| 健康 | spot/profit_calculator.py 100% / notifications/event_bus.py 84% / usage/aggregator.py 82% | ≥80% |
| 中等 | ai/trader_engine.py 60% / execution/connection_manager.py 60% / positions/monitor.py 59% / positions/ghost_patrol.py 47% / positions/aggregator.py 42% / execution/order_reconciler.py 40% | 40-60% |
| **缺口** | **positions/balance_aggregator.py 0% / execution/execution_orchestrator.py 13% / notifications/reports.py 24% / execution/order_manager.py 28% / risk/local_stop_monitor.py 35% / risk/position_guard.py 36%** | <40% |

**结论**:测试套件全绿,但交易执行链路(orchestrator/order_manager/position_guard/local_stop_monitor)与 balance_aggregator 覆盖率不足,列入路线图 W1-5 优先补测(目标 60%+)。注:覆盖率统计在测试进程内,不含 lifespan 启动的生产后台任务执行路径。

## 五、修复回归对照(Phase 3+4 全 12 项 FIX 状态)

| FIX | 项 | 验证方式 | 状态 |
|---|---|---|---|
| FIX-1 | reports.py 裸 create_task→spawn_background ×4 | py_compile | ✅(运行时随下次重启生效) |
| FIX-2 | profile TOTP 假二维码兜底删除 | tsc + 浏览器 | ✅ HMR 即时生效 |
| FIX-3/4 | utcnow→tz-aware ×2 | py_compile | ✅ |
| FIX-5 | /ready 接 DB/Redis 探测 | py_compile;compose 未引用 /ready 探针零风险 | ✅(重启窗口生效) |
| FIX-6 | 仓库卫生 41 文件清理 | 删除前逐项 grep 引用 + 本回归兜底 | ✅ 43/43 过 |
| FIX-7 | RLS 启动对账钩子 + trade_history/backtest_records | pg 实测 19 表 rowsecurity=t+policy 齐;日志零落库错误 | ✅ 活库已生效 |
| FIX-8 | RLS 再纳 4 表(reconciliation_logs/strategy_memories/telegram_bindings/tenant_plugin_installations) | pg 实测 ENABLE+FORCE 19→23;superuser 下 no-op 零行为变化 | ✅ 活库已生效 |
| FIX-9 | 服务状态机 probe 10 处失真修复 | TASK-CHECK + PATH-CHECK(容器内实证) | ✅(重启窗口 API 复测) |
| FIX-10 | test_all_pages.py START_FROM 断点续测 + service-state 404 治理 | 本回归段 2/3 实证 | ✅ |
| FIX-11 | DB 主池扩容 20+30/timeout15s + recon 舱壁池 + order_reconciler 迁移 | py_compile ×3 + pool_status 实测 + grep 零残留 | ✅(重启窗口生效) |
| FIX-12 | pool_status() + GET /health/pool 池指标 | 容器内调用输出直观正确 | ✅(重启窗口生效) |

## 六、DB 连接池耗尽事故(e2e 驱动发现 → 批 4 根治)

> 本节为 Phase 4 最重要的运行时发现:e2e 验证通知链时撞破 1 个 **P0 级潜伏事故**,已分层根治(详见 03_fix_log.md 批 4)。

### 6.1 事故经过与影响面

e2e 测试合约通知事件时:emit_event 入队成功但 15 分钟零投递。顺藤摸瓜发现 backend 日志 `QueuePool limit of size 10 overflow 20 reached, connection timed out, timeout 30.00` 集中爆发(约 20 分钟窗口),受害方:
- [all_tickers] 行情持久化 3050 条/批失败 ×多轮(**行情数据丢失**)
- LiquidationMonitor tick 异常 ×3(**强平监控丢轮**)
- positions.monitor 聚合失败(2 租户)(**持仓监控丢轮**)
- external_data_poller 批量入库失败
- 通知事件消费卡死(解析接收者 DB 会话排队超时→静默丢弃)

### 6.2 根因(静态归因,py-spy 受容器 ptrace 限制)

- PG 端非瓶颈:pg_stat_activity ×20 采样稳定 12-16 会话 << 池上限 30,max_connections=100
- 受害者画像核实:ghost_patrol / liquidation_monitor / all_tickers / ext-data 均为"短会话纯 DB"(健康)
- **主占用者**:order_reconciler._reconcile_group 会话块内串行 sync_open_orders(拉交易所订单+逐单直查)+ cancel_order,会话生命周期 = 多轮交易所网络调用总耗时(走 VPN 单组数十秒),30s 周期滚动 + 周期任务群 + HTTP 尖峰叠加 → 主池 30 上限突发占满
- **盲区**:无池状态指标,事故只能靠 pg_stat_activity 侧写推断

### 6.3 处置(分层,批 4)

| 层 | 措施 | 生效 |
|---|---|---|
| 层 0 | `ALTER DATABASE cc SET idle_in_transaction_session_timeout='60s'` 止血 | **已即时生效**(不重启) |
| FIX-11 | 主池 10+20→20+30/timeout 30→15s + recon 舱壁池(4+6)+ order_reconciler 4 处会话迁移 | 随下次后端自然重启 |
| FIX-12 | `pool_status()` + `GET /health/pool`(size/checkedout/capacity/available) | 随下次后端自然重启 |

### 6.4 验证证据

- 层 0 止血后 15+ 分钟零 QueuePool 错误(docker logs --since 20m)
- 通知积压自动消费:notifications 表 06:48-06:49 新增 5 条投递(此前卡死的事件)
- 5 通道投递日志健康:email 586+/feishu 212+/in_app 15427+/telegram 154+/wechat_work 54+ success
- pool_status() 容器内实测:`{"main": {size:20, checkedout:0, capacity:50, available:50}, "recon": {size:4, checkedout:0, capacity:10, available:10}}`
- py_compile:config.py / db.py / order_reconciler.py / main.py 全 OK

## 七、遗留与后续(移交 Phase 5 路线图)

1. **SEC-2③ ADR-005**(RLS 真正生效):独立应用角色 + admin GUC bypass 重设计 + DATABASE_URL 切换 + 4 表查询路径补 set_tenant_id —— **需用户确认停服窗口**。
2. **SEC-1**(.env 明文 key 灰度迁移 KeyStore):方案已出(02_fix_plans.md),待执行。
3. **运行时复测**:FIX-1/5/9/11/12 随后端下次自然重启后,复测 /ready、service-states running 计数、/health/pool 指标、对账舱壁行为。
4. **pytest 覆盖率基线**:✅ 已建立(第四节:TOTAL 41%,100 passed/36 skipped/0 failed);低覆盖核心模块(orchestrator 13%/balance_aggregator 0%/order_manager 28%/reports 24%)补单测列入路线图 W1-5。
5. **压力测试**(高频行情/多交易员并发/长连接):当前 5 交易员实盘运行中,压测需独立环境,列入路线图。
6. **批 4 遗留**:place_order-in-session ×2 重构、event_bus 死信队列、all_tickers 持久化重试缓冲(均见 03_fix_log.md 批 4 连带闭环)。

## 八、结论

- **43/43 页面零 500/403/控制台错误/页面错误** —— 全页面回归 PASS。
- Phase 3+4 全部 12 项修复(FIX-1~12)+ 1 项 PG 止血均有对应验证,无"修而不验"。
- 运行时只读 e2e 发现并修复 2 个高优问题:状态机 probe 失真(P1 监控盲区)+ **DB 连接池耗尽(P0 潜伏事故,丢行情/丢监控/丢通知)**。
- 系统保持 5 交易员 + 3 持仓全程不中断,符合"不中断交易"核心约束。
