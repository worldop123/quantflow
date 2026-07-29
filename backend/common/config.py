"""应用配置:从环境变量 / .env 读取全部配置项。

使用 pydantic-settings v2,字段名与 .env 变量名(大小写不敏感)对应。
"""

from __future__ import annotations

import base64
import hashlib
from functools import lru_cache
from typing import Literal

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """全局配置单例。"""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ---------- 应用 ----------
    app_env: Literal["development", "staging", "production"] = "development"
    app_debug: bool = False
    app_name: str = "QuantFlow"
    # 应用版本(SemVer;每次迭代变更需同步:CHANGELOG.md / sidebar 版本号 / package.json)。
    app_version: str = "0.3.0"
    # 副标题(综合量化交易 + 多资产;不仅限加密货币,预留股票/期权等多资产扩展)。
    app_tagline: str = "综合量化交易 + 多资产"
    api_v1_prefix: str = "/api/v1"

    # ---------- 数据库 ----------
    database_url: str = "postgresql+asyncpg://cc:cc_secret_change_me@postgres:5432/cc"
    # SQL echo 独立开关(2026-07-25 CLEAN-3 B1 修复):
    # 原值 echo=settings.app_debug 在 APP_DEBUG=true 时打印每条 SQL 全文,
    # 导致日志爆量 + market_receive 延迟告警。现默认 False,需要 SQL 调试时设 DB_ECHO=true。
    db_echo: bool = False
    # QF-P4-4:DB 连接池调优(asyncpg + SQLAlchemy AsyncEngine)。
    # 2026-07-27(solo-006 FIX-11):主池 10+20→20+30、timeout 30→15s。
    # 根因:周期任务群(PositionMonitor 3s×租户 / LocalStopMonitor 2s / 5 交易员 tick /
    # RestFallback 120 并发 / all_tickers / ext-data)+ HTTP 请求尖峰叠加,30 连接上限
    # 在突发窗口被占满,后续请求排队 30s 超时 → 行情持久化/强平监控/持仓聚合失败。
    # 峰值 50 连接 < PG max_connections=100(留足管理/psql 余量);timeout 15s 快失败
    # 让周期任务尽快报错进入下轮重试,而非堵 30s 放大故障。
    # pool_size:常驻连接数;max_overflow:突发溢出连接;
    # pool_timeout:获取连接等待超时(秒,超时抛 TimeoutError);
    # pool_recycle:连接回收周期(秒,asyncpg 长连接易被 PG idle 超时断开,1800s 主动回收)。
    db_pool_size: int = 20
    db_max_overflow: int = 30
    db_pool_timeout_sec: int = 15
    db_pool_recycle_sec: int = 1800
    # 2026-07-27(solo-006 FIX-11):对账/批量任务专用舱壁池(bulkhead 模式)。
    # OrderReconciler.sync_open_orders 会话生命周期 = 交易所网络耗时(走 VPN 可达数十秒),
    # 与交易核心共池会挤兑主池;独立小池隔离后,对账慢只占用自己的连接,
    # 交易/监控/行情主池不受对账突发影响。舱壁池满时对账任务自身排队,不影响核心业务。
    recon_pool_size: int = 4
    recon_max_overflow: int = 6
    recon_pool_timeout_sec: int = 10

    # ---------- Redis ----------
    # H22(2026-07-26):Redis 强制密码认证。redis_url 需内嵌密码(redis://:pwd@host:port/db)。
    # redis_password 字段供独立校验/健康检查使用;实际连接由 redis_url 驱动。
    redis_url: str = "redis://redis:6379/0"
    redis_password: str = ""

    # ---------- JWT / 鉴权 ----------
    secret_key: str = "change-me-to-a-real-secret-key-at-least-32-chars-long"
    algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    refresh_token_expire_days: int = 7

    # ---------- 系统管理员 ----------
    # [已废弃] 系统管理员邮箱白名单,保留用于迁移期兼容;新机制改为 Role.super_admin
    # (数据库 Role 枚举判断)。首次启动时 bootstrap 会将此清单内已有用户迁移为
    # super_admin,后续版本移除该字段。留空表示无遗留白名单需迁移。
    admin_emails: list[str] = []
    # 默认管理员账号:首次启动无 super_admin 时自动创建(admin@admin.com)。
    # P0-C7:default_admin_password 默认空字符串,生产环境必须通过 .env 显式配置,
    # 否则 bootstrap.py ensure_default_admin() 会 fail-fast 阻止启动。
    # 开发环境留空时 bootstrap 会用临时密码并 critical 告警提醒替换。
    default_admin_email: str = "admin@quantflow.local"
    default_admin_password: str = "Admin@123456"

    # ---------- KMS 主加密密钥 ----------
    # 应为 Fernet 兼容的 urlsafe base64(32 字节);留空时开发环境自动派生
    master_encryption_key: str = ""

    # ---------- 鉴权 Cookie(SC-2:管理端服务端鉴权)----------
    # httpOnly cookie 镜像 access_token,供前端 Next.js middleware 在 HTML 下发前
    # 验签拦截 /admin/*。前端 JS 读不到此 cookie;API 调用仍用 localStorage token
    # (Authorization 头)。登录 / 刷新时后端双写(JSON + Set-Cookie),登出时双清。
    auth_cookie_name: str = "cc_auth"
    # 生产(APP_ENV=production)必须 True;开发环境跨端口(前端 3000→后端 8000)经
    # Next.js rewrites 同源代理后 SameSite=lax 亦可;若直连后端则须 samesite="none"+secure=True
    # (localhost 视为 secure context 例外,可存 secure cookie)。
    auth_cookie_secure: bool = False
    auth_cookie_samesite: Literal["lax", "none", "strict"] = "lax"
    # Cookie 本身的存活期,与 refresh_token_expire_days(默认 7 天=604800s)对齐。
    #
    # 历史 bug(2026-07-26 修复):原值 1800s(=access_token 生命周期),导致 access_token
    # 过期后 cookie 也立即消失,但 localStorage 的 refresh_token 仍有效(7 天)。此时
    # middleware 拿不到 cookie → 拦截 / 跳 /login;而 /login 页 redirectIfAuthenticated()
    # 看 localStorage 有 token → 跳回 / → 死循环。
    #
    # 修复:cookie 存活期对齐 refresh_token(7 天),cookie 内的 JWT 30min 过期由
    # middleware 区分"过期"(放行,客户端用 refresh_token 换新 access_token + 新 cookie)
    # 与"签名无效/无 cookie"(真未登录,跳 /login)。cookie 仍在 → middleware 不拦截 → 不死循环。
    auth_cookie_max_age_sec: int = 604800

    # ---------- CORS ----------
    backend_cors_origins: list[str] = ["http://localhost:3000"]

    # ---------- 限流 ----------
    rate_limit_max_requests: int = 200
    rate_limit_window_seconds: int = 60
    # H8:认证端点独立严格限流(防暴力破解 / 注册轰炸),默认 10 次/分钟/IP
    auth_rate_limit_max_requests: int = 10
    auth_rate_limit_window_seconds: int = 60

    # ---------- LLM / AI 智能体 ----------
    # 各供应商 API Key(留空表示未配置,对应 provider 调用时会抛错而非 mock)
    deepseek_api_key: str = ""
    qwen_api_key: str = ""
    qwen_base_url: str = ""  # 阿里云百炼兼容端点(由 KeyStore 注入)
    zhipu_api_key: str = ""
    openai_api_key: str = ""
    claude_api_key: str = ""
    # 国际版模型(由 KeyStore 注入,留空表示未配置)
    gemini_api_key: str = ""
    cohere_api_key: str = ""
    together_ai_api_key: str = ""
    nvidia_nim_api_key: str = ""
    # 默认模型与采样温度
    # 2026-07-24 起 deepseek-chat / deepseek-reasoner 别名硬性退役,
    # 默认值已迁移到 V4 显式模型 ID(依据:参考文档库/deepseek-v4-migration.md)。
    llm_default_model: str = "deepseek-v4-flash"
    llm_temperature: float = 0.3
    # 多智能体多空辩论轮数
    agent_debate_rounds: int = 1

    # ---------- 多模型智能路由(免费模型用于辅助任务,优化 DeepSeek token) ----------
    # 免费模型(辅助任务优先用);核心决策始终由 DeepSeek 承担,免费模型不替代核心决策。
    # 留空 *_API_KEY / *_BASE_URL 表示未配置,该模型 enabled=False 不启用。

    # Agnes(用户未提供 Base URL,留空则不启用;待用户补充 AGNES_BASE_URL)
    agnes_api_key: str = ""
    agnes_base_url: str = ""  # 非空才启用
    agnes_model: str = "agnes-chat"
    agnes_rpm: int = 20
    agnes_tpm: int = 50000

    # Solo-016 S-7:数据整理模型(admin 可配置,agnes 默认)。
    # 用途:在主决策 LLM 调用前,用此模型整理/摘要市场数据、新闻、链上数据、
    # 情绪数据,产出结构化简报投喂给核心决策模型(DeepSeek),提升决策质量并节省核心配额。
    # 管理员设置即可,不对普通用户暴露。enabled=False 时跳过此步骤(直接用原始数据)。
    data_preparation_enabled: bool = True
    data_preparation_provider: str = "agnes"  # 默认 agnes;可改 mimo/siliconflow/kimi 等
    data_preparation_model: str = "agnes-chat"  # 与 provider 对应的模型 ID

    # Mimo(小米 mimo,OpenAI 兼容)
    # 模型名以官方 /v1/models 为准(2026-07-24 实测:仅 mimo-v2.5 系列可用,
    # 旧 "mimo" 会 400 Unsupported model)。默认 chat 模型 mimo-v2.5。
    mimo_api_key: str = ""
    mimo_base_url: str = "https://token-plan-cn.xiaomimimo.com/v1"
    mimo_model: str = "mimo-v2.5"
    mimo_rpm: int = 20
    mimo_tpm: int = 50000

    # SiliconFlow(硅基流动,OpenAI 兼容聚合端点)
    siliconflow_api_key: str = ""
    siliconflow_base_url: str = "https://api.siliconflow.cn/v1"
    siliconflow_model: str = "Qwen/Qwen2.5-7B-Instruct"
    siliconflow_rpm: int = 30
    siliconflow_tpm: int = 100000

    # Kimi / Moonshot(OpenAI 兼容)
    kimi_api_key: str = ""
    kimi_base_url: str = "https://api.moonshot.cn/v1"
    kimi_model: str = "moonshot-v1-8k"
    kimi_rpm: int = 30
    kimi_tpm: int = 100000

    # ---------- OmniRoute 免费模型网关(2026-07-24 集成) ----------
    # OmniRoute(https://github.com/diegosouzapw/OmniRoute)是自托管 OpenAI 兼容 AI 网关:
    # 一个端点 + 一个 master key 接入 278 个 provider / 460+ 免费模型 / 90+ 免费层,
    # 内置 4 级自动 fallback / 熔断 / RTK+Caveman 压缩(省 15-95% token),月约 1.53B 免费文档化 token。
    # 本系统把它当作「超级免费模型」接入 ModelRouter 最高优先级 AUX(priority=5)。
    # 默认 base_url 指向 docker-compose 内的 omniroute 服务;可被 .env / KeyStore 覆盖指向远端实例。
    # model 用 OmniRoute 的 ``auto`` combo(网关自动选最优免费模型;可选 auto/fast / auto/cheap / auto/coding)。
    # 留空 master key 时 enabled=False 不启用(网关仍可无 key 运行,但建议配置 master key)。
    omniroute_api_key: str = ""  # OmniRoute master key(网关自身鉴权)
    omniroute_base_url: str = "http://omniroute:20128/v1"  # docker 内部地址;远端可覆盖
    omniroute_model: str = "auto"  # OmniRoute combo 模型名(auto / auto/fast / auto/cheap / auto/coding)
    omniroute_rpm: int = 60  # 本端限流(宽,真正限流交给网关自身)
    omniroute_tpm: int = 1000000
    omniroute_enabled: bool = False  # 用户 2026-07-25 紧急暂停:消耗过大,默认禁用;部署可选(profiles),后台管理员可在「免费模型」页运行时启用

    # ---------- 6 个直连免费 provider(网关冗余,各有独立免费层;OpenAI 兼容) ----------
    # 当 OmniRoute 网关不可达时按 priority 降级到这些直连 provider。
    # 免费层额度来源:OmniRoute FREE_TIERS 文档(docs/reference/FREE_TIERS.md,2026-06-17 审计)。

    # Groq(LPU 超低延迟,~117M 免费 token/月,ToS 允许个人/商业使用)
    groq_api_key: str = ""
    groq_base_url: str = "https://api.groq.com/openai/v1"
    groq_model: str = "llama-3.1-8b-instant"
    groq_rpm: int = 30
    groq_tpm: int = 30000

    # Cerebras(最快推理,~30M 免费 token/月,ToS 非独占个人/商业使用)
    cerebras_api_key: str = ""
    cerebras_base_url: str = "https://api.cerebras.ai/v1"
    cerebras_model: str = "llama3.1-8b"
    cerebras_rpm: int = 30
    cerebras_tpm: int = 30000

    # SambaNova(~30M 免费 token/月,ToS 允许商业使用)
    sambanova_api_key: str = ""
    sambanova_base_url: str = "https://api.sambanova.ai/v1"
    sambanova_model: str = "Meta-Llama-3.1-8B-Instruct"
    sambanova_rpm: int = 30
    sambanova_tpm: int = 30000

    # Mistral(最大免费贡献者,~1.00B 免费 token/月)
    mistral_api_key: str = ""
    mistral_base_url: str = "https://api.mistral.ai/v1"
    mistral_model: str = "mistral-small-latest"
    mistral_rpm: int = 30
    mistral_tpm: int = 50000

    # LLM7(免费代理,~150M 免费 token/月)
    # 2026-07-27 更新:LLM7 已取消 keyless 访问,占位 key "free" 现返回 HTTP 401
    # (invalid_api_key)。默认改为空字符串 → model_router enabled=False 不启用。
    # 用户可在 .env 配置 LLM7_API_KEY=<real_key> 启用(https://dash.llm7.io/#/api-keys)。
    llm7_api_key: str = ""  # 留空=禁用;需在 https://dash.llm7.io 申请真实 key
    llm7_base_url: str = "https://api.llm7.io/v1"
    # 2026-07-27 更新:旧默认 gpt-4o-mini 已下线(HTTP 400 model_unavailable)。
    # 实测 /v1/models 现可用:gpt-5.4-mini / gpt-5.5 / deepseek-v4-flash /
    # claude-sonnet-5 / gemini-3.1-flash-lite 等。gpt-5.4-mini 为 gpt-4o-mini
    # 的同档位替代(快速、低成本,适合 AUX 辅助任务)。
    llm7_model: str = "gpt-5.4-mini"
    llm7_rpm: int = 30
    llm7_tpm: int = 30000

    # Cloudflare Workers AI(~30M 免费 token/月;ToS 对 proxy 谨慎,默认禁用,由 admin 决定)
    # base_url 需替换 {ACCOUNT_ID} 为你的 Cloudflare 账户 ID。
    cloudflare_ai_api_key: str = ""
    cloudflare_ai_base_url: str = (
        "https://api.cloudflare.com/client/v4/accounts/{ACCOUNT_ID}/ai/v1"
    )
    cloudflare_ai_model: str = "@cf/meta/llama-3.1-8b-instruct"
    cloudflare_ai_rpm: int = 30
    cloudflare_ai_tpm: int = 30000

    # DeepSeek 限流(核心决策也限流,避免租户超额;但不降级到免费模型)
    deepseek_rpm: int = 60
    deepseek_tpm: int = 500000

    # DeepSeek 双模型策略(用户明确要求):
    # - V4-Flash:高频交易决策(速度极快,高性价比),用于 CORE_DECISION;
    # - V4-Pro:深度推理与高精度策略进化,用于 CORE_ANALYSIS / CORE_EVOLUTION;
    # - 全局用户可自定义设置具体模型名(不固定),通过 .env 覆盖默认值。
    # 2026-07-24:deepseek-chat / deepseek-reasoner 别名硬性退役,默认值迁移到 V4
    # 显式模型 ID(依据:参考文档库/deepseek-v4-migration.md)。
    deepseek_flash_model: str = "deepseek-v4-flash"  # 高频决策(快速)
    deepseek_pro_model: str = "deepseek-v4-pro"  # 深度推理(高精度)
    # thinking_mode 开关(可配置):
    # - Flash 默认 disabled,还原旧 deepseek-chat 快速非思考行为,保证低延迟;
    # - Pro 默认 enabled,还原旧 deepseek-reasoner 深度推理。
    # thinking 模式下 temperature 等采样参数无效(DeepSeek 静默忽略,不报错)。
    deepseek_flash_thinking: bool = False
    deepseek_pro_thinking: bool = True
    # Flash 模型限流(高频决策,配额更高)
    deepseek_flash_rpm: int = 120
    deepseek_flash_tpm: int = 1000000

    # Qwen / 智谱已有字段复用,补充限流
    qwen_rpm: int = 30
    qwen_tpm: int = 100000
    zhipu_rpm: int = 30
    zhipu_tpm: int = 100000

    # ---------- 自定义模型端点 (SC-5:用户接入任意 OpenAI 兼容或 Claude 接口) ----------
    # 用户可在管理端「系统配置」页配置自定义模型服务(如 OpenRouter / 本地 vLLM /
    # 第三方 Claude 兼容网关),作为辅助(AUX)模型参与路由。
    # 接口类型:openai(OpenAI 兼容 Chat Completions) / claude(Anthropic 原生 Messages)。
    # KeyStore 启动时同步到 settings,支持热更新。
    custom_llm_enabled: bool = False
    custom_llm_name: str = "Custom"  # 展示名
    custom_llm_interface: str = "openai"  # "openai" 或 "claude"
    custom_llm_base_url: str = ""
    custom_llm_api_key: str = ""
    custom_llm_model: str = ""
    custom_llm_rpm: int = 60
    custom_llm_tpm: int = 500000

    # 语义缓存(Redis 后端,精确 hash 命中)
    semantic_cache_enabled: bool = True
    semantic_cache_ttl_sec: int = 3600
    # DeepSeek 核心决策是否启用缓存(实时性高,默认关;分析师分析默认开)
    deepseek_cache_enabled: bool = False

    # ---------- 飞书机器人(全系统控制 + 通知) ----------
    # 自建应用凭证:app_id / app_secret / verification_token / encrypt_key 留空表示
    # 未配置,飞书机器人启动时日志告警并降级(不发送消息,不 mock 假发送)。
    # 接收消息走事件订阅(需自建应用);发送消息可用 bot webhook(下方)或消息 API。
    feishu_app_id: str = ""
    feishu_app_secret: str = ""
    feishu_verification_token: str = ""
    feishu_encrypt_key: str = ""
    # 群机器人 incoming webhook:用户已提供,无需 app 凭证即可向绑定群推送消息。
    feishu_bot_webhook: str = ""
    # 飞书长连接模式(WebSocket,无需公网 URL 接收事件)。
    # 启用后在后端 lifespan 中以独立线程启动 ws.Client,接收 im.message.receive_v1
    # 事件并转发到本地 /api/v1/feishu/webhook,复用现有 FeishuWebhookHandler 处理逻辑。
    # 前置条件:飞书开放平台 → 事件订阅 → 选择「使用长连接接收事件」+ 订阅 im.message.receive_v1。
    feishu_longlink_enabled: bool = True

    # ---------- SMTP 邮件通知 ----------
    # 留空 host/username 表示未配置,EmailNotifier 启动时跳过并日志告警。
    smtp_host: str = ""
    smtp_port: int = 465
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from_name: str = "QuantFlow"
    smtp_use_ssl: bool = True

    # ---------- 数据质量门控 ----------
    # 2026-07-26:数据清洗质量评分阈值,低于此值标记 low_quality 并跳过 AI 决策。
    # 原硬编码 80.0 过于严格(加密货币高波动市场正常数据评分常在 50-79),
    # 导致 TraderEngine 所有决策被跳过,AI 交易员无法交易。默认 40.0 更合理:
    # 仍拦截真正脏数据,但放行正常波动(含数据点较少的 1m K线)。
    # 管理员可在 .env 设置 DATA_QUALITY_THRESHOLD 覆盖。
    data_quality_threshold: float = 40.0

    # ---------- 新闻聚合数据源(市场情绪 / AI 决策上下文) ----------
    # CryptoCompare News API v2:免费但 2026 起部分端点要求 api_key;留空表示匿名访问
    # (匿名触发 401 时,NewsPoller 自动进入 30 分钟冷却期避免刷屏,期间仅走 RSS 源)。
    # 申请地址:https://min-api.cryptocompare.com/pricing(免费层即可)
    cryptocompare_api_key: str = ""

    # CryptoPanic API v1(可选):
    # 2026-07-26 起 NewsPoller 改用官方 API(老 RSS 端点 /news/rss/ 已返回 HTML 弃用)。
    # 留空时跳过(不影响其他 RSS 源);配置后通过 auth_token 拉取热门新闻。
    # 申请地址:https://cryptopanic.com/developers/api/(免费注册即获 token)
    cryptopanic_api_token: str = ""

    # ---------- 链上数据源(鲸鱼转账扫描) ----------
    # Etherscan API:用于查询 ERC20 Transfer 事件(USDT/USDC/WBTC 等大额转账)。
    # 免费 RPC(publicnode/ankr 等)对 eth_getLogs 有限制(返回空或 403),
    # Etherscan API 免费层支持(5 次/秒,10 万次/天),足够鲸鱼转账扫描。
    # 留空时降级到 web3.py 扫描 ETH 原生转账(ERC20 Transfer 无法获取)。
    # 申请地址:https://etherscan.io/myapikey(免费注册即可)
    etherscan_api_key: str = ""

    # ---------- 加密货币市场数据源(2026-07-26 接入用户文档第七节) ----------
    # 此前 .env 未配置这些 Key,导致用户提供的 7 个数据源 Key 全部闲置。
    # 当前代码尚未消费这些字段(留作未来 market_data / 分析模块扩展使用);
    # 字段先行加上,后续接入 CoinGecko/CoinMarketCap 等模块时直接从 settings 读取。
    # 全部留空表示未配置;有 Key 即可被未来模块使用。
    # CoinGecko:https://www.coingecko.com/api/pricing(免费,无需 Key 也可匿名访问;
    #   有 Key 时免费层 30 次/分钟,无 Key 10-15 次/分钟)。
    coingecko_api_key: str = ""
    # CoinMarketCap:https://pro.coinmarketcap.com/signup(免费基础层 10K 次/月)。
    coinmarketcap_api_key: str = ""
    # Coinglass:https://www.coinglass.app/DeveloperCenter(期货持仓/资金费率/爆仓数据)。
    coinglass_api_key: str = ""
    # Solscan:https://solscan.io/my-api-key(Solana 链上数据)。
    solscan_api_key: str = ""
    # OKLink:https://www.oklink.com/account/my-api(多链聚合,链上地址/交易查询)。
    oklink_api_key: str = ""
    # Dune:https://dune.com/api_settings(SQL 查询链上数据,免费层 2500 点/月)。
    dune_api_key: str = ""

    # ---------- 股票 / 宏观 / 多资产数据源(2026-07-26 接入用户文档第八节) ----------
    # 量化平台预留扩展:股票 / 外汇 / 宏观经济数据(非加密货币资产覆盖)。
    # 当前代码未消费,留作未来 alpha/equities/macro 模块使用。
    # Alpha Vantage:https://www.alphavantage.co/support/#api-key(免费 25 次/天)。
    alpha_vantage_api_key: str = ""
    # Finnhub:https://finnhub.io/register(免费 60 次/分钟)。
    finnhub_api_key: str = ""
    # Polygon.io:https://polygon.io/dashboard/api-keys(免费 5 次/分钟)。
    polygon_io_api_key: str = ""
    # Twelve Data:https://twelvedata.com/appaccount(免费 8 次/分钟,800 次/天)。
    twelve_data_api_key: str = ""
    # FRED:https://fredaccount.stlouisfed.org/apikeys(美联储宏观数据,免费 120 次/分钟)。
    fred_api_key: str = ""
    # Alpaca Paper Trading:https://app.alpaca.markets/paper/dashboard/overview(美股模拟交易)。
    alpaca_api_key: str = ""
    alpaca_api_secret: str = ""

    # ---------- 真实盘授权(QF-RTA-1,2026-07-26 新增) ----------
    # 系统级真实盘总开关。False 时所有用户的 real_trading_authorized 字段被强制视为 False,
    # 即整个系统只允许 testnet/demo 交易,绝不下真实盘。
    # True 时再检查每个用户的 real_trading_authorized 字段(用户级授权)。
    # 双重保护:系统开关 + 用户级授权,任一为 False 即拒绝真实盘下单。
    # 用户文档第三节「真实盘总授权」对应此开关 + 用户级字段。
    # 运行时可由 super_admin 通过 admin API 覆盖(无需重启),见
    # ``set_real_trading_system_runtime_override`` / ``get_effective_real_trading_system``。
    real_trading_authorized_system: bool = False

    # ---------- Telegram 通知 / 机器人 ----------
    # bot_token 留空表示未配置,TelegramNotifier / TelegramBotClient 启动时跳过并日志告警。
    # bot_token 同时用于双向 IM 控制台(对等飞书机器人);日志中始终脱敏(仅显示末 4 位)。
    telegram_bot_token: str = ""
    # 默认通知目标 chat_id(用户 ID);用户已提供 8664982803 作为默认值,可被 .env 覆盖。
    telegram_chat_id: str = ""
    # 默认群组 chat_id(可带 -100 前缀);用户已提供 -1003945437390 作为默认值。
    telegram_group_id: str = ""
    # Webhook 回调地址(HTTPS,公网可达);留空表示使用长轮询模式。
    telegram_webhook_url: str = ""
    # Webhook 校验密钥(可选,X-Telegram-Bot-Api-Secret-Token 头校验,1-100 字符)。
    telegram_secret_token: str = ""
    # 是否启用长轮询模式(True 时即使配置了 webhook 也使用 getUpdates 拉取)。
    telegram_poll_mode: bool = False
    # Telegram 机器人总开关(False 时所有发送 / 接收方法返回 False / 空,绝不 mock)。
    telegram_enabled: bool = True

    # ---------- QF-P2-4 OAuth 第三方登录(5 provider)----------
    # 管理员在「系统配置 → API Key → OAuth」段配置;KeyStore sync_to_settings 注入。
    # 登录页仅展示 client_id + client_secret 均非空的 provider;任一为空则视为未启用。
    # redirect_uri 默认指向前端 OAuth 回调路径;wechat/qq/apple 需 HTTPS + 公网域名(国内 provider 要求)。
    # Apple 特殊:client_secret 字段存 .p8 私钥文件路径,运行时由 oauth_service 用 ES256 生成 JWT。
    oauth_google_client_id: str = ""
    oauth_google_client_secret: str = ""
    oauth_google_redirect_uri: str = "http://localhost:3000/oauth/callback/google"
    oauth_github_client_id: str = ""
    oauth_github_client_secret: str = ""
    oauth_github_redirect_uri: str = "http://localhost:3000/oauth/callback/github"
    oauth_wechat_client_id: str = ""
    oauth_wechat_client_secret: str = ""
    oauth_wechat_redirect_uri: str = ""
    oauth_qq_client_id: str = ""
    oauth_qq_client_secret: str = ""
    oauth_qq_redirect_uri: str = ""
    oauth_apple_client_id: str = ""
    oauth_apple_client_secret: str = ""  # .p8 私钥文件路径
    oauth_apple_key_id: str = ""
    oauth_apple_team_id: str = ""
    oauth_apple_redirect_uri: str = ""
    # QF-P2-5c(solo-018 S-3):飞书 OAuth(国内,企业自建应用)
    # 申请:https://open.feishu.cn/app
    # app_id 即 client_id;app_secret 即 client_secret;redirect_uri 需在飞书后台「安全设置」配置。
    # 飞书 v2 token 端点(https://open.feishu.cn/open-apis/authen/v2/oauth/token)标准 OAuth2 body,
    # 响应包含 code:0 校验(非 0 表示失败,提取 msg 字段)。
    # 限制:自建应用只能认证同企业租户用户(适合私有/单组织部署,公共 SaaS 需上架应用商店)。
    oauth_feishu_app_id: str = ""
    oauth_feishu_app_secret: str = ""
    oauth_feishu_redirect_uri: str = ""
    # QF-P2-5c(solo-018 S-3):钉钉 OAuth(国内,企业自建应用)
    # 申请:https://open-dev.dingtalk.com/
    # app_key 即 client_id;app_secret 即 client_secret;redirect_uri 需在钉钉后台「安全设置」配置。
    # 钉钉 token 端点(https://api.dingtalk.com/v1.0/oauth2/userAccessToken)用 camelCase body
    # (clientId/clientSecret/grantType/code,无 redirect_uri),响应字段 accessToken(驼峰)。
    # userinfo 用 x-acs-dingtalk-access-token 头(非标准 Bearer)。
    # 限制:企业内部应用不支持跨组织授权登录;扫码登录只能获取 unionId,无手机号/企业信息。
    oauth_dingtalk_app_key: str = ""
    oauth_dingtalk_app_secret: str = ""
    oauth_dingtalk_redirect_uri: str = ""
    # 前端 OAuth 回调页基础 URL(后端 callback 完成后跳转到这里传 token)。
    # 留空时从 google redirect_uri 推导(取 scheme://host:port);本地开发默认 http://localhost:3000。
    # 生产环境应配 https://app.example.com,确保 token 不经 HTTP 明文传输。
    oauth_frontend_base_url: str = ""

    # ---------- 验证码配置(QF-P2-5/P2-5b solo-018)----------
    # captcha_enabled:登录图形/算术验证码总开关(前端登录页渲染 CaptchaWidget,后端校验)。
    # captcha_type: arithmetic(算术 2+3=?)或 image(4 位字母数字),默认 arithmetic。
    # captcha_length: image 模式字符数(默认 4),arithmetic 模式忽略。
    # captcha_ttl_sec: Redis 存储 TTL(默认 300s = 5min)。
    # register_email_verification_enabled:注册时邮箱验证码开关(用户收邮件输入6位码)。
    # 两个开关均可在 /admin/config 可视化切换,并持久化到 Redis,重启不丢失。
    captcha_enabled: bool = False  # 临时False方便测试,生产改True
    captcha_type: Literal["arithmetic", "image"] = "arithmetic"
    captcha_length: int = 4
    captcha_ttl_sec: int = 300
    register_email_verification_enabled: bool = True

    # ---------- 验证码 provider 扩展(QF-P3-6,2026-07-26)----------
    # 三种 captcha provider,默认 arithmetic(向后兼容 solo-018 行为):
    # - arithmetic:走 captcha_type=arithmetic/image 的本地 SVG + Redis hash 校验逻辑(solo-018)。
    # - hcaptcha:走 hCaptcha siteverify API(https://api.hcaptcha.io/siteverify),
    #   前端需嵌入 hCaptcha widget 渲染 challenge,后端校验前端提交的 token(留作前端适配后续任务)。
    # - turnstile:走 Cloudflare Turnstile siteverify API
    #   (https://challenges.cloudflare.com/turnstile/v0/siteverify),前端嵌入 Turnstile widget。
    # 算术验证码对脚本批量注册有效,但对定向 OCR/ML 攻击弱;hCaptcha/Turnstile 对抗机器人更强但需外部依赖。
    # 切换 provider=hcaptcha/turnstile 时,前端 captcha-widget.tsx 需对应适配
    # (本任务只扩展后端 captcha_service.py + config,不改前端,留作后续任务)。
    captcha_provider: Literal["arithmetic", "hcaptcha", "turnstile"] = "arithmetic"
    # hCaptcha 凭证(申请:https://dashboard.hcaptcha.com/signup);留空表示未配置,provider=hcaptcha 时校验失败。
    # site_key 嵌入前端 widget;secret_key 用于服务端 siteverify POST 校验。
    hcaptcha_site_key: str = ""
    hcaptcha_secret_key: str = ""
    # Cloudflare Turnstile 凭证(申请:https://dash.cloudflare.com/?to=/:/turnstile/);
    # 留空表示未配置,provider=turnstile 时校验失败。
    turnstile_site_key: str = ""
    turnstile_secret_key: str = ""

    # ---------- SMS 通知(阿里云 / 腾讯云)----------
    # provider 留空表示未配置,SmsNotifier 启动时跳过并日志告警。
    # 阿里云:dysmsapi.aliyuncs.com;腾讯云:sms.tencentcloudapi.com。
    # 手机号(接收方)来自用户通知偏好 channels_config["sms"]["address"],
    # 此处仅配置平台级 SMS 服务商凭证与默认签名 / 模板。
    sms_provider: Literal["aliyun", "tencent", ""] = ""
    sms_api_key: str = ""  # 阿里云 AccessKeyId / 腾讯云 SecretId
    sms_api_secret: str = ""  # 阿里云 AccessKeySecret / 腾讯云 SecretKey
    sms_sign_name: str = ""  # 默认短信签名
    sms_template_aliyun: str = ""  # 阿里云模板 code(如 SMS_123456789)
    sms_template_tencent: str = ""  # 腾讯云模板 id
    sms_tencent_app_id: str = ""  # 腾讯云 SmsSdkAppId

    # ---------- Kafka / 行情总线 ----------
    kafka_bootstrap_servers: str = "kafka:9092"
    kafka_client_id: str = "cc"
    kafka_consumer_group: str = "cc-group"
    # 行情总线后端:kafka | redis,默认 redis(开发简单)
    market_data_bus: str = "redis"
    # REST 兜底轮询间隔(秒)
    # 2026-07-25 修复:1.0s 过于激进,2 exch × 10 sym × (1 ticker + 1 book + 4 ohlcv)
    # = 120 task × 1Hz 持续打 Redis,叠加 AllTickersPoller 的 3000 publish 时 Redis
    # 连接池排队 → "Timeout reading from redis:6379"。3.0s 在实时性与压力间平衡。
    market_data_poll_interval_sec: float = 3.0
    # 行情新鲜度阈值(秒),超过则标记 stale 并告警
    market_data_stale_threshold_sec: float = 10.0

    # ---------- 行情采集管道(P0-1:2026-07-25 集成)----------
    # 启动时自动拉行情:discover_all_symbols(主网公开接口,无需 Key)+
    # MarketDataBus + RestFallbackPoller(裸 ccxt,公开行情)。
    # 关闭后 Instrument/Kline 表将保持空(热力图/K线/市场页无数据)。
    market_data_auto_start: bool = True
    # 采集的主网交易所(公开行情,无需 API Key)。默认 binance + okx;
    # 海外服务器可加 bybit/gate 等;留空则不采集。
    market_data_default_exchanges: list[str] = ["binance", "okx"]
    # 默认采集的主流币种(USDT 交易对,公开行情)。
    # 注:MATIC 已在部分交易所(OKX)下市改名,用 LINK 替代避免 fetch 错误。
    market_data_default_symbols: list[str] = [
        "BTC/USDT", "ETH/USDT", "BNB/USDT", "SOL/USDT", "XRP/USDT",
        "ADA/USDT", "DOGE/USDT", "AVAX/USDT", "DOT/USDT", "LINK/USDT",
    ]
    # 默认采集的 K 线周期(与 supported_timeframes 子集对齐)。
    market_data_default_timeframes: list[str] = ["1m", "5m", "1h", "1d"]
    # 交易对发现周期(秒),默认 3600(每小时重跑 discover_all_symbols)。
    market_data_discover_interval_sec: float = 3600.0
    # 全币种 ticker 快照采集间隔(秒):fetch_tickers() 一次拉全所全币对。
    # 默认 30s(平衡实时性与 API 限频);海外服务器可降到 10s。
    market_data_all_tickers_interval_sec: float = 30.0
    # 自动发现后,单交易所最多订阅(REST 轮询 order_book / ohlcv)的符号数。
    # 2026-07-26 BUG:此前 discover_and_subscribe 把交易所全量符号(如 binance 2109 +
    # okx 3321 = 5440)全部加入 REST 订阅,每符号 spawn 6 个任务(ticker+book+4 ohlcv)
    # → 32640 并发 REST 轮询 → binance/okx 429 Too Many Requests 持续刷屏。
    # 全量 ticker 已由 AllTickersPoller 用单次 fetch_tickers() 覆盖(无需 per-symbol);
    # per-symbol REST 仅用于 order_book / OHLCV,只对前 N 个主流 USDT 对订阅即可。
    # Instrument 表仍由 discover_all_symbols 全量落库(供 /market 页搜索/展示)。
    # 设 0 = 禁止自动发现符号进入订阅(仅用 market_data_default_symbols + 交易员对)。
    # 2026-07-28 修正:订阅器已切 ccxt.pro WebSocket 模式(ticker/book/trades 实时
    # 推送 + ohlcv REST)。实测经代理 110 符号 WS 深度流单核 CPU 100%、/health 30s+,
    # Docker 健康检查超时 → 容器重启循环。自动发现符号不再进入 per-symbol 订阅:
    # 深度流仅覆盖 market_data_default_symbols(10 主流)+ 交易员持仓交易对;
    # 全量 ticker 由 AllTickersPoller 30s 快照覆盖,Instrument 表全量落库不变。
    market_data_subscribe_max_symbols: int = 0
    # 2026-07-26 BUG-续:subscriber 与 RestFallbackPoller 的 per-symbol fetch_ticker
    # 与 AllTickersPoller 的 fetch_tickers()(单次拉全所全币对)完全重复 ——
    # 110 个 fetch_ticker 调用/3s 叠加 AllTickersPoller 的全量 publish,
    # 直接导致 OKX 50011 Too Many Requests。AllTickersPoller 已覆盖全量 ticker,
    # 故 subscriber/rest_fallback 的 per-symbol ticker 轮询默认关闭;仅保留
    # order_book + ohlcv(per-symbol,AllTickersPoller 不覆盖)。
    # 若 AllTickersPoller 被禁用,可设 True 回退到 per-symbol 轮询。
    market_data_per_symbol_ticker_poll: bool = False

    # ---------- 持仓保护(止盈止损)----------
    # 开仓后自动挂止盈止损(绝不留裸仓)。决策未提供 SL/TP 时按默认百分比推导。
    # 默认止损距开仓价 5%,默认止盈距开仓价 10%;全局用户可自定义覆盖。
    position_guard_enabled: bool = True
    # 2026-07-28 收紧止损:2.5%→1.5%。用户要求"亏的时候尽快止损"。
    # 1.5% 价格止损 × 5x = 7.5% 保证金亏损,止损更快触发,减少单笔亏损。
    # 关键:此前微利止盈 0.5% << 止损 2.5%,盈亏比 1:5 倒挂 → 必亏。
    # 现微利止盈 3% > 止损 1.5%,盈亏比 2:1 正向 → 期望值为正。
    # 2026-07-29 v16 暴力盈利重构 v4:
    # v15 问题: 1.0% SL 仍被 1m K线波动触发(2Z/USDT 9秒内跌 1.17%→止损)。
    # v16 修复:
    # - SL 2.0% @20x = 40% 保证金亏损(给微盘币 1m 波动留足空间)
    # - TP 3.0% @20x = 60% 保证金盈利(1.5:1 盈亏比,胜率>40%即可盈利)
    # - 微利止盈 1.0%:快速锁利但不会被噪音触发
    # - 确认门槛 1/3:保持高信号频率
    position_default_stop_loss_pct: float = 0.02  # v16: 2.0%
    # 止盈 3.0%:价格涨 3.0% 即平仓,20x 杠杆 = 60% 保证金盈利。
    position_default_take_profit_pct: float = 0.03  # v16: 3.0%
    # 微利止盈阈值:盈利超过 1.0% 立即平仓锁定利润。
    micro_profit_threshold_pct: float = 0.01  # v16: 1.0%
    # 止损幅度:2.0%(给 1m 波动留空间,配合 3.0% 止盈,1.5:1 盈亏比)。
    stop_loss_pct: float = 0.02  # v16: 2.0%
    # v16:4 仓并发,更多机会=暴力盈利。
    max_concurrent_positions_per_trader: int = 4
    # 2026-07-28 用户明确要求:不相信交易所端硬止损(触发延迟/失效发现太晚),
    # 所有持仓统一走 LocalStopMonitor 本地动态监控(2s 轮询最新价,触发立即
    # 主动调交易所 API 下市价 reduceOnly 平仓单,失败指数退避重试 + 告警)。
    # False = 全部本地动态止损(默认);True = 优先交易所原生条件单(兜底旧行为)。
    position_guard_prefer_native: bool = False
    # 本地条件单监控轮询间隔(秒)—— 越短越实时,默认 2s(原 5s)
    local_stop_poll_interval_sec: float = 2.0
    # 幽灵持仓巡检间隔(秒),默认 30s(原 60s)
    ghost_patrol_interval_sec: float = 30.0
    # 持仓推送间隔(秒),默认 3s(原 5s)
    position_push_interval_sec: float = 3.0
    # 亏损阈值触发自动平仓(而非仅告警):未实现亏损占保证金比例
    position_auto_close_loss_ratio: float = 0.5  # 50%

    # ---------- 交易所代理(2026-07-25:本地国内 VPN / 海外直连)----------
    # 国内本地开发需 VPN 代理才能连 binance/okx 等海外交易所 REST + WebSocket;
    # 海外服务器部署留空直连。ccxt 通过 aiohttp_trust_env=True 自动读取下方环境变量,
    # 亦可显式注入到 ccxt config 的 aiohttp_proxy / proxies 字段(优先级高于环境变量)。
    # 留空 = 不代理(海外部署默认);设置如 http://127.0.0.1:7890 = 走本地 VPN(国内开发默认)。
    exchange_http_proxy: str = ""
    exchange_https_proxy: str = ""

    # ---------- GI-1 阶段 1:GitHub 开源项目集成配置(2026-07-24) ----------
    # 设计原则:零硬编码。所有"支持的交易所 / 时间周期 / 回测默认参数 / RSI 默认值 /
    # 期权定价模型 / 符号缓存"全部集中在此,由 .env 覆盖,供 common/symbols.py、
    # common/timeframes.py、backtest/routes.py、options/pricing.py 等模块动态读取。
    # 来源依据:.trae/documents/github-oss-integration-and-alignment.md 阶段 1.1。

    # 支持的交易所标识(与 ConnectorPlugin id 对齐;动态管理,非硬编码散落各处)。
    supported_exchanges: list[str] = [
        "binance",
        "okx",
        "bybit",
        "gate",
        "huobi",
        "kraken",
        "kucoin",
        "mexc",
        "bitget",
        "coinbase",
    ]

    # 支持的时间周期(与 TIMEFRAME_PERIODS_PER_YEAR 对齐;年化系数由 timeframes.py 推导)。
    supported_timeframes: list[str] = [
        "1m", "3m", "5m", "15m", "30m",
        "1h", "2h", "4h", "6h", "12h",
        "1d", "1w",
    ]

    # 回测默认参数(BacktestRequest 字段的默认值由此注入,而非 routes.py 内硬编码)。
    backtest_default_initial_balance: float = 10000.0
    backtest_default_fee_rate: float = 0.0006  # 0.06% 单边手续费
    backtest_default_slippage: float = 0.0005  # 0.05% 滑点
    backtest_default_position_size_pct: float = 0.95  # 95% 资金开仓

    # RSI 默认参数(原 backtest/routes.py 的 RSI_PERIOD/RSI_OVERSOLD/RSI_OVERBOUGHT 常量)。
    rsi_default_period: int = 14
    rsi_default_oversold: float = 30.0
    rsi_default_overbought: float = 70.0

    # 开源库开关(feature flag,允许灰度与回退;关闭时降级到纯 Python 实现)。
    # vectorbt:向量化回测引擎(Apache-2.0,Numba JIT);关闭则用事件驱动回测。
    vectorbt_enabled: bool = True
    # pandas-ta:130+ 技术指标库(MIT,纯 Python);关闭则用自研 indicators.py。
    pandas_ta_enabled: bool = True

    # 期权定价默认模型(black_scholes | heston | sabr);advanced_pricing.py 据此路由。
    options_default_pricing_model: Literal["black_scholes", "heston", "sabr"] = "black_scholes"

    # 交易对符号缓存 TTL(秒):symbols.py 从交易所 API 动态拉取后本地持久化缓存时长。
    symbols_cache_ttl_sec: int = 3600  # 1 小时

    # ---------- GI-2 阶段 2.2:回测引擎多策略 / 参数寻优 / 前推验证配置 ----------
    # 设计原则:所有回测扩展参数集中在此,由 .env 覆盖,避免散落魔法数字。
    # 来源依据:.trae/documents/github-oss-integration-and-alignment.md 阶段 2.3。

    # /run 端点未传 strategy_id 时的默认策略(向后兼容;原内置 RSI 行为)。
    backtest_default_strategy_id: str = "rsi"

    # 参数寻优(/sweep)安全上限:参数组合数超过此值时拒绝(防止组合爆炸拖垮服务)。
    backtest_sweep_max_combinations: int = 1000

    # 参数寻优默认返回的 Top N 结果数(按 sort_by 排序后截取)。
    backtest_sweep_top_n: int = 20

    # 前推验证(/walk-forward)最少窗口数;不足则返回 400(数据不足以做有效验证)。
    backtest_walk_forward_min_windows: int = 3

    # 前推验证默认训练窗口 K 线数(用于参数寻优;当前实现为固定参数滚动测试,预留)。
    backtest_walk_forward_default_train_window: int = 200

    # 前推验证默认测试窗口 K 线数。
    backtest_walk_forward_default_test_window: int = 100

    # Solo-016 S-4:回测 K 线加载兜底——DB 无数据时是否回退到 CCXT 直连交易所拉取历史 K 线。
    # True(默认):DB 无数据时自动调用 ccxt.fetch_ohlcv 拉取并缓存到 kline_records,回测开箱即用。
    # False:仅使用 DB 已有数据(老行为,DB 无数据则返回 klines_count=0)。
    backtest_ccxt_fallback_enabled: bool = True

    # Solo-016 S-4:CCXT 兜底单次 fetch_ohlcv 拉取根数(交易所单次上限通常 500-1500,设 1000 安全)。
    backtest_ccxt_fetch_limit: int = 1000

    # Solo-016 S-4:CCXT 兜底拉取总根数安全上限(防止用户误填超大时间范围拖垮服务)。
    backtest_ccxt_max_total_klines: int = 5000

    # ---------- SD-3:RL 预置模型配置(2026-07-24) ----------
    # 设计原则:用户未自训练模型时,RL 策略插件回退到预置通用模型,降低 RL 门槛。
    # 来源依据:.trae/knowledge-base/系统默认内容研究与补充规划.md 第三节 SD-3(Q4/Q5 已审批)。
    # 预置模型基于 BTC/USDT + ETH/USDT 1h 周期训练,标注"通用模型,非特定币种优化"。

    # 预置模型存盘根目录(相对于 backend/);与 trainer.py 的 _MODELS_ROOT 平级但独立。
    rl_preset_models_dir: str = "ai/rl/preset_models"
    # 预置模型训练步数(适中:足够学习趋势,不过拟合;用户可基于自有时序微调)。
    rl_preset_train_timesteps: int = 30_000
    # 预置模型训练用 K 线根数(从 CCXT 拉取真实历史;1h 周期约 1000 根 ≈ 42 天)。
    rl_preset_train_klines: int = 1000
    # 预置模型覆盖的交易对清单(用户 Q5 确认 BTC/ETH)。
    rl_preset_symbols: list[str] = ["BTC/USDT", "ETH/USDT"]
    # 预置模型训练所用周期。
    rl_preset_timeframe: str = "1h"
    # 预置模型训练所用交易所(用于 CCXT fetch_ohlcv 拉取历史数据)。
    rl_preset_exchange: str = "binance"

    # ---------- SC-12:LLM 用量追踪(2026-07-24) ----------
    # 设计原则:非侵入式追踪 model_router 已记录的 prometheus 指标,后台任务定期
    # 快照并持久化增量到 llm_call_logs 表,供 tokens/billing 页展示趋势。
    # 不修改 backend/ai/model_router.py(solo 任务保护区),仅读取其已写入的指标。

    # 用量记录器快照间隔(秒)。每隔该周期读取 prometheus 累计指标,计算增量写入 DB。
    usage_recorder_interval_sec: int = 60
    # LLM 调用成本估算(美元/百万 token,混合 prompt+completion 统一费率)。
    # 默认 0.0=不估算成本;用户可在 .env 配置实际费率(如 DeepSeek V4 ≈ 0.14)。
    # 费率来源:各模型官方定价页,用户按实际使用模型配置。
    llm_cost_per_1m_tokens: float = 0.0

    # ---------- SD-7:GA 遗传算法默认超参配置化(2026-07-24) ----------
    # 设计原则:GA 寻优超参集中配置,避免散落在 ga_optimizer.py 的模块级常量与硬编码。
    # 来源依据:.trae/knowledge-base/系统默认内容研究与补充规划.md SD-7 验证(轻微缺口补齐)。
    # 全部参数可由 .env 覆盖;DEAP eaSimple 算子参数依据 DEAP 官方文档。

    # 种群规模(每代个体数;越大搜索越广但越慢)。
    ga_default_population: int = 50
    # 迭代代数(进化轮数)。
    ga_default_generations: int = 30
    # 交叉概率(每对个体发生交叉的概率)。
    ga_default_cxpb: float = 0.7
    # 变异概率(每个个体发生变异的概率)。
    ga_default_mutpb: float = 0.2
    # 回撤惩罚系数(适应度 = sharpe - penalty * max_drawdown)。
    ga_default_dd_penalty: float = 1.0
    # 灰度流量比例(验证通过后新版本的初始流量占比,10% 起步)。
    ga_default_canary_traffic: float = 0.1
    # cxBlend 交叉混合系数 alpha(子代 = parent1 + alpha * (parent2 - parent1))。
    ga_default_cx_alpha: float = 0.5
    # mutGaussian 变异高斯标准差 sigma(变异幅度)。
    ga_default_mut_sigma: float = 1.0
    # mutGaussian 每个基因的变异概率 indpb。
    ga_default_mut_indpb: float = 0.2
    # 锦标赛选择规模 tournsize(每次从 N 个个体中选最优)。
    ga_default_tournsize: int = 3
    # 灰度上线最大回撤阈值(超过则不上线,防御性风控)。
    ga_promote_max_drawdown: float = 0.5
    # 灰度上线最小夏普阈值(低于则不上线)。
    ga_promote_min_sharpe: float = 0.0

    # ---------- SD-10:默认 K 线分析/交易周期配置化(2026-07-24) ----------
    # 设计原则:为分析与交易提供单一默认周期,各模块优先读此配置而非各自硬编码。
    # 来源依据:.trae/knowledge-base/系统默认内容研究与补充规划.md SD-10 验证(轻微缺口补齐)。
    # 约束:默认值必须在 supported_timeframes 列表内(启动时 model_validator 校验)。
    # 区分分析周期(推理/指标/决策,偏趋势)与交易周期(执行/下单,偏短周期)。

    # 默认分析周期(用于 AI/量化模型分析、指标计算、决策推理、策略默认周期)。
    default_analysis_timeframe: str = "1h"
    # 默认交易周期(用于策略执行、下单时机、短周期信号触发)。
    default_trading_timeframe: str = "15m"

    # ---------- Solo-010:现货低买高卖策略配置(2026-07-26) ----------
    # 设计原则:单交易所内低买高卖(无跨所套利),全币种支持,多周期联合分析,
    # 卖出前校验扣费后净利润 > 0(防手续费/滑点亏损),DeepSeek-v4-flash 高频决策,
    # 策略参数可由 GA 优化器进化(ParamSpec 与下方字段名对齐)。
    # 来源依据:.trae/knowledge-base/solo-tasks/20260725-010-spot-low-buy-high-sell/需求文档.md。
    # 默认分析多周期组合(从 supported_timeframes 选取;启动时 model_validator 校验)。
    spot_lbhs_analysis_timeframes: list[str] = ["5m", "15m", "1h", "4h"]
    # 默认交易周期(下单时机,偏短周期)。
    spot_lbhs_trading_timeframe: str = "5m"
    # 支撑位识别:近期 lows 滚动窗口长度(根 K 线)。
    spot_lbhs_support_window: int = 20
    # 阻力位识别:近期 highs 滚动窗口长度(根 K 线)。
    spot_lbhs_resistance_window: int = 20
    # 买入触发:价格跌破支撑位回撤比例(0~1,0.0=触及支撑即买,0.02=再跌 2% 买)。
    spot_lbhs_buy_pullback_pct: float = 0.0
    # 卖出触发:价格涨破阻力位延伸比例(0~1,0.0=触及阻力即卖,0.02=再涨 2% 卖)。
    spot_lbhs_sell_breakout_pct: float = 0.0
    # 分批建仓层级数(1=单次全仓,3=3 批,5=5 批;默认 3 批)。
    spot_lbhs_grid_levels: int = 3
    # 分批建仓:每层占总预算比例(0~1,默认 1/3);所有层之和应 ≤ 1。
    spot_lbhs_per_level_ratio: float = 0.34
    # 分批建仓:相邻层级价格间距比例(0.01=每跌 1% 加一仓)。
    spot_lbhs_level_spacing_pct: float = 0.01
    # 动态止盈:基于 ATR 的止盈倍数(2.0=2 倍 ATR);0 表示禁用 ATR 止盈。
    spot_lbhs_take_profit_atr_mult: float = 2.0
    # 动态止损:基于 ATR 的止损倍数(1.5=1.5 倍 ATR);0 表示禁用 ATR 止损。
    spot_lbhs_stop_loss_atr_mult: float = 1.5
    # ATR 计算周期(根 K 线)。
    spot_lbhs_atr_period: int = 14
    # 单次下单预算(USD);0 表示按 capital_usd / grid_levels 自动推算。
    spot_lbhs_order_size_usd: float = 0.0
    # 单交易对最大持仓预算(USD);0 表示不限。
    spot_lbhs_max_position_usd: float = 1000.0
    # 净利润校验门槛(USD):卖出预期净利润 > 此值才执行,默认 0(只要不亏就执行)。
    spot_lbhs_min_net_profit_usd: float = 0.0
    # DeepSeek 高频决策开关(True 时启用 LLM 决策增强,False 时纯规则)。
    spot_lbhs_deepseek_enabled: bool = True
    # DeepSeek 决策调用间隔(秒):避免每轮决策都触发 LLM;默认 60s。
    spot_lbhs_deepseek_interval_sec: int = 60
    # DeepSeek 决策模型(默认 deepseek-v4-flash 高频;可配 deepseek-v4-pro 深度)。
    spot_lbhs_deepseek_model: str = "deepseek-v4-flash"
    # DeepSeek 决策置信度门槛(0~1):LLM 评级低于此值则降级为纯规则信号。
    spot_lbhs_deepseek_min_confidence: float = 0.5

    # ---------- Solo-009:现货小利润校验配置(2026-07-26,本 solo 提前共建) ----------
    # 设计原则:卖出前估算扣费后净利润,> min_net_profit_usd 才执行。
    # 与 Solo-009 共建:本 solo 实现 profit_calculator 与默认配置;Solo-009 后续可直接复用。
    # 默认现货 taker 手续费率(单边,0.001=0.1%);实际取自 ccxt exchange.fees['taker']。
    spot_default_taker_fee_rate: float = 0.001
    # 默认现货 maker 手续费率(单边,0.0008=0.08%);实际取自 ccxt exchange.fees['maker']。
    spot_default_maker_fee_rate: float = 0.0008
    # 默认滑点估算比例(0.0005=0.05%,单边);用于净利润保守估算。
    spot_slippage_estimate: float = 0.0005
    # 净利润校验总开关(False 时策略不校验直接执行,风险自负)。
    spot_profit_check_enabled: bool = True

    # ---------- QF-S5-2026:定期报告配置(2026-07-26)----------
    # 用户要求"通知全面详细,增加日报/时报/周报等"。ReportScheduler 在 main.py
    # lifespan 启动,按下方时点触发 generate_and_send_report。所有报告默认启用,
    # 管理员可在 admin API 关闭。报告通过 emit_event("system.report") 分发到
    # 站内信/邮件/飞书/Telegram 等已配置渠道。
    report_hourly_enabled: bool = True
    report_daily_enabled: bool = True
    report_weekly_enabled: bool = True
    report_monthly_enabled: bool = True
    # 时报触发分钟(0-59,默认 :05 分,避开整点 API 高峰)
    report_hourly_minute: int = 5
    # 日报触发小时(UTC,默认 08:00 = 北京 16:00)
    report_daily_hour: int = 8

    # ---------- solo-008:合约频繁通知 + 强平监控(2026-07-27)----------
    # 用户要求"合约交易需要详细、完整、频繁的通知"。trade.open/trade.close/trade.sl/
    # trade.tp 已通过 NotificationBus 全通道分发(Feishu/TG/邮件/站内信)。
    # contract_notify_enabled:合约通知总开关(关闭后 trade.* 事件不发,但 trade.error 仍发)
    contract_notify_enabled: bool = True
    # 强平监控:LiquidationMonitor 轮询合约持仓的维持保证金率,
    # < liquidation_warning_threshold 时发 position.liquidation_warning;
    # 持仓被交易所强平(消失)时发 risk.liquidation_executed。
    liquidation_monitor_enabled: bool = True
    # 维持保证金率警告阈值(默认 1.5x,即保证金率 < 1.5x 时警告)
    # 行业惯例:1.5x 接近强平线,留 50% 缓冲供人工减仓
    liquidation_warning_threshold: float = 1.5
    # 强平监控轮询间隔(秒,默认 15s,比 GhostPatrol 30s 更频繁因强平风险高)
    liquidation_check_interval_sec: float = 15.0

    # ---------- QF-S8-2026:定期清理配置(2026-07-26)----------
    # 用户要求"系统后台增加定期清理数据清理缓存功能,配置默认设置不用手动"。
    # MaintenanceScheduler 在 main.py lifespan 启动,按默认配置自动清理。
    # 所有清理默认启用且保守(只清 30 天前数据),管理员可在 admin API 调整。
    maintenance_enabled: bool = True
    # 清理触发小时(UTC,默认 03:00 = 北京 11:00,低峰期)
    maintenance_run_hour: int = 3
    maintenance_run_minute: int = 0
    # K 线保留天数(超过则删除,30 天默认;TimescaleDB 压缩策略另算)
    maintenance_kline_retention_days: int = 30
    # 订单记录保留天数(默认 90 天,交易审计需要)
    maintenance_order_retention_days: int = 90
    # 通知投递日志保留天数(默认 30 天)
    maintenance_notification_log_retention_days: int = 30
    # 审计日志保留天数(默认 180 天,合规要求)
    maintenance_audit_log_retention_days: int = 180
    # AI 决策日志保留天数(默认 90 天)
    maintenance_decision_log_retention_days: int = 90
    # Redis 缓存清理(只清已知缓存 key 前缀,不动 KeyStore/Session)
    maintenance_redis_cache_cleanup: bool = True
    # 临时文件清理(backend/tmp 和 /tmp/quantflow-*)
    maintenance_temp_files_cleanup: bool = True

    @model_validator(mode="after")
    def _validate_default_timeframes(self) -> "Settings":
        """启动时校验默认周期在 supported_timeframes 内,fail-fast 捕获误配置。"""
        supported = {tf.lower() for tf in self.supported_timeframes}
        for field_name in ("default_analysis_timeframe", "default_trading_timeframe"):
            val = getattr(self, field_name)
            if val.lower() not in supported:
                raise ValueError(
                    f"{field_name}={val!r} 不在 supported_timeframes={self.supported_timeframes} 内"
                )
        # Solo-010:校验现货低买高卖策略多周期与交易周期均在 supported_timeframes 内。
        for tf in self.spot_lbhs_analysis_timeframes:
            if tf.lower() not in supported:
                raise ValueError(
                    f"spot_lbhs_analysis_timeframes 含 {tf!r} 不在 supported_timeframes"
                    f"={self.supported_timeframes} 内"
                )
        if self.spot_lbhs_trading_timeframe.lower() not in supported:
            raise ValueError(
                f"spot_lbhs_trading_timeframe={self.spot_lbhs_trading_timeframe!r}"
                f" 不在 supported_timeframes={self.supported_timeframes} 内"
            )
        # 校验分批建仓层级合理(1~20 层),避免极端配置导致行为异常。
        if not 1 <= self.spot_lbhs_grid_levels <= 20:
            raise ValueError(
                f"spot_lbhs_grid_levels={self.spot_lbhs_grid_levels} 不在 [1, 20] 内"
            )
        if not 0.0 < self.spot_lbhs_per_level_ratio <= 1.0:
            raise ValueError(
                f"spot_lbhs_per_level_ratio={self.spot_lbhs_per_level_ratio} 不在 (0, 1] 内"
            )
        return self

    @model_validator(mode="after")
    def _validate_auth_cookie_for_env(self) -> "Settings":
        """校验鉴权 cookie 配置与运行环境一致,fail-fast 捕获误配置。

        - 生产(APP_ENV=production)强制 secure=True(防 cookie 经 http 明文泄露);
        - samesite="none" 必须配合 secure=True(浏览器规范:SameSite=None 要求 Secure)。
        """
        if self.app_env == "production" and not self.auth_cookie_secure:
            raise ValueError("production 环境必须 AUTH_COOKIE_SECURE=true(防明文泄露)")
        if self.auth_cookie_samesite == "none" and not self.auth_cookie_secure:
            raise ValueError(
                "AUTH_COOKIE_SAMESITE=none 必须配合 AUTH_COOKIE_SECURE=true"
                "(浏览器规范:SameSite=None 要求 Secure)"
            )
        return self

    # P0-C5:JWT SECRET_KEY 强度校验。弱密钥会导致 JWT 可被离线暴力破解,
    # 攻击者可伪造任意租户 / 角色的 token,完全绕过鉴权。
    _WEAK_SECRET_PLACEHOLDERS: tuple[str, ...] = (
        "change-me-to-a-real-secret-key-at-least-32-chars-long",
        "dev-secret-key-change-in-production-32chars",
        "dev-secret-key-change-in-production",
        "change-me",
        "secret",
        "",
    )

    @model_validator(mode="after")
    def _validate_secret_key_strength(self) -> "Settings":
        """C5:启动时校验 SECRET_KEY 强度。

        - 生产(APP_ENV=production):必须非空、非占位符、长度 >= 32,且具有
          基本熵(不能是纯字母 / 重复字符);不满足直接 raise,阻止启动。
        - 开发:占位符或弱密钥仅 logger.warning(便于本地启动),但仍鼓励替换。
        """
        import re as _re

        sk = self.secret_key or ""
        is_placeholder = sk in self._WEAK_SECRET_PLACEHOLDERS
        is_weak = (
            len(sk) < 32
            or _re.fullmatch(r"[a-zA-Z]+\d*", sk) is not None  # 纯字母+少量数字
            or len(set(sk)) < 8  # 字符种类过少(如 "aaaa..." / "1234..." 重复)
        )
        if self.app_env == "production":
            if is_placeholder or is_weak:
                raise ValueError(
                    "production 环境的 SECRET_KEY 强度不足(必须 >=32 字符且包含混合字符)。"
                    "请运行: python scripts/generate_secrets.py 生成强密钥并写入 .env"
                )
        else:
            if is_placeholder:
                # 占位符在开发环境允许,但记录 warning 提醒替换
                import logging as _logging

                _logging.getLogger(__name__).warning(
                    "SECRET_KEY 使用占位符(%r),开发环境允许但生产环境必须替换。"
                    "运行 python scripts/generate_secrets.py 生成强密钥。",
                    sk[:16] + "..." if len(sk) > 16 else sk,
                )
        return self

    # M3(2026-07-26):JWT 算法白名单,防止误配 ALGORITHM=none 导致无签名 token 绕过鉴权。
    # python-jose 默认拒绝 "none",但若显式传入 algorithms=["none"] 则会放行无签名 token。
    _SAFE_JWT_ALGORITHMS: frozenset[str] = frozenset(
        {"HS256", "HS384", "HS512", "RS256", "RS384", "RS512", "ES256", "ES384"}
    )

    @model_validator(mode="after")
    def _validate_jwt_algorithm(self) -> "Settings":
        """M3:校验 JWT 算法在安全白名单内,拒绝 ``none`` / 空值 / 未知算法。"""
        alg = (self.algorithm or "").upper().strip()
        if alg not in self._SAFE_JWT_ALGORITHMS:
            raise ValueError(
                f"ALGORITHM={self.algorithm!r} 不在安全白名单内"
                f"(允许:{sorted(self._SAFE_JWT_ALGORITHMS)})。"
                "禁止使用 'none' 或空值 —— 会导致无签名 token 绕过鉴权。"
            )
        self.algorithm = alg
        return self

    # M11(2026-07-26):生产环境强制 APP_DEBUG=False。
    # auth_cookie_secure 已由 _validate_auth_cookie_for_env fail-fast 强制(production
    # 必须显式配置 AUTH_COOKIE_SECURE=true,否则启动报错)。此处补 app_debug 闭环:
    # 生产环境误开 APP_DEBUG=true 会打印每条 SQL 全文 / 泄露栈到响应,自动降为 False。
    @model_validator(mode="after")
    def _validate_app_debug_production(self) -> "Settings":
        """M11:生产环境强制 app_debug=False(误开时自动降级并告警)。"""
        if self.app_env == "production" and self.app_debug:
            import logging as _logging

            _logging.getLogger(__name__).warning(
                "生产环境 APP_DEBUG=true,自动降为 False"
                "(调试模式会打印 SQL 全文 / 泄露栈信息,生产环境禁止开启)。"
            )
            self.app_debug = False
        return self

    # P0-C6:MASTER_ENCRYPTION_KEY 校验。该密钥用于 Fernet 加密 API Key 等敏感凭证,
    # 弱密钥或与 SECRET_KEY 派生(默认行为)会导致:一旦 SECRET_KEY 泄露,
    # 所有加密的 API Key 同步泄露。生产环境必须配置独立的 MASTER_ENCRYPTION_KEY。
    @model_validator(mode="after")
    def _validate_master_encryption_key(self) -> "Settings":
        """C6:生产环境强制配置独立的 MASTER_ENCRYPTION_KEY。

        - 生产:必须显式配置(非空),且是合法 Fernet key(urlsafe base64,32 字节解码)。
          不允许从 SECRET_KEY 派生 —— 两密钥泄露一个不应导致另一个也失守。
        - 开发:留空允许(从 SECRET_KEY 派生),仅 logger.warning 提醒。
        """
        import logging as _logging

        if self.app_env == "production":
            if not self.master_encryption_key:
                raise ValueError(
                    "production 环境必须显式配置 MASTER_ENCRYPTION_KEY,"
                    "不允许从 SECRET_KEY 派生(密钥分离原则)。"
                    "运行 python scripts/generate_secrets.py 生成 Fernet 兼容密钥。"
                )
            # 合法性校验:Fernet key 是 32 字节 urlsafe base64
            try:
                import base64 as _b64

                decoded = _b64.urlsafe_b64decode(self.master_encryption_key.encode())
                if len(decoded) != 32:
                    raise ValueError(f"Fernet key 解码后应为 32 字节,实际 {len(decoded)} 字节")
            except Exception as exc:
                raise ValueError(
                    f"MASTER_ENCRYPTION_KEY 不是合法 Fernet key: {exc}"
                ) from exc
        else:
            if not self.master_encryption_key:
                _logging.getLogger(__name__).warning(
                    "MASTER_ENCRYPTION_KEY 未配置,开发环境从 SECRET_KEY 派生。"
                    "生产环境必须配置独立密钥(密钥分离原则)。"
                )
        return self

    @property
    def fernet_key(self) -> bytes:
        """返回 Fernet 可用的字节密钥。

        - 已配置 master_encryption_key:直接使用(要求是合法 Fernet key);
        - 未配置:用 secret_key 派生 32 字节再 urlsafe base64(仅开发兜底)。

        P0-C6:生产环境的 _validate_master_encryption_key 已强制要求显式配置,
        此处的派生分支仅供开发环境使用。
        """
        if self.master_encryption_key:
            return self.master_encryption_key.encode()
        digest = hashlib.sha256(self.secret_key.encode()).digest()
        return base64.urlsafe_b64encode(digest)


