"""全量 API Key 管理员集成。

集中存储管理员级 API Key / 凭证(38 项,覆盖 8 大类:交易所 / 中国版模型 /
国际版模型 / 聚合器 / 本地模型 / 加密数据源 / 股票宏观数据源 / 通知渠道)。

设计要点:
- 全程 KMS 加密:所有敏感值用 ``saas.kms.encrypt_value`` 加密后存于内存,
  日志 / 前端绝不出现明文;对外展示用 ``mask_value`` 脱敏。
- 合并更新:编辑 Key 时识别 ``"***"`` 占位与 Fernet 密文(以 ``gAAAAA`` 开头),
  视为未变更,保留已存储值(复用 ``notifications/preferences._merge_entry`` 逻辑)。
- 单例模式:``KeyStore.get_instance()`` 模块级单例,惰性初始化默认值;
  生产环境应替换为 Redis 持久化(此处保留内存实现,与现有 admin 配置存储风格一致)。
- 热更新:set/update 后尝试触发热更新(model_router / connection_manager /
  event_bus),失败仅记录日志,不阻塞主操作。
- 测试连通性:按分类调真实 API,零 mock,10s 超时,失败返回错误而非抛异常。
- 降级安全:Key 未配置时返回 None / False,不抛异常。
"""

from __future__ import annotations

import asyncio
import importlib
import json
import logging
import os
import time
from dataclasses import asdict, dataclass, field as dc_field
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from saas.kms import decrypt_value, encrypt_value, mask_value

logger = logging.getLogger(__name__)

# Fernet 密文前缀(与 saas.kms._FERNET_PREFIX 保持一致)
_FERNET_PREFIX = "gAAAAA"
# 脱敏占位符(前端回传此值表示"未变更")
_MASK_PLACEHOLDER = "***"
# 测试连通性超时(秒)
_TEST_TIMEOUT_SEC = 10.0


# ---- solo-003 S-1(2026-07-27):API Key scope 分层 ----
# 用户原话:"一些apikey的真实启动调用用户应该统一用程序默认配置的来
# 而不是单独自己设置apikey,减轻服务器压力"
#
# 3 种 scope 语义:
# - SYSTEM_DEFAULT:公共数据/通用服务(行情/新闻/链上/免费模型/OmniRoute/OAuth 应用/SMTP/官方通知机器人),
#   admin 配置一次所有用户共享,用户端不显示,减轻用户配置负担 + 服务器压力(共享 quota)
# - USER_OVERRIDE:模型 Key(DeepSeek/OpenAI 等),admin 可配默认,用户可自配覆盖用自己的 quota
# - USER_ONLY:交易所签名 Key(OKX Live/Binance Live 等实盘账户),必须用户自己配(每个用户用自己的交易账户)
#
# 前端展示规则:
# - admin/config:显示全部 38 项 + scope 徽章(系统默认/可覆盖/用户必填)
# - 用户端 /api-keys:只显示 USER_ONLY + USER_OVERRIDE(不显示 SYSTEM_DEFAULT)
class KeyScope(str, Enum):
    """API Key 的配置层级(决定用户是否需要自己配置)。

    - SYSTEM_DEFAULT:admin 配置一次全局共享,用户无需配置(公共数据/免费模型/OAuth/SMTP/官方机器人)
    - USER_OVERRIDE:admin 配默认,用户可自配覆盖(模型 Key,quota 限制需用户自己扩展)
    - USER_ONLY:用户必须自配(交易所签名 Key,每个用户用自己的交易账户)
    """

    SYSTEM_DEFAULT = "system_default"
    USER_OVERRIDE = "user_override"
    USER_ONLY = "user_only"


def _scope_for_category(category: "KeyCategory") -> KeyScope:
    """根据 KeyCategory 自动推断默认 scope。

    规则(依据 solo-003 S-1 研究结论):
    - EXCHANGE:USER_ONLY(实盘签名必须自配;testnet/demo 也归此类,因测试时也要用用户自己账户)
    - CN_MODEL / GLOBAL_MODEL:USER_OVERRIDE(可共享默认,用户可覆盖)
    - AGGREGATOR / LOCAL_MODEL:SYSTEM_DEFAULT(OmniRoute/Ollama 免费共享)
    - CRYPTO_DATA / STOCK_DATA:SYSTEM_DEFAULT(公共数据)
    - NOTIFIER:SYSTEM_DEFAULT(管理员官方机器人 + SMTP)
    - OAUTH:SYSTEM_DEFAULT(管理员 OAuth 应用)
    """
    if category == KeyCategory.EXCHANGE:
        return KeyScope.USER_ONLY
    if category in (KeyCategory.CN_MODEL, KeyCategory.GLOBAL_MODEL):
        return KeyScope.USER_OVERRIDE
    return KeyScope.SYSTEM_DEFAULT

# ---- QF-P1-6:Redis 持久化 + 明文 Key 迁出源码 ----
# Redis hash key:存储全部 KeyEntry(加密后的 JSON)
_KEYSTORE_REDIS_KEY = "keystore:entries"
# Redis 不可用时的降级日志频率(避免刷屏)
_REDIS_UNAVAILABLE_WARNED = False

# ---- 环境变量名映射(QF-P1-6) ----
# 默认规则:UPPER(provider)_UPPER(field_name),以下为与 .env 命名不一致的例外:
_ENV_VAR_OVERRIDES: dict[tuple[str, str], str] = {
    # SMTP user 字段对应 .env 的 SMTP_USERNAME(非 SMTP_USER)
    ("smtp", "user"): "SMTP_USERNAME",
    # Telegram user_id 字段对应 .env 的 TELEGRAM_CHAT_ID(非 TELEGRAM_USER_ID)
    ("telegram", "user_id"): "TELEGRAM_CHAT_ID",
    # OmniRoute api_key 对应 OMNIROUTE_MASTER_KEY(管理端 master key)
    ("omniroute", "api_key"): "OMNIROUTE_MASTER_KEY",
    # 2026-07-28 修复:Polygon provider 对应 .env 的 POLYGON_IO_API_KEY(与 config.py
    # 字段 polygon_io_api_key 对齐),而非默认推导的 POLYGON_API_KEY。此前命名不一致
    # 导致 KeyStore 读不到 .env 的 Polygon Key,管理端显示"未配置"。
    ("polygon", "api_key"): "POLYGON_IO_API_KEY",
    # Feishu webhook_url 对应 FEISHU_BOT_WEBHOOK
    ("feishu_webhook", "webhook_url"): "FEISHU_BOT_WEBHOOK",
    # Ollama default_model 对应 OLLAMA_DEFAULT_MODEL
    ("ollama", "default_model"): "OLLAMA_DEFAULT_MODEL",
    # OmniRoute default_model 对应 OMNIROUTE_MODEL
    ("omniroute", "default_model"): "OMNIROUTE_MODEL",
    # QF-P2-4:OAuth 5 provider 的 env 前缀统一为 OAUTH_{PROVIDER}_*(而非 {PROVIDER}_OAUTH_*)
    # 与 config.py 字段命名 oauth_{provider}_{field} 对齐,便于 .env 集中管理
    ("google_oauth", "client_id"): "OAUTH_GOOGLE_CLIENT_ID",
    ("google_oauth", "client_secret"): "OAUTH_GOOGLE_CLIENT_SECRET",
    ("google_oauth", "redirect_uri"): "OAUTH_GOOGLE_REDIRECT_URI",
    ("github_oauth", "client_id"): "OAUTH_GITHUB_CLIENT_ID",
    ("github_oauth", "client_secret"): "OAUTH_GITHUB_CLIENT_SECRET",
    ("github_oauth", "redirect_uri"): "OAUTH_GITHUB_REDIRECT_URI",
    ("wechat_oauth", "client_id"): "OAUTH_WECHAT_CLIENT_ID",
    ("wechat_oauth", "client_secret"): "OAUTH_WECHAT_CLIENT_SECRET",
    ("wechat_oauth", "redirect_uri"): "OAUTH_WECHAT_REDIRECT_URI",
    ("qq_oauth", "client_id"): "OAUTH_QQ_CLIENT_ID",
    ("qq_oauth", "client_secret"): "OAUTH_QQ_CLIENT_SECRET",
    ("qq_oauth", "redirect_uri"): "OAUTH_QQ_REDIRECT_URI",
    ("apple_oauth", "client_id"): "OAUTH_APPLE_CLIENT_ID",
    ("apple_oauth", "client_secret"): "OAUTH_APPLE_CLIENT_SECRET",
    ("apple_oauth", "key_id"): "OAUTH_APPLE_KEY_ID",
    ("apple_oauth", "team_id"): "OAUTH_APPLE_TEAM_ID",
    ("apple_oauth", "redirect_uri"): "OAUTH_APPLE_REDIRECT_URI",
    # QF-P2-5c(solo-018 S-3):飞书 + 钉钉 OAuth(国内 provider,与现有 5 个对齐)
    # 飞书 app_id/app_secret 命名(而非 client_id/client_secret),与飞书开放平台术语一致
    ("feishu_oauth", "app_id"): "OAUTH_FEISHU_APP_ID",
    ("feishu_oauth", "app_secret"): "OAUTH_FEISHU_APP_SECRET",
    ("feishu_oauth", "redirect_uri"): "OAUTH_FEISHU_REDIRECT_URI",
    # 钉钉 app_key/app_secret 命名(钉钉开发者后台术语)
    ("dingtalk_oauth", "app_key"): "OAUTH_DINGTALK_APP_KEY",
    ("dingtalk_oauth", "app_secret"): "OAUTH_DINGTALK_APP_SECRET",
    ("dingtalk_oauth", "redirect_uri"): "OAUTH_DINGTALK_REDIRECT_URI",
}

# .env 文件缓存(避免重复读取)
_dotenv_cache: dict[str, str] | None = None


def _env_var_name(provider: str, field: str) -> str:
    """根据 (provider, field) 生成环境变量名。

    默认规则:UPPER(provider)_UPPER(field_name);
    例外见 _ENV_VAR_OVERRIDES(与 .env 实际命名对齐)。
    """
    override = _ENV_VAR_OVERRIDES.get((provider, field))
    if override:
        return override
    return f"{provider.upper()}_{field.upper()}"


def _get_env_value(env_var: str) -> str:
    """读取环境变量值(优先 os.environ,回退 .env 文件)。

    Pydantic Settings 不写入 os.environ,需显式读 .env 文件。
    Docker 部署时 env vars 在 os.environ;本地开发时在 .env 文件。
    """
    global _dotenv_cache
    # 1. 优先读真实环境变量(Docker / shell export)
    val = os.environ.get(env_var)
    if val:
        return val.strip()
    # 2. 回退读 .env 文件(本地开发,缓存避免重复 IO)
    if _dotenv_cache is None:
        try:
            from dotenv import dotenv_values
            _dotenv_cache = dict(dotenv_values(".env"))
        except Exception:  # noqa: BLE001 - .env 不存在或 dotenv 未装
            _dotenv_cache = {}
    return (_dotenv_cache.get(env_var) or "").strip()


class KeyCategory(str, Enum):
    """Key 大类(9 类)。"""

    EXCHANGE = "exchange"  # 交易所凭证(租户级)
    CN_MODEL = "cn_model"  # 中国版模型(DeepSeek / Qwen / 智谱 / 腾讯 / 百度 / Kimi / MiniMax / SiliconFlow / Agnes / Mimo)
    GLOBAL_MODEL = "global_model"  # 国际版模型(OpenAI / Claude / Gemini / Cohere / Together / NVIDIA NIM)
    AGGREGATOR = "aggregator"  # 聚合器(SiliconFlow 国际版 / OpenRouter 等)
    LOCAL_MODEL = "local_model"  # 本地模型(Ollama)
    CRYPTO_DATA = "crypto_data"  # 加密数据源(CoinGecko / CMC / Coinglass / Etherscan / Solscan / OKLink / Dune)
    STOCK_DATA = "stock_data"  # 股票/宏观数据源(Alpha Vantage / Finnhub / Polygon / Twelve Data / FRED / Alpaca)
    NOTIFIER = "notifier"  # 通知渠道(SMTP / 飞书 / Telegram)
    OAUTH = "oauth"  # 第三方登录(Google / GitHub / 微信 / QQ / Apple)


# 系统级 Key 分类(仅 require_admin 可编辑;EXCHANGE 为租户级,租户可编辑自己的)
_SYSTEM_LEVEL_CATEGORIES: frozenset[KeyCategory] = frozenset(
    {
        KeyCategory.CN_MODEL,
        KeyCategory.GLOBAL_MODEL,
        KeyCategory.AGGREGATOR,
        KeyCategory.LOCAL_MODEL,
        KeyCategory.CRYPTO_DATA,
        KeyCategory.STOCK_DATA,
        KeyCategory.NOTIFIER,
        KeyCategory.OAUTH,
    }
)


