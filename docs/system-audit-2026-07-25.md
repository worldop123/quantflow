# 系统全面审计报告 (2026-07-25)

> 基于真实运行时证据(审计当时 2026-07-25 端口 8001 后端 + 3000 前端实跑,非静态推断)。
>
> **端口迁移说明**:后端端口已于 SC-15(2026-07-25)由 8001 迁移至 8000;本报告为审计当时的历史快照。

## 一、根因排序(按影响面)

### 🔴 P0-1:行情数据采集管道未启动 —— 所有图表/热力图/交易所数据为空的根因 ✅ 已修复

**修复前证据**:
- `GET /api/v1/market/heatmap` → `[]`
- `GET /api/v1/instruments?is_active=true` → `{"items":[],"total":0}`
- `GET /api/v1/instruments/klines?exchange=binance&symbol=BTC/USDT&timeframe=1d` → `{"items":[]}`

**修复后验证**(2026-07-25 重启后端后):
- Instrument 表:0 → **6465** 条交易对
- Heatmap:`[]` → **9 条真实数据**(BTC $64k -1.63%, ETH $1860 -0.96%, SOL $74 -2.42% 等)
- Klines BTC/USDT 1h:0 → **真实 OHLCV**(open 64093.86, close 64040.01)

**修复方案**:新增 [backend/market_data/ingestion.py](file:///c:/Users/xloin/Music/cc/backend/market_data/ingestion.py) `MarketDataIngestion` 单例,
在 [backend/main.py](file:///c:/Users/xloin/Music/cc/backend/main.py#L208-L226) lifespan 启动时调用,串联:
1. `ConnectionManager.discover_all_symbols()`(主网公开 fetch_markets,无需 Key)
2. `MarketDataBus.start()`(行情发布订阅总线)
3. `RestFallbackPoller.start()`(裸 ccxt 拉 ticker/orderbook/kline 落库)
配置项见 [config.py:306-322](file:///c:/Users/xloin/Music/cc/backend/common/config.py#L306-L322)(`market_data_auto_start` / `_default_exchanges` / `_default_symbols` / `_default_timeframes` / `_discover_interval_sec`)。

**根因**:
- [backend/main.py:45-259](file:///c:/Users/xloin/Music/cc/backend/main.py#L45-L259) 的 `lifespan` 启动钩子**没有调用**:
  - `ConnectionManager.discover_all_symbols()`([backend/execution/connection_manager.py:237](file:///c:/Users/xloin/Music/cc/backend/execution/connection_manager.py#L237))→ Instrument 表永远空
  - `MarketDataBus.start()`([backend/market_data/bus.py:57](file:///c:/Users/xloin/Music/cc/backend/market_data/bus.py#L57))→ 行情总线未启动
  - `RestFallbackPoller.start()`([backend/market_data/rest_fallback.py:68](file:///c:/Users/xloin/Music/cc/backend/market_data/rest_fallback.py#L68))→ 没有生产者调用 CCXT `fetch_ohlcv`/`fetch_ticker`
- 后端代码全是真实的(无 mock),但**没有任何模块在拉数据**

**影响**:
- 热力图空白、K线图空白、市场页无数据、首页无市场总览
- 用户感知"所有交易所没联通上" —— 实际是采集管道没跑,不是 API Key 问题

**修复**:在 lifespan 启动 discover_all_symbols(主网公开接口,无需 Key)+ MarketDataBus + RestFallbackPoller(默认币种 × 周期),并加定时刷新。

---

### 🔴 P0-2:前端用 `next dev` 跑 —— 点击菜单/页面卡顿的根因

**证据**:
- 后台任务日志显示 `✓ Starting...` `Ready in 2.5s`(dev 模式特征,prod 是 `Ready in xxx ms`)
- 每次导航触发按需编译(`Compiled / in 6.8s (1019 modules)` 实测)

**根因**:
- `next dev` 模式每次访问新路由都 JIT 编译,首访 6-10 秒
- [frontend/app/(dashboard)/layout.tsx:24-50](file:///c:/Users/xloin/Music/cc/frontend/app/(dashboard)/layout.tsx#L24-L50) 在 `useEffect` 里 `await getCurrentUser()`,期间 `loading=true` 显示**全屏 spinner**,每次路由切换都走这个流程
- `initTheme()` + `registerBuiltinUIPlugins()` 每次挂载都跑

**修复**:
1. 生产用 `pnpm build && pnpm start`(导航从 6s → 200ms)
2. 布局改为非阻塞:用户态用 React Context 缓存,不每次路由都拉
3. dashboard layout 首次加载后才显示 spinner,后续导航不阻塞

---

### 🟡 P1-1:首页数据稀疏

**现状**([frontend/app/(dashboard)/page.tsx:121-180](file:///c:/Users/xloin/Music/cc/frontend/app/(dashboard)/page.tsx#L121-L180)):
- 4 张统计卡:总交易员 / 活跃 / 总 PnL / 总敞口
- 状态条:持仓数 / 今日订单 / 数据质量 / 系统状态
- Top 5 交易员表

**缺失**(用户期望):
- 市场总览(BTC/ETH/主流币价格 + 24h 涨跌)
- AI 决策数(今日)+ 最近 3 条决策(可追溯)
- 通知未读数
- Token 用量(本月消耗 / 配额)
- 风控状态(熔断器)
- 策略表现排行

---

### 🟡 P1-2:多个后端模块无前端 / 前端不全

| 模块 | 后端 | 前端 | 状态 |
|------|------|------|------|
| TradingAgents 多智能体辩论 | `backend/ai/agents/` | `/ai` 仅触发按钮 | ❌ 缺决策历史/辩论回放/实时流 |
| AI 决策追溯(决策日志) | `backend/ai/decision_logs`(待核) | 无 | ❌ 无前端 |
| 知识库 | `backend/ai/knowledge/`(待核) | 无 | ❌ 无前端 |
| 记忆系统 | `backend/ai/memory/`(待核) | 无 | ❌ 无前端 |
| 策略进化库 | `backend/evolution/` | `/evolution` 部分 | ⚠️ 缺进化代际/适应度曲线 |
| 回测 | `backend/backtest/` | `/backtest` | ✅ 完整 |
| 强化学习 | `backend/rl/` | `/rl`? | ⚠️ 待核 |
| MTF 共振 | `backend/mtf/` | `/mtf` | ✅ 完整 |
| 数据质量 | `backend/data_quality/` | `/data-quality` | ✅ 完整 |
| 免费模型网关 | `backend/ai/free_models_routes.py` | `/free-models` | ✅ 完整 |
| 持仓监控 | `backend/positions/` | `/positions` | ✅ 完整 |
| 通知 | `backend/notifications/` | `/notifications` | ✅ 完整 |

---

### 🟢 P2-1:交易所连通性测试结果(44 项,25 通过 / 19 失败)

**通过(25)**:okx_demo / okx_live / bybit_live / qwen / deepseek / siliconflow / cohere / gemini / nvidia_nim / coingecko / coinglass / coinmarketcap / dune / etherscan / solscan / alpha_vantage / finnhub / fred / polygon / alpaca / twelve_data / feishu_webhook / feishu_app / smtp / telegram

**失败(19)分类**:
- **余额不足(非配置问题)**:minimax(402) / claude(400 credit) / kimi(429) / zhipu(429 余额不足) / openai(429 quota)
- **API Key 无效**:binance_testnet(-2015 Invalid API-key) / bybit_testnet(10003 invalid)
- **Key 未配置**:omniroute / mistral / groq / sambanova / cerebras / tencent_hunyuan
- **服务问题**:llm7(model unavailable) / agnes(DNS 解析失败) / ollama(连接失败,本地未启) / oklink(ConnectError) / mimo(400 Unsupported) / together_ai(401)

详细结果:`tests/_key_test_results.json`

---

### 🟢 P2-2:菜单结构已合规(非主要问题)

**现状**([frontend/lib/nav.ts:115-169](file:///c:/Users/xloin/Music/cc/frontend/lib/nav.ts#L115-L169)):
- 5 组(trading / analysis / strategy / account / admin),手风琴折叠
- 总 26 项 ≤ 30 上限,每组 ≤ 8 项,2 级层次
- 符合 project_memory 中的菜单规范

**用户感知"堆叠"可能源于**:
- dev 模式下首屏渲染慢,看着像"堆叠"
- 默认所有组收起只剩标题,点开有动画延迟
- 建议:当前所在组自动展开已实现([sidebar.tsx:191-199](file:///c:/Users/xloin/Music/cc/frontend/components/dashboard/sidebar.tsx#L191-L199)),改 prod 后体感会好

---

## 二、修复优先级

| 优先级 | 任务 | 预期效果 |
|--------|------|----------|
| P0 | 接入行情采集管道(discover + bus + poller) | 热力图/K线/市场页有真实数据 |
| P0 | 前端切 prod 构建 + 布局非阻塞 | 导航 6s → 200ms |
| P1 | 首页补 6 类数据卡 | 数据丰富 |
| P1 | AI 决策历史页(可追溯) | 满足"有迹可循" |
| P1 | 知识库 / 记忆 / 进化前端 | 补齐模块缺口 |
| P2 | 修复 19 个失败 Key | 全量连通 |
| P2 | TradingAgents 前端增强 | 多智能体可视化 |

---

## 三、本次审计未覆盖(需后续)

- 期权页 `/options` 真实数据验证
- 风控熔断器实际触发逻辑
- CI/CD pipeline 设置
- Docker 一键部署脚本验证
- 全部 i18n key 完整性(zh/en 对照)

---

**审计人**:assistant | **审计时间**:2026-07-25 | **方法**:实跑后端+前端+API 调用+读源码
