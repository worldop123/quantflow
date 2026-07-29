# API Key 缺口分析与配置指南

> 生成时间:2026-07-25(2026-07-26 QF-P3-5 增量更新:补 OAuth 5 provider + SMTP + Email Code + TOTP)
> 数据源:backend/admin/key_store.py 的 `_default_keys()`(已配置 38 项)与用户提供的
> `C:\Users\xloin\Desktop\sddsds_整理_明文版.md` 交叉比对。
> 权威配置文件:`backend/admin/key_store.py`(`KeyStore` 单例,内存加密存储,Fernet + Redis 持久化)。
> 申请渠道:每项均标注官方 `apply_url`。

---

## 0. 总览

系统支持 **9 大类** Key(见 `KeyCategory` 枚举,`key_store.py:131-142`):

| 大类 | enum 值 | 已配置 provider 数 | 缺口数 | 系统级 | 来源任务 |
|---|---|---|---|---|---|
| 交易所 | `exchange` | 5 | 1 (binance_live) | 否(租户级) | SC-6 |
| 中国版模型 | `cn_model` | 10(含 2 不完整) | 2 | 是 | SC-8 |
| 国际版模型 | `global_model` | 7 + 5 空 + custom_llm | 5 | 是 | SC-8 |
| 聚合器 | `aggregator` | 1(omniroute,keyless) | 1 (openrouter,可选) | 是 | SC-8 |
| 本地模型 | `local_model` | 1(ollama,keyless) | 0 | 是 | SC-8 |
| 加密数据源 | `crypto_data` | 7 | 3 | 是 | SC-6 |
| 股票/宏观数据源 | `stock_data` | 6 | 3 | 是 | SC-6 |
| 通知渠道 | `notifier` | 4 | 3 | 是 | SC-6 |
| 第三方登录 | `oauth` | 7(5 国际国内 + 飞书 + 钉钉,均 enabled=False) | 7(用户全部未申请) | 是 | QF-P2-4 + QF-P2-5c |

**已配置**:38 项 Key(全部 Fernet 加密 + Redis 持久化于 `KeyStore` 单例,启动时 `_load_defaults()` 加载 + `load_from_redis()` 覆盖默认值)。
**缺口**:需用户申请/补全 **25 项**(其中 7 项 OAuth provider 全部待用户申请 client_id/secret)。

---

## 1. 配置位置(如何填入 Key)

### 1.1 管理端 UI(推荐)
- **路径**:前端「管理端 → 系统配置 → 密钥仓库」(admin 后台 KeyStore 页面)。
- **分类标签**:9 大类分别对应 9 个 tab(8 个 SC 系列已有 + 1 个 OAuth 段 QF-P2-4 新增)。
- **字段**:每个 provider 的表单字段由 `EXCHANGE_KEY_CONFIG` / `MODEL_KEY_CONFIG` 动态生成
  (见 `key_store.py:161-571`),前端展示脱敏值(`mask_value`),提交 `"***"` 占位表示未变更。
- **热更新**:保存后自动触发 `_try_reload()`(model_router / connection_manager / event_bus),
  **无需重启后端**(`key_store.py:462-463,715-716`)。
- **Redis 持久化**(QF-P1-6):写操作后 fire-and-forget 异步 `save_to_redis()`,
  admin 编辑的值持久化到 Redis hash `keystore:entries`,重启后 `load_from_redis()` 恢复。

### 1.2 直接改代码(仅默认值)
- 编辑 `backend/admin/key_store.py` 的 `_default_keys()` 函数(行 1694+),
  增/改 `_env_entry(KeyCategory.XXX, "provider", "field", default_value="...", always_enabled=True)` 行。
- **注意**:此为默认值,生产环境应通过管理端 UI 覆盖(内存单例,Redis 持久化)。
- **生产持久化**:已实现 Redis 持久化(QF-P1-6),`keystore:entries` hash 存全部 KeyEntry。

### 1.3 环境变量(部分系统级)
- `.env` / `.env.example` 中的 `DEEPSEEK_API_KEY` 等占位;KeyStore 启动时同步覆盖到 `settings`
  (见 `_SETTINGS_MAP`,`key_store.py:934-1023`)。
- **OAuth 字段**:`OAUTH_GOOGLE_CLIENT_ID` / `OAUTH_GITHUB_CLIENT_SECRET` 等 16 项(.env 命名
  与 `config.py:410-445` 字段对齐,见 `_ENV_VAR_OVERRIDES` `key_store.py:66-91`)。
- **SMTP 字段**:`SMTP_HOST` / `SMTP_USERNAME` / `SMTP_PASSWORD` 等 6 项(`.env.example:366-373`)。
- **禁止**将真实 Key 提交进 `.env.example` / 仓库,只填本地 `.env` 或管理端 UI。

---

## 2. 交易所(`exchange`)

### 2.1 已配置(5 个 provider,12 个字段)

| provider | 环境 | 字段 | 状态 |
|---|---|---|---|
| `okx_demo` | 模拟盘 | key/secret/passphrase | ✅ 完整 |
| `okx_live` | 实盘(小额) | key/secret/passphrase | ✅ 完整 |
| `binance_testnet` | 模拟盘 | key/secret | ✅ 完整 |
| `bybit_testnet` | 模拟盘 | key/secret | ✅ 完整 |
| `bybit_live` | 实盘(小额) | key/secret | ✅ 完整(账户暂无 USDT,需充值才能实盘测试) |

### 2.2 缺口(1 项必补 + 3 项可选)

