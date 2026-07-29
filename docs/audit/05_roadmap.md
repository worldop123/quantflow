# QuantFlow 未来优化路线图 (Phase 5 — Roadmap)

> 生成时间:2026-07-27
> 来源:Phase 1 问题矩阵(01_issues_matrix.md)+ Phase 3 修复日志批 4 遗留(03_fix_log.md)+ Phase 4 回归遗留(04_regression_report.md)
> 运行时约束:**5 个交易员 running + 3 个持仓 open,所有 Wave 1 项均不停服;Wave 2 项需自然重启窗口;ADR-005 需用户确认停服窗口**
> 每项标注:收益 / 成本 / 前置依赖。历史 5 个 pending solo(007/008/009/011/012)经逐一代码核查**已全部 completed**(详见各 solo 任务清单进度记录),HIST-1 关闭。

---

## Wave 0 — 随下次后端自然重启(零开发,仅复测)

| # | 项 | 收益 | 成本 | 前置依赖 |
|---|---|---|---|---|
| W0-1 | 复测 FIX-5 `/ready`:DB 挂时返回 503,就绪探针真实生效 | 探针语义真实,K8s/compose 可摘流 | 10 分钟(curl 验证) | 后端重启 |
| W0-2 | 复测 FIX-9 状态机 probe:GET /api/v1/admin/service-states running 计数 4→预期 ~17 | 监控盲区消除,21 服务状态真实 | 10 分钟(API 复测) | 后端重启 |
| W0-3 | 复测 FIX-11/12:`GET /health/pool` 指标 + 对账舱壁行为(recon 池 checkedout 独立起伏,主池不受挤兑) | 池压力有现场,防 QueuePool 事故复发 | 15 分钟(压一轮对账观察) | 后端重启 |
| W0-4 | 复测 FIX-1 报告任务 spawn_background:时/日/周/月报触发后无 "Task was destroyed" 告警 | 定期报告不再静默丢失 | 10 分钟(日志观察) | 后端重启 |

## Wave 1 — 近端优化(不停服,热更新/增量可做)

| # | 项 | 收益 | 成本 | 前置依赖 |
|---|---|---|---|---|
| W1-1 | **SEC-1:.env 明文 key 灰度迁移 KeyStore**(方案已出,02_fix_plans.md)。先验 KeyStore 完整性 → .env 7+ 明文 key(DEEPSEEK/MIMO/QWEN/ZHIPU/KIMI/SILICONFLOW/FEISHU_APP_SECRET)改占位符,KeyStore 热更新兜底 | 消除本地文件即全量密钥的风险;.env 与 KeyStore 双写漂移归零 | 1h(含回滚预案) | 无(灰度方案,不直接删) |
| W1-2 | **event_bus 死信队列**:通知事件解析接收者失败时不再静默丢弃,入 Redis DLQ + 指数退避重试 3 次 + 终败告警 | 通知必达语义闭环(批 4 事故复盘核心遗留) | 2h | 无 |
| W1-3 | **all_tickers 持久化重试缓冲**:3050 条/批 upsert 失败时数据即丢,加内存环形缓冲(容量 3 批)+ 下轮重试 + 连续失败熔断告警 | 行情数据零丢失(批 4 受害方) | 1.5h | 无 |
| W1-4 | **dust 持仓清理**:15 个交易所聚合持仓实证为 dust 历史残留(amount 1e-7~1e-4,trader_id=null,protection_mode=None),提供 admin 一键归档/清理端点 + 前端对账中心入口 | 对账视图去噪,持仓聚合口径干净 | 1h | 无(只动 dust,不碰本系统开仓) |
| W1-5 | **pytest 覆盖率基线 + 低覆盖核心模块补单测**:基线已随本轮回填(04_regression_report.md 第四节);交易内核(trader_engine)/ 风控(position_guard/local_stop_monitor)/ 执行(execution_orchestrator)优先补到 60%+ | 核心交易路径回归有网 | 基线 0(已跑)+ 补测 4-6h | 无 |
| W1-6 | **前端 60 页交互抽查**:按钮→API 映射抽 10 页(43 页 HTTP 层已过,交互层补抽) | 前后端契约运行时缺口早发现 | 1h | 无 |
| W1-7 | **CONT-1:前后端契约 CI 对账**:CI 导出 openapi.json + orval 生成前端类型,契约漂移编译期暴露 | 杜绝 TraderUpdate schema 不匹配类历史事故 | 2h(CI 配置) | 无 |
| W1-8 | **N+1 可选优化**:positions/aggregator.py `_persist` 单 session 逐行 upsert → 批量 IN(持仓数有界 <50,收益有限,顺路做) | 高频聚合 DB 往返减半 | 30 分钟 | 无 |

## Wave 2 — 需重启窗口(与后端下次自然重启/发版窗口合并)