# 交易所/模型供应商的 Key 字段配置(动态表单依据)
EXCHANGE_KEY_CONFIG: dict[str, dict] = {
    "okx": {
        "fields": ["key", "secret", "passphrase"],
        "required": ["key", "secret"],
        "apply_url": "https://www.okx.com/account/my-api",
        "permissions": ["read", "trade", "withdraw"],
    },
    "binance": {
        "fields": ["key", "secret"],
        "required": ["key", "secret"],
        "apply_url": "https://www.binance.com/en/my/settings/api-management",
        "permissions": ["read", "spot_trading", "futures_trading", "withdraw"],
    },
    "bybit": {
        "fields": ["key", "secret"],
        "required": ["key", "secret"],
        "apply_url": "https://www.bybit.com/app/user/api-management",
        "permissions": ["read", "trade", "withdraw"],
    },
    "gate": {
        "fields": ["key", "secret"],
        "required": ["key", "secret"],
        "apply_url": "https://www.gate.io/myaccount/apiview",
        "permissions": ["read", "trade", "withdraw"],
    },
    "bitget": {
        "fields": ["key", "secret", "passphrase"],
        "required": ["key", "secret", "passphrase"],
        "apply_url": "https://www.bitget.com/api-exchange",
        "permissions": ["read", "trade", "withdraw"],
    },
    "deribit": {
        "fields": ["key", "secret"],
        "required": ["key", "secret"],
        "apply_url": "https://www.deribit.com/kb/api-key",
        "permissions": ["read", "trade", "withdraw"],
    },
}

# 模型供应商 Key 配置
MODEL_KEY_CONFIG: dict[str, dict] = {
    "deepseek": {
        "fields": ["api_key"],
        "required": ["api_key"],
        "apply_url": "https://platform.deepseek.com/api_keys",
        "docs_url": "https://api-docs.deepseek.com/",
        "models": ["deepseek-v4-flash", "deepseek-v4-pro"],
        "free_models": ["deepseek-v4-flash"],
        "pricing_note": "v4-flash 免费(限时)/v4-pro 付费;2026-07-24 deepseek-chat 已废弃",
    },
    "openai": {
        "fields": ["api_key"],
        "required": ["api_key"],
        "apply_url": "https://platform.openai.com/api-keys",
        "docs_url": "https://developers.openai.com/api/docs/models",
        "models": ["gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-luna"],
        "free_models": [],
        "pricing_note": "全付费;gpt-5.6-sol 旗舰/terra 平衡/luna 轻量;1.05M 上下文",
    },
    "claude": {
        "fields": ["api_key"],
        "required": ["api_key"],
        "apply_url": "https://console.anthropic.com/settings/keys",
        "docs_url": "https://docs.claude.com/en/docs/about-claude/models/overview",
        "models": ["claude-opus-5", "claude-sonnet-5", "claude-haiku-4-5"],
        "free_models": [],
        "pricing_note": "全付费;opus-5 旗舰(2026-07-24 GA)/sonnet-5 平衡/haiku-4-5 轻量;1M 上下文",
    },
    "qwen": {
        "fields": ["api_key"],
        "required": ["api_key"],
        "apply_url": "https://dashscope.console.aliyun.com/apiKey",
        "docs_url": "https://help.aliyun.com/zh/model-studio/models",
        "models": ["qwen3.7-max", "qwen3.7-plus", "qwen3.6-flash"],
        "free_models": [],
        "pricing_note": "付费;新用户赠 7000 万 tokens;qwen3.6-max-preview 等 2026-10-10 下线,替代 qwen3.7-max",
    },
    "zhipu": {
        "fields": ["api_key"],
        "required": ["api_key"],
        "apply_url": "https://open.bigmodel.cn/usercenter/apikeys",
        "docs_url": "https://docs.bigmodel.cn/cn/guide/models/text/glm-4",
        "models": ["glm-4-plus", "glm-4-air-250414", "glm-4-flash-250414"],
        "free_models": ["glm-4-flash-250414"],
        "pricing_note": "glm-4-flash-250414 永久免费;glm-4-plus 旗舰 ¥5/M;glm-4-air 高性价比",
    },
    "kimi": {
        "fields": ["api_key"],
        "required": ["api_key"],
        "apply_url": "https://platform.moonshot.cn/console/api-keys",
        "docs_url": "https://platform.moonshot.cn/docs/intro",
        "models": ["kimi-k3", "kimi-k2.7-code"],
        "free_models": [],
        "pricing_note": "付费;kimi-k3 旗舰(2026-07-16,2.8T MoE,1M 上下文);kimi-k2.5 2026-08-31 下线",
    },
    # ---- 其余中国版模型(补全 SC-8:与 _default_keys 对齐,管理端表单字段完整)----
    "mimo": {
        "fields": ["api_key", "base_url"],
        "required": ["api_key"],
        "apply_url": "https://www.xiaomimimo.com/",
        "docs_url": "https://platform.xiaomimimo.com/docs/zh-CN/quick-start/first-api-call",
        "models": ["mimo-v2.5-pro", "mimo-v2.5"],
        "free_models": [],
        "pricing_note": "付费;mimo-v2.5-pro 旗舰(256K 上下文,默认 thinking)/mimo-v2.5 标准;OpenAI + Anthropic 双兼容",
    },
    "siliconflow": {
        "fields": ["api_key", "base_url"],
        "required": ["api_key"],
        "apply_url": "https://cloud.siliconflow.cn/account/ak",
        "docs_url": "https://docs.siliconflow.cn/cn/userguide/introduction",
        "models": [
            "deepseek-ai/DeepSeek-R1",
            "Qwen/Qwen3-30B-A3B",
            "Qwen/Qwen3-8B",
            "deepseek-ai/DeepSeek-R1-0528-Qwen3-8B",
        ],
        "free_models": [
            "Qwen/Qwen3-8B",
            "deepseek-ai/DeepSeek-R1-0528-Qwen3-8B",
            "Qwen/Qwen2.5-7B-Instruct",
            "Qwen/Qwen2.5-Coder-7B-Instruct",
            "THUDM/GLM-4-9B-0414",
        ],
        "pricing_note": "9 个永久免费模型;新用户送 ¥14;R1 付费 ¥4/M;OpenAI 兼容",
    },
    "agnes": {
        "fields": ["api_key", "base_url"],
        "required": ["api_key", "base_url"],
        "apply_url": "https://platform.agnes-ai.com",
        "docs_url": "https://wiki.agnes-ai.com/zh-Hans/docs/overview",
        "models": ["agnes-2.5-pro-alpha", "agnes-2.0-flash"],
        "free_models": ["agnes-2.0-flash"],
        "pricing_note": "agnes-2.0-flash 永久免费(1M 上下文);agnes-2.5-pro-alpha 付费旗舰(2026-07-24);base_url 默认 https://apihub.agnes-ai.com/v1",
    },
    "minimax": {
        # MiniMax 用 JWT 作 api_key,group_id 从 payload 解出;两个字段均需填
        "fields": ["api_key", "group_id"],
        "required": ["api_key"],
        "apply_url": "https://platform.minimaxi.com/user-center/basic-information/interface-key",
        "docs_url": "https://platform.minimaxi.com/document/ChatCompletion%20Pro",
        "models": ["MiniMax-M3", "MiniMax-Text-01"],
        "free_models": [],
        "pricing_note": "付费;MiniMax-M3 旗舰(2026-06-01,428B MoE,1M 上下文,512K 输出);abab6.5s-chat 已旧",
    },
    "tencent_hunyuan": {
        # 腾讯混元:SecretId/SecretKey 签名鉴权(非 OpenAI 兼容),tencentcloud-sdk 调用
        "fields": ["secret_id", "secret_key"],
        "required": ["secret_id", "secret_key"],
        "apply_url": "https://console.cloud.tencent.com/cam/capi",
        "docs_url": "https://cloud.tencent.com/document/product/1759/106152",
        "models": ["hunyuan-turbo", "hunyuan-turbos-latest", "hunyuan-lite"],
        "free_models": ["hunyuan-lite"],
        "pricing_note": "hunyuan-lite 免费层(开通送 50 万 tokens);turbo 旗舰 ¥15/M;turbos-latest 超低价 ¥0.8/M;Hy3 2026-07-06 发布",
    },
    "baidu_qianfan": {
        # 百度千帆:api_key(bce-v3 token)+ secret_key 鉴权;v2 OpenAI 兼容端点
        "fields": ["api_key", "secret_key"],
        "required": ["api_key"],
        "apply_url": "https://console.bce.baidu.com/iam/#/iam/apikey/list",
        "docs_url": "https://cloud.baidu.com/doc/WENXINWORKSHOP/s/QNekydd1q",
        "models": ["ernie-4.5-300B-A47B-Instruct", "ernie-4.0-turbo", "ernie-speed"],
        "free_models": ["ernie-speed", "ernie-lite"],
        "pricing_note": "ernie-speed/lite 免费;ernie-4.5-300B 开源旗舰 ¥120/M;ernie-4.0-turbo 高性价比;ERNIE 5.0 闭源仅千帆",
    },
    "gemini": {
        "fields": ["api_key"],
        "required": ["api_key"],
        "apply_url": "https://aistudio.google.com/app/apikey",
        "docs_url": "https://ai.google.dev/gemini-api/docs/models",
        "models": ["gemini-3.5-flash", "gemini-3.1-flash-lite"],
        "free_models": ["gemini-3.5-flash"],
        "pricing_note": "gemini-3.5-flash 有免费层(速率限制);3.5-flash 旗舰(2026-05-19 GA,1M 上下文);gemini-2.0-flash 已弃用",
    },
    # ---- 其余国际版模型(补全 SC-8:与 _default_keys 对齐)----
    "cohere": {
        # Command A+ 2026-05 发布,MoE 218B,Trial key 免费至速率上限
        "fields": ["api_key"],
        "required": ["api_key"],
        "apply_url": "https://dashboard.cohere.com/api-keys",
        "docs_url": "https://docs.cohere.com/docs/models",
        "models": ["command-a-plus-05-2026", "command-a-03-2025"],
        "free_models": ["command-a-plus-05-2026"],
        "pricing_note": "command-a-plus Trial key 免费(1000 calls/月);MoE 218B/25B active;128K 上下文;多模态",
    },
    "nvidia_nim": {
        # NVIDIA NIM OpenAI 兼容端点;model 含 provider 前缀(如 meta/llama-4-scout-17b-16e-instruct)
        "fields": ["api_key", "base_url"],
        "required": ["api_key"],
        "apply_url": "https://build.nvidia.com/",
        "docs_url": "https://build.nvidia.com/models",
        "models": [
            "meta/llama-4-scout-17b-16e-instruct",
            "deepseek-ai/deepseek-v4-flash",
            "qwen/qwen3-coder-480b-a35b-instruct",
            "moonshotai/kimi-k2.6",
        ],
        "free_models": [
            "meta/llama-4-scout-17b-16e-instruct",
            "deepseek-ai/deepseek-v4-flash",
            "qwen/qwen3-coder-480b-a35b-instruct",
            "moonshotai/kimi-k2.6",
        ],
        "pricing_note": "免费层 ~40 RPM 无信用卡;约 46 个免费模型;meta/llama-4-maverick 端点 2026-07-27 弃用",
    },
    "together_ai": {
        "fields": ["api_key", "base_url"],
        "required": ["api_key"],
        "apply_url": "https://api.together.ai/settings/api-keys",
        "docs_url": "https://docs.together.ai/docs/inference-models",
        "models": [
            "meta-llama/Llama-3.3-70B-Instruct-Turbo-Free",
            "deepseek-ai/DeepSeek-R1-Distill-Llama-70B-Free",
            "meta-llama/Llama-Vision-Free",
            "meta-llama/Llama-4-Scout-17B-16E-Instruct",
            "deepseek-ai/DeepSeek-V3.1",
        ],
        "free_models": [
            "meta-llama/Llama-3.3-70B-Instruct-Turbo-Free",
            "deepseek-ai/DeepSeek-R1-Distill-Llama-70B-Free",
            "meta-llama/Llama-Vision-Free",
        ],
        "pricing_note": "3 个 -Free 后缀模型免费;新用户送 $5;Llama-4-Scout 付费 $0.10/$0.30;DeepSeek-V3→V3.1 自动 redirect",
    },
    # ---- 6 个直连免费 provider(2026-07-24 集成,网关冗余)----
    "groq": {
        "fields": ["api_key", "base_url"],
        "required": ["api_key"],
        "apply_url": "https://console.groq.com/keys",
        "docs_url": "https://console.groq.com/docs/models",
        "models": [
            "openai/gpt-oss-120b",
            "openai/gpt-oss-20b",
            "llama-3.3-70b-versatile",
            "groq/compound",
            "meta-llama/llama-4-maverick-17b-128e-instruct",
        ],
        "free_models": [
            "openai/gpt-oss-120b",
            "openai/gpt-oss-20b",
            "llama-3.3-70b-versatile",
            "groq/compound",
            "meta-llama/llama-4-maverick-17b-128e-instruct",
        ],
        "pricing_note": "免费层 30 RPM 无信用卡;gpt-oss-120b 推荐;llama-3.3-70b-versatile 2026-08-16 弃用迁 gpt-oss",
    },
    "cerebras": {
        "fields": ["api_key", "base_url"],
        "required": ["api_key"],
        "apply_url": "https://cloud.cerebras.ai/",
        "docs_url": "https://inference-docs.cerebras.ai/models/overview",
        "models": [
            "llama3.1-8b",
            "gpt-oss-120b",
            "qwen-3-235b-a22b-instruct-2507",
            "gemma-4-31b",
            "zai-glm-4.7",
        ],
        "free_models": [
            "llama3.1-8b",
            "gpt-oss-120b",
            "qwen-3-235b-a22b-instruct-2507",
            "gemma-4-31b",
            "zai-glm-4.7",
        ],
        "pricing_note": "免费层 1M tokens/day + 30 RPM;2100-2700 t/s 超低延迟;免费层上下文上限 8K",
    },
    "sambanova": {
        "fields": ["api_key", "base_url"],
        "required": ["api_key"],
        "apply_url": "https://cloud.sambanova.ai/",
        "docs_url": "https://docs.sambanova.ai/docs/en/models/sambacloud-models",
        "models": [
            "Meta-Llama-3.3-70B-Instruct",
            "DeepSeek-V3.1",
            "DeepSeek-R1-0528",
            "Llama-4-Maverick-17B-128E-Instruct",
            "Meta-Llama-3.1-8B-Instruct",
        ],
        "free_models": [
            "Meta-Llama-3.3-70B-Instruct",
            "DeepSeek-V3.1",
            "DeepSeek-R1-0528",
            "Llama-4-Maverick-17B-128E-Instruct",
            "Meta-Llama-3.1-8B-Instruct",
        ],
        "pricing_note": "免费层 20 RPM/200K TPD;新账户送 $5;DeepSeek-R1 推理模型免费;Developer Tier 绑卡升速",
    },
    "mistral": {
        "fields": ["api_key", "base_url"],
        "required": ["api_key"],
        "apply_url": "https://console.mistral.ai/api-keys",
        "docs_url": "https://docs.mistral.ai/getting-started/models/models-overview/",
        "models": ["mistral-medium-latest", "mistral-small-latest", "mistral-large-latest"],
        "free_models": [],
        "pricing_note": "付费;medium-latest 旗舰 3.5(2026-04,$1.5/$7.5);small-latest 4(2026-03);large-latest 3(2025-12);新命名 model-generation-YYMM",
    },
    "llm7": {
        # keyless 免费网关,api_key 默认 "free" 占位;仅需 base_url
        "fields": ["api_key", "base_url"],
        "required": [],
        "apply_url": "https://llm7.io",
        "docs_url": "https://llm7.io",
        "models": ["gpt-4o-mini", "gpt-4.1-mini", "Qwen3-235B", " Mistral"],
        "free_models": ["gpt-4o-mini", "gpt-4.1-mini", "Qwen3-235B", " Mistral"],
        "pricing_note": "keyless 永久免费网关;默认 enabled;原 Mistral 字符串前有空格属上游命名",
    },
    "cloudflare_ai": {
        # base_url 含 account_id 模板,用户需填完整 URL
        "fields": ["api_key", "base_url"],
        "required": ["api_key", "base_url"],
        "apply_url": "https://dash.cloudflare.com/",
        "docs_url": "https://developers.cloudflare.com/workers-ai/models/",
        "models": [
            "@cf/meta/llama-3.3-70b-instruct-fp8-fast",
            "@cf/meta/llama-4-scout-17b-16e-instruct",
            "@cf/meta/llama-3.1-8b-instruct-fp8-fast",
            "@cf/openai/gpt-oss-120b",
            "@cf/mistralai/mistral-small-3.1-24b-instruct",
            "@cf/deepseek-ai/deepseek-r1-distill-qwen-32b",
        ],
        "free_models": [
            "@cf/meta/llama-3.3-70b-instruct-fp8-fast",
            "@cf/meta/llama-4-scout-17b-16e-instruct",
            "@cf/meta/llama-3.1-8b-instruct-fp8-fast",
            "@cf/openai/gpt-oss-120b",
        ],
        "pricing_note": "10K Neurons/day 免费;llama-4-scout 10M 上下文;Workers Paid $0.011/1K Neurons",
    },
    # ---- 聚合器:OmniRoute 免费模型网关(2026-07-24 集成)----
    "omniroute": {
        # keyless 网关:master key 可选(留空=免费模型 keyless 直连;设置后解锁付费 provider
        # 与面板鉴权)。apply_url 指向面板;fields 含 default_model 供用户覆盖 combo。
        "fields": ["api_key", "base_url", "default_model"],
        "required": [],  # keyless:api_key / base_url 均有默认,全可选
        "apply_url": "http://localhost:20128",  # 宿主面板端口(OMNIROUTE_PORT=20128);容器内亦监听 20128
        "models": ["auto", "auto/fast", "auto/cheap", "auto/coding"],
    },
    # 自定义模型端点 (SC-5):用户接入任意 OpenAI 兼容 / Claude 接口模型服务,
    # 在管理端「系统配置」页配置;字段含接口类型(openai/claude)、base_url、模型名。
    "custom_llm": {
        "fields": ["name", "interface", "base_url", "api_key", "model"],
        "required": ["base_url", "api_key", "model"],
        "apply_url": "",  # 用户自定义,无固定申请地址
        "models": [],
    },
    # ---- 本地模型(补全 SC-8):Ollama 自托管,keyless,仅需 base_url + 模型名 ----
    "ollama": {
        "fields": ["base_url", "default_model"],
        "required": [],
        "apply_url": "https://ollama.com/download",
        "docs_url": "https://ollama.com/library",
        "models": ["qwen3:8b", "llama3.3:8b", "deepseek-r1:8b"],
        "free_models": ["qwen3:8b", "llama3.3:8b", "deepseek-r1:8b"],
        "pricing_note": "本地自托管完全免费;模型名由 ollama pull 决定;默认值仅作示例",
    },
    "telegram": {
        "fields": ["bot_token"],
        "required": ["bot_token"],
        "apply_url": "https://t.me/BotFather",
    },
    "feishu_app": {
        "fields": ["app_id", "app_secret", "encrypt_key", "verification_token"],
        "required": ["app_id", "app_secret"],
        "apply_url": "https://open.feishu.cn/app",
    },
    # ---- QF-P2-4(2026-07-26):OAuth 第三方登录 provider ----
    # 管理员在「系统配置 → API Key → OAuth」段配置 client_id + client_secret + redirect_uri。
    # 5 个 provider:google / github / wechat / qq / apple。每个 provider 独立启用/禁用。
    # 登录页仅展示 enabled=true 且 client_id+client_secret 均非空的 provider。
    # Apple 特殊:client_secret 为 .p8 私钥文件路径,运行时用 ES256 JWT 动态生成 client_secret。
    "google_oauth": {
        "fields": ["client_id", "client_secret", "redirect_uri"],
        "required": ["client_id", "client_secret"],
        "apply_url": "https://console.cloud.google.com/apis/credentials",
    },
    "github_oauth": {
        "fields": ["client_id", "client_secret", "redirect_uri"],
        "required": ["client_id", "client_secret"],
        "apply_url": "https://github.com/settings/developers",
    },
    "wechat_oauth": {
        "fields": ["client_id", "client_secret", "redirect_uri"],
        "required": ["client_id", "client_secret"],
        "apply_url": "https://open.weixin.qq.com/cgi-bin/showdocument?action=dir_list&t=resource/res_list&verify=1&id=open1419317853",
    },
    "qq_oauth": {
        "fields": ["client_id", "client_secret", "redirect_uri"],
        "required": ["client_id", "client_secret"],
        "apply_url": "https://wiki.connect.qq.com/",
    },
    "apple_oauth": {
        # Apple:client_id = Services ID;client_secret = .p8 私钥文件路径(运行时生成 JWT)
        # key_id + team_id 为 .p8 对应的 Key ID 和 Team ID(从 Apple Developer 后台获取)
        "fields": ["client_id", "client_secret", "key_id", "team_id", "redirect_uri"],
        "required": ["client_id", "client_secret", "key_id", "team_id"],
        "apply_url": "https://developer.apple.com/account/resources/identifiers/list/serviceId",
    },
    # QF-P2-5c(solo-018 S-3):飞书 + 钉钉(国内 provider,企业自建应用)
    # 飞书字段命名沿用开放平台术语(app_id/app_secret),与 google/github 的 client_id/client_secret 不同
    "feishu_oauth": {
        "fields": ["app_id", "app_secret", "redirect_uri"],
        "required": ["app_id", "app_secret"],
        "apply_url": "https://open.feishu.cn/app",
    },
    # 钉钉字段命名沿用开发者后台术语(app_key/app_secret)
    "dingtalk_oauth": {
        "fields": ["app_key", "app_secret", "redirect_uri"],
        "required": ["app_key", "app_secret"],
        "apply_url": "https://open-dev.dingtalk.com/",
    },
}


