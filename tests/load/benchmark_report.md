# 压测基准报告(Benchmark Report)

> 压测范围:行情 / 下单 / 多租户
> 压测脚本:[`tests/load/locustfile.py`](./locustfile.py)
> 状态:模板(首次执行后填入实测数据,反 vibe coding —— 所有结论须基于真实 Locust 输出)

---

## 一、执行环境

| 项目 | 取值 |
|---|---|
| 执行日期 | YYYY-MM-DD |
| 后端版本 | `cc-backend` 0.1.0(commit: `<sha>`) |
| 部署形态 | □ docker-compose 单机  □ K8s 多副本(__副本) |
| 机器规格 | CPU __核 / 内存 __GB / 磁盘 __ |
| PostgreSQL | timescale/timescaledb:2.17.2-pg16(连接池上限 `pool_size`__) |
| Redis | redis:7-alpine |
| 行情总线 | `MARKET_DATA_BUS=<redis|kafka>` |
| 限流配置 | `RATE_LIMIT_MAX_REQUESTS=200` / `RATE_LIMIT_WINDOW_SECONDS=60` |
| Locust 版本 | locust>=2.31.0(`websockets>=13.0` □已装 / □降级 HTTP 轮询) |

> 压测前需后端已启动(`docker compose up -d`),并预置一个已绑定 testnet API Key 的交易员
> (通过环境变量 `CC_TEST_TOKEN` / `CC_TEST_TENANT_ID` / `CC_TEST_TRADER_ID` 注入),
> 否则 `OrderUser` 将因无 `trader_id` 仅做只读拉取。

---

## 二、压测场景与结论汇总

三个场景对应 `locustfile.py` 的三个 `HttpUser` 类,权重 5:1:1,通过 `-u` 控制总并发。

| 场景 | 类 | 权重 | 目标并发 | 模拟负载 | 目标指标 | 结论 |
|---|---|---|---|---|---|---|
| 行情订阅 | `MarketDataUser` | 5 | 1000 WS 连接 | WS 持仓流 + 期权链 HTTP 查询 | 建连 P99 < 500ms,0 掉线 | □达标 □未达标 |
| 下单链路 | `OrderUser` | 1 | 100 并发 | POST `/testnet-trade` + GET `/orders` | 下单 P95 < 800ms,错误率 < 5% | □达标 □未达标 |
| 多租户 | `MultiTenantUser` | 1 | 100 租户 | 持仓 / 用量 / 风控配置 混合读 | RLS 隔离 0 泄漏,P95 < 300ms | □达标 □未达标 |

### 执行命令记录

```bash
# 行情场景:1000 并发 WS,每秒起 50,跑 120s
locust -f tests/load/locustfile.py MarketDataUser --headless \
    -u 1000 -r 50 -t 120s --host http://localhost:8000

# 混合场景:1200 总并发,权重自动按 5:1:1 分配
CC_TEST_TOKEN=<access_token> CC_TEST_TENANT_ID=<tid> CC_TEST_TRADER_ID=<trader_id> \
locust -f tests/load/locustfile.py --headless -u 1200 -r 50 -t 180s \
    --host http://localhost:8000
```

---

## 三、场景一:行情订阅(MarketDataUser)

### 3.1 指标实测

| 指标 | `ws:positions/stream:connect` | `GET /options/chain` | `GET /positions (poll)` |
|---|---|---|---|
| 请求数 | __ | __ | __ |
| 失败数 | __ | __ | __ |
| 平均延迟(ms) | __ | __ | __ |
| 中位数(ms) | __ | __ | __ |
| P95(ms) | __ | __ | __ |
| P99(ms) | __ | __ | __ |
| RPS | __ | __ | __ |

### 3.2 瓶颈分析

> 填写实际观察到的瓶颈(基于 Locust Web UI 的图表与后端日志)。

- **WebSocket 建连**:
  - 是否出现建连排队?后端 `positions/routes.py` 的 `/stream` 端点为每连接起一个
    Redis pub/sub 订阅协程,1000 连接意味着 1000 个长驻协程 + 1000 条 Redis 订阅。
    若建连 P99 抬升,怀疑 □协程调度开销 □Redis 订阅数上限 □uvicorn worker 单核瓶颈。
  - 实测观察:__
- **期权链 HTTP 查询**:`/api/v1/options/chain/deribit/{underlying}` 直接穿透到 Deribit
  testnet,延迟受交易所 RTT 主导。400/502 为预期(无 API Key / 交易所不可达,脚本已 `success()`)。
  - 实测观察:__

### 3.3 优化建议

- 行情推送走 Redis pub/sub 扇出,单进程承载 1000 连接时应确认 `uvicorn --workers` 与
  `asyncio` 事件循环不在单核打满;必要时横向扩 uvicorn 副本 + sticky WS 路由。