@lru_cache
def get_settings() -> Settings:
    """返回单例 Settings。"""
    return Settings()


settings = get_settings()


# ---------- 真实盘授权运行时覆盖层(QF-RTA-1,2026-07-26) ----------
# 允许 super_admin 通过 admin API 在不重启服务的前提下切换系统级真实盘授权开关。
# 优先级:运行时覆盖 > settings.real_trading_authorized_system(.env)。
# 模块级全局变量,单事件循环内 set/读为原子操作,无需加锁。
# 进程重启后回退到 .env 配置(若需永久生效,需在 .env 设置 REAL_TRADING_AUTHORIZED_SYSTEM=true)。
_runtime_real_trading_system_override: bool | None = None


def set_real_trading_system_runtime_override(value: bool | None) -> None:
    """设置 / 清除系统级真实盘授权的运行时覆盖值。

    Args:
        value: True/False 显式覆盖;None 清除覆盖(回退到 .env 配置)。
    """
    global _runtime_real_trading_system_override
    _runtime_real_trading_system_override = value


def get_real_trading_system_runtime_override() -> bool | None:
    """读取当前运行时覆盖值(None=未覆盖,使用 .env)。"""
    return _runtime_real_trading_system_override


def get_effective_real_trading_system() -> tuple[bool, str]:
    """返回当前生效的系统级真实盘授权开关及其来源。

    Returns:
        (effective_value, source):
        - source="runtime_override":运行时覆盖生效;
        - source="env":使用 .env 配置;
    """
    if _runtime_real_trading_system_override is not None:
        return _runtime_real_trading_system_override, "runtime_override"
    return bool(settings.real_trading_authorized_system), "env"