def get_exchange_key_config(exchange: str) -> dict:
    """返回交易所的 Key 字段配置。"""
    return EXCHANGE_KEY_CONFIG.get(exchange, {
        "fields": ["key", "secret"],
        "required": ["key", "secret"],
        "apply_url": "",
        "permissions": ["read", "trade"],
    })


def get_model_key_config(provider: str) -> dict:
    """返回模型供应商的 Key 字段配置。"""
    return MODEL_KEY_CONFIG.get(provider, {
        "fields": ["api_key"],
        "required": ["api_key"],
        "apply_url": "",
    })


@dataclass
class KeyEntry:
    """单个 Key 字段条目。

    Attributes:
        category: 大类。
        provider: 供应商标识(如 "okx_demo" / "deepseek" / "coingecko")。
        field_name: 字段名(如 "api_key" / "api_secret" / "passphrase" / "base_url")。
        encrypted_value: 已加密的值(Fernet 密文,以 gAAAAA 开头);空串表示未配置。
        enabled: 是否启用(缺失字段默认 False)。
        last_tested: 上次测试时间(ISO8601),None 表示未测试过。
        last_updated: 上次更新时间(ISO8601)。
        test_status: 上次测试状态(ok / fail / missing / untested)。
        scope: solo-003 S-1 配置层级(system_default/user_override/user_only),
            决定用户是否需要自己配置。默认从 category 推断(_scope_for_category)。
    """

    category: KeyCategory
    provider: str
    field_name: str
    encrypted_value: str = ""
    enabled: bool = True
    last_tested: str | None = None
    last_updated: str = ""
    test_status: str = "untested"
    # solo-003 S-1(2026-07-27):配置层级,None 表示由 __post_init__ 按 category 自动推断
    scope: KeyScope | None = None

    def __post_init__(self) -> None:
        """构造完成后,若 scope 未显式指定,按 category 自动推断。

        避免 dataclass default_factory 无法访问 self.category 的问题;
        所有构造点(_entry / set_key / update_key / Redis 加载)无需显式传 scope。
        """
        if self.scope is None:
            self.scope = _scope_for_category(self.category)

    def masked_value(self) -> str:
        """脱敏显示值:空串返回空,密文先解密再脱敏。"""
        if not self.encrypted_value:
            return ""
        plain = decrypt_value(self.encrypted_value)
        return mask_value(plain)

    def to_dict(self, *, masked: bool = True) -> dict[str, Any]:
        """序列化为 dict(masked=True 时返回脱敏值,False 时返回加密密文)。"""
        d = asdict(self)
        d["category"] = self.category.value
        # solo-003 S-1:scope 序列化为字符串值
        d["scope"] = self.scope.value if isinstance(self.scope, KeyScope) else str(self.scope)
        if masked:
            d["masked_value"] = self.masked_value()
            d.pop("encrypted_value", None)
        else:
            d["masked_value"] = self.masked_value()
        return d