| provider | 缺失 | 申请地址 | 配置位置 | 优先级 |
|---|---|---|---|---|
| `binance_live` | key/secret/提现关闭确认/IP 白名单 | https://www.binance.com/en/my/settings/api-management | 管理端「密钥仓库→交易所→binance_live」 | **高**(实盘测试必备) |
| `gate` | 全部(用户未提供) | https://www.gate.io/myaccount/apiview | 同上→gate | 可选 |
| `bitget` | 全部(用户未提供) | https://www.bitget.com/api-exchange | 同上→bitget(需 passphrase) | 可选 |
| `deribit` | 全部(用户未提供,期权) | https://www.deribit.com/kb/api-key | 同上→deribit | 可选(期权交易) |

**字段定义**(`EXCHANGE_KEY_CONFIG`,`key_store.py:161-198`):
- okx/bitget:`["key","secret","passphrase"]`,required `[key,secret]` (okx) / 全部 (bitget)
- binance/bybit/gate/deribit:`["key","secret"]`,required `[key,secret]`

### 2.3 VPN/海外服务器说明(用户关注)
- 用户本地通过 VPN 代理可连所有交易所;**海外服务器部署后无需 VPN**(直连)。
- 代码层无 VPN 硬编码,`ccxt` 走系统默认网络出口;部署时确保服务器出口 IP 在交易所白名单即可。
- **建议**:实盘 Key 申请时即配置 IP 白名单(海外服务器出口 IP),避免 Key 被滥用。

### 2.4 Binance Demo 合约资金划转限制(已知限制,2026-07-25 测试发现)

**问题**:Binance 模拟盘(`enable_demo_trading(True)` 走 `demo.binance.com` 域名)
支持现货 + 合约行情与下单,但**不支持 `sapi` 端点**(包括 `sapi/v1/futures/transfer` 资金划转)。
CCXT 报错:`NotSupported: binance does not have a testnet/sandbox URL for sapi endpoints`。

**影响**:用户 Binance Demo 现货钱包有 USDT 4993.59,但合约钱包 USDT=0,无法通过代码自动划转,
合约下单报 `InsufficientFunds: Margin is insufficient`。

**用户需手动操作(三选一)**:
1. 登录 https://demo.binance.com →「钱包→现货」→「划转」→ 选择「现货 → U本位永续合约」→ 划转 1000 USDT
2. 改用 Binance Futures Testnet 独立 key(testnet.binancefuture.com,与 demo.binance.com 不同账户体系):
   - 申请地址:https://testnet.binancefuture.com → 登录后右上角「API Key」生成
   - 配置位置:管理端「密钥仓库→交易所→binance_testnet」,需单独 key/secret 字段
3. 走 Binance Live(testnet=False)小额实盘合约(海外服务器部署后,IP 白名单生效)

**代码层处理**(`backend/execution/exchange_adapter.py:_diag_binance_futures.py`):
诊断脚本已检测合约钱包余额,不足时尝试 `sapiPostFuturesTransfer`(捕获 NotSupported),
返回 `BINANCE_FUTURES_RESULT=SKIP` 提示用户手动划转,不阻断主链路。

### 2.5 OKX 双向持仓 posSide 处理(2026-07-25 已修复)

**问题**:OKX 默认双向持仓模式(long_short_mode),合约下单必须显式传 `posSide`(long/short);
原代码未传,OKX 返回 `sCode 51000 "Parameter posSide error"`。

**修复**:`OrderRequest` 新增 `position_side` 字段,`CCXTAdapter.create_order` 先尝试
`set_position_mode(False, symbol)` 切换到单向(net)模式(幂等);失败则按 `position_side`
显式传 `posSide` 参数。详见 `docs/api-keys-test-report.md` §2.5。

---

## 3. 中国版模型(`cn_model`,10 个 provider)

### 3.1 已配置

| provider | 字段 | 状态 | apply_url |
|---|---|---|---|
| `deepseek` | api_key | ✅ 完整 | https://platform.deepseek.com/api_keys |
| `mimo` | api_key + base_url | ✅ 完整 | https://www.xiaomimimo.com/ |
| `qwen`(阿里云百炼) | api_key + base_url | ✅ 完整(Workspace ID 未填,非必需) | https://dashscope.console.aliyun.com/apiKey |
| `zhipu`(智谱 GLM) | api_key | ✅ 完整 | https://open.bigmodel.cn/usercenter/apikeys |
| `tencent_hunyuan` | secret_id + secret_key | ✅ 完整 | https://console.cloud.tencent.com/cam/capi |
| `kimi`(Moonshot) | api_key | ✅ 完整 | https://platform.moonshot.cn/console/api-keys |
| `minimax` | api_key(JWT) + group_id | ✅ 完整(group_id 已从 JWT 解出) | https://platform.minimaxi.com/user-center/basic-information/interface-key |
| `siliconflow` | api_key | ✅ 完整 | https://cloud.siliconflow.cn/account/ak |

### 3.2 缺口(2 项不完整)

| provider | 缺失字段 | 申请地址 | 配置位置 | 说明 |
|---|---|---|---|---|
| `baidu_qianfan` | **secret_key**(空,enabled=False) | https://console.bce.baidu.com/iam/#/iam/apikey/list | 管理端→cn_model→baidu_qianfan | api_key(bce-v3 token)已有,缺 secret_key 导致鉴权失败;补全后改 enabled=true |
| `agnes` | **base_url**(空) | 用户自定义(平台归属未确认) | 管理端→cn_model→agnes | api_key 已有但平台未确认;**需用户告知 Agnes 的 base_url 与模型名** |

