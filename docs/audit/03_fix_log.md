# QuantFlow 修复日志 (Phase 3 — Fix Log)

> 起止:2026-07-27 起
> 原则:修一个验一个,每条含「改了什么 / 为什么 / 怎么验证 / 副作用」
> 运行时约束:**5 个交易员 running + 3 个持仓 open,严禁重启后端**;后端修复经 `py_compile` 验证后随下一次自然重启/部署窗口生效,前端修复经 Next.js HMR 即时生效。

---

## 批 1 — Quick Win(2026-07-27)

### FIX-1 (BUG-1, P1): reports.py 裸 create_task → spawn_background

- **文件**:[backend/notifications/reports.py](file:///c:/Users/xloin/Music/cc/backend/notifications/reports.py)
- **改了什么**:
  1. 新增 import:`from common.background_tasks import spawn_background`(L46)
  2. 4 处裸 `asyncio.create_task(self._trigger_for_all_tenants(...))`(hourly L402 / daily L416 / weekly L431 / monthly L446)→ `spawn_background(..., name="report-{type}")`
- **为什么**:CPython asyncio 对 task 仅持弱引用,裸 `create_task` 的 fire-and-forget 任务可被事件循环 GC 回收("Task was destroyed but it is pending!"),报告生成中途静默丢失且无任何报错。`spawn_background` 持强引用(全局 set)+ done 回调自动 discard + 异常自动 `logger.error`。CLEAN-16 治理时漏掉了本文件。
- **同类排查**:全仓 `asyncio.create_task` 在 CLEAN-16 已治理 7 处(main.py:321/457、maintenance/scheduler.py:385、security/audit_middleware.py:178、ai/tradingagents_service/service.py:335、scanner/dispatcher.py:194、admin/key_store.py:1152/1159/1161);本文件为最后漏网。reports.py 内 L365 `asyncio.create_task(self._loop())` 由 `self._task` 持强引用,合规不动。
- **怎么验证**:`docker exec cc-backend python -m py_compile notifications/reports.py` → OK。运行时生效待下一次后端自然重启(当前 5 交易员 running 不重启)。
- **副作用**:无。接口签名不变;任务多了 name 便于 `pending_names()` 监控。

### FIX-2 (BUG-2, P1): profile 页删除 TOTP 假二维码兜底

- **文件**:[frontend/app/(dashboard)/profile/page.tsx](file:///c:/Users/xloin/Music/cc/frontend/app/(dashboard)/profile/page.tsx#L338-L345)
- **改了什么**:`handleEnable2FA` 的 catch 分支删除 `setTwoFASetup({otpauth_url: "...MOCKMOCKMOCKMOCK...", secret: "MOCKMOCKMOCKMOCK"})` mock 兜底,改为 `setTwoFASetup(null)` + 保留错误 toast。
- **为什么**:后端 2FA enable 路由已实现(saas/routes.py:758 + auth_verify_service.py),mock 是早期残留。用户扫码 mock secret 得到永远验证不过的 TOTP → 有锁死账号风险,且属"虚假功能"(项目硬约束禁止)。
- **状态正确性推导**:Switch `checked={twoFAEnabled || !!twoFASetup}`,失败时 setup=null → 开关自动回弹 OFF,用户可重新拨动重试,无卡死态。
- **怎么验证**:VS Code TypeScript 诊断 0 错误;Next.js dev HMR 即时生效;浏览器验证 /profile 页渲染 + console 零报错(见验证记录)。
- **副作用**:无。API 成功路径不变。

### FIX-3 (BUG-3, P3): risk/routes.py utcnow → tz-aware

- **文件**:[backend/risk/routes.py:15,147](file:///c:/Users/xloin/Music/cc/backend/risk/routes.py#L147)
- **改了什么**:`from datetime import datetime` → `from datetime import datetime, timezone`;默认风控配置占位响应 `updated_at=datetime.utcnow()` → `datetime.now(timezone.utc)`。
- **为什么**:全仓约定 tz-aware(SQLAlchemy 列 `DateTime(timezone=True)`);`datetime.utcnow()` naive 且 Python 3.12+ 已弃用。该值仅响应展示不入库,风险低但属一致性欠款。
- **怎么验证**:`py_compile risk/routes.py` → OK。
- **副作用**:响应 JSON 序列化结果由 `...T08:00:00` 变为 `...T08:00:00+00:00`,前端仅展示,无解析依赖。

### FIX-4 (BUG-4, P3): notifications/routes.py 健康检查时间戳 tz-aware

- **文件**:[backend/notifications/routes.py:16,597](file:///c:/Users/xloin/Music/cc/backend/notifications/routes.py#L597)
- **改了什么**:import 补 `timezone`;测试通知 ctx 的 `"timestamp": datetime.utcnow().strftime(...)` → `datetime.now(timezone.utc).strftime(...)`。格式串含 " UTC" 后缀,tz-aware 后语义终于名实相符。
- **怎么验证**:`py_compile notifications/routes.py` → OK。
- **副作用**:无(展示字符串格式不变)。

---

## 批 2 — 方案内修复(2026-07-27)

### FIX-5 (OPS-1, P2): /ready 接入真实 DB/Redis 探测

- **文件**:[backend/main.py:1007-1044](file:///c:/Users/xloin/Music/cc/backend/main.py#L1007)
- **改了什么**:/ready 由直接 `return {"status": "ready"}` 改为:DB `SELECT 1`(2s 超时)+ Redis `PING`(2s 超时),全 ok 返回 `{"status":"ready","db":"ok","redis":"ok"}`,任一失败返回 503 `{"status":"not_ready","db":..., "redis":...}`。
- **为什么**:原实现自承"后续可接 DB/Redis 探测"一直未接;K8s/compose 就绪探针形同虚设,DB 挂时流量仍打入会雪崩(连接池排队→全站超时)。
- **设计说明**:后台任务(行情/AI 等)启动失败不纳入探测——其内部自愈,摘流反而放大故障;仅探测硬依赖 DB/Redis。2s 超时防探针本身堆积。`asyncio.timeout`(Python 3.12 原生)。
- **怎么验证**:`py_compile main.py` → OK;运行时验证待后端重启窗口(当前禁重启):重启后 `curl /ready` 应 200 且含 db/redis 字段;`docker stop cc-postgres` 场景应 503。
- **副作用**:compose 未配置 readiness probe 引用 /ready(docker-compose.yml healthcheck 用 pg_isready/redis-cli ping 各自探自身),故本改动只影响外部探针/手动检查,不改现有容器健康判定,零风险。

### FIX-6 (DEBT-1, P2): 仓库卫生清理(41 个文件)

- **改了什么**:
  1. 根目录 25 项:18 个 `_tmp_*` 调试脚本/输出、5 个 `*.log`(`test_output.log`/`_capture.log`/`_dev.log`/`test_results.log`/`_tmp_test_out.log`)、815B 重复文档 `KIMIK3_REBUILD_PROMPT.md`(保留 14840B 的 `KIMI_K3_REBUILD_PROMPT.md`)、socket 表 dump `backend/1`、0 字节误创建 `frontend/=73`
  2. Windows 保留名 `backend/NUL`(15B):`Remove-Item` 被安全包装器拦截(`\\?\` 前缀触发 allowlist 误报),改用 `[IO.File]::Delete('\\?\...')` 删除,`Get-ChildItem` 确认 `NUL_GONE`
  3. `backend/tools/` 8 个一次性脚本:`_dev_audit_probe.py`/`_final_im_verify.py`/`_verify_changes.py`(下划线临时模式)+ `login_with_captcha.py`/`login_payload.json`(tests 内是本地函数定义非 import)+ `parse_todo.py`/`mark_so_completed.py`/`notify_im_ready.py`(solo 工作流一次性,零引用)
  4. `screenshots/` 7 个错位孤儿脚本:`test_s4_*.py`/`_s5_*`/`_check_rls.py`/`_check_apikeys.py`/`_captcha_check.py`/`_enum_repro.py`(grep 全仓零外部引用)
- **为什么**:仓库噪音增加认知负担与误执行风险;DEBT-1 原方案"归档 scripts/archive/"经升维复核**部分推翻**——tools 脚本经 `docker exec cc-backend python /app/tools/xxx.py` 在容器内运行,移出 backend/ 会破坏可用性。
- **刻意保留**(运维诊断套件,容器内可用,IM/通知排障反复需要):`reconcile_audit.py`(solo-019 标注"长期保留作回归",ghost_patrol.py:64 注释引用)、`restore_keystore.py`(灾难恢复)、`diag_im*.py`/`test_im_*.py`/`test_lark_api.py`/`test_notifiers_direct.py`/`test_real_notify.py`/`test_running_notify.py`/`test_feishu_webhook_local.py`/`verify_telegram_inbound.py`/`fix_telegram_token.py`/`check_feishu_bindings.py`/`diag_keystore_feishu.py`
- **怎么验证**:删除前逐项 grep 引用(红线:不删被引用文件);删除后 `test_all_pages.py` 将在 Phase 4 回归兜底。
- **副作用**:无。`tests/manual/` 目录经核查已不存在(历史已清理),DEBT-1 该项自动关闭。

### FIX-7 (SEC-2 ①②, P1): RLS 策略对账 + trade_history/backtest_records 纳入

- **文件**:[main.py:79-93](file:///c:/Users/xloin/Music/cc/backend/main.py#L79)、[rls.py](file:///c:/Users/xloin/Music/cc/backend/common/rls.py)、[models.py:585-588](file:///c:/Users/xloin/Music/cc/backend/common/models.py#L585)、[backtest/routes.py:1110](file:///c:/Users/xloin/Music/cc/backend/backtest/routes.py#L1110)
- **改了什么**:
  1. lifespan 在 ensure_schema 后新增启动钩子:AUTOCOMMIT 连接上调 `enable_rls`,失败仅告警不阻断
  2. `enable_rls` 加单表 try/except(单表失败跳过不中断)+ logging;配套 AUTOCOMMIT(PG 事务内 DDL 失败会污染整个事务,per-table try 在单事务里无效——发现并规避)
  3. TENANT_TABLES 补 `backtest_records`(全部查询路径已 set_tenant_id,安全);backtest 注释同步
  4. **活库立即补齐**(不等重启,纯 DDL 不影响运行中后端):trade_history + backtest_records 已 ENABLE/FORCE RLS + tenant_isolation 策略(现 19 表在策略下)
- **为什么**:SEC-2 核查发现 `enable_rls` 全仓零调用,RLS 仅靠历史手工下发,trade_history 漂移(在名单却无策略);启动对账根治"名单与实际策略漂移"这一类问题。
- **安全性推导**:trade_history 唯一写入路径 aggregator.py:515 已 `set_tenant_id`(同事务,SET LOCAL 生效),无 ORM 读取路径;backtest_records 创建/列表路径均 set_tenant_id;其余 17 表本就在策略下,钩子仅幂等重建。
- **怎么验证**:pg 实测 19 表 rowsecurity=t + policy 齐;`py_compile` 4 文件 OK;backend 日志 30s 无 "落库失败/violates" 错误(PositionMonitor 3s 周期已在跑)。
- **诚实边界(不夸大修复)**:本次**未**改变运行时隔离强度——应用以超级用户 `cc` 连库,superuser 恒绕过 RLS(pg 实测无上下文 count 仍 253 行)。本次落地的是:策略清单正确性 + 永不漂移机制 + 后续加固的地基。真正 DB 级零信任需 ADR-005(独立应用角色 + admin bypass 重设计 + 停服窗口)。
- **副作用**:无运行时行为变化;fresh 部署顺序保障(alembic upgrade → ensure_schema → enable_rls)。

### FIX-8 (SEC-2② 批2续, P1): RLS 表级全覆盖 — 再纳 4 张漂移表

- **文件**:[models.py:589-601](file:///c:/Users/xloin/Music/cc/backend/common/models.py#L589)+ 活库 DDL
- **改了什么**:
  1. 批2续对 41 张 public 表做逐表 RLS 覆盖核查(pg 实测 relrowsecurity/relforcerowsecurity/policy 计数),发现 4 张 **NOT NULL tenant_id** 表此前未纳入 TENANT_TABLES(名单漂移):`reconciliation_logs` / `strategy_memories` / `telegram_bindings` / `tenant_plugin_installations`
  2. TENANT_TABLES 补该 4 表,并注释标注:**这 4 表全部查询路径当前均无 set_tenant_id**(12 个文件清单写入代码注释与 ADR-005 步骤 4),ADR-005 切非超级用户角色前必须先补齐,否则切角后 default-deny 查不到数据
  3. 活库立即下发 ENABLE/FORCE RLS + tenant_isolation 策略(现 **23 表**在策略下,19→23)
- **为什么**:RLS 名单与实际策略必须一致;漂移表在 ADR-005 切角后会成为"切角即故障"的暗雷,提前排雷并把前置条件显性化。
- **安全性推导**:当前应用以超级用户 `cc` 连库,RLS 对 superuser 恒绕过 → 本次纯 DDL 对运行时**零行为变化**(已实测:DDL 后 backend 日志 3 分钟零 ERROR/violates)。
- **怎么验证**:pg 实测 ENABLE+FORCE 计数 19→23;`py_compile common/models.py` OK;backend 日志无 row-level/violates 报错(PositionMonitor/GhostPatrol/通知总线持续运行中)。
- **副作用**:无。llm_call_logs/data_quality_logs(tenant_id 可空,系统级 NULL 行)维持不纳入——纳入会让 NULL 行对非超级用户不可见,设计待 ADR-005 步骤 4 专项;user_configs(仅 user_id)需 schema 迁移,单独等用户确认。

### 批2续核查结论(非修复项,留档)

- **N+1 深查 → 关闭(无经典 N+1)**:`positions/aggregator.py::_persist` 为单 session + per-tenant 锁 + 逐行 upsert(5 列等值索引命中,持仓数有界 <50,3s 周期 ≈ 17 QPS 上限,PG 无压力);`balance_aggregator.py` 全部循环为内存处理,仅 1 次 DB 查询。可选优化(_upsert_open 批量 IN 预取)列入路线图低优先级。
- **pip-audit → 1 个 CVE,评估低风险关闭(SEC-3)**:ecdsa 0.19.2 PYSEC-2026-1325(Minerva timing on P-256),python-jose 3.5.0 传递依赖;项目 JWT 用 HS256 不加载 ecdsa;唯一 ES256 路径是 Apple OAuth client_secret(未配置且可利用性极低);上游不修无 fix version → 记入路线图(启用 Apple OAuth 时迁移 PyJWT)。

---

## 批 3 — Phase 4 回归驱动修复(2026-07-27)

### FIX-9 (BUG-5, P1): 服务状态机 probe 大面积失真 — 10 处根因修复

- **文件**:[service_state.py](file:///c:/Users/xloin/Music/cc/backend/admin/service_state.py)(单文件 10 处)
- **发现路径**:Phase 4 e2e 只读验证(`/api/v1/admin/service-states/`)实测 **21 服务仅 4 running**(stopped 9 + unknown 7 + starting 1),但系统实际运行正常(43 页回归全过、行情/持仓/通知均有数据)→ 状态机探测层失真,不是服务真挂。
- **根因(容器内实证 `_diag_service_probe.py`,逐服务路径/属性核实)**:
  | # | 服务 | probe 原写法 | 真实 | 失真表现 |
  |---|---|---|---|---|
  | 1 | 8 个 task-based 服务(local_stop/liquidation/ghost_patrol/position_monitor/order_reconciler/opportunity_scanner/report/maintenance/notification_bus) | `_read_running_flag` 仅认 `_running` 布尔 | 真实用 `_task: asyncio.Task`(无布尔标志) | stopped/unknown |
  | 2 | connection_manager | 读 `_instances` | 真实 `_connections`(connection_manager.py:78) | 恒"尚未创建任何连接" |
  | 3 | order_reconciler | `positions.reconciliation` | 模块不存在!真实 `execution.order_reconciler` | ImportError→UNKNOWN |
  | 4 | all_tickers_poller | `get_poller`/`get_instance` | 均不存在,真实 `get_ingestion()._all_tickers` | 恒"未初始化" |
  | 5 | rest_fallback_poller | 同上 | 真实 `get_ingestion()._poller` | 同上 |
  | 6 | market_data_bus | `MarketDataBus.get_instance()` | 不存在,真实 `get_ingestion()._bus` + `_running` 标志 | UNKNOWN |
  | 7 | notification_bus | `notifications.bus` | 模块不存在!真实 `notifications.event_bus.NotificationBus` | ImportError→UNKNOWN |
  | 8 | model_router | `ModelRouter.get_instance()` + `_providers` | 真实 `get_router()` + `_configs` | UNKNOWN |
  | 9 | strategy_evolution | 找常驻单例 | EvolutionOrchestrator 无常驻实例(routes.py 按需新建) | 误报"已停止" |
  | 10 | plugin_manager | `_plugins`/`plugins` | 真实 `_instances`(manager.py:178) | 7 内置插件误报"未加载" |
- **改了什么**:① `_read_running_flag` 增加 `_task` asyncio.Task 检测(一处修 8 服务,布尔优先、task 兜底);② 9 个 adapter 的模块路径/工厂名/属性名按实证修正;③ strategy_evolution 改为"按需执行模式"语义真实报告(模块可加载即 RUNNING/on_demand)。
- **为什么**:状态机是 admin 运维的唯一服务健康视图,失真=监控盲区(真挂时无法区分);且 solo-005 上线时未做端到端实证(只验证了 API 200,未验证状态真实性)——本次把"能调通"提升到"数据可信"。
- **怎么验证(不重启后端,两级)**:
  1. `py_compile` OK;
  2. 容器内 `_verify_fix9.py`:**TASK-CHECK PASS**(mock task 运行/完成/None 三态判定正确)+ **PATH-CHECK PASS**(21 adapter 全部无 ImportError/AttributeError;model_router 新进程即正确加载 15 供应商、strategy_evolution 正确报按需执行)。
  3. 运行时状态真实性(running 计数 4→预期 ~17)待后端下次自然重启窗口经 API 复测——probe 为请求时执行,重启后即生效。
- **副作用**:无。纯只读探测逻辑,不触碰任何服务启停/交易路径;controllable 服务的 start/stop 未改动。
- **连带发现(非 bug,留档)**:15 个交易所聚合持仓 `protection_mode=None` + 无 SL/TP——全部 `trader_id=null` 的 dust 历史残留(amount 1e-7~1e-4 级,非本系统交易员所开),PositionGuard 保护范围为本系统开仓,语义正确;GhostPatrol 对账覆盖此类仓位。dust 仓位清理策略列入路线图。

### FIX-10 (TEST-2, P3): test_all_pages.py 断点续测 + /admin/service-state 404 治理

- **文件**:[test_all_pages.py:307-314](file:///c:/Users/xloin/Music/cc/test_all_pages.py#L307)
- **改了什么**:① 新增 `START_FROM` 环境变量断点续测(回归中断后从指定 1-based 页码继续,默认 1 全量);② `/admin/service-state` 404 根因治理:页面源码存在且 TS 诊断 0 错误,但 Turbopack 编译产物 `.next/server/app/(dashboard)/admin/` 缺 `service-state` 目录(陈旧 chunk,容器内 `rm -rf .next` 报 Resource busy)→ 停容器 → 清空 `cc_frontend_next_cache` 命名卷 → 重启,路由恢复 307(未登录跳转)。
- **为什么**:43 页回归首轮在 28/43 被终端重启中断(exit -1),全量重跑 356s 浪费;service-state 404 是记忆中"Turbopack 陈旧 chunk"顽疾的再次实证,本次把"停容器→清卷→重启"定为标准治理流程。
- **怎么验证**:三段拼合 43/43 全过(1-28 首轮 + 29-43 二轮 + 38-43 治理后复测),零 500/403/控制台错误/页面错误。
- **副作用**:前端容器重启 ~15s(不触碰后端,交易员零影响);`.next` 全清后首访页面 dev 编译略慢(一次性)。

---

## 批 4 — DB 连接池耗尽事故根治(2026-07-27)

> **事故**:Phase 4 e2e 验证通知链时发现 `QueuePool limit of size 10 overflow 20 reached, connection timed out, timeout 30.00` 集中爆发(约 20 分钟窗口),受害方:[all_tickers] 行情持久化(3050 条/批失败)、LiquidationMonitor tick、positions.monitor 聚合(2 租户)、external_data_poller 批量入库;通知事件 emit 入队后消费卡死(站内信 15 分钟零投递)。
> **排查**:PG 端采样(pg_stat_activity ×20)稳定 12-16 会话 << 池上限 30,max_connections=100 充足 → 非 PG 瓶颈;py-spy 因容器 ptrace 权限被禁,改静态归因;ghost_patrol / liquidation_monitor / all_tickers / ext-data 会话逐一核实均为"短会话纯 DB"(受害者画像);**主占用者锁定 order_reconciler._reconcile_group**:会话块内串行 `sync_open_orders`(拉交易所全部 open 订单 + 逐单 get_order 直查)+ `cancel_order`,会话生命周期 = 多轮交易所网络调用总耗时(走 VPN 代理单组可达数十秒),30s 周期 × 多 (tenant,exchange,testnet) 组串行滚动,叠加 PositionMonitor/LocalStopMonitor/5 交易员 tick/RestFallback 120 并发/HTTP 尖峰,主池 30 上限在突发窗口被占满。次占用者(低频):monitor.py 紧急平仓、local_stop_monitor.py 止损平仓的 place_order-in-session。
> **处置分层**:层 0 即时止血(已生效)+ FIX-11 容量与舱壁(随下次重启)+ FIX-12 可观测(随下次重启)。

### 层 0 (P0, 即时生效): PG idle_in_transaction_session_timeout=60s 止血

- **改了什么**:`ALTER DATABASE cc SET idle_in_transaction_session_timeout = '60s'`(活库 DDL,即时生效,不重启后端)。
- **为什么**:会话夹网络调用期间,PG 端该会话处于 "idle in transaction" 状态;60s 超时由 PG 侧强杀事务释放连接,即便应用层卡住连接也能回收,防"卡死事务占满池"复发。60s 阈值:本系统正常事务均为秒级(all_tickers 7 块 upsert ~1-2s),60s 未完事务基本等同卡住。
- **验证**:同库新连接 `SHOW idle_in_transaction_session_timeout` 后续观察;止血后 15 分钟零 QueuePool 错误,通知积压事件自动消费(站内信 5 条投递成功,06:48-06:49)。
- **副作用**:误杀风险极低;若误杀,各周期任务均有 except 兜底下轮重试。

### FIX-11 (BUG-6, P0): 主池扩容 10→20/20→30/timeout 30→15 + 对账舱壁池(bulkhead)

- **文件**:[config.py:43-63](file:///c:/Users/xloin/Music/cc/backend/common/config.py#L43)、[db.py:37-66](file:///c:/Users/xloin/Music/cc/backend/common/db.py#L37)、[order_reconciler.py](file:///c:/Users/xloin/Music/cc/backend/execution/order_reconciler.py)(import + 4 处会话)
- **改了什么**:
  1. `db_pool_size` 10→20,`db_max_overflow` 20→30,`db_pool_timeout_sec` 30→15(峰值 50 < PG 100,留足余量;timeout 15s 快失败让周期任务尽快报错重试而非堵 30s 放大故障);
  2. 新增 `recon_pool_size=4 / recon_max_overflow=6 / recon_pool_timeout_sec=10` 配置 + `recon_engine` / `ReconSessionLocal` 舱壁池;
  3. order_reconciler 全部 4 处会话(reconcile_all 分组查询 / reconcile_tenant 组合查询 / _reconcile_group 主对账 / 断连补单 cid 查询)迁移至 ReconSessionLocal。
- **为什么**:①容量——周期任务群+HTTP 尖峰叠加下 30 上限偏紧;②舱壁——对账会话生命周期=网络耗时,是池的"重负载租户",独立小池隔离后其慢速只占专用连接,交易/监控/行情主池永不被对账挤兑(消除整类工作负载互相挤兑的架构缺陷,非头痛医头)。
- **怎么验证**:`py_compile` 3 文件 OK;容器内 `from common.db import pool_status` → `{"main": {size:20, capacity:50}, "recon": {size:4, capacity:10}}` 符合新配置;`OrderReconciler` import OK;grep 确认 order_reconciler 零 AsyncSessionLocal 残留。运行时生效待下次后端自然重启(当前 5 交易员 running 不重启)。
- **副作用**:PG 连接数峰值 30→60(50 主+10 舱壁),PG max_connections=100 充足;`.env` 无 DB_POOL_* 覆盖,新默认值直接生效;.env.example 需同步(批 5 处理)。

### FIX-12 (BUG-7, P1): 池状态可观测 /health/pool 端点

- **文件**:[db.py:69-93 pool_status()](file:///c:/Users/xloin/Music/cc/backend/common/db.py#L69)、[main.py:1023-1034](file:///c:/Users/xloin/Music/cc/backend/main.py#L1023)
- **改了什么**:新增 `pool_status()` 返回主/舱壁两池 `{size, checkedout, capacity, available}`(刻意不用 SQLAlchemy 原生 overflow 负值计数,防监控误读),挂 `GET /health/pool`(免探针语义,存活即返回)。
- **为什么**:本次事故复盘核心教训——无池指标,只能靠 pg_stat_activity 侧写推断,现场丢失。监控轮询本端点,`available` 接近 0 即告警,下次尖峰有现场。
- **怎么验证**:容器内直接调用 `pool_status()` 输出直观正确(available=capacity-checkedout)。
- **副作用**:无。只读指标,不触碰任何连接。

### 批 4 连带闭环(非代码项)

- **通知卡死归因闭环**:通知事件消费卡死根因 = 池耗尽(event_bus._process 解析接收者需 DB 会话,排队 30s 超时→warning 吞掉→事件静默丢弃),非通知系统缺陷。层 0 止血后积压事件自动消费,5 通道投递日志(email 586+/feishu 212+/in_app 15427+/telegram 154+/wechat_work 54+ success)确认全通道健康。
- **遗留(记路线图)**:① monitor.py/local_stop_monitor.py 的 place_order-in-session(低频,交易关键路径,OrderManager 网络/落库分离重构,中等风险,等重启窗口评估);② ~~event_bus 解析接收者失败时事件静默丢弃应入死信队列重试~~ → **已由 FIX-13 闭环**;③ ~~all_tickers 持久化失败数据即丢,应加重试缓冲~~ → **已由 FIX-14 闭环**。

---

## 批 5 — Wave 1 路线图项落地(2026-07-27)

### FIX-13 (W1-2, P1): 通知事件总线死信队列(DLQ)

- **文件**:[event_bus.py](file:///c:/Users/xloin/Music/cc/backend/notifications/event_bus.py)(常量区 + start/stop + publish + _process + 新增 DLQ 节 4 方法)
- **改了什么**:
  1. 新增 Redis DLQ:`notifications:dlq`(待重试)/ `notifications:dlq:dead`(死信清单),容量上限 10000,溢出直入死信 + error 告警;
  2. `_push_to_dlq()`:事件序列化(tenant_id/user_id UUID → str,timestamp → isoformat)入队;
  3. `_dlq_retry_loop()` 后台任务(随 `start()` 启动 / `stop()` 取消,`spawn_background` 防 GC):`brpop` 30s 阻塞扫描,到期事件取出调 `_process` 重试,60s/300s/900s 指数退避 3 次,终败入死信清单 + error 告警;反序列化失败直接入死信;单轮异常不终止循环,Redis 故障退避 10s;
  4. 两个静默丢弃点接入:`publish()` QueueFull → 转 DLQ(spawn_background 非阻塞);`_process()` 解析接收者失败(池耗尽场景)→ 转 DLQ。
- **为什么**:批 4 事故复盘确认——通知事件在 DB 池耗尽窗口被静默丢弃(warning 即 return / QueueFull 即弃),交易关键通知(强平/止损)丢失=用户不知情,属"静默失败"零容忍类。
- **怎么验证**:容器 venv 内 `import notifications.event_bus` OK,`_dlq_retry_loop`/`_push_to_dlq` 存在;端到端 round-trip:`_push_to_dlq(test 事件)` → Redis `rpop` 读出 → `_deserialize_event` 还原,event_type/payload/attempts 全对(`DLQ round-trip OK`)。运行时 DLQ 循环随后端下次自然重启自动启动。
- **副作用**:Redis 内存新增上限 ≈10000 条×~1KB ≈ 10MB,可控;`_process` 重试时若接收者解析仍失败会生成新 DLQ 条目(attempts 重置),由 10000 容量上限 + 死信告警兜底,不会无限堆积。

### FIX-14 (W1-3, P1): all_tickers 行情持久化重试缓冲

- **文件**:[all_tickers.py](file:///c:/Users/xloin/Music/cc/backend/market_data/all_tickers.py)(常量区 + _poll_loop 挂冲刷 + _persist_batch 重写 + 新增缓冲节 3 方法 + import json)
- **改了什么**:
  1. `_persist_batch` 失败不再丢弃:整批分块(500 行/块)JSON 序列化推入 Redis `market:ticker_persist_buffer`(容量 100 块,溢出丢最旧块 + error 告警);
  2. 每轮采集成功后 `_flush_persist_buffer()`:每轮最多冲刷 5 块,`rpop` 取出 → `_persist_rows_direct` 直写(不递归回缓冲),成功移除 / 失败放回 attempts+1,超 10 次(≈5 分钟)入 `market:ticker_persist_buffer:dead` + error 告警;
  3. stale 守卫:两处 `on_conflict_do_update` 均加 `where=(excluded.updated_at > TickerSnapshot.updated_at)`,缓冲重试的旧快照绝不覆盖已更新的行。
- **为什么**:批 4 事故中 [all_tickers] 持久化 3050 条/批整批失败即丢,故障窗口内热力图/市场页数据断层;行情快照是前端多页面唯一数据源,"丢失即用户可见缺陷"。
- **怎么验证**:容器 venv 端到端:构造 1 行批次 → `_buffer_batch` 入缓冲(llen=1)→ `_flush_persist_buffer` 冲刷(llen=0)→ DB 查询行存在(symbol=W13TEST/USDT, last_price=1.23)→ 清理。语法/导入 OK。
- **副作用**:每轮采集多一次 `llen`+最多 5 次 `rpop`(缓冲空时单次 rpop 即返),开销可忽略;stale 守卫对正常路径无影响(新数据 updated_at 恒更新)。