class KeyStore:
    """Key 存储单例。

    内存配置存储(模块级 dict,惰性初始化默认值)。生产环境应替换为 Redis 持久化。
    """

    _instance: "KeyStore | None" = None

    def __new__(cls) -> "KeyStore":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False  # type: ignore[attr-defined]
        return cls._instance

    def __init__(self) -> None:
        if getattr(self, "_initialized", False):
            return
        self._initialized = True  # type: ignore[attr-defined]
        # key: (category_value, provider, field_name) -> KeyEntry
        self._keys: dict[tuple[str, str, str], KeyEntry] = {}
        self._load_defaults()

    @classmethod
    def get_instance(cls) -> "KeyStore":
        """返回(惰性创建)全局单例。"""
        return cls()

    @classmethod
    def reset_instance(cls) -> None:
        """重置单例(主要用于测试)。"""
        cls._instance = None

    # ---------------- 默认值加载 ----------------

    def _load_defaults(self) -> None:
        """加载全量 Key 结构 + 环境变量值(QF-P1-6 重构)。

        加载流程:
        1. ``_default_keys()`` 返回结构定义 + 从环境变量(.env / os.environ)读取值;
        2. 值经 Fernet 加密后存入 ``self._keys`` 内存 dict;
        3. 启动时 ``main.py`` lifespan 会调用 ``load_from_redis()``,若 Redis 有数据
           则覆盖环境变量值(admin 编辑后的配置优先于 .env 初始值)。

        无明文 Key 硬编码(原实现已废弃),全部从环境变量加载。
        """
        for entry in _default_keys():
            self._keys[
                (entry.category.value, entry.provider, entry.field_name)
            ] = entry

    # ---------------- Redis 持久化(QF-P1-6)----------------

    async def load_from_redis(self) -> bool:
        """从 Redis hash 加载全部 KeyEntry(覆盖内存中的环境变量默认值)。

        启动时由 ``main.py`` lifespan 调用,在 ``sync_to_settings()`` 之前执行。
        加载优先级:Redis(admin 配置)> 环境变量(.env / Docker env)> 空值。

        Returns:
            True 表示从 Redis 成功加载(覆盖了内存值);False 表示 Redis 无数据或不可用
            (保持内存中的环境变量默认值不变)。
        """
        global _REDIS_UNAVAILABLE_WARNED
        try:
            from common.redis_client import get_redis
            redis = get_redis()
            data = await redis.hgetall(_KEYSTORE_REDIS_KEY)
            if not data:
                logger.info(
                    "[QF-P1-6] Redis 无 KeyStore 数据,使用环境变量默认值"
                    "(admin 编辑后将持久化到 Redis)"
                )
                return False
            loaded = 0
            for field_key, json_value in data.items():
                # 解析 field_key: "cn_model:deepseek:api_key"
                parts = field_key.split(":", 2)
                if len(parts) != 3:
                    continue
                category_str, provider, field_name = parts
                try:
                    category = KeyCategory(category_str)
                except ValueError:
                    continue
                try:
                    entry_data = json.loads(json_value)
                except (json.JSONDecodeError, TypeError):
                    continue
                self._keys[(category_str, provider, field_name)] = KeyEntry(
                    category=category,
                    provider=provider,
                    field_name=field_name,
                    encrypted_value=entry_data.get("encrypted_value", ""),
                    enabled=entry_data.get("enabled", True),
                    last_tested=entry_data.get("last_tested"),
                    last_updated=entry_data.get("last_updated", ""),
                    test_status=entry_data.get("test_status", "untested"),
                )
                loaded += 1
            logger.info(
                "[QF-P1-6] 从 Redis 加载 %d 个 KeyEntry(覆盖环境变量默认值)", loaded
            )
            _REDIS_UNAVAILABLE_WARNED = False
            return loaded > 0
        except Exception as exc:  # noqa: BLE001 - Redis 不可用不阻断启动
            if not _REDIS_UNAVAILABLE_WARNED:
                logger.warning(
                    "[QF-P1-6] Redis 不可用,降级为环境变量默认值: %s", exc
                )
                _REDIS_UNAVAILABLE_WARNED = True
            return False

    async def save_to_redis(self) -> bool:
        """将全部 KeyEntry 保存到 Redis hash(加密后的 JSON)。

        写操作(set_key / update_key / delete_key / set_enabled)后自动触发。
        失败仅日志不抛异常(降级:内存仍有效,下次启动从环境变量重新加载)。

        Returns:
            True 表示保存成功;False 表示 Redis 不可用(降级内存模式)。
        """
        global _REDIS_UNAVAILABLE_WARNED
        try:
            from common.redis_client import get_redis
            redis = get_redis()
            pipe = redis.pipeline()
            pipe.delete(_KEYSTORE_REDIS_KEY)
            for (cat, prov, field), entry in self._keys.items():
                field_key = f"{cat}:{prov}:{field}"
                value = json.dumps({
                    "encrypted_value": entry.encrypted_value,
                    "enabled": entry.enabled,
                    "last_tested": entry.last_tested,
                    "last_updated": entry.last_updated,
                    "test_status": entry.test_status,
                }, ensure_ascii=False)
                pipe.hset(_KEYSTORE_REDIS_KEY, field_key, value)
            await pipe.execute()
            _REDIS_UNAVAILABLE_WARNED = False
            return True
        except Exception as exc:  # noqa: BLE001
            if not _REDIS_UNAVAILABLE_WARNED:
                logger.warning("[QF-P1-6] 保存 KeyStore 到 Redis 失败(降级内存): %s", exc)
                _REDIS_UNAVAILABLE_WARNED = True
            return False

    def _schedule_redis_save(self) -> None:
        """异步触发 Redis 保存(写操作后调用,fire-and-forget 不阻塞主流程)。

        无事件循环时静默跳过(下次启动从环境变量加载);有事件循环时 create_task。
        """
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                loop.create_task(self.save_to_redis())
        except RuntimeError:
            # 无事件循环(如测试环境),静默跳过
            pass

    # ---------------- 查询 ----------------

    def get_all_keys(self) -> dict[KeyCategory, list[KeyEntry]]:
        """按分类返回全部 Key(每类按 provider / field 排序)。"""
        result: dict[KeyCategory, list[KeyEntry]] = {
            cat: [] for cat in KeyCategory
        }
        for entry in self._keys.values():
            result[entry.category].append(entry)
        for cat in result:
            result[cat].sort(key=lambda e: (e.provider, e.field_name))
        return result

    def get_keys_by_category(self, category: KeyCategory) -> list[KeyEntry]:
        """按分类返回 Key 列表(按 provider / field 排序)。"""
        return sorted(
            (e for e in self._keys.values() if e.category == category),
            key=lambda e: (e.provider, e.field_name),
        )

    def get_key(
        self, category: KeyCategory, provider: str, field: str
    ) -> KeyEntry | None:
        """获取单个 Key 条目,不存在返回 None。"""
        return self._keys.get((category.value, provider, field))

    def get_provider_fields(
        self, category: KeyCategory, provider: str
    ) -> dict[str, str]:
        """获取某 provider 下全部字段的明文(运行时使用)。"""
        result: dict[str, str] = {}
        for entry in self._keys.values():
            if entry.category == category and entry.provider == provider:
                result[entry.field_name] = (
                    decrypt_value(entry.encrypted_value)
                    if entry.encrypted_value
                    else ""
                )
        return result

    # ---------------- 写入 ----------------

    def set_key(
        self,
        category: KeyCategory,
        provider: str,
        field: str,
        value: str,
        enabled: bool = True,
    ) -> KeyEntry:
        """设置 Key(加密存储,覆盖原值)。"""
        enc = encrypt_value(value) if value else ""
        now = _now_iso()
        entry = KeyEntry(
            category=category,
            provider=provider,
            field_name=field,
            encrypted_value=enc,
            enabled=enabled,
            last_updated=now,
            test_status="untested",
        )
        self._keys[(category.value, provider, field)] = entry
        # QF-P1-6:持久化到 Redis(异步 fire-and-forget,失败降级内存)
        self._schedule_redis_save()
        # 触发热更新(失败不阻塞)
        self._try_reload(category)
        return entry

    def update_key(
        self,
        category: KeyCategory,
        provider: str,
        field: str,
        value: str,
        enabled: bool | None = None,
    ) -> KeyEntry | None:
        """合并更新 Key(识别 ***占位 与 Fernet 密文,保留已存储值)。

        - 提交值为 ``"***"`` 或以 ``gAAAAA`` 开头:视为未变更,保留已存储加密值;
        - 提交值为空串:清空该字段;
        - 提交值为新明文:加密后落库。
        """
        existing = self.get_key(category, provider, field)
        if existing is None:
            # 不存在则按 set_key 处理(但若 value 为占位则视为空值)
            if value == _MASK_PLACEHOLDER or value.startswith(_FERNET_PREFIX):
                return None
            return self.set_key(category, provider, field, value, enabled or True)

        # 复用 notifications/preferences._merge_entry 的判定逻辑:
        # ***占位 / Fernet 密文 → 保留已存储值
        if value == _MASK_PLACEHOLDER or value.startswith(_FERNET_PREFIX):
            new_enc = existing.encrypted_value
        else:
            new_enc = encrypt_value(value) if value else ""

        existing.encrypted_value = new_enc
        if enabled is not None:
            existing.enabled = enabled
        existing.last_updated = _now_iso()
        existing.test_status = "untested"

        # QF-P1-6:持久化到 Redis(异步 fire-and-forget,失败降级内存)
        self._schedule_redis_save()
        self._try_reload(category)
        return existing

    def delete_key(
        self, category: KeyCategory, provider: str, field: str
    ) -> bool:
        """删除 Key,返回是否删除成功。"""
        key = (category.value, provider, field)
        if key not in self._keys:
            return False
        del self._keys[key]
        # QF-P1-6:持久化到 Redis(异步 fire-and-forget,失败降级内存)
        self._schedule_redis_save()
        self._try_reload(category)
        return True

    def set_enabled(
        self, category: KeyCategory, provider: str, field: str, enabled: bool
    ) -> KeyEntry | None:
        """仅切换启用状态,不修改值。"""
        entry = self.get_key(category, provider, field)
        if entry is None:
            return None
        entry.enabled = enabled
        entry.last_updated = _now_iso()
        # QF-P1-6:持久化到 Redis(异步 fire-and-forget,失败降级内存)
        self._schedule_redis_save()
        self._try_reload(category)
        return entry

    # ---------------- KeyStore → settings 同步 ----------------

    # KeyStore (provider, field) → settings 字段名 映射表。
    # 类型转换:port → int, use_ssl → bool,其余按 str。
    _SETTINGS_MAP: dict[tuple[str, str], tuple[str, str]] = {
        # ---- 中国版模型 ----
        ("deepseek", "api_key"): ("deepseek_api_key", "str"),
        ("mimo", "api_key"): ("mimo_api_key", "str"),
        ("mimo", "base_url"): ("mimo_base_url", "str"),
        ("qwen", "api_key"): ("qwen_api_key", "str"),
        ("qwen", "base_url"): ("qwen_base_url", "str"),
        ("zhipu", "api_key"): ("zhipu_api_key", "str"),
        ("kimi", "api_key"): ("kimi_api_key", "str"),
        ("siliconflow", "api_key"): ("siliconflow_api_key", "str"),
        ("agnes", "api_key"): ("agnes_api_key", "str"),
        ("agnes", "base_url"): ("agnes_base_url", "str"),
        # ---- 国际版模型 ----
        ("openai", "api_key"): ("openai_api_key", "str"),
        ("claude", "api_key"): ("claude_api_key", "str"),
        ("gemini", "api_key"): ("gemini_api_key", "str"),
        ("cohere", "api_key"): ("cohere_api_key", "str"),
        ("together_ai", "api_key"): ("together_ai_api_key", "str"),
        ("nvidia_nim", "api_key"): ("nvidia_nim_api_key", "str"),
        # ---- 6 个直连免费 provider(2026-07-24 集成,网关冗余)----
        ("groq", "api_key"): ("groq_api_key", "str"),
        ("groq", "base_url"): ("groq_base_url", "str"),
        ("cerebras", "api_key"): ("cerebras_api_key", "str"),
        ("cerebras", "base_url"): ("cerebras_base_url", "str"),
        ("sambanova", "api_key"): ("sambanova_api_key", "str"),
        ("sambanova", "base_url"): ("sambanova_base_url", "str"),
        ("mistral", "api_key"): ("mistral_api_key", "str"),
        ("mistral", "base_url"): ("mistral_base_url", "str"),
        ("llm7", "api_key"): ("llm7_api_key", "str"),
        ("llm7", "base_url"): ("llm7_base_url", "str"),
        ("cloudflare_ai", "api_key"): ("cloudflare_ai_api_key", "str"),
        ("cloudflare_ai", "base_url"): ("cloudflare_ai_base_url", "str"),
        # ---- 聚合器:OmniRoute 免费模型网关(2026-07-24 集成)----
        ("omniroute", "api_key"): ("omniroute_api_key", "str"),
        ("omniroute", "base_url"): ("omniroute_base_url", "str"),
        ("omniroute", "default_model"): ("omniroute_model", "str"),
        # ---- 自定义模型端点 (SC-5) ----
        # custom_llm_enabled 不在此映射:它是派生字段,由 sync_to_settings 末尾
        # 根据 base_url + api_key + model 三字段是否均启用且非空推导,而非单 KeyEntry。
        ("custom_llm", "api_key"): ("custom_llm_api_key", "str"),
        ("custom_llm", "base_url"): ("custom_llm_base_url", "str"),
        ("custom_llm", "interface"): ("custom_llm_interface", "str"),
        ("custom_llm", "model"): ("custom_llm_model", "str"),
        ("custom_llm", "name"): ("custom_llm_name", "str"),
        # ---- 通知渠道:飞书 ----
        ("feishu_app", "app_id"): ("feishu_app_id", "str"),
        ("feishu_app", "app_secret"): ("feishu_app_secret", "str"),
        ("feishu_app", "verification_token"): ("feishu_verification_token", "str"),
        ("feishu_app", "encrypt_key"): ("feishu_encrypt_key", "str"),
        ("feishu_webhook", "webhook_url"): ("feishu_bot_webhook", "str"),
        # ---- 通知渠道:Telegram ----
        ("telegram", "bot_token"): ("telegram_bot_token", "str"),
        ("telegram", "user_id"): ("telegram_chat_id", "str"),
        ("telegram", "group_id"): ("telegram_group_id", "str"),
        # ---- 通知渠道:SMTP ----
        ("smtp", "host"): ("smtp_host", "str"),
        ("smtp", "port"): ("smtp_port", "int"),
        ("smtp", "user"): ("smtp_username", "str"),
        ("smtp", "password"): ("smtp_password", "str"),
        ("smtp", "from_name"): ("smtp_from_name", "str"),
        ("smtp", "use_ssl"): ("smtp_use_ssl", "bool"),
        # ---- 第三方登录 OAuth(QF-P2-4):5 个 provider × {client_id, client_secret, redirect_uri} ----
        # Apple 额外有 key_id + team_id(用于运行时生成 ES256 JWT client_secret)
        ("google_oauth", "client_id"): ("oauth_google_client_id", "str"),
        ("google_oauth", "client_secret"): ("oauth_google_client_secret", "str"),
        ("google_oauth", "redirect_uri"): ("oauth_google_redirect_uri", "str"),
        ("github_oauth", "client_id"): ("oauth_github_client_id", "str"),
        ("github_oauth", "client_secret"): ("oauth_github_client_secret", "str"),
        ("github_oauth", "redirect_uri"): ("oauth_github_redirect_uri", "str"),
        ("wechat_oauth", "client_id"): ("oauth_wechat_client_id", "str"),
        ("wechat_oauth", "client_secret"): ("oauth_wechat_client_secret", "str"),
        ("wechat_oauth", "redirect_uri"): ("oauth_wechat_redirect_uri", "str"),
        ("qq_oauth", "client_id"): ("oauth_qq_client_id", "str"),
        ("qq_oauth", "client_secret"): ("oauth_qq_client_secret", "str"),
        ("qq_oauth", "redirect_uri"): ("oauth_qq_redirect_uri", "str"),
        ("apple_oauth", "client_id"): ("oauth_apple_client_id", "str"),
        ("apple_oauth", "client_secret"): ("oauth_apple_client_secret", "str"),
        ("apple_oauth", "key_id"): ("oauth_apple_key_id", "str"),
        ("apple_oauth", "team_id"): ("oauth_apple_team_id", "str"),
        ("apple_oauth", "redirect_uri"): ("oauth_apple_redirect_uri", "str"),
        # QF-P2-5c(solo-018 S-3):飞书 + 钉钉 OAuth → settings 字段映射
        # 飞书字段名(app_id/app_secret)与 settings 字段名(oauth_feishu_app_id/app_secret)对齐
        ("feishu_oauth", "app_id"): ("oauth_feishu_app_id", "str"),
        ("feishu_oauth", "app_secret"): ("oauth_feishu_app_secret", "str"),
        ("feishu_oauth", "redirect_uri"): ("oauth_feishu_redirect_uri", "str"),
        # 钉钉字段名(app_key/app_secret)与 settings 字段名(oauth_dingtalk_app_key/app_secret)对齐
        ("dingtalk_oauth", "app_key"): ("oauth_dingtalk_app_key", "str"),
        ("dingtalk_oauth", "app_secret"): ("oauth_dingtalk_app_secret", "str"),
        ("dingtalk_oauth", "redirect_uri"): ("oauth_dingtalk_redirect_uri", "str"),
    }

    def sync_to_settings(self) -> None:
        """将 KeyStore 中所有已启用 Key 解密后注入 ``settings``。

        应用启动时(lifespan startup)调用,确保运行时模型路由 / 交易所连接器 /
        通知器拿到真实 Key 而非 ``.env`` placeholder。KeyStore 修改后也会自动触发
        (通过 ``_try_reload`` 调用),实现热更新无需重启。

        - 注入 ``enabled=True`` 且非空值的字段;
        - 对于 ``entry 不存在 / disabled / 值为空`` 的字段,将 settings 对应字段重置为空(0/False/"");
        - 未在 ``_SETTINGS_MAP`` 中的字段(如交易所凭证,租户级)跳过;
        - 类型转换:port→int, use_ssl→bool,其余按 str;
        - 异常仅日志,不抛出(降级安全:settings 保持原值)。
        """
        from common.config import settings

        injected = 0
        for (provider, field), (settings_field, cast) in self._SETTINGS_MAP.items():
            try:
                entry: KeyEntry | None = None
                for e in self._keys.values():
                    if e.provider == provider and e.field_name == field:
                        entry = e
                        break
                # 2026-07-27 修复:KeyStore 未配置该字段(entry is None)时保留
                # .env 默认值,不覆盖。原逻辑无条件重置为空,导致 .env 配置了
                # AGNES_BASE_URL/MODEL 但 KeyStore 无对应条目时被清空 →
                # AGNES 数据整理步骤被跳过 → AI 决策质量下降。同一 bug 也会
                # 影响 mimo/qwen/kimi/groq 等 provider 的 .env 配置被覆盖。
                # 仅当 entry 存在但被 admin 显式禁用/清空时才重置(尊重 admin 操作)。
                if entry is None:
                    continue  # KeyStore 未配置该字段,保留 .env 默认值
                if not entry.enabled or not entry.encrypted_value:
                    if cast == "int":
                        setattr(settings, settings_field, 0)
                    elif cast == "bool":
                        setattr(settings, settings_field, False)
                    else:
                        setattr(settings, settings_field, "")
                    continue
                value = decrypt_value(entry.encrypted_value)
                if not value:
                    if cast == "int":
                        setattr(settings, settings_field, 0)
                    elif cast == "bool":
                        setattr(settings, settings_field, False)
                    else:
                        setattr(settings, settings_field, "")
                    continue
                if cast == "int":
                    try:
                        setattr(settings, settings_field, int(value))
                    except (TypeError, ValueError):
                        logger.warning("KeyStore 同步 %s 转 int 失败: %r", settings_field, value)
                        setattr(settings, settings_field, 0)
                        continue
                elif cast == "bool":
                    setattr(settings, settings_field, value.lower() in ("true", "1", "yes", "on"))
                else:
                    setattr(settings, settings_field, value)
                injected += 1
            except Exception as exc:  # noqa: BLE001 - 单字段失败不阻塞其他
                logger.warning("KeyStore 同步 %s.%s → settings.%s 失败: %s",
                               provider, field, settings_field, exc)

        # ---- 派生 custom_llm_enabled (SC-5) ----
        # custom_llm 是整体开关,无单独 KeyEntry;当 base_url + api_key + model
        # 三字段均存在、启用且非空时视为已配置,model_router 据此注册 CustomLLMProvider。
        # admin 想临时禁用可将任一字段 enabled=False。
        custom_ready = True
        for cf in ("base_url", "api_key", "model"):
            ce = self.get_key(KeyCategory.GLOBAL_MODEL, "custom_llm", cf)
            if ce is None or not ce.enabled or not ce.encrypted_value:
                custom_ready = False
                break
        settings.custom_llm_enabled = custom_ready
        if custom_ready:
            injected += 1
        logger.info("KeyStore → settings 同步完成:注入 %d 个字段(custom_llm_enabled=%s)",
                    injected, custom_ready)

    # ---------------- 测试连通性 ----------------

    async def test_key(
        self, category: KeyCategory, provider: str, field: str
    ) -> dict[str, Any]:
        """测试 Key 连通性,返回 {success, latency_ms, error}。

        按 category 分发到不同测试器;失败返回 success=False,不抛异常。
        """
        entry = self.get_key(category, provider, field)
        if entry is None:
            return {"success": False, "latency_ms": 0, "error": "Key 不存在"}
        if not entry.encrypted_value:
            return {"success": False, "latency_ms": 0, "error": "Key 未配置"}

        # 标记测试中
        start = time.monotonic()
        try:
            await asyncio.wait_for(
                _dispatch_test(category, provider, field, self),
                timeout=_TEST_TIMEOUT_SEC,
            )
            latency_ms = int((time.monotonic() - start) * 1000)
            entry.last_tested = _now_iso()
            entry.test_status = "ok"
            return {"success": True, "latency_ms": latency_ms, "error": None}
        except asyncio.TimeoutError:
            latency_ms = int((time.monotonic() - start) * 1000)
            entry.last_tested = _now_iso()
            entry.test_status = "fail"
            return {
                "success": False,
                "latency_ms": latency_ms,
                "error": f"测试超时(>{_TEST_TIMEOUT_SEC:.0f}s)",
            }
        except Exception as exc:  # noqa: BLE001 - 测试失败不阻塞
            latency_ms = int((time.monotonic() - start) * 1000)
            entry.last_tested = _now_iso()
            entry.test_status = "fail"
            msg = str(exc) or exc.__class__.__name__
            # 截断过长错误信息(避免泄露完整请求体)
            if len(msg) > 200:
                msg = msg[:200] + "..."
            return {"success": False, "latency_ms": latency_ms, "error": msg}

    # ---------------- 热更新 ----------------

    def _try_reload(self, category: KeyCategory) -> None:
        """按分类触发热更新(失败仅日志,不阻塞)。"""
        # 先同步 KeyStore → settings,确保 reload 读到最新 Key
        try:
            self.sync_to_settings()
        except Exception as exc:  # noqa: BLE001
            logger.warning("_tryreload: sync_to_settings 失败: %s", exc)
        try:
            # 2026-07-26 CLEAN-16:改用 spawn_background 持强引用,防 GC 导致热
            # 更新静默失败(用户改了 Key 但 reload 任务被回收,配置不生效)。
            from common.background_tasks import spawn_background

            if category == KeyCategory.EXCHANGE:
                spawn_background(
                    _safe_reload(reload_exchange_connections()),
                    name=f"reload-exchange-{category.value}",
                )
            elif category in (
                KeyCategory.CN_MODEL,
                KeyCategory.GLOBAL_MODEL,
                KeyCategory.AGGREGATOR,
                KeyCategory.LOCAL_MODEL,
            ):
                spawn_background(
                    _safe_reload(reload_model_router()),
                    name=f"reload-model-{category.value}",
                )
            elif category == KeyCategory.NOTIFIER:
                spawn_background(
                    _safe_reload(reload_notifiers()),
                    name=f"reload-notifier-{category.value}",
                )
        except Exception as exc:  # noqa: BLE001 - 热更新失败不阻塞
            logger.warning("触发 %s 热更新失败: %s", category.value, exc)


