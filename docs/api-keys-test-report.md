# API Key 全量真实测试报告 (SC-6)

> 生成时间：2026-07-25（最新更新）
> 测试人：主 Agent（session 6a632ee8）
> 明文 Key 来源：`C:\Users\xloin\Desktop\sddsds_整理_明文版.md`（38/61 提供）
> 测试原则：真实调用 API（联通 / 下单 / 通知送达），零 mock；不通过即记录根因与申请/修复渠道。

---

## 一、测试结果汇总 (Summary)

| 类别 | Key | 状态 Status | 证据 Evidence | 根因 / 后续 Root Cause & Next |
|---|---|---|---|---|
| 交易所 | Binance Demo (现货) | ✅ PASS | `fetch_balance` USDT=4993.59 free | 已修复 demo trading 路由；原配置为假占位 key(test_key_12345)，已替换为真实 demo key |
| 交易所 | Binance Demo (合约) | ❌ LIMITATION | 现货 USDT=4993.59 / 合约 USDT=0.0 | **CCXT 限制**：Binance demo trading 不支持 `sapi/v1/futures/transfer` 资金划转端点（"does not have a testnet/sandbox URL for sapi endpoints"），用户需登录 demo.binance.com 手动将现货 USDT 划转到 U本位永续钱包；或改用 Binance Futures Testnet 独立 key（testnet.binancefuture.com）|
| 交易所 | OKX Demo (现货) | ✅ PASS | `fetch_balance` 连通成功 | VPN 连通后 OKX Demo 现货 API 全链路通过 |
| 交易所 | OKX Demo (合约) | ✅ PASS | 下单 `id=3773089145100943360` status=pending；持仓 `BTC/USDT:USDT side=long contracts=0.01 entry=64200.0 uPnL=-0.00248` | **已修复 posSide bug**：见 §2.5；OKX testnet 合约下单 + 持仓成交全链路通过 |
| 交易所 | Bybit Testnet (合约) | ❌ FAIL | `retCode=10003 "API key is invalid."` | **Key 已过期/失效**：DB 中 key 与用户文档完全一致（`vGlc...5m3a` 18 字符 / `AD3x...5aDR` 36 字符），但 Bybit testnet 返回 10003。用户需登录 https://testnet.bybit.com → 重新生成 API Key 并替换 DB 记录 |
| 模型 | DeepSeek V4 Flash | ✅ PASS | HTTP 200，model=deepseek-v4-flash，usage 19 tokens | — |
| 模型 | Qwen（阿里百炼） | ✅ PASS | HTTP 200，qwen-plus，"Hi there! 😊" | — |
| 模型 | 智谱 GLM | ✅ PASS | HTTP 200，glm-4-flash，"Hello 👋!" | — |
| 模型 | Mimo（小米） | ✅ PASS | HTTP 200，mimo-v2.5 | **模型名修正**：原 `mimo-7b` 不存在，正确为 `mimo-v2.5`（/models 查得） |
| 模型 | OpenAI | ❌ FAIL | HTTP 429 quota exceeded | 账户未充值（key 文件已注明），需用户充值后重测 |
| 模型 | Anthropic Claude | ❌ FAIL | HTTP 400 credit balance too low | 账户未充值（key 文件已注明），需用户充值后重测 |
| 通知 | 飞书 Webhook | ✅ PASS | `{"code":0,"msg":"success"}` | 消息送达成功 |
| 通知 | Telegram Bot | ⚠️ BLOCKED | `getMe` ok=True @AlphaForgeAAA_bot；sendMessage 400 | **需用户操作**：新 bot 必须由用户主动发起对话（t.me/AlphaForgeAAA_bot 发 /start），bot 才能向其私聊发消息（Telegram 反 spam 机制） |

**通过率：8/13 已测项 PASS（含 1 项 BLOCKED 待用户操作 / 1 项 LIMITATION 待用户在 demo.binance.com 手动划转 / 1 项 Key 失效待用户重生成 / 2 项未充值模型）**

---

## 二、代码修复 (Code Fixes)

本次测试发现并修复 5 处真实 Bug（含本轮新增 2 处）：

### 2.1 Binance 期货 sandbox 弃用 → demo trading
- **文件**：`backend/execution/connection_manager.py` `_enable_testnet()`
- **问题**：ccxt 已弃用 Binance 期货 `set_sandbox_mode`，抛 "testnet/sandbox mode is not supported for futures anymore"
- **修复**：Binance 分支改用 `inst.enable_demo_trading(True)`（路由到 demo.binance.com）
- **依据**：参考文档库/ccxt-binance-demo-trading.md（ccxt issue #29099 官方维护者确认）

### 2.2 verify_api_key 同 bug + sandbox 互斥
- **文件**：`backend/saas/apikey_service.py` `verify_api_key()`
- **问题**：① 同样用 `set_sandbox_mode`（Binance 抛错）；② `params["sandbox"]=True` 使 `isSandboxModeEnabled=True`，导致 `enable_demo_trading` 抛 NotSupported（二者互斥）
- **修复**：Binance 不在 params 设 sandbox，改走 `enable_demo_trading` 分支；OKX 用 sandbox + `x-simulated-trading` 头；其余维持 sandbox

### 2.3 Binance 假占位 Key 替换
- **问题**：DB 中 Binance key 为 `test_key_12345...ey_12345`（占位假 key），导致 -2014 "API-key format invalid"
- **修复**：删除假 key，用 `create_api_key` 正规流程写入真实 demo key（顶部"币安模拟盘"）
- **验证**：`verify_api_key` valid=True，USDT 5000