### 3.3 模型版本(用户关注「最新版本」)
- DeepSeek:已用 **`deepseek-v4-flash` / `deepseek-v4-pro`**(`MODEL_KEY_CONFIG.deepseek.models`,
  `key_store.py:207`),非退役的 `deepseek-chat` 别名。`.env.example` 的 `LLM_DEFAULT_MODEL` 已更新。
- 各 provider 的 `models` 列表见 `key_store.py:201-571`,用户可在管理端覆盖默认模型 ID。

---

## 4. 国际版模型(`global_model`)

### 4.1 已配置(6 个付费 provider,账户均暂未充值,仅接口适配)

| provider | 字段 | 状态 | apply_url |
|---|---|---|---|
| `nvidia_nim` | api_key | ✅(base_url/model 未填) | https://build.nvidia.com/ |
| `openai` | api_key | ✅ | https://platform.openai.com/api-keys |
| `claude` | api_key | ✅ | https://console.anthropic.com/settings/keys |
| `gemini` | api_key + project_id | ✅ | https://aistudio.google.com/app/apikey |
| `cohere` | api_key | ✅ | https://dashboard.cohere.com/api-keys |
| `together_ai` | api_key | ✅ | https://api.together.ai/settings/api-keys |

### 4.2 缺口(5 个免费 provider,enabled=False,api_key 空)

> 这 5 个是 **免费层 provider**,申请后可显著扩容免费 token 额度,作为 DeepSeek 的 AUX 冗余。
> 核心决策仍由 DeepSeek 承担,免费模型仅承担摘要/翻译/Embedding 等辅助任务(绝不消耗 DeepSeek 配额)。

| provider | 免费额度 | 申请地址 | 配置位置 |
|---|---|---|---|
| `groq` | ~117M token/月(LPU 超低延迟) | https://console.groq.com/keys | 管理端→global_model→groq |
| `cerebras` | Wafer-Scale 超低延迟 | https://cloud.cerebras.ai/ | 管理端→cerebras |
| `sambanova` | RDU 加速 | https://cloud.sambanova.ai/ | 管理端→sambanova |
| `mistral` | ~500K token/月 | https://console.mistral.ai/api-keys | 管理端→mistral |
| `cloudflare_ai` | 10K 神经元/天(需 account_id 拼接 base_url) | https://dash.cloudflare.com/ | 管理端→cloudflare_ai(填完整 base_url) |

### 4.3 已启用(keyless)
- `llm7`:api_key 默认 `"free"`,keyless 开箱即用(`key_store.py:1815-1818` `_default_keys()` 中的 `_env_entry`)。

### 4.4 自定义模型端点(SC-5,用户关注)
- `custom_llm`:5 字段(name/interface/base_url/api_key/model),默认空 + enabled=False。
- **接口类型**:`openai`(OpenAI 兼容 `/chat/completions`)或 `claude`(Anthropic 原生 `/messages`)。
- **配置位置**:管理端「系统配置→自定义模型」或「密钥仓库→global_model→custom_llm」。
- **自动启用**:base_url + api_key + model 三字段均填且启用时,`sync_to_settings` 派生
  `custom_llm_enabled=True`,model_router 自动注册 `CustomLLMProvider`(`key_store.py:1081-1095`
  `sync_to_settings` 末尾的派生逻辑)。
- **用途**:接入 OpenRouter / 本地 vLLM / 第三方网关等任意 OpenAI 兼容 / Claude 接口模型。

---

## 5. 聚合器(`aggregator`)

| provider | 状态 | 申请地址 | 说明 |
|---|---|---|---|
| `omniroute` | ✅ keyless,默认启用 | http://localhost:3001(自托管面板) | 自托管 OpenAI 兼容网关,460+ 免费模型,master key 可选 |
| `openrouter`(可选) | ❌ 未配置 | https://openrouter.ai/keys | 国际聚合器;当前系统未在 MODEL_KEY_CONFIG 注册,如需接入走 `custom_llm` 端点 |

---

## 6. 本地模型(`local_model`)

| provider | 状态 | 申请地址 | 说明 |
|---|---|---|---|
| `ollama` | ✅ keyless(base_url=`http://localhost:11434/v1`,model=`qwen3.5`) | https://ollama.com/download | 用户已配置本地 ollama |
| `vllm` | ❌ 未配置(可选) | https://docs.vllm.ai/ | 走 `custom_llm` 端点接入 |
| `llama.cpp` | ❌ 未配置(可选) | https://github.com/ggerganov/llama.cpp | 走 `custom_llm` 端点接入 |
| `sglang` | ❌ 未配置(可选) | https://github.com/sgl-project/sglang | 走 `custom_llm` 端点接入 |

---

## 7. 加密数据源(`crypto_data`)

### 7.1 已配置(7 个)

| provider | 状态 | apply_url |
|---|---|---|
| `coingecko` | ✅ | https://www.coingecko.com/api/pricing |
| `coinmarketcap` | ✅ | https://pro.coinmarketcap.com/signup |
| `coinglass` | ✅ | https://www.coinglass.com/DeveloperCenter/ApiKey |
| `etherscan` | ✅ | https://etherscan.io/myapikey |
| `solscan` | ✅ | https://solscan.io/account/api |
| `oklink` | ✅ | https://www.oklink.com/account/my-api |
| `dune` | ✅ | https://dune.com/settings/api |

### 7.2 缺口(3 项,当前系统未在 KeyStore 注册 provider)