- WS 消息可合并推送(聚合 200ms 窗口的持仓快照),降低写频率。

---

## 四、场景二:下单链路(OrderUser)

### 4.1 指标实测

| 指标 | `POST /testnet-trade` | `GET /orders` |
|---|---|---|
| 请求数 | __ | __ |
| 失败数 | __ | __ |
| 平均延迟(ms) | __ | __ |
| P95(ms) | __ | __ |
| P99(ms) | __ | __ |
| 错误率 | __% | __% |

> `POST /testnet-trade` 链路:AI 决策 → 风控审批 → CCXT 下单 → 回报。400(无 API Key /
> 风控拦截)与 429(限流)被脚本视为预期成功,不计失败。

### 4.2 瓶颈分析

- **交易所 RTT 主导**:真实下单穿透到交易所 testnet,P95 主要受交易所 API 延迟与限频约束,
  非本系统瓶颈。需区分「交易所等待」与「系统内部处理」(看后端日志中
  `execution_orchestrator` 的下单耗时分布)。
- **风控审批**:风控规则引擎串联校验,若 P95 抬升,排查 `risk/engine.py` 是否有同步阻塞。
- **连接复用**:`ConnectionManager` 按 `tenant+exchange+is_testnet` 复用 ccxt 实例,
  100 并发应确认未反复重建连接。

### 4.3 优化建议

- 下单链路对交易所的等待用 `asyncio` 异步化已就绪;风控规则避免在热路径做 DB 同步查询,
  热配置走 Redis 缓存。
- 订单查询 `GET /orders` 应走索引(`tenant_id` + `trader_id` + `created_at`),确认
  `orders` 表有对应索引。

---

## 五、场景三:多租户(MultiTenantUser)

### 5.1 指标实测

| 指标 | `GET /positions (multi-tenant)` | `GET /billing/usage` | `GET /risk/config` |
|---|---|---|---|
| 请求数 | __ | __ | __ |
| 平均延迟(ms) | __ | __ | __ |
| P95(ms) | __ | __ | __ |
| 错误率 | __% | __% | __% |
| RLS 越权泄漏次数 | __ (须为 0) | — | __ (须为 0) |

### 5.2 瓶颈分析

- **RLS 隔离正确性**:每个虚拟用户注册独立租户,100 租户并发拉取各自持仓。压测期间需
  抽查:任意租户的响应中不得出现他租户的持仓(用 `AuditMiddleware` 越权告警计数验证,
  `audit_logs` 中 `security.cross_tenant_denied` 应仅在故意越权测试时出现)。
- **连接池压力**:100 租户并发 → 100 个独立 `SET LOCAL app.tenant_id` 会话,需确认
  `AsyncSessionLocal` 的 `pool_size` / `max_overflow` 足够,否则出现等待连接的延迟尖峰。
- **配置查询**:`risk/config/{tenant_id}` 与 `billing/usage` 应命中缓存,若 P95 高,排查
  是否每次回源 DB。

### 5.3 优化建议

- RLS 在数据层兜底,`AuditMiddleware` 在应用层早筛租户级资源路径,两层叠加降低无效请求
  触达 DB。压测后核对 `audit_logs` 中越权告警数量是否符合预期。
- 多租户热配置(风控阈值 / 配额)建议 Redis 缓存 + 写时失效,避免每请求回源。

---

## 六、整体瓶颈与优化结论

> 基于以上三场景实测,填写系统级瓶颈排序与优化优先级。

### 6.1 瓶颈排序(按影响降序)

1. __
2. __
3. __

### 6.2 优化项与优先级

| 优化项 | 影响场景 | 优先级 | 负责人 | 预期收益 | 状态 |
|---|---|---|---|---|---|
| uvicorn 横向扩副本 + WS sticky 路由 | 行情 | P0 | | 1000 连接稳定 | □ |
| 风控热配置 Redis 缓存 | 下单 / 多租户 | P1 | | P95 下降 __% | □ |
| DB 连接池扩容 + 索引核对 | 多租户 | P1 | | 连接等待消除 | □ |
| WS 消息聚合推送 | 行情 | P2 | | 写频率下降 | □ |

### 6.3 回归验证

优化后重跑同一压测脚本,对比本次基线,确认:
- [ ] 行情 1000 WS 连接建连 P99 下降至目标值以内,0 掉线
- [ ] 下单 P95 达标,错误率 < 5%(扣除预期 400/429)
- [ ] 多租户 RLS 越权泄漏次数 = 0,P95 达标

---

## 七、附:Locust 原始统计(粘贴处)

```
# 在此粘贴 locust --headless 结束时打印的统计表(Type/Name/Req/Fails/Avg/Min/Max/P95/P99)
```