# ---------------- 热更新实现 ----------------


async def reload_model_router() -> None:
    """重新加载模型路由配置。

    ModelRouter 单例无 reload 方法,通过重置单例触发下次 get_router() 重新加载;
    importlib.reload 可强制重新解析模块(此处优先用 reset)。
    """
    try:
        from ai.agents.model_router import ModelRouter

        ModelRouter._instance = None  # 重置单例,下次访问时重新加载
        logger.info("ModelRouter 单例已重置,下次访问将重新加载配置")
    except Exception as exc:  # noqa: BLE001
        logger.warning("重置 ModelRouter 失败: %s", exc)
        try:
            importlib.reload(importlib.import_module("ai.agents.model_router"))
        except Exception as exc2:  # noqa: BLE001
            logger.warning("importlib.reload(ai.agents.model_router) 也失败: %s", exc2)


async def reload_exchange_connections() -> None:
    """重建受影响的交易所连接池。

    ConnectionManager 单例无显式 reload,通过 close_all + reset_instance 触发重建。
    """
    try:
        from execution.connection_manager import ConnectionManager

        cm = ConnectionManager.get_instance()
        try:
            await cm.close_all()
        except Exception as exc:  # noqa: BLE001
            logger.debug("close_all 异常(忽略): %s", exc)
        ConnectionManager.reset_instance()
        logger.info("ConnectionManager 已重置,下次访问将重建连接池")
    except Exception as exc:  # noqa: BLE001
        logger.warning("重置 ConnectionManager 失败: %s", exc)


async def reload_notifiers() -> None:
    """重载通知器链。

    NotificationBus 单例的 _notifiers 缓存需清空以触发重新加载。
    """
    try:
        from notifications.event_bus import NotificationBus

        bus = NotificationBus.get_instance()
        # 清空缓存,下次 start() 时重新调用 get_notifiers()
        bus._notifiers = None
        bus._notifier_map = {}
        logger.info("NotificationBus 通知器缓存已清空,下次启动将重新加载")
    except Exception as exc:  # noqa: BLE001
        logger.warning("重载通知器链失败: %s", exc)


async def _safe_reload(coro: "Any") -> None:
    """执行热更新协程,捕获所有异常(仅日志)。"""
    try:
        await coro
    except Exception as exc:  # noqa: BLE001 - 热更新失败不阻塞
        logger.warning("热更新失败: %s", exc)


# ---------------- 测试连通性分发 ----------------


async def _dispatch_test(
    category: KeyCategory,
    provider: str,
    field: str,
    store: KeyStore,
) -> None:
    """按分类分发到对应测试器(无返回值,异常由调用方捕获)。"""
    if category == KeyCategory.EXCHANGE:
        await _test_exchange(provider, store)
    elif category in (KeyCategory.CN_MODEL, KeyCategory.GLOBAL_MODEL, KeyCategory.AGGREGATOR):
        await _test_llm(provider, store)
    elif category == KeyCategory.LOCAL_MODEL:
        await _test_local_model(provider, store)
    elif category == KeyCategory.CRYPTO_DATA:
        await _test_crypto_data(provider, store)
    elif category == KeyCategory.STOCK_DATA:
        await _test_stock_data(provider, store)
    elif category == KeyCategory.NOTIFIER:
        await _test_notifier(provider, store)
    else:
        raise ValueError(f"不支持的分类: {category}")