> 注:这 3 个数据源**当前未在 `_default_keys()` / `MODEL_KEY_CONFIG` 注册**,
> 需先在 `key_store.py` 增加 provider 定义 + 测试逻辑(`_test_crypto_data`,行 911+),再配置 Key。

| provider | 申请地址 | 用途 |
|---|---|---|
| `bscscan` | https://bscscan.com/myapikey | BSC 链上数据 |
| `arbiscan` | https://arbiscan.io/myapikey | Arbitrum 链上数据 |
| `flipside` | https://flipsidecrypto.xyz/ | 链上分析 SQL |

### 7.3 无需 Key
- `defillama`(免费,api_key 空)— 当前未在 KeyStore 注册,fallback 走公共端点。
- `alternative.me` Fear & Greed(无需 Key)。

---

## 8. 股票/宏观数据源(`stock_data`)

### 8.1 已配置(6 个)

| provider | 状态 | apply_url |
|---|---|---|
| `alpha_vantage` | ✅ | https://www.alphavantage.co/support/#api-key |
| `finnhub` | ✅ | https://finnhub.io/register |
| `polygon` | ✅ | https://polygon.io/dashboard/api-keys |
| `twelve_data` | ✅ | https://twelvedata.com/appkeys |
| `fred` | ✅ | https://fredaccount.stlouisfed.org/apikeys |
| `alpaca`(Paper) | ✅ key + secret | https://app.alpaca.markets/paper/dashboard/overview |

### 8.2 缺口(3 项,未在 KeyStore 注册)

| provider | 申请地址 | 用途 |
|---|---|---|
| `nasdaq_data_link` | https://data.nasdaq.com/ | Nasdaq 历史数据 |
| `trading_economics` | https://tradingeconomics.com/ | 宏观经济指标 |
| `tushare` | https://tushare.pro/register | A 股/中国期货数据(需积分) |

### 8.3 无需 Key
- `akshare`(无需 Key,Python 库直接调用)。

---

## 9. 通知渠道(`notifier`)

### 9.1 已配置(4 个)

| provider | 字段 | 状态 | 说明 |
|---|---|---|---|
| `smtp` | host/user/password/port/use_ssl/from_name | ✅(163 邮箱,465+SSL) | 测试:`_test_notifier` SMTP_SSL 登录 + 实发测试邮件(自发自收) |
| `feishu_webhook` | webhook_url | ✅ | 群机器人 incoming webhook |
| `feishu_app` | app_id/app_secret/verification_token/encrypt_key | ✅ | 自建应用(完整四件套) |
| `telegram` | bot_token/user_id/group_id | ✅(用 AlphaForgeAAA bot `8802034849`) | 测试:`_test_notifier` 调 getMe 校验 token |

> AppriseNotifier 已注册,支持 100+ 通知服务(`apprise` 库);但以下 3 个常用渠道
> 当前未在 KeyStore 注册独立 provider,可走 Apprise 通用 URL 接入。

### 9.2 SMTP 配置详解(QF-P2-3 邮箱验证码依赖)

**SMTP 是邮箱验证码 / 忘记密码链路的底层依赖**(`saas/auth_verify_service.py:send_email_code`
调 `EmailNotifier` 发 6 位验证码),配置不完整则验证码功能降级。

#### 9.2.1 字段映射(`key_store.py` ↔ `config.py` ↔ `.env.example`)

| KeyStore 字段 | settings 字段 | .env 变量 | 类型 | 默认值 |
|---|---|---|---|---|
| `host` | `smtp_host` | `SMTP_HOST` | str | ""(必填) |
| `port` | `smtp_port` | `SMTP_PORT` | int | 465 |
| `user` | `smtp_username` | `SMTP_USERNAME` | str | ""(必填) |
| `password` | `smtp_password` | `SMTP_PASSWORD` | str | ""(必填) |
| `use_ssl` | `smtp_use_ssl` | `SMTP_USE_SSL` | bool | true |
| `from_name` | `smtp_from_name` | `SMTP_FROM_NAME` | str | "QuantFlow" |

> 注:`user` 字段在 KeyStore 命名为 `user`(`_ENV_VAR_OVERRIDES` 例外映射到 `SMTP_USERNAME`,
> 见 `key_store.py:53`),对外暴露 settings 字段名为 `smtp_username`(`config.py:309`)。

#### 9.2.2 常见邮箱服务商配置(Gmail / QQ / 163 / Aliyun)

| 服务商 | SMTP_HOST | SMTP_PORT | SMTP_USE_SSL | 备注 |
|---|---|---|---|---|
| **163 邮箱** | `smtp.163.com` | 465 | true | 必须用**授权码**(非登录密码);登录 163 → 设置 → POP3/SMTP/IMAP → 开启 SMTP 并生成授权码 |
| **QQ 邮箱** | `smtp.qq.com` | 465 | true | 必须用**授权码**(非 QQ 密码);登录 QQ 邮箱 → 设置 → 账户 → 开启 SMTP 并生成授权码 |
| **Gmail** | `smtp.gmail.com` | 465 | true | 必须用**应用专用密码**(非账户密码,需两步验证后生成);海外服务器可用,国内需 VPN |
| **阿里云邮件推送** | `smtpdm.aliyun.com` | 465 | true | 企业级;需先在阿里云邮件推送控制台创建发信域名 + 发信地址;每封 0.0005 元 |
| **腾讯企业邮箱** | `smtp.exmail.qq.com` | 465 | true | 企业邮箱;用邮箱密码登录;需管理员在管理端开启 SMTP |
| **Outlook / Office365** | `smtp.office365.com` | 587 | **false**(STARTTLS) | 用账号密码或应用专用密码;`use_ssl=false` 走 SMTP + STARTTLS |