| # | 项 | 收益 | 成本 | 前置依赖 |
|---|---|---|---|---|
| W2-1 | **place_order-in-session ×2 重构**:monitor.py 紧急平仓 / local_stop_monitor.py 止损平仓的会话内网络调用,OrderManager 网络/落库分离(先网络调用,后短会话落库) | 消除批 4 同类"会话夹网络"残留(低频但交易关键路径) | 3h(中等风险,需单测+e2e) | 重启窗口 + W0-3 舱壁行为验证 |
| W2-2 | **ARCH-1:main.py 拆分**(1021 行):`realtime/ws_endpoint.py` 迁出 230 行 /ws 逻辑 + `common/bootstrap_stages.py` lifespan 分阶段(430 行) | 变更爆炸半径收敛,启动逻辑可测 | 2h | 重启窗口(入口文件必重启) |
| W2-3 | **user_configs 表 schema 确认**:仅 user_id 无 tenant_id,确认设计意图(用户级配置跨租户共享 or 补 tenant_id 列),如需补列出迁移脚本 | RLS 覆盖口径完整 | 评估 30 分钟 + 迁移 1h | 用户确认设计意图 |
| W2-4 | **2 张 NULL 租户系统日志表**(llm_call_logs/data_quality_logs)归属设计:系统级共享(显式标 shared)or 强制 tenant_id | ADR-005 步骤 4 前置,RLS 表级口径闭环 | 评估 30 分钟 | 与 ADR-005 合并决策 |

## Wave 3 — 中长期(架构演进 / 需独立环境 / 需停服窗口)

| # | 项 | 收益 | 成本 | 前置依赖 |
|---|---|---|---|---|
| W3-1 | **SEC-2③ ADR-005 实施(RLS 真正生效)**:独立应用角色(非 superuser)创建 + admin GUC bypass 重设计 + DATABASE_URL 切换 + 剩余 4 表查询路径补 set_tenant_id。当前应用以 superuser `cc` 连库,RLS 对 superuser 恒失效,隔离 100% 依赖路由层(路由层已验证完备,无即时泄漏,但纵深防御缺失) | DB 级零信任落地,任一路由层漏洞不再升级为跨租户泄漏 | 4h + 停服窗口 ~15 分钟 | **用户确认停服窗口**(破坏性变更,方案见 02_fix_plans.md ADR-005) |
| W3-2 | **压力测试**:高频行情(4000+ ticker)/ 多交易员并发(50 租户)/ 长连接稳定性,独立 Docker 环境 + 独立 PG | 容量基线与拐点数据 | 1 天(环境+脚本+执行) | 独立环境(实盘 5 交易员不可压) |
| W3-3 | **ARCH-2:超长文件拆分**(key_store.py 1905 / execution_orchestrator.py 1653 / models.py 1632 / upload.py 1220 / trader_engine.py 1079)。功能优先不强拆,随各模块下次大改顺带拆 | 维护成本与冲突率下降 | 各 2-3h | 各模块功能迭代窗口 |
| W3-4 | **SEC-3 条件触发**:若启用 Apple OAuth,迁移 python-jose → PyJWT(cryptography 后端,恒定时间),消除 ecdsa Minerva 侧信道(PYSEC-2026-1325)。当前未配置 Apple provider,JWT 主链路 HS256 不受影响,已评估低风险关闭 | 条件触发,启用前必做 | 1h | 启用 Apple OAuth 决策 |
| W3-5 | **多资产扩展联动**:现货/合约架构向股票等标的扩展(与 solo-003 平台化改造协同,交易所抽象层已就绪) | 产品定位"综合量化交易 + 多资产"落地 | 独立 solo 立项 | solo-003 平台化改造主线 |

---

## 核查节奏建议

| 节奏 | 内容 | 触发 |
|---|---|---|
| **每周(自动)** | CI 跑 test_all_pages.py 43 页回归 + pytest 覆盖率 + /health/pool 指标巡检 | CI 定时 |
| **每月(轻量)** | 依赖 CVE 扫描(pip-audit)+ 池指标/Redis 内存/PG 会话复盘 + 死信队列积压检查 | 人工 1h |
| **每季度(深度)** | 按本审计十维度框架全量复查(功能/Bug/架构/性能/安全/UI/测试/文档/可观测/开源生态) | 人工 1 天 |
| **大版本前(全量)** | 本审计 Phase 0-4 全流程 + 压力测试(W3-2) | 发版窗口 |

## 与本轮修复的衔接

- 本轮(2026-07-27)已交付:FIX-1~12 + 层 0 PG 止血,43/43 页面零 500/403/控制台错误,5 通道通知健康,全程 5 交易员 + 3 持仓零中断。
- Wave 0 四项复测是本轮修复的"最后一公里",随后端下次自然重启闭环。
- Wave 1 八项全部不停服,建议按 W1-2 → W1-3 → W1-1 顺序优先做(通知必达 > 行情零丢失 > 密钥卫生)。
- W3-1(ADR-005)是唯一需要用户决策的破坏性变更,其余全部可自主推进。