async def _test_exchange(provider: str, store: KeyStore) -> None:
    """测试交易所 Key:用 CCXT 创建实例,调 fetch_balance。"""
    import ccxt.async_support as ccxt

    fields = store.get_provider_fields(KeyCategory.EXCHANGE, provider)
    api_key = fields.get("api_key", "")
    api_secret = fields.get("api_secret", "")
    passphrase = fields.get("passphrase", "")
    if not api_key or not api_secret:
        raise ValueError("api_key / api_secret 未配置")

    # provider 命名规则:<exchange_id>[_demo|_live|_testnet]
    parts = provider.split("_", 1)
    exchange_id = parts[0]
    suffix = parts[1] if len(parts) > 1 else ""
    is_testnet = suffix in ("demo", "testnet")

    exchange_class = getattr(ccxt, exchange_id, None)
    if exchange_class is None:
        raise ValueError(f"ccxt 不支持的交易所: {exchange_id}")

    config: dict[str, Any] = {
        "apiKey": api_key,
        "secret": api_secret,
        "enableRateLimit": True,
        "timeout": int(_TEST_TIMEOUT_SEC * 1000),
        "options": {},
    }
    if passphrase:
        config["password"] = passphrase
    inst = exchange_class(config)
    if is_testnet:
        # OKX demo 用 x-simulated-trading 头;其余统一 set_sandbox_mode
        try:
            inst.set_sandbox_mode(True)
            if exchange_id == "okx":
                inst.headers["x-simulated-trading"] = "1"
        except Exception:  # noqa: BLE001
            pass
    try:
        await inst.fetch_balance()
    finally:
        try:
            await inst.close()
        except Exception:  # noqa: BLE001
            pass


async def _test_llm(provider: str, store: KeyStore) -> None:
    """测试 LLM Key:OpenAI 兼容 1 token 请求。"""
    import httpx

    # 在 CN_MODEL / GLOBAL_MODEL / AGGREGATOR 中查找该 provider 的配置
    fields: dict[str, str] = {}
    for cat in (KeyCategory.CN_MODEL, KeyCategory.GLOBAL_MODEL, KeyCategory.AGGREGATOR):
        fields = store.get_provider_fields(cat, provider)
        if fields:
            break
    api_key = fields.get("api_key", "")
    if not api_key:
        raise ValueError("api_key 未配置")

    base_url = fields.get("base_url", "") or _default_llm_base_url(provider)
    model = fields.get("default_model", "") or _default_llm_model(provider)
    if not model:
        raise ValueError("default_model 未配置且无内置默认值")

    url = f"{base_url.rstrip('/')}/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": 1,
    }
    async with httpx.AsyncClient(timeout=_TEST_TIMEOUT_SEC) as client:
        resp = await client.post(url, json=payload, headers=headers)
        if resp.status_code >= 400:
            raise ValueError(f"HTTP {resp.status_code}: {resp.text[:120]}")


async def _test_local_model(provider: str, store: KeyStore) -> None:
    """测试本地模型(Ollama):调 /api/tags。"""
    import httpx

    if provider != "ollama":
        raise ValueError(f"不支持的本地模型: {provider}")
    fields = store.get_provider_fields(KeyCategory.LOCAL_MODEL, provider)
    base_url = fields.get("base_url", "") or "http://localhost:11434"
    url = f"{base_url.rstrip('/')}/api/tags"
    async with httpx.AsyncClient(timeout=_TEST_TIMEOUT_SEC) as client:
        resp = await client.get(url)
        if resp.status_code >= 400:
            raise ValueError(f"HTTP {resp.status_code}: {resp.text[:120]}")


async def _test_crypto_data(provider: str, store: KeyStore) -> None:
    """测试加密数据源 Key:调对应 API 1 次请求。"""
    import httpx

    fields = store.get_provider_fields(KeyCategory.CRYPTO_DATA, provider)
    api_key = fields.get("api_key", "")
    if not api_key:
        raise ValueError("api_key 未配置")

    async with httpx.AsyncClient(timeout=_TEST_TIMEOUT_SEC) as client:
        if provider == "coingecko":
            # CoinGecko Demo Key(CG- 免费档):走 api.coingecko.com + x-cg-demo-api-key 头
            resp = await client.get(
                "https://api.coingecko.com/api/v3/coins/markets",
                params={"vs_currency": "usd", "ids": "bitcoin"},
                headers={"x-cg-demo-api-key": api_key},
            )
        elif provider == "coinmarketcap":
            resp = await client.get(
                "https://pro-api.coinmarketcap.com/v1/cryptocurrency/map",
                headers={"X-CMC_PRO_API_KEY": api_key},
                params={"limit": 1},
            )
        elif provider == "coinglass":
            # Coinglass v4 API:header CG-API-KEY;supported-exchanges 轻量只读
            resp = await client.get(
                "https://open-api-v4.coinglass.com/api/futures/supported-exchanges",
                headers={"accept": "application/json", "CG-API-KEY": api_key},
            )
        elif provider == "etherscan":
            resp = await client.get(
                "https://api.etherscan.io/api",
                params={
                    "module": "stats",
                    "action": "ethsupply",
                    "apikey": api_key,
                },
            )
        elif provider == "solscan":
            # Solscan Pro API v2.0:token-api plan 用 `token` 头(JWT)。
            # JWT 有效性校验:返回 "upgrade your api key level" 表示已认证但 plan 不足 → 视为通过;
            # "Token is missing" 才是真认证失败。
            resp = await client.get(
                "https://pro-api.solscan.io/v2.0/token/holders",
                headers={"token": api_key},
                params={
                    "address": "So11111111111111111111111111111111111111112",
                    "page": "1",
                    "page_size": "1",
                },
            )
            if resp.status_code == 401 and "upgrade your api key level" in resp.text:
                return  # JWT 已认证,仅 plan 不足
        elif provider == "oklink":
            resp = await client.get(
                "https://www.oklink.com/api/v5/explorer/eth/address",
                headers={"Ok-Access-Key": api_key},
                params={"address": "0x0000000000000000000000000000000000000000"},
            )
        elif provider == "dune":
            # Dune:GET /api/v1/query/{id} 返回查询元数据(验证 key 有效性)
            resp = await client.get(
                "https://api.dune.com/api/v1/query/1",
                headers={"x-dune-api-key": api_key},
            )
        else:
            raise ValueError(f"不支持的加密数据源: {provider}")

        if resp.status_code >= 400:
            raise ValueError(f"HTTP {resp.status_code}: {resp.text[:120]}")


async def _test_stock_data(provider: str, store: KeyStore) -> None:
    """测试股票/宏观数据源 Key:调对应 API 1 次请求。"""
    import httpx

    fields = store.get_provider_fields(KeyCategory.STOCK_DATA, provider)
    api_key = fields.get("api_key", "")
    api_secret = fields.get("api_secret", "")
    if not api_key:
        raise ValueError("api_key 未配置")

    async with httpx.AsyncClient(timeout=_TEST_TIMEOUT_SEC) as client:
        if provider == "alpha_vantage":
            resp = await client.get(
                "https://www.alphavantage.co/query",
                params={"function": "GLOBAL_QUOTE", "symbol": "IBM", "apikey": api_key},
            )
        elif provider == "finnhub":
            resp = await client.get(
                "https://finnhub.io/api/v1/quote",
                params={"symbol": "AAPL", "token": api_key},
            )
        elif provider == "polygon":
            resp = await client.get(
                "https://api.polygon.io/v2/aggs/ticker/AAPL/prev",
                params={"adjusted": "true", "apiKey": api_key},
            )
        elif provider == "twelve_data":
            resp = await client.get(
                "https://api.twelvedata.com/price",
                params={"symbol": "AAPL", "apikey": api_key},
            )
        elif provider == "fred":
            resp = await client.get(
                "https://api.stlouisfed.org/fred/series",
                params={"series_id": "GDP", "api_key": api_key, "file_type": "json"},
            )
        elif provider == "alpaca":
            if not api_secret:
                raise ValueError("alpaca api_secret 未配置")
            resp = await client.get(
                "https://paper-api.alpaca.markets/v2/account",
                headers={
                    "APCA-API-KEY-ID": api_key,
                    "APCA-API-SECRET-KEY": api_secret,
                },
            )
        else:
            raise ValueError(f"不支持的股票数据源: {provider}")

        if resp.status_code >= 400:
            raise ValueError(f"HTTP {resp.status_code}: {resp.text[:120]}")


async def _test_notifier(provider: str, store: KeyStore) -> None:
    """测试通知渠道 Key:发测试消息 / 验证凭证。"""
    import httpx

    fields = store.get_provider_fields(KeyCategory.NOTIFIER, provider)

    if provider == "smtp":
        # SMTP 测试:登录 + 实际发一封测试邮件到自己邮箱(自发自收)。
        # 2026-07-26 改进:原实现只登录不发信,管理员测了"通过"但忘记密码仍发不出
        # 邮件(可能是 163 反垃圾拦截正文/发件人策略)。改为实发一封测试邮件,管理员
        # 能立即在邮箱收到确认,验证完整链路(登录 + 投递 + 反垃圾通过)。
        import smtplib
        from email.mime.text import MIMEText
        from ssl import create_default_context

        host = fields.get("host", "")
        user = fields.get("user", "")
        password = fields.get("password", "")
        use_ssl = fields.get("use_ssl", "true").lower() in ("true", "1", "yes")
        if not host or not user or not password:
            raise ValueError("SMTP host / user / password 未配置")
        port = int(fields.get("port", "465"))
        from_name = fields.get("from_name", "QuantFlow")

        def _smtp_login_and_send() -> None:
            ctx = create_default_context()
            msg = MIMEText(
                f"QuantFlow SMTP 测试邮件\n\n"
                f"这是管理员从后台发起的 SMTP 连通性测试。\n"
                f"收到此邮件说明 SMTP 配置完全正常,忘记密码 / 通知邮件均可正常发送。\n\n"
                f"配置详情:\n  发件人:{from_name} <{user}>\n  服务器:{host}:{port}\n  SSL:{use_ssl}",
                "plain",
                "utf-8",
            )
            msg["Subject"] = f"【{from_name}】SMTP 测试邮件"
            msg["From"] = f"{from_name} <{user}>"
            msg["To"] = user  # 自发自收
            if use_ssl:
                with smtplib.SMTP_SSL(host, port, context=ctx, timeout=_TEST_TIMEOUT_SEC) as s:
                    s.login(user, password)
                    s.sendmail(user, [user], msg.as_string())
            else:
                with smtplib.SMTP(host, port, timeout=_TEST_TIMEOUT_SEC) as s:
                    s.starttls(context=ctx)
                    s.login(user, password)
                    s.sendmail(user, [user], msg.as_string())

        await asyncio.to_thread(_smtp_login_and_send)
        return

    if provider == "feishu_webhook":
        webhook_url = fields.get("webhook_url", "")
        if not webhook_url:
            raise ValueError("webhook_url 未配置")
        async with httpx.AsyncClient(timeout=_TEST_TIMEOUT_SEC) as client:
            resp = await client.post(
                webhook_url,
                json={"msg_type": "text", "content": {"text": "[admin test] Key 测试"}},
            )
            if resp.status_code >= 400:
                raise ValueError(f"HTTP {resp.status_code}: {resp.text[:120]}")
        return

    if provider == "feishu_app":
        app_id = fields.get("app_id", "")
        app_secret = fields.get("app_secret", "")
        if not app_id or not app_secret:
            raise ValueError("app_id / app_secret 未配置")
        async with httpx.AsyncClient(timeout=_TEST_TIMEOUT_SEC) as client:
            resp = await client.post(
                "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
                json={"app_id": app_id, "app_secret": app_secret},
            )
            if resp.status_code >= 400:
                raise ValueError(f"HTTP {resp.status_code}: {resp.text[:120]}")
            data = resp.json()
            if data.get("code") != 0:
                raise ValueError(f"飞书返回错误: {data.get('msg', 'unknown')}")
        return

    if provider == "telegram":
        bot_token = fields.get("bot_token", "")
        if not bot_token:
            raise ValueError("bot_token 未配置")
        async with httpx.AsyncClient(timeout=_TEST_TIMEOUT_SEC) as client:
            # 调 getMe 验证 token(不实际发信,避免打扰用户)
            resp = await client.get(
                f"https://api.telegram.org/bot{bot_token}/getMe"
            )
            if resp.status_code >= 400:
                raise ValueError(f"HTTP {resp.status_code}: {resp.text[:120]}")
            data = resp.json()
            if not data.get("ok"):
                raise ValueError(f"Telegram 返回错误: {data.get('description', 'unknown')}")
        return

    raise ValueError(f"不支持的通知渠道: {provider}")


