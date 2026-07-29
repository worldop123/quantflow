# QuantFlow 复杂问题修复方案 (Phase 2 — Fix Plans / ADR)

> 生成时间:2026-07-27
> 范围:P1/P2 中需要方案评审或分步灰度的问题(Quick Win 直接修,见 03_fix_log.md)
> 状态标记:[待用户确认] = 涉及破坏性/灰度变更;[可直接执行] = 低风险已排期

---

## ADR-001 (SEC-1, P1): .env 明文密钥灰度迁移至 KeyStore [待用户确认]

### 背景与现状
- `.env` L63-157 含 7+ 明文 key:DEEPSEEK_API_KEY / MIMO / QWEN / ZHIPU / KIMI / SILICONFLOW / FEISHU_APP_SECRET 等。
- 项目硬约束:".env 不得含明文 exchange/LLM key,应只存 KeyStore(加密)"。
- KeyStore 已具备:Redis 加密存储(Fernet)+ 启动时 `load_from_redis() + sync_to_settings()` 热更新,无需重启。
- 风险:.env 已 gitignore(无远端泄漏),但本地文件即全量密钥;.env 与 KeyStore 双写易漂移(以谁为准不明确)。

### 方案(三阶段灰度,不直接删)

**阶段 A — 完整性核验(只读,零风险)**
1. 后端启动后调 `KeyStore.load_from_redis()`,对 7 个 key 逐项比对 `.env` 值与 KeyStore 值:
   - 一致 → 标记 `migratable`
   - KeyStore 缺失/不一致 → 以 .env 为准**写入** KeyStore(自动补齐),标记 `backfilled`
2. 输出核验报告(管理端系统配置页可见,不明文显示,仅显示 masked + 状态)。

**阶段 B — 加载顺序反转(代码改动,低风险)**
1. 现状:`settings` 启动时读 .env → KeyStore 覆盖 sync。
2. 改为:KeyStore 为权威源,.env 仅作**首次 bootstrap 种子**;sync_to_settings 后,`.env` 中对应 key 不再被任何代码路径读取(grep 确认 `settings.deepseek_api_key` 等消费点全部来自 sync 后值)。
3. 增加启动日志:"N keys loaded from KeyStore (authoritative), M from .env fallback"。

**阶段 C — .env 占位符化(需用户确认的破坏性步骤)**
1. 用户确认阶段 B 运行 ≥24h 无异常后,将 .env 中 7 个 key 值替换为 `__MANAGED_BY_KEYSTORE__` 占位符。
2. 保留 key 名(注释说明"已迁移 KeyStore,管理端可编辑"),避免部署脚本校验缺失报错。
3. 回滚预案:把真实值从 KeyStore 导出写回 .env 即可(提供 `scripts/keystore_export.py`)。

### 兼容性 / 回滚
- 阶段 A/B 完全可逆,不删任何数据;阶段 C 前自动备份 .env 到 `.env.bak.<ts>`(gitignored)。
- 影响面:LLM 调用链(DeepSeek 主量化)、通知链(飞书)、免费模型网关——全部经 settings 消费,无直接读 .env 的消费点(Phase 1 已 grep 确认 `os.environ.get` 直接读 key 的仅部署脚本)。

### 工作量与排期
- 阶段 A:30 分钟(本次可执行);阶段 B:40 分钟(本次可执行);阶段 C:10 分钟 + 24h 观察(**等用户确认**)。

---

## ADR-002 (ARCH-1, P2): main.py 1021 行拆分 [可直接执行,排期 Phase 3 批 3]