#### 9.2.3 配置示例(163 邮箱)

```env
# .env
SMTP_HOST=smtp.163.com
SMTP_PORT=465
SMTP_USERNAME=your_email@163.com
SMTP_PASSWORD=your_auth_code  # 163 授权码,非登录密码
SMTP_FROM_NAME=QuantFlow
SMTP_USE_SSL=true
```

#### 9.2.4 测试连通性

- **API**:`POST /api/v1/admin/keys/notifier/smtp/test`
- **测试逻辑**(`key_store.py:_test_notifier` L1488-1530):`SMTP_SSL` 登录 + 实际发一封
  测试邮件到自己邮箱(自发自收),验证完整链路(登录 + 投递 + 反垃圾通过)。
- **改进点**(2026-07-26):原实现只登录不发信,管理员测了"通过"但忘记密码仍发不出邮件
  (可能被 163 反垃圾拦截)。改为实发测试邮件,管理员能立即在邮箱收到确认。
- **失败排查**:
  - `535 Error: authentication failed` → 密码用了登录密码而非授权码
  - `554 DT:SPM` → 反垃圾拦截(检查 from_name / 主题 / 内容是否触发规则)
  - 超时 → 检查 VPN(国内连 Gmail 需代理)/ 防火墙端口

### 9.3 缺口(3 项,未在 KeyStore 注册)

| provider | 申请地址 | 配置方式 |
|---|---|---|
| `discord` | https://discord.com/developers/docs/intro → 频道设置 → 集成 → Webhook | Apprise URL `discord://webhook_id/webhook_token` |
| `slack` | https://api.slack.com/messaging/webhooks | Apprise URL `slack://token_a/token_b/token_c/channel` |
| `企业微信` | https://work.weixin.qq.com/api/doc/90000/90136/91770 | Apprise URL 或原生 webhook |

---

## 10. 第三方登录 OAuth + 邮箱验证码 + TOTP(QF-P2-3 + QF-P2-4 + QF-P2-5c)

> **来源**:QF-P2-3(邮箱验证码 + 忘记密码 + Google Authenticator TOTP)+ QF-P2-4(OAuth 第三方登录
> 5 provider:Google / GitHub / 微信 / QQ / Apple)+ QF-P2-5c(solo-018 S-3:飞书 + 钉钉 OAuth)。
> 这是 `KeyCategory.OAUTH` 第 9 大类,2026-07-26 新增。

### 10.1 OAuth provider 字段清单(`MODEL_KEY_CONFIG` `key_store.py:531-570`)

| provider | 字段 | required | .env 变量前缀 | 申请地址 |
|---|---|---|---|---|
| `google_oauth` | client_id / client_secret / redirect_uri | client_id, client_secret | `OAUTH_GOOGLE_*` | https://console.cloud.google.com/apis/credentials |
| `github_oauth` | client_id / client_secret / redirect_uri | client_id, client_secret | `OAUTH_GITHUB_*` | https://github.com/settings/developers |
| `wechat_oauth` | client_id / client_secret / redirect_uri | client_id, client_secret | `OAUTH_WECHAT_*` | https://open.weixin.qq.com/ |
| `qq_oauth` | client_id / client_secret / redirect_uri | client_id, client_secret | `OAUTH_QQ_*` | https://connect.qq.com/ |
| `apple_oauth` | client_id / client_secret / key_id / team_id / redirect_uri | client_id, client_secret, key_id, team_id | `OAUTH_APPLE_*` | https://developer.apple.com/account/resources/identifiers/list |
| `feishu_oauth`(QF-P2-5c) | app_id / app_secret / redirect_uri | app_id, app_secret | `OAUTH_FEISHU_*` | https://open.feishu.cn/app |
| `dingtalk_oauth`(QF-P2-5c) | app_key / app_secret / redirect_uri | app_key, app_secret | `OAUTH_DINGTALK_*` | https://open-dev.dingtalk.com/ |

> 注:`feishu_oauth` 字段名为 `app_id/app_secret`(沿用飞书开放平台术语),
> `dingtalk_oauth` 字段名为 `app_key/app_secret`(沿用钉钉开发者后台术语),
> 与 google/github 等的 `client_id/client_secret` 命名不同,但语义等价。

### 10.2 OAuth 已配置状态(全部 enabled=False,待用户申请)

> 7 个 provider 全部已注册到 `MODEL_KEY_CONFIG` + `_default_keys()`,字段结构完整,
> 但 `client_id` / `client_secret` 等敏感字段默认空(`enabled=False` + `test_status="missing"`)。
> `redirect_uri` 字段非敏感,默认值已填(always_enabled=True),用户改 redirect_uri 即可。
> **登录页仅展示** `enabled=true` 且 `client_id+client_secret` 均非空的 provider
> (`oauth_service.is_provider_configured`),未配置的自动隐藏,不影响其他 provider。