# ---------------- LLM 默认配置 ----------------


def _default_llm_base_url(provider: str) -> str:
    """LLM provider 默认 base_url(OpenAI 兼容)。"""
    table = {
        "deepseek": "https://api.deepseek.com/v1",
        "mimo": "https://token-plan-cn.xiaomimimo.com/v1",
        "qwen": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "zhipu": "https://open.bigmodel.cn/api/paas/v4",
        "kimi": "https://api.moonshot.cn/v1",
        "minimax": "https://api.minimax.chat/v1",
        "siliconflow": "https://api.siliconflow.cn/v1",
        "agnes": "https://api.agnes.chat/v1",
        "openai": "https://api.openai.com/v1",
        "claude": "https://api.anthropic.com/v1",
        "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
        "cohere": "https://api.cohere.ai/compatibility/v1",
        "together_ai": "https://api.together.xyz/v1",
        "nvidia_nim": "https://integrate.api.nvidia.com/v1",
        "tencent_hunyuan": "https://hunyuan.tencentcloudapi.com/v1",
        "baidu_qianfan": "https://aip.baidubce.com/rpc/2.0/ai_custom/v1",
        # ---- 6 个直连免费 provider(2026-07-24 集成)----
        "groq": "https://api.groq.com/openai/v1",
        "cerebras": "https://api.cerebras.ai/v1",
        "sambanova": "https://api.sambanova.ai/v1",
        "mistral": "https://api.mistral.ai/v1",
        "llm7": "https://api.llm7.io/v1",
        "cloudflare_ai": "https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1",
        # ---- 聚合器:OmniRoute 免费模型网关(2026-07-24 集成)----
        "omniroute": "http://omniroute:20128/v1",
    }
    return table.get(provider, "")


def _default_llm_model(provider: str) -> str:
    """LLM provider 默认模型名。"""
    table = {
        "deepseek": "deepseek-v4-flash",
        # SC-4:旧别名 mimo 不存在(/models 查得正确名为 mimo-v2.5,见 docs/api-keys-test-report.md)
        "mimo": "mimo-v2.5",
        "qwen": "qwen-plus",
        "zhipu": "glm-4",
        "kimi": "moonshot-v1-8k",
        "minimax": "abab6.5-chat",
        "siliconflow": "Qwen/Qwen2.5-7B-Instruct",
        "agnes": "agnes-chat",
        "openai": "gpt-4o-mini",
        "claude": "claude-3-5-sonnet-latest",
        "gemini": "gemini-flash-latest",
        "cohere": "command-r-plus-08-2024",
        "together_ai": "meta-llama/Llama-3-8b-chat-hf",
        "nvidia_nim": "meta/llama-3.1-8b-instruct",
        "tencent_hunyuan": "hunyuan-pro",
        "baidu_qianfan": "ernie-4.0-8k-latest",
        # ---- 6 个直连免费 provider(2026-07-24 集成)----
        "groq": "llama-3.1-8b-instant",
        "cerebras": "llama3.1-8b",
        "sambanova": "Meta-Llama-3.1-8B-Instruct",
        "mistral": "mistral-small-latest",
        "llm7": "gpt-4o-mini",
        "cloudflare_ai": "@cf/meta/llama-3.1-8b-instruct",
        # ---- 聚合器:OmniRoute combo 模型(2026-07-24 集成)----
        "omniroute": "auto",
    }
    return table.get(provider, "")


# ---------------- 默认 Key 清单(38 项) ----------------


def _now_iso() -> str:
    """当前 UTC ISO8601 时间字符串。"""
    return datetime.now(tz=timezone.utc).isoformat()


def _entry(
    category: KeyCategory,
    provider: str,
    field_name: str,
    plaintext: str,
    *,
    enabled: bool = True,
) -> KeyEntry:
    """构造 KeyEntry(明文加密存储)。"""
    enc = encrypt_value(plaintext) if plaintext else ""
    return KeyEntry(
        category=category,
        provider=provider,
        field_name=field_name,
        encrypted_value=enc,
        enabled=enabled,
        last_updated=_now_iso(),
        test_status="missing" if not plaintext else "untested",
    )