### 背景与现状
- [main.py](file:///c:/Users/xloin/Music/cc/backend/main.py) 1021 行:lifespan ~430 行 + `/ws` 端点 ~230 行 + 28 个路由挂载 + 4 个中间件 + health/ready/metrics。
- 问题:变更爆炸半径大(任何启动逻辑/Ws 改动都触碰主入口);WS 租户频道重写逻辑与启动逻辑耦合;冲突率高。

### 方案(两刀,不追求完美拆分)

**刀 1 — `realtime/ws_endpoint.py`(迁出 /ws,~230 行)**
1. 新建 `backend/realtime/__init__.py` + `backend/realtime/ws_endpoint.py`。
2. 迁出:ws 端点函数、`_rewrite_channel` 租户频道重写、pubsub 清理逻辑;main.py 仅保留 `app.add_api_websocket_route("/ws", ws_endpoint)`(或 `app.websocket("/ws")` 薄壳)。
3. 依赖注入:WS 内用到的 `get_redis` / 鉴权 / tenant 解析保持现有 import 路径不变,纯物理迁移。

**刀 2 — `common/bootstrap_stages.py`(lifespan 分阶段,~430 行)**
1. lifespan 体内现状:ensure_schema → KeyStore 加载 → Redis 连接 → ConnectionManager → MarketDataBus → AllTickersPoller → RestFallbackPoller → PositionMonitor → LocalStopMonitor → GhostPatrol → 通知总线 → ReportScheduler → MaintenanceScheduler → 自动恢复交易员 → RealtimeBridge → ... → teardown。
2. 每个阶段抽为 `async def stage_xxx(app, ctx) -> None`,注册进 `BOOT_STAGES: list[BootStage]`(name/coro/critical 标记)。
3. lifespan 简化为 ~40 行编排器:顺序执行 stages,critical 失败中止启动,非 critical 失败记日志继续;teardown 逆序。
4. 收益:启动顺序可读、可加新阶段不改主文件、单阶段可单测。

### 兼容性 / 回滚
- 纯代码物理迁移 + 函数抽取,不改任何行为/契约;逐刀提交,每刀 py_compile + 现有回归(test_all_pages)验证。
- 回滚:git revert 单刀即可。
- **执行前置约束**:需后端重启窗口(与批 1 后端修复同窗口生效),执行时必须先确认 0 交易员 running 或取得用户授权。

### 工作量
- 刀 1:30 分钟;刀 2:40 分钟;回归:6 分钟。

---

## ADR-003 (CONT-1, P2→路线图): 前后端契约自动对账 [路线图,本期不实施]

- 方案:CI 增加 `uv run python -c "from main import app; import json; print(json.dumps(app.openapi()))"` 导出 openapi.json → orval/ openapi-typescript 生成前端类型 → diff 检测漂移。
- 依赖:需 CI 环境(当前无 GitHub Actions);列入 05_roadmap.md。

## ADR-004 (DEBT-1, P2): 仓库清理 [可直接执行,批 2 执行]

- 分类:① 明确临时文件(`_tmp_*`/`_debug_*`/`*.log`/`backend/1`/`backend/NUL`/`frontend/=73`)→ 直接删除;② 重复文档(`KIMIK3_REBUILD_PROMPT.md` vs `KIMI_K3_REBUILD_PROMPT.md`)→ 保留内容较全者;③ `backend/tools/` 25 个一次性脚本 + `tests/manual/` 15 个调试脚本 → 归档 `scripts/archive/`(不删,保留参考价值);④ `screenshots/` 混入的 .py → 归位。
- 红线:不删任何被 import 的文件(删除前 grep 引用);`tests/live_keys.json` 等敏感物保留且确认 .dockerignore/.gitignore 覆盖。
- 执行时点:批 2(纯文件操作,不影响运行中后端)。
- **执行结果(2026-07-27)**:①②④ 已完成(41 文件,见 FIX-6);③ 经升维复核**部分推翻**——tools 脚本经 `docker exec /app/tools/` 容器内运行,移出 backend/ 破坏可用性,改为只删 8 个确认一次性脚本,保留 17 个运维诊断套件。

---

## ADR-005 (SEC-2③, P1): RLS 真正生效 — 独立应用角色 + admin bypass 重设计 [待用户确认,需停服窗口]

### 背景(实测证据)
- 应用以**超级用户** `cc` 连接 PG(docker POSTGRES_USER 默认即 superuser)。
- PG 语义:superuser 及 BYPASSRLS 角色**恒绕过** RLS,FORCE 也无效。实测:无 tenant 上下文 `count(trade_history)` 仍返回全量 253 行。
- 结论:现有 19 表策略 + set_tenant_id 调用对当前连接**全部是 no-op**;多租户隔离 100% 依赖路由层 WHERE 过滤(目前完备,但无纵深防御)。

### 方案(四步,需停服窗口执行)

**步骤 1 — 角色拆分(init-db.sql + 迁移脚本)**
```sql
CREATE ROLE cc_app LOGIN PASSWORD '<强随机>';   -- 非 superuser,无 BYPASSRLS
GRANT CONNECT ON DATABASE cc TO cc_app;
GRANT USAGE ON SCHEMA public TO cc_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO cc_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO cc_app;
```
- `cc`(superuser)仅用于 alembic 迁移 / DDL / 运维;应用运行用 `cc_app`。

**步骤 2 — admin bypass 重设计(代码)**
- 现状:`bypass_rls()` 执行 `SET LOCAL row_security = off` —— 非 superuser/BYPASSRLS 角色执行会 ERROR。
- 改为策略级旁路:所有 tenant_isolation 策略升级为
  `USING (tenant_id = current_setting('app.tenant_id', true)::uuid OR current_setting('app.is_admin', true) = 'on')`
- `bypass_rls()` 改为 `SELECT set_config('app.is_admin', 'on', true)`(普通 GUC,任何角色可 SET)。
- 影响面:10+ admin 路由(bypass_rls 调用点)无需改代码(函数内部换实现);enable_rls 的 CREATE POLICY 语句同步升级。
- 安全权衡:app.is_admin 是可被应用代码随意 SET 的 GUC——它防的是"路由层漏写 WHERE"这一类事故,不防"应用被 RCE"。这是与当前威胁模型匹配的现实主义纵深。

**步骤 3 — DATABASE_URL 切换(部署)**
- .env / compose:`DATABASE_URL` 用户改 `cc_app`;alembic 仍走 `cc`(env.py 独立 URL 或容器命令单独指定)。
- 灰度:先切 staging 验证 43 页回归 + e2e 全链路,再切生产。

**步骤 4 — 剩余表查询路径补齐(代码)**
- **名单已修正(2026-07-27 批2续 FIX-8)**:reconciliation_logs / strategy_memories / telegram_bindings / tenant_plugin_installations 已纳入 TENANT_TABLES + 活库已下发 ENABLE/FORCE + policy(现 23 表在策略下;superuser 下为 no-op,运行时零行为变化)。
- **切角前置(必须先做)**:上述 4 表的全部查询路径当前**均无 set_tenant_id**,切到 cc_app 后会立即 default-deny(查不到数据)。需逐处注入:
  - `reconciliation_logs`:[positions/routes.py](file:///c:/Users/xloin/Music/cc/backend/positions/routes.py) + [ghost_patrol.py](file:///c:/Users/xloin/Music/cc/backend/positions/ghost_patrol.py) + [admin/routers/reconciliation.py](file:///c:/Users/xloin/Music/cc/backend/admin/routers/reconciliation.py)(写入按行 tenant 注入;admin 跨租户查询走 is_admin 旁路)
  - `strategy_memories`:[memory_adapter.py](file:///c:/Users/xloin/Music/cc/backend/ai/tradingagents_service/memory_adapter.py) + [orchestrator.py](file:///c:/Users/xloin/Music/cc/backend/ai/evolution/orchestrator.py) + [ai/routes.py](file:///c:/Users/xloin/Music/cc/backend/ai/routes.py)
  - `telegram_bindings`:[binding.py](file:///c:/Users/xloin/Music/cc/backend/telegram/binding.py) + [routes.py](file:///c:/Users/xloin/Music/cc/backend/telegram/routes.py) + [command_router.py](file:///c:/Users/xloin/Music/cc/backend/telegram/command_router.py) + [webhook.py](file:///c:/Users/xloin/Music/cc/backend/telegram/webhook.py)
  - `tenant_plugin_installations`:[plugins/routes.py](file:///c:/Users/xloin/Music/cc/backend/plugins/routes.py)
- llm_call_logs / data_quality_logs(tenant_id 可空,系统级行 NULL):策略需扩展为 `tenant_id IS NULL OR ...` 或系统行改写入专用系统租户 → 设计待定,本期暂缓(路由层已过滤)。
- user_configs(仅 user_id):加 tenant_id 列(schema 迁移,回填 `UPDATE user_configs SET tenant_id = (SELECT tenant_id FROM users WHERE users.id = user_configs.user_id)`)→ 纳入 RLS。**schema 迁移需用户确认**。

### 兼容性 / 回滚
- 步骤 1-3 可独立成一批(角色+URL 切换);步骤 4 逐表独立灰度。
- 回滚:DATABASE_URL 切回 `cc` 即恢复现状(策略存在但被绕过,无副作用)。
- 风险:切换后任何漏写 set_tenant_id/is_admin 的查询会立刻 default-deny(表现为空结果/报错)——**这是特性**(暴露既有路由层漏洞),但必须配 43 页回归 + e2e 全量验证。

### 工作量与前置
- 步骤 1-3:约 2h + 全量回归;步骤 4:每表 30-60min。
- 前置:用户批准停服窗口(当前 5 交易员 running);步骤 4 的 user_configs 迁移单独确认。

---
