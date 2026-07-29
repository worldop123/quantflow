# QuantFlow 问题清单与优先级矩阵 (Phase 1 — Issues Matrix)

> 生成时间:2026-07-27
> 核查方式:主 Agent 逐行取证(不信任二手结论),3 个并行子 Agent 广域扫描后**逐项人工复核**
> 重要说明:子 Agent 初报 20+ 项,经主 Agent 逐项复核**证伪 4 项**(Redis 池/Semaphore/REST 阻塞/positions&risk 鉴权——实际均已正确实现),下表全部为**有文件行号证据的确认项**。

## 复核证伪记录 (Dismissed After Verification)

| 子 Agent 初报 | 复核证据 | 结论 |
|---|---|---|
| Redis 连接池未设上限 | [redis_client.py](file:///c:/Users/xloin/Music/cc/backend/common/redis_client.py#L48-L62) `ConnectionPool(max_connections=50, health_check_interval=30, Retry(ExponentialBackoff,3))` | ❌ 伪报,已合规 |
| all_tickers Semaphore 无上限 | [all_tickers.py](file:///c:/Users/xloin/Music/cc/backend/market_data/all_tickers.py#L50) `_PUBLISH_CONCURRENCY=5` + gather 持引用 | ❌ 伪报,已合规 |
| rest_fallback 用 time.sleep 阻塞事件循环 | [rest_fallback.py](file:///c:/Users/xloin/Music/cc/backend/market_data/rest_fallback.py#L221) 全部 `asyncio.sleep`,apply_proxy 已注入 | ❌ 伪报 |
| positions/risk 路由未鉴权 | [positions/routes.py](file:///c:/Users/xloin/Music/cc/backend/positions/routes.py#L283) / [risk/routes.py](file:///c:/Users/xloin/Music/cc/backend/risk/routes.py#L125) 每端点 `Depends(require_role(...))` | ❌ 伪报,鉴权完备 |
| trader_engine 14 处 except 疑似静默吞 | 逐处复核:全部 `logger.exception/warning` 带上下文,含决策落库/告警/状态置 error | ❌ 无静默吞,交易内核健康 |

---

## P1 — 高(静默失败 / 假功能 / 自约束违反)

| ID | 位置 | 现象 | 根因 | 影响 | 修复建议 | 成本 |
|---|---|---|---|---|---|---|
| **BUG-1** | [reports.py:400/411/423/435](file:///c:/Users/xloin/Music/cc/backend/notifications/reports.py#L400) | 时/日/周/月报触发用裸 `asyncio.create_task(self._trigger_for_all_tenants(...))`,无强引用 | CLEAN-16 治理时漏掉本文件;CPython asyncio 弱引用,事件循环 GC 可回收未完成任务 | 报告任务在生成中途被 GC 回收 → 报告**静默丢失**,无任何报错;用户核心需求"定期报告"不可靠 | 改用 `common.background_tasks.spawn_background`(强引用+异常日志) | 10 分钟 |
| **BUG-2** | [profile/page.tsx:339-343](file:///c:/Users/xloin/Music/cc/frontend/app/(dashboard)/profile/page.tsx#L339) | TOTP 启用 API 失败时,前端兜底渲染**假二维码**(secret=`MOCKMOCKMOCKMOCK`) | 早期后端未实现时的兜底残留;后端实际已实现(saas/routes.py:758 + auth_verify_service.py) | 用户扫码得到永远验证不过的 TOTP → 锁死账号风险 + 虚假功能(用户最痛恨) | 删除 mock 兜底,错误时显示错误态+重试按钮 | 10 分钟 |
| **SEC-1** | [.env:63-157](file:///c:/Users/xloin/Music/cc/.env) | 7+ 个明文 key:DEEPSEEK/MIMO/QWEN/ZHIPU/KIMI/SILICONFLOW/FEISHU_APP_SECRET | 历史遗留;违反项目硬约束".env 不得含明文 key"(应只存 KeyStore) | 已 gitignore(无泄漏风险),但本地文件即全量密钥;与 KeyStore 双写易产生漂移 | Phase 2 出方案:先验 KeyStore 完整性 → .env 改占位符(需灰度,不直接删) | 方案评审 |
| **SEC-2** | [rls.py](file:///c:/Users/xloin/Music/cc/backend/common/rls.py) + pg 角色 | **RLS 三层缺口**:① `enable_rls` 全仓零调用(策略仅靠历史手工下发,`trade_history` 在 TENANT_TABLES 但策略从未下发——漂移实证);② tenant_id 表未纳入(初查 6 张:backtest_records/reconciliation_logs/telegram_bindings/strategy_memories + NULL 租户表 llm_call_logs/data_quality_logs;批2续表级核查再发现 tenant_plugin_installations 共 4 张 NOT NULL 表漂移);③ **最致命:应用以超级用户 `cc` 连库,RLS 对 superuser 恒失效**(pg 实测:无上下文 count 仍返回全量 253 行),DB 级零信任形同虚设,隔离 100% 依赖路由层 | 设计落地不完整 + 部署期角色规划缺失 | 路由层过滤目前完备(Phase 1 已验证鉴权覆盖),故无即时泄漏;但纵深防御缺失,任一路由层漏洞即升级为跨租户泄漏 | ①② 已修复(FIX-7 启动对账钩子 + backtest_records;FIX-8 批2续再纳 4 表,活库现 23 表在策略下);③ 完整加固(独立应用角色 + admin GUC bypass 重设计 + 4 表查询路径补 set_tenant_id)见 ADR-005,需停服窗口 | ①② 已修;③ ADR |
| **SEC-3** | ecdsa 0.19.2(python-jose 3.5.0 传递依赖) | pip-audit 报 PYSEC-2026-1325:Minerva timing attack on P-256(sign_digest 泄漏 nonce → 私钥可恢复);上游不修(认定侧信道 out of scope),无 fix version | 传递依赖 | **评估:低风险**——项目 JWT 用 HS256(HMAC,不加载 ecdsa);唯一 ES256 使用点是 Apple OAuth client_secret 签名(admin/key_store.py:574 注释),当前未配置 Apple provider,且攻击需服务端计时 oracle,实际可利用性极低 | 记入路线图:若启用 Apple OAuth,优先迁移 PyJWT(cryptography 后端,恒定时间);本期不动作 | 已评估关闭 |
| **TEST-1** | test_all_pages.py | 43 页回归在 28/43 处因终端中断(exit -1),已测 28 页全 OK | 终端生命周期 | admin/service-state 等 15 页最近一轮未覆盖 | Phase 4 全量重跑 43/43 | 6 分钟 |

## P2 — 中(可维护性 / 运维 / 卫生)

| ID | 位置 | 现象 | 影响 | 修复建议 | 成本 |
|---|---|---|---|---|---|
| **ARCH-1** | [main.py](file:///c:/Users/xloin/Music/cc/backend/main.py) | 1021 行:lifespan 430 行 + /ws 端点 230 行 + 28 路由挂载 + 4 中间件 | 变更爆炸半径大;WS 逻辑与启动逻辑耦合 | 拆 `realtime/ws_endpoint.py`(WS 迁出)+ `common/bootstrap_stages.py`(lifespan 分阶段) | 1h,Phase 2 方案 |
| **ARCH-2** | key_store.py 1905 行 / execution_orchestrator.py 1653 行 / models.py 1632 行 / upload.py 1220 行 / trader_engine.py 1079 行 | 超长文件 Top5 | 维护成本高,冲突率高 | 列入路线图,不强拆(功能优先) | 路线图 |
| **OPS-1** | [main.py:1007-1015](file:///c:/Users/xloin/Music/cc/backend/main.py#L1007) | `/ready` 直接返回 ready,注释自承"后续可接 DB/Redis 探测" | K8s/compose 就绪探针形同虚设,DB 挂时流量仍打入 | 接 `SELECT 1` + `redis.ping()`,超时 2s,失败 503 | 20 分钟 |
| **DEBT-1** | 仓库根目录 | ~30 个 `_tmp_*`/`_debug_*`/`.log` 残留;`backend/1`、`backend/NUL`(Windows 保留名)、`frontend/=73` 误创建文件;`KIMIK3_REBUILD_PROMPT.md` 与 `KIMI_K3_REBUILD_PROMPT.md` 重复;backend/tools 25 个一次性脚本;tests/manual 15 个调试脚本;screenshots/ 混放 .py | 仓库噪音,新人认知负担,误执行风险 | 分类清理:删除明确临时文件(保留 live_keys.json 等敏感物);tools/manual 归档到 `scripts/archive/`;重复文档去重 | 40 分钟 |
| **CONT-1** | 前后端契约 | 无 OpenAPI schema 自动对账;历史发生过 TraderUpdate schema 不匹配 | 契约漂移只能运行时暴露 | 路线图:CI 加 openapi.json 导出 + 前端类型生成(orval) | 路线图 |

## P3 — 低(一致性 / 体验 / 历史遗留)

| ID | 位置 | 现象 | 修复建议 |
|---|---|---|---|
| **BUG-3** | [risk/routes.py:147](file:///c:/Users/xloin/Music/cc/backend/risk/routes.py#L147) | 默认风控配置占位响应用 `datetime.utcnow()`(naive),与全仓 tz-aware 约定不一致(仅响应展示,不入库) | 改 `datetime.now(timezone.utc)` |
| **BUG-4** | [notifications/routes.py:597](file:///c:/Users/xloin/Music/cc/backend/notifications/routes.py#L597) | 健康检查时间戳用 `datetime.utcnow()`(展示用) | 改 tz-aware |
| **HIST-1** | solo-007/008/009/011/012 | 历史 pending:现货 demo 战报/合约频繁通知/现货小利润验证/VPN 共存文档/全币种验证 | Phase 5 路线图排期 |

## Phase 1 续查项(修复期穿插,当前未定论)

| 项 | 动作 | 时点 | 结论(2026-07-27 批2续) |
|---|---|---|---|
| N+1 深查 | positions/aggregator.py、balance_aggregator.py 循环内 session 逐处复核 | Phase 3 批 2 | ✅ 关闭:无经典 N+1。`_persist` 为单 session 逐行 upsert(per-tenant 锁串行化,5 列等值索引命中,持仓数有界 <50);balance_aggregator 循环均为内存处理,仅 1 次 DB 查询。可选优化(批量 IN)列路线图 |
| pip-audit 依赖 CVE | 容器内跑 `uv run pip-audit` | Phase 3 批 2 | ✅ 关闭:1 个 CVE(ecdsa PYSEC-2026-1325),评估低风险已关闭,见 SEC-3 |
| RLS 表级覆盖清单 | 41 表逐表核对 RLS policy | Phase 3 批 2 | ✅ 关闭并修复(FIX-8):41 表 = 23 表 RLS+policy(19→23)+ 13 共享表无 tenant_id(合规)+ 2 NULL 租户系统日志表(设计待定,ADR-005 步骤 4)+ user_configs 仅 user_id(schema 迁移待确认)+ plugin_submissions 全局共享 |
| pytest --cov 基线 | 容器内跑覆盖率 | Phase 4 | 待执行 |
| 前端 60 页交互抽查 | 按钮→API 映射抽 10 页 | Phase 4 | 待执行(42 页回归已通过 1 轮,见 TEST-1) |

## 优先级排序(影响 × 成本)

```
立即修(Quick Win):BUG-1 → BUG-2 → BUG-3 → BUG-4(合计 ~35 分钟,全部低风险)
本批方案修:OPS-1(20min)→ TEST-1(回归,6min)→ DEBT-1(40min)
Phase 2 方案先行:SEC-1(.env 灰度)→ ARCH-1(main.py 拆分)
路线图:ARCH-2 / CONT-1 / HIST-1
```