| provider | 状态 | 缺失字段 | 用户操作 |
|---|---|---|---|
| `google_oauth` | ❌ 未配置 | client_id / client_secret | 去 Google Cloud Console 创建 OAuth 2.0 客户端 |
| `github_oauth` | ❌ 未配置 | client_id / client_secret | 去 GitHub Settings → Developer settings → OAuth Apps |
| `wechat_oauth` | ❌ 未配置 | client_id / client_secret | 去微信开放平台创建网站应用(需企业资质) |
| `qq_oauth` | ❌ 未配置 | client_id / client_secret | 去 QQ 互联创建网站应用 |
| `apple_oauth` | ❌ 未配置 | client_id / client_secret / key_id / team_id | 去 Apple Developer 创建 Services ID + 下载 .p8 私钥 |
| `feishu_oauth` | ❌ 未配置 | app_id / app_secret | 去飞书开放平台创建自建应用并启用网页登录 |
| `dingtalk_oauth` | ❌ 未配置 | app_key / app_secret | 去钉钉开发者后台创建应用 |

### 10.3 OAuth 工作原理(`saas/oauth_service.py` + `saas/oauth_routes.py`)

3 个端点(`/api/auth/oauth` 前缀,见 `gateway/router.py` 挂载):
1. `GET /api/auth/oauth/providers` — 列出已配置的 provider(`is_provider_configured` 过滤)
2. `GET /api/auth/oauth/{provider}/login` — 生成 state(Redis 5min TTL + 单次使用 CSRF 保护)+ 302 跳授权页
3. `GET /api/auth/oauth/{provider}/callback?code=...&state=...` — 校验 state + token 交换 + userinfo 拉取 + find-or-create 用户 + 302 跳前端

**Apple 特殊处理**:
- `client_secret` 字段存 `.p8` 私钥**文件路径**(非密钥本身);
- 运行时 `oauth_service._generate_apple_client_secret_jwt` 用 ES256 算法 + `key_id` + `team_id` 动态生成 JWT client_secret(有效期 6 个月,自动续签);
- userinfo 不走单独端点(`userinfo_url=""`),从 `id_token` JWT payload 解析 sub / email / name。

**用户绑定逻辑**:
- 同 provider + subject 直接登录(已绑定用户);
- 邮箱已存在则绑定 oauth_provider/oauth_subject 到现有用户;
- 全新用户自动创建 tenant + user + 4 类默认配置(同 QF-P1-7 注册流程)。

### 10.4 OAuth redirect_uri 配置要点

- **本地开发**:`http://localhost:3000/oauth/callback/{provider}`(默认值,前端 `app/oauth/callback/page.tsx` Suspense 处理)
- **生产部署**:`https://your-domain.com/oauth/callback/{provider}`(必须 HTTPS,Apple 强制要求)
- **微信/QQ/Apple 国内 provider**:必须用已备案域名,`localhost` 不被接受(微信测试可用 `http://127.0.0.1`,但仍需在开放平台配置)
- **配置位置**:管理端「密钥仓库→OAuth→{provider}→redirect_uri」或 `.env` 中 `OAUTH_{PROVIDER}_REDIRECT_URI`
- **后端 OAuth 回调前缀**:`/api/auth/oauth/{provider}/callback`(由后端处理 token 交换 + 用户登录,再 302 跳前端 `/oauth/callback/{provider}?token=...`)

### 10.5 邮箱验证码(Email Code,QF-P2-3)— 复用 SMTP,无独立 Key

**功能**:`saas/auth_verify_service.py:send_email_code` + `verify_email_code`
- 注册 / 登录时发送 6 位 cryptographically secure 验证码到用户邮箱;
- 5 分钟 TTL,5 次失败销毁(防爆破);
- 60 秒发送频控锁(防滥用);
- 防枚举:不暴露邮箱是否存在(未注册邮箱也返回"已发送")。

**所需 Key**:**无独立 Key**,复用 `notifier.smtp` 的 6 字段(host/port/user/password/use_ssl/from_name)。
SMTP 配置不完整则 `send_email_code` 抛 `SMTPNotConfiguredError`,前端展示"邮件服务未配置"。

### 10.6 TOTP(Google Authenticator,QF-P2-3)— pyotp 内置,无 Key

**功能**:`saas/auth_verify_service.py:totp_setup / totp_confirm / totp_disable / totp_status / totp_login_challenge / totp_login_verify`
- 用户在设置页启用 TOTP:后端用 `pyotp.random_base32()` 生成 secret,Fernet 加密落库到 `User.totp_secret`;
- 生成 `otpauth://totp/...` URI + qrcode data URL,前端扫码导入 Authenticator App;
- 启用后登录需输入 6 位动态码(30 秒一周期);
- 5 分钟 challenge token(防重放)+ 邮箱脱敏提示;
- 5 次失败销毁 challenge,需重新发起登录。

**所需 Key**:**无 Key**,`pyotp` 是纯 Python 库(已加 `pyproject.toml:pyotp>=2.9.0`),
TOTP secret 存数据库(`User.totp_secret` Fernet 加密),不需向任何第三方申请凭证。
失败时(`ImportError`)TOTP 功能降级,返回友好错误,不阻断登录主链路。

### 10.7 OAuth + Email Code + TOTP 测试连通性

- **OAuth provider 测试**:当前未在 `_dispatch_test` 实现 OAuth provider 测试逻辑
  (`_dispatch_test` 只支持 exchange / cn_model / global_model / aggregator / local_model / crypto_data / stock_data / notifier 8 类),
  OAuth provider 在管理端「测试」按钮点击会返回 `不支持的分类: oauth`。
  **待办**:后续可在 `_dispatch_test` 加 OAuth 分支,测试方式为调 `oauth_service.is_provider_configured` 校验
  client_id + client_secret 非空,实际 token 交换测试需用户手动点击登录按钮走完整 OAuth 流程。
- **SMTP 测试**:见 §9.2.4(实发测试邮件)。
- **TOTP 测试**:无外部连通性测试,功能测试在浏览器手动走设置页扫码 + 登录页输入动态码。