def _default_keys() -> list[KeyEntry]:
    """全量 Key 结构定义(QF-P1-6 重构:明文 Key 已迁出源码)。

    **重大变更(2026-07-25 QF-P1-6)**:
    - 原实现(已废弃)在源码中硬编码 38 项真实 API Key,违反安全硬约束
      (project_memory: ".env 文件不得包含明文 exchange/LLM keys")。
    - 新实现仅返回结构定义(category / provider / field_name / enabled),
      值从环境变量(.env / os.environ)加载;Redis hash 持久化 admin 编辑后的值。
    - 加载优先级:Redis(admin 配置)> 环境变量(.env / Docker env)> 空值(未配置)。

    环境变量命名规则(见 ``_env_var_name``):
    - 默认:``UPPER(provider)_UPPER(field_name)``,如 ``DEEPSEEK_API_KEY``
    - 例外见 ``_ENV_VAR_OVERRIDES``,如 ``SMTP_USERNAME`` / ``TELEGRAM_CHAT_ID``

    缺失字段(环境变量未配置)标记 enabled=False + test_status="missing",空串存储。
    LLM7 keyless 网关 api_key 默认 "free" 占位(非真实 Key)。
    """
    entries: list[KeyEntry] = []

    def _env_entry(
        category: KeyCategory,
        provider: str,
        field: str,
        *,
        enabled_if_set: bool = True,
        default_value: str = "",
        always_enabled: bool = False,
    ) -> KeyEntry:
        """从环境变量加载 Key 值并构造 KeyEntry(QF-P1-6)。

        Args:
            category: Key 大类。
            provider: 供应商标识。
            field: 字段名。
            enabled_if_set: 环境变量有值时是否 enabled(默认 True)。
            default_value: 环境变量无值时的默认明文(仅用于非敏感的 base_url / 默认配置,
                绝不用于 api_key / secret)。
            always_enabled: 无论是否有值都 enabled(用于 base_url 等非敏感配置)。
        """
        env_var = _env_var_name(provider, field)
        value = _get_env_value(env_var)
        if not value:
            value = default_value
        has_value = bool(value)
        enabled = always_enabled or (has_value and enabled_if_set)
        return _entry(category, provider, field, value, enabled=enabled)

    # ---------------- 交易所(5 个 provider,12 个字段) ----------------
    # OKX Demo(模拟盘) — 申请:https://www.okx.com/account/my-api
    entries.append(_env_entry(KeyCategory.EXCHANGE, "okx_demo", "api_key"))
    entries.append(_env_entry(KeyCategory.EXCHANGE, "okx_demo", "api_secret"))
    entries.append(_env_entry(KeyCategory.EXCHANGE, "okx_demo", "passphrase"))
    # OKX Live(实盘)
    entries.append(_env_entry(KeyCategory.EXCHANGE, "okx_live", "api_key"))
    entries.append(_env_entry(KeyCategory.EXCHANGE, "okx_live", "api_secret"))
    entries.append(_env_entry(KeyCategory.EXCHANGE, "okx_live", "passphrase"))
    # Binance Testnet — 申请:https://testnet.binance.vision/
    entries.append(_env_entry(KeyCategory.EXCHANGE, "binance_testnet", "api_key"))
    entries.append(_env_entry(KeyCategory.EXCHANGE, "binance_testnet", "api_secret"))
    # Bybit Testnet — 申请:https://testnet.bybit.com/
    entries.append(_env_entry(KeyCategory.EXCHANGE, "bybit_testnet", "api_key"))
    entries.append(_env_entry(KeyCategory.EXCHANGE, "bybit_testnet", "api_secret"))
    # Bybit Live
    entries.append(_env_entry(KeyCategory.EXCHANGE, "bybit_live", "api_key"))
    entries.append(_env_entry(KeyCategory.EXCHANGE, "bybit_live", "api_secret"))

    # ---------------- 中国版模型(10 个 provider) ----------------
    # DeepSeek — 申请:https://platform.deepseek.com/api_keys
    entries.append(_env_entry(KeyCategory.CN_MODEL, "deepseek", "api_key"))
    # Mimo(小米)— 申请:https://token-plan-cn.xiaomimimo.com/
    entries.append(_env_entry(KeyCategory.CN_MODEL, "mimo", "api_key"))
    entries.append(_env_entry(
        KeyCategory.CN_MODEL, "mimo", "base_url",
        default_value="https://token-plan-cn.xiaomimimo.com/v1", always_enabled=True,
    ))
    # Qwen(阿里云百炼)— 申请:https://bailian.console.aliyun.com/
    entries.append(_env_entry(KeyCategory.CN_MODEL, "qwen", "api_key"))
    entries.append(_env_entry(KeyCategory.CN_MODEL, "qwen", "base_url"))
    # 智谱 GLM — 申请:https://open.bigmodel.cn/usercenter/apikeys
    entries.append(_env_entry(KeyCategory.CN_MODEL, "zhipu", "api_key"))
    # 腾讯混元 — 申请:https://console.cloud.tencent.com/cam/capi
    entries.append(_env_entry(KeyCategory.CN_MODEL, "tencent_hunyuan", "secret_id"))
    entries.append(_env_entry(KeyCategory.CN_MODEL, "tencent_hunyuan", "secret_key"))
    # 百度千帆 — 申请:https://console.bce.baidu.com/iam/#/iam/apikey/list
    entries.append(_env_entry(KeyCategory.CN_MODEL, "baidu_qianfan", "api_key"))
    entries.append(_env_entry(KeyCategory.CN_MODEL, "baidu_qianfan", "secret_key"))
    # Kimi / Moonshot — 申请:https://platform.moonshot.cn/console/api-keys
    entries.append(_env_entry(KeyCategory.CN_MODEL, "kimi", "api_key"))
    # MiniMax — 申请:https://www.minimaxi.com/user-center/basic-information/interface-key
    entries.append(_env_entry(KeyCategory.CN_MODEL, "minimax", "api_key"))
    entries.append(_env_entry(KeyCategory.CN_MODEL, "minimax", "group_id"))
    # SiliconFlow — 申请:https://cloud.siliconflow.cn/account/ak
    entries.append(_env_entry(KeyCategory.CN_MODEL, "siliconflow", "api_key"))
    # Agnes
    entries.append(_env_entry(KeyCategory.CN_MODEL, "agnes", "api_key"))

    # ---------------- 国际版模型(6 个 provider) ----------------
    # NVIDIA NIM — 申请:https://build.nvidia.com/
    entries.append(_env_entry(KeyCategory.GLOBAL_MODEL, "nvidia_nim", "api_key"))
    # OpenAI — 申请:https://platform.openai.com/api-keys
    entries.append(_env_entry(KeyCategory.GLOBAL_MODEL, "openai", "api_key"))
    # Claude(Anthropic)— 申请:https://console.anthropic.com/
    entries.append(_env_entry(KeyCategory.GLOBAL_MODEL, "claude", "api_key"))
    # Gemini(Google)— 申请:https://aistudio.google.com/apikey
    entries.append(_env_entry(KeyCategory.GLOBAL_MODEL, "gemini", "api_key"))
    entries.append(_env_entry(KeyCategory.GLOBAL_MODEL, "gemini", "project_id"))
    # Cohere — 申请:https://dashboard.cohere.com/api-keys
    entries.append(_env_entry(KeyCategory.GLOBAL_MODEL, "cohere", "api_key"))
    # Together AI — 申请:https://api.together.xyz/settings/api-keys
    entries.append(_env_entry(KeyCategory.GLOBAL_MODEL, "together_ai", "api_key"))

    # ---- 6 个直连免费 provider(2026-07-24 集成,网关冗余)----
    # Groq(LPU 超低延迟,~117M 免费 token/月;申请:https://console.groq.com/keys)
    entries.append(_env_entry(KeyCategory.GLOBAL_MODEL, "groq", "api_key"))
    entries.append(_env_entry(
        KeyCategory.GLOBAL_MODEL, "groq", "base_url",
        default_value="https://api.groq.com/openai/v1", always_enabled=True,
    ))
    # Cerebras(Wafer-Scale Engine 超低延迟;申请:https://cloud.cerebras.ai/)
    entries.append(_env_entry(KeyCategory.GLOBAL_MODEL, "cerebras", "api_key"))
    entries.append(_env_entry(
        KeyCategory.GLOBAL_MODEL, "cerebras", "base_url",
        default_value="https://api.cerebras.ai/v1", always_enabled=True,
    ))
    # SambaNova(RDU 加速;申请:https://cloud.sambanova.ai/)
    entries.append(_env_entry(KeyCategory.GLOBAL_MODEL, "sambanova", "api_key"))
    entries.append(_env_entry(
        KeyCategory.GLOBAL_MODEL, "sambanova", "base_url",
        default_value="https://api.sambanova.ai/v1", always_enabled=True,
    ))
    # Mistral(多语言,免费层 ~500K token/月;申请:https://console.mistral.ai/api-keys)
    entries.append(_env_entry(KeyCategory.GLOBAL_MODEL, "mistral", "api_key"))
    entries.append(_env_entry(
        KeyCategory.GLOBAL_MODEL, "mistral", "base_url",
        default_value="https://api.mistral.ai/v1", always_enabled=True,
    ))
    # LLM7(keyless 免费网关,api_key 默认 "free" 占位;https://llm7.io)
    entries.append(_env_entry(
        KeyCategory.GLOBAL_MODEL, "llm7", "api_key",
        default_value="free", always_enabled=True,
    ))
    entries.append(_env_entry(
        KeyCategory.GLOBAL_MODEL, "llm7", "base_url",
        default_value="https://api.llm7.io/v1", always_enabled=True,
    ))
    # Cloudflare Workers AI(免费层 10K 神经元/天;申请:https://dash.cloudflare.com/)
    entries.append(_env_entry(KeyCategory.GLOBAL_MODEL, "cloudflare_ai", "api_key"))
    entries.append(_env_entry(KeyCategory.GLOBAL_MODEL, "cloudflare_ai", "base_url"))

    # ---- 自定义模型端点 (SC-5):用户接入任意 OpenAI 兼容 / Claude 接口模型 ----
    # 归入 GLOBAL_MODEL 分类;5 字段默认空 / enabled=False,admin 填写后启用。
    # interface 取值 openai(OpenAI 兼容 /chat/completions) 或 claude(Anthropic /messages)。
    # sync_to_settings 会派生 custom_llm_enabled:base_url + api_key + model 三字段
    # 均启用且非空时自动置 True,model_router 据 custom_enabled 注册 CustomLLMProvider。
    entries.append(_env_entry(
        KeyCategory.GLOBAL_MODEL, "custom_llm", "name",
        default_value="Custom",
    ))
    entries.append(_env_entry(
        KeyCategory.GLOBAL_MODEL, "custom_llm", "interface",
        default_value="openai",
    ))
    entries.append(_env_entry(KeyCategory.GLOBAL_MODEL, "custom_llm", "base_url"))
    entries.append(_env_entry(KeyCategory.GLOBAL_MODEL, "custom_llm", "api_key"))
    entries.append(_env_entry(KeyCategory.GLOBAL_MODEL, "custom_llm", "model"))

    # ---------------- 聚合器(OmniRoute 免费模型网关,2026-07-24 集成)----------------
    # OmniRoute 自托管 AI 网关:一个端点 + master key 解锁 460+ 免费模型 / 90+ 免费层。
    # **keyless**:master key 可选(留空=免费模型 keyless 直连,enabled 由 settings.omniroute_enabled
    # 标志决定,默认 True 一键开箱即用;设置 master key 后解锁付费 provider 与面板鉴权)。
    # base_url 默认指向 docker-compose 内的 omniroute 服务,可指向远端实例。
    entries.append(_env_entry(KeyCategory.AGGREGATOR, "omniroute", "api_key"))
    entries.append(_env_entry(
        KeyCategory.AGGREGATOR, "omniroute", "base_url",
        default_value="http://omniroute:20128/v1", always_enabled=True,
    ))
    entries.append(_env_entry(
        KeyCategory.AGGREGATOR, "omniroute", "default_model",
        default_value="auto", always_enabled=True,
    ))

    # ---------------- 本地模型(1 个 provider) ----------------
    # Ollama — https://ollama.com/
    entries.append(_env_entry(
        KeyCategory.LOCAL_MODEL, "ollama", "base_url",
        default_value="http://localhost:11434/v1", always_enabled=True,
    ))
    entries.append(_env_entry(
        KeyCategory.LOCAL_MODEL, "ollama", "default_model",
        default_value="qwen3.5", always_enabled=True,
    ))

    # ---------------- 加密数据源(7 个 provider) ----------------
    # CoinGecko — 申请:https://www.coingecko.com/api/pricing
    entries.append(_env_entry(KeyCategory.CRYPTO_DATA, "coingecko", "api_key"))
    # CoinMarketCap — 申请:https://pro.coinmarketcap.com/signup
    entries.append(_env_entry(KeyCategory.CRYPTO_DATA, "coinmarketcap", "api_key"))
    # Coinglass — 申请:https://www.coinglass.app/
    entries.append(_env_entry(KeyCategory.CRYPTO_DATA, "coinglass", "api_key"))
    # Etherscan — 申请:https://etherscan.io/myapikey
    entries.append(_env_entry(KeyCategory.CRYPTO_DATA, "etherscan", "api_key"))
    # Solscan — 申请:https://solscan.io/
    entries.append(_env_entry(KeyCategory.CRYPTO_DATA, "solscan", "api_key"))
    # OKLink — 申请:https://www.oklink.com/account/my-api
    entries.append(_env_entry(KeyCategory.CRYPTO_DATA, "oklink", "api_key"))
    # Dune — 申请:https://dune.com/settings/api
    entries.append(_env_entry(KeyCategory.CRYPTO_DATA, "dune", "api_key"))

    # ---------------- 股票/宏观数据源(6 个 provider) ----------------
    # Alpha Vantage — 申请:https://www.alphavantage.co/support/#api-key
    entries.append(_env_entry(KeyCategory.STOCK_DATA, "alpha_vantage", "api_key"))
    # Finnhub — 申请:https://finnhub.io/
    entries.append(_env_entry(KeyCategory.STOCK_DATA, "finnhub", "api_key"))
    # Polygon — 申请:https://polygon.io/dashboard/api-keys
    entries.append(_env_entry(KeyCategory.STOCK_DATA, "polygon", "api_key"))
    # Twelve Data — 申请:https://twelvedata.com/pricing
    entries.append(_env_entry(KeyCategory.STOCK_DATA, "twelve_data", "api_key"))
    # FRED — 申请:https://fredaccount.stlouisfed.org/apikeys
    entries.append(_env_entry(KeyCategory.STOCK_DATA, "fred", "api_key"))
    # Alpaca Paper — 申请:https://app.alpaca.markets/
    entries.append(_env_entry(KeyCategory.STOCK_DATA, "alpaca", "api_key"))
    entries.append(_env_entry(KeyCategory.STOCK_DATA, "alpaca", "api_secret"))

    # ---------------- 通知渠道(4 个 provider) ----------------
    # SMTP(默认 163 邮箱,用户可在 .env 覆盖)
    entries.append(_env_entry(
        KeyCategory.NOTIFIER, "smtp", "host",
        default_value="smtp.163.com", always_enabled=True,
    ))
    entries.append(_env_entry(KeyCategory.NOTIFIER, "smtp", "user"))
    entries.append(_env_entry(
        KeyCategory.NOTIFIER, "smtp", "from_name",
        default_value="QuantFlow", always_enabled=True,
    ))
    entries.append(_env_entry(KeyCategory.NOTIFIER, "smtp", "password"))
    entries.append(_env_entry(
        KeyCategory.NOTIFIER, "smtp", "use_ssl",
        default_value="true", always_enabled=True,
    ))
    entries.append(_env_entry(
        KeyCategory.NOTIFIER, "smtp", "port",
        default_value="465", always_enabled=True,
    ))
    # 飞书 Webhook(群机器人)— 申请:https://open.feishu.cn/app/
    entries.append(_env_entry(KeyCategory.NOTIFIER, "feishu_webhook", "webhook_url"))
    # 飞书自建应用
    entries.append(_env_entry(KeyCategory.NOTIFIER, "feishu_app", "app_id"))
    entries.append(_env_entry(KeyCategory.NOTIFIER, "feishu_app", "app_secret"))
    entries.append(_env_entry(KeyCategory.NOTIFIER, "feishu_app", "verification_token"))
    entries.append(_env_entry(KeyCategory.NOTIFIER, "feishu_app", "encrypt_key"))
    # Telegram Bot — 申请:https://t.me/BotFather
    entries.append(_env_entry(KeyCategory.NOTIFIER, "telegram", "bot_token"))
    entries.append(_env_entry(KeyCategory.NOTIFIER, "telegram", "user_id"))
    entries.append(_env_entry(KeyCategory.NOTIFIER, "telegram", "group_id"))

    # ---------------- 第三方登录 OAuth(5 个 provider,QF-P2-4)----------------
    # 管理员在「系统配置 → API Key → OAuth」段配置 client_id + client_secret + redirect_uri。
    # 默认 redirect_uri 指向前端 OAuth 回调路径(容器内 frontend:3000;宿主 localhost:3000)。
    # redirect_uri 标记 always_enabled=True(非敏感,默认值即可生效);client_id/secret 默认空。
    # Apple 特殊:client_secret 字段存 .p8 私钥文件路径,运行时由 oauth_service 动态生成 JWT。
    # Google — 申请:https://console.cloud.google.com/apis/credentials
    entries.append(_env_entry(KeyCategory.OAUTH, "google_oauth", "client_id"))
    entries.append(_env_entry(KeyCategory.OAUTH, "google_oauth", "client_secret"))
    entries.append(_env_entry(
        KeyCategory.OAUTH, "google_oauth", "redirect_uri",
        default_value="http://localhost:3000/oauth/callback/google", always_enabled=True,
    ))
    # GitHub — 申请:https://github.com/settings/developers
    entries.append(_env_entry(KeyCategory.OAUTH, "github_oauth", "client_id"))
    entries.append(_env_entry(KeyCategory.OAUTH, "github_oauth", "client_secret"))
    entries.append(_env_entry(
        KeyCategory.OAUTH, "github_oauth", "redirect_uri",
        default_value="http://localhost:3000/oauth/callback/github", always_enabled=True,
    ))
    # 微信 — 申请:https://open.weixin.qq.com/
    entries.append(_env_entry(KeyCategory.OAUTH, "wechat_oauth", "client_id"))
    entries.append(_env_entry(KeyCategory.OAUTH, "wechat_oauth", "client_secret"))
    entries.append(_env_entry(
        KeyCategory.OAUTH, "wechat_oauth", "redirect_uri",
        default_value="https://www.quantflow.example.com/oauth/callback/wechat", always_enabled=True,
    ))
    # QQ — 申请:https://wiki.connect.qq.com/
    entries.append(_env_entry(KeyCategory.OAUTH, "qq_oauth", "client_id"))
    entries.append(_env_entry(KeyCategory.OAUTH, "qq_oauth", "client_secret"))
    entries.append(_env_entry(
        KeyCategory.OAUTH, "qq_oauth", "redirect_uri",
        default_value="https://www.quantflow.example.com/oauth/callback/qq", always_enabled=True,
    ))
    # Apple — 申请:https://developer.apple.com/account/resources/identifiers/list/serviceId
    # client_id = Services ID;client_secret = .p8 私钥文件路径;key_id + team_id 从 Developer 后台获取
    entries.append(_env_entry(KeyCategory.OAUTH, "apple_oauth", "client_id"))
    entries.append(_env_entry(KeyCategory.OAUTH, "apple_oauth", "client_secret"))
    entries.append(_env_entry(KeyCategory.OAUTH, "apple_oauth", "key_id"))
    entries.append(_env_entry(KeyCategory.OAUTH, "apple_oauth", "team_id"))
    entries.append(_env_entry(
        KeyCategory.OAUTH, "apple_oauth", "redirect_uri",
        default_value="https://www.quantflow.example.com/oauth/callback/apple", always_enabled=True,
    ))
    # QF-P2-5c(solo-018 S-3):飞书 — 申请:https://open.feishu.cn/app
    # 字段:app_id + app_secret + redirect_uri;v2 标准 OAuth2 token 交换
    entries.append(_env_entry(KeyCategory.OAUTH, "feishu_oauth", "app_id"))
    entries.append(_env_entry(KeyCategory.OAUTH, "feishu_oauth", "app_secret"))
    entries.append(_env_entry(
        KeyCategory.OAUTH, "feishu_oauth", "redirect_uri",
        default_value="https://www.quantflow.example.com/oauth/callback/feishu", always_enabled=True,
    ))
    # 钉钉 — 申请:https://open-dev.dingtalk.com/
    # 字段:app_key + app_secret + redirect_uri;camelCase token 交换 + x-acs-dingtalk-access-token userinfo
    entries.append(_env_entry(KeyCategory.OAUTH, "dingtalk_oauth", "app_key"))
    entries.append(_env_entry(KeyCategory.OAUTH, "dingtalk_oauth", "app_secret"))
    entries.append(_env_entry(
        KeyCategory.OAUTH, "dingtalk_oauth", "redirect_uri",
        default_value="https://www.quantflow.example.com/oauth/callback/dingtalk", always_enabled=True,
    ))

    return entries


# ---------------- 兼容别名 ----------------

# 旧代码可能用 key_store.get_store() 等命名
def get_key_store() -> KeyStore:
    """返回全局 KeyStore 单例(与 get_instance 等价)。"""
    return KeyStore.get_instance()


__all__ = [
    "EXCHANGE_KEY_CONFIG",
    "MODEL_KEY_CONFIG",
    "KeyCategory",
    "KeyEntry",
    "KeyStore",
    "get_exchange_key_config",
    "get_key_store",
    "get_model_key_config",
    "reload_model_router",
    "reload_exchange_connections",
    "reload_notifiers",
]