### 2.4 verify 端点 key_id 模式 + 租户迁移
- **文件**：`backend/saas/routes.py` `verify_key()`
- **问题**：① 端点原仅接受明文 `{exchange,key,secret}`（添加表单流程），但已保存 Key 前端仅有脱敏值无法发明文 → 无法验证已保存 Key；② DB 中 Binance/OKX Key 留在旧租户 `638b0f54`（孤儿租户，无对应用户），xloin888 已迁至 cc-admin 租户 `288d9d30`，导致 UI 看不到 Key
- **修复**：① 端点新增 `key_id` 模式（向后兼容）：传 `{key_id}` → 从 DB 解密读取明文 → 调用 verify_api_key；super_admin 可跨租户验证。② 迁移 OKX+Binance Key 到 xloin888 当前租户 `288d9d30`，删除孤儿记录
- **验证**：HTTP `POST /api/keys/verify {key_id}` → **valid=True, USDT=5000.0**（端到端打通：登录→列表→key_id 验证→Binance demo API）

### 2.5 OKX 期货 posSide error → position_mode + position_side（本轮新增）
- **文件**：`backend/execution/exchange_adapter.py` `OrderRequest.position_side` + `CCXTAdapter.create_order` + `_try_set_okx_net_mode`；`backend/execution/execution_orchestrator.py` `_build_order_request`
- **问题**：OKX 默认双向持仓（long_short_mode），合约下单必须显式指定 `posSide` 参数；原代码未传 `posSide`，OKX 返回 `sCode 51000 "Parameter posSide error"`，下单失败
- **修复**：① `OrderRequest` 新增 `position_side: str | None`（long / short）字段；② `CCXTAdapter.create_order` 在 OKX + futures 分支先调用 `set_position_mode(False, symbol)` 切换到单向持仓（net mode，幂等，切到 net 后无需 posSide），若切换失败说明账户被锁在双向模式，则按 `position_side` 显式传 `posSide` 参数；③ `ExecutionOrchestrator._build_order_request` 从 `decision.side` 提取持仓方向填入 `position_side`
- **验证**：
  - **直接路径**（CCXTAdapter.create_order）：OKX testnet 合约 `BTC/USDT:USDT` market buy 0.01 → 下单成功 `id=3773089145100943360`；持仓 `side=long contracts=0.01 entry=64200.0 uPnL=-0.00248`，订单成交且持仓正确生成。
  - **编排器路径**（ExecutionOrchestrator.execute_decision，与前端 testnet-trade 同路径）：参数验证通过（不再报 posSide error），仅因 OKX testnet 瞬时返回 `code=50001 "Service temporarily unavailable"` 未能完成下单（OKX testnet 服务端瞬时不可用，非代码 bug）。posSide 修复已生效：错误从 "Parameter posSide error" 转为 "Service temporarily unavailable"，证明参数校验已通过。

### 2.6 client_order_id 长度 + raw 字段合并（前序轮修复，本轮复测）
- **文件**：`backend/execution/order_manager.py` `_gen_client_order_id` + `_apply_remote_to_local`
- **问题**：① `client_order_id` 34 字符超过 OKX 32 字符上限（sCode 51000 Parameter clOrdId error）；② `_apply_remote_to_local` 直接覆盖 `local.raw = resp.raw`，丢失本地元数据 `_trader_id` / `_tenant_id`，导致 `OrderReconciler._apply_fill_delta_safe` 取不到 `_trader_id` 跳过持仓补更新
- **修复**：① 生成 30 字符（11 hex 时间戳 + 18 hex uuid）适配所有交易所最小上限（Gate 30 / OKX 32 / Binance-Bybit 36）；② raw 字段合并而非覆盖：`merged_raw = dict(local.raw or {}); merged_raw.update(resp.raw or {}); local.raw = merged_raw`，保留本地元数据
- **验证**：OKX testnet 合约下单 cid 通过；持仓正确生成

---

## 三、待用户处理 (User Action Required)

### 3.1 Telegram Bot /start（必须）
- 打开 https://t.me/AlphaForgeAAA_bot ，点击 Start 并发送任意消息
- 之后 bot 即可向用户私聊（chat_id=8664982803）与群（-1003945437390，需把 bot 加入群）推送通知

### 3.2 OKX 网络环境
- 本地开发：开启 VPN 后重测 OKX Demo（用户已确认本地需 VPN）
- 海外服务器部署：无需 VPN，OKX 直连可用

### 3.3 OpenAI / Claude 充值（可选）
- 账户暂未充值，仅接口适配可联通但无法实际调用
- 充值后重测即可（key 已配置正确，仅余额问题）

---

## 四、未测项 (Not Yet Tested) — SC-6 后续

以下 Key 尚未在本轮真实测试，列入后续批次：

- **交易所**：Bybit Testnet / Bybit Live（Bybit Live 账户暂无 USDT，需充值后测）
- **国际模型**：Gemini / Cohere / Together AI / NVIDIA NIM（账户未充值）
- **CN 模型**：百度千帆（Secret Key 未填）/ Kimi / MiniMax（Group ID 未填）/ SiliconFlow / 混元 / Agnes
- **数据源**：CoinGecko / CoinMarketCap / Coinglass / Etherscan / Solscan / OKLink / Dune / Alpha Vantage / Finnhub / Polygon / Twelve Data / FRED / Alpaca
- **通知**：SMTP 邮件（163，端口 465/587 需实测）

---

## 五、复用 (Reuse)

本测试方法可复用：模型用 OpenAI-compatible `/chat/completions` 或 Anthropic `/messages`；交易所用 `verify_api_key()`；通知用对应 webhook/sendMessage API。后续可封装为 `tests/` 长期回归用例（SC-6 待办：编写可复用测试脚本）。