---

## 11. 测试连通性(用户关注「真实测试才算通过」)

### 11.1 测试入口
- **API**:`POST /api/v1/admin/keys/{category}/{provider}/test`
  (见 `key_store.py:1099-1141` 的 `test_key` 分发逻辑)。
- **管理端 UI**:每个 Key 条目旁有「测试」按钮,调用上述 API。
- **超时**:10 秒(`_TEST_TIMEOUT_SEC = 10.0`,`key_store.py:41`)。
- **零 mock**:失败返回错误(不抛异常),成功返回 `test_status="ok"` + `last_tested` 时间戳。
- **OAuth 例外**:OAuth provider 当前不支持测试按钮(见 §10.7),需走登录页手动测试。

### 11.2 各类测试逻辑
- **交易所**(`_test_exchange`):调 `ccxt` 真实 `fetch_balance()` / `fetch_ticker()`,验证 API 连通 + 权限。
- **模型**(`_test_llm`):OpenAI 兼容端点发 1 条 `chat/completions` 请求(1 token),验证鉴权 + 模型可用。
- **加密数据源**(`_test_crypto_data`,`key_store.py:1357-1426`):
  - coingecko:`GET /coins/markets` + `x-cg-demo-api-key` 头
  - coinmarketcap:`GET /cryptocurrency/map` + `X-CMC_PRO_API_KEY` 头
  - 其余按 provider 调真实端点
- **股票数据源**(`_test_stock_data`,`key_store.py:1429-1479`):调各 provider 真实端点。
- **通知渠道**(`_test_notifier`,`key_store.py:1482-1578`):
  - SMTP:`SMTP_SSL` 登录 + 实发测试邮件(自发自收,见 §9.2.4)
  - Telegram:调 getMe 验证 token(不实际发信,避免打扰用户)
  - 飞书 webhook:发测试卡片到 webhook
  - 飞书 app:调 `tenant_access_token/internal` 端点验证 app_id/app_secret

### 11.3 测试结果落库
- `test_status`:ok / fail / missing / untested
- `last_tested`:ISO8601 时间戳
- 管理端 UI 展示测试状态徽章。

### 11.4 批量测试建议
- 当前无批量测试端点(逐个 provider 调用);**待办**:增加 `POST /api/v1/admin/keys/test-all`
  并发测试全部分类,生成测试报告(可作为 CI/CD 质量门禁)。

---

## 12. 优先补齐清单(建议顺序)

| 优先级 | 项目 | 理由 |
|---|---|---|
| P0 | `baidu_qianfan` secret_key + `agnes` base_url | 已有 api_key 但鉴权失败,补全即解锁 2 个 CN 模型 |
| P0 | `binance_live` Key | 实盘测试唯一缺口(已有 OKX/Bybit Live) |
| P0 | SMTP 完整配置(163/QQ/Gmail 授权码) | QF-P2-3 邮箱验证码 + 忘记密码依赖;不配则注册/登录验证码降级 |
| P1 | OAuth 5 provider(google/github/wechat/qq/apple)client_id/secret | QF-P2-4 第三方登录;提升用户体验,降低注册门槛 |
| P1 | 5 个免费 provider(groq/cerebras/sambanova/mistral/cloudflare_ai) | 免费 token 扩容,AUX 冗余,显著降本 |
| P1 | 真实盘总授权(用户文档第三节) | 未填则 AI Agent 不得执行真实盘测试 |
| P2 | OAuth 飞书 + 钉钉(QF-P2-5c,solo-018 S-3) | 企业内部用户登录,需企业账号 + 备案域名 |
| P2 | bscscan/arbiscan/flipside | 链上数据补全(需先在 KeyStore 注册 provider) |
| P2 | nasdaq/trading_economics/tushare | 宏观数据补全(需先在 KeyStore 注册) |
| P3 | discord/slack/企业微信 | 通知渠道补全(走 Apprise URL) |
| P3 | openrouter(走 custom_llm) | 可选聚合器 |

---

## 13. 配置完整性自检命令

启动后端后,执行以下检查(无需重启):

```bash
# 查询全部 Key 状态(管理端超级管理员 token)
curl -X GET http://localhost:8000/api/v1/admin/keys \
  -H "Authorization: Bearer <ADMIN_TOKEN>" | jq '.[] | {category, provider, field, test_status, enabled}'

# 测试单个 Key
curl -X POST http://localhost:8000/api/v1/admin/keys/cn_model/deepseek/test \
  -H "Authorization: Bearer <ADMIN_TOKEN>"

# 测试交易所连通
curl -X POST http://localhost:8000/api/v1/admin/keys/exchange/okx_demo/test \
  -H "Authorization: Bearer <ADMIN_TOKEN>"

# 测试 SMTP(实发测试邮件到自己邮箱)
curl -X POST http://localhost:8000/api/v1/admin/keys/notifier/smtp/test \
  -H "Authorization: Bearer <ADMIN_TOKEN>"

# 查询已配置的 OAuth provider(前端登录页用)
curl -X GET http://localhost:8000/api/auth/oauth/providers
```

预期:已配置的 38 项 `test_status` 应为 `ok`(真实联通);缺口项 `test_status="missing"`。
OAuth 7 provider 全部未配置时 `/providers` 返回空数组,登录页 OAuth 区域自动隐藏。

---

## 14. 待办(TODO,系统级增强)

1. **KeyStore 持久化**:**已完成**(QF-P1-6),Redis hash `keystore:entries` 持久化,
   `load_from_redis()` 启动时覆盖环境变量默认值,`save_to_redis()` 写操作后 fire-and-forget 持久化。
2. **批量测试端点**:`POST /api/v1/admin/keys/test-all`,作为部署后健康检查 + CI 门禁。
3. **新增 provider 注册**:bscscan/arbiscan/flipside/nasdaq/trading_economics/tushare/discord/slack/企业微信
   需在 `MODEL_KEY_CONFIG` 或独立 config 注册 + 测试逻辑。
4. **OAuth provider 测试逻辑**:`_dispatch_test` 当前不支持 OAuth 类(返回 `不支持的分类: oauth`),
   后续可加分支校验 client_id + secret 非空 + 调 `is_provider_configured`。
5. **`.env.example` 补 OAuth 字段**:当前 `.env.example` 已有 `SMTP_*` 6 项(L366-373),
   但**未补 `OAUTH_*` 16 项**(google/github/wechat/qq/apple × {client_id, client_secret, redirect_uri}
   + apple {key_id, team_id} + feishu {app_id, app_secret, redirect_uri} + dingtalk {app_key, app_secret, redirect_uri}),
   建议在后续 `.env.example` 完善任务中补全(避免用户不知道有这些字段可填)。
6. **密钥轮换告警**:Key 即将过期 / 长期未测试时,通过通知渠道告警。
7. **IP 白名单管理**:实盘 Key 配置时记录绑定 IP,部署迁移时提醒更新白名单。
8. **OAuth 第三方登录用户解绑**:当前 OAuth 绑定后无解绑端点,后续可在 `user_config_router`
   加 `DELETE /api/user/oauth/{provider}` 解绑(需用户密码二次确认)。

---

## 15. 变更历史

| 日期 | 任务 | 变更 |
|---|---|---|
| 2026-07-24 | SC-7 | 初版:88 条 Key 全量清单 + 8 大类 + 状态汇总 + 申请地址 |
| 2026-07-25 | QF-P1-6 | KeyStore Redis 持久化 + 明文 Key 迁出源码(38 项从 .env 加载) |
| 2026-07-26 | QF-P3-5 | 增量更新:新增 §10 OAuth + Email Code + TOTP(7 provider);§9.2 SMTP 配置详解(Gmail/QQ/163/Aliyun);总览 8→9 大类;优先级清单补 SMTP + OAuth;待办补 .env.example OAuth 字段缺失 |
| 2026-07-26 | QF-P3-6 | 新增 captcha provider 切换字段(``CAPTCHA_PROVIDER`` + ``HCAPTCHA_*`` + ``TURNSTILE_*``);3 个 provider(arithmetic/hcaptcha/turnstile)申请地址与配置方式见 ``docs/security-testing-guide.md`` §1 |

---

## 16. Captcha Provider(hCaptcha / Cloudflare Turnstile,QF-P3-6)

> **来源**:QF-P3-6(2026-07-26)扩展 captcha_service 支持 hCaptcha / Cloudflare Turnstile。
> 这是 ``captcha_provider`` 切换字段,不属于 KeyStore 9 大类,通过 ``.env`` 直接配置
> (与 SMTP 字段同款,独立 provider 不走 KeyStore 加密存储——hCaptcha/Turnstile 的 site_key
> 嵌入前端 widget,本身是公开值,无需 Fernet 加密;secret_key 才需保密但仍走 .env 即可)。

### 16.1 字段清单(``backend/common/config.py:464-482`` ↔ ``.env``)

| settings 字段 | .env 变量 | 类型 | 默认 | 说明 |
|---|---|---|---|---|
| ``captcha_provider`` | ``CAPTCHA_PROVIDER`` | Literal["arithmetic","hcaptcha","turnstile"] | ``"arithmetic"`` | provider 路由 |
| ``hcaptcha_site_key`` | ``HCAPTCHA_SITE_KEY`` | str | "" | 嵌入前端 widget(公开值) |
| ``hcaptcha_secret_key`` | ``HCAPTCHA_SECRET_KEY`` | str | "" | 后端 siteverify(私密,走 .env) |
| ``turnstile_site_key`` | ``TURNSTILE_SITE_KEY`` | str | "" | 嵌入前端 widget(公开值) |
| ``turnstile_secret_key`` | ``TURNSTILE_SECRET_KEY`` | str | "" | 后端 siteverify(私密,走 .env) |

### 16.2 申请地址与额度

| Provider | 申请地址 | 免费层额度 | 特点 |
|---|---|---|---|
| **hCaptcha** | https://dashboard.hcaptcha.com/signup | 1000 次/月 | 行为分析 + 视觉挑战;付费层可定制 |
| **Cloudflare Turnstile** | https://dash.cloudflare.com/?to=/:/turnstile/ | 无限次 | Cloudflare 账户即可;无感挑战(无视觉谜题) |

### 16.3 切换流程

1. 在 hCaptcha / Cloudflare 后台创建 site,获得 site_key + secret_key
2. 在 ``.env`` 配置 ``CAPTCHA_PROVIDER=hcaptcha``(或 ``turnstile``)+ 对应 site_key / secret_key
3. **前端适配**(本任务未改 ``captcha-widget.tsx``,留作后续任务):
   - 改 ``frontend/components/auth/captcha-widget.tsx`` 按 ``captcha_provider`` 渲染对应 widget
   - 改 ``frontend/lib/api.ts`` 把 ``captcha_answer`` 字段改为对应 provider 的 token

完整配置与切换示例见 ``docs/security-testing-guide.md`` §1。
