"""免费模型目录与网关状态探测。

汇总 **OmniRoute 网关 + 6 个直连免费 provider**(共 7 项)的元信息(免费层额度 /
ToS / 适用任务 / 默认模型 / 限流),供:

- ``free_models_routes.GET /api/v1/free-models`` 返回目录 + 网关可达性 + 预算汇总;
- 前端「免费模型」页渲染卡片与启停开关;
- ``ModelRouter`` AUX 路由优先级参考(priority 字段与 ``model_router._load_configs`` 对齐)。

**配置归属(遵循项目硬约束,避免 UI 堆叠):**
- 本目录仅收录 7 个免费 provider(OmniRoute 网关 + groq/cerebras/sambanova/mistral/
  llm7/cloudflare_ai 6 直连),由「免费模型」页统一展示与启停;
- **CN 模型(Mimo/SiliconFlow/Kimi/Agnes/Qwen/智谱)不在此重复**,它们已在
  「设置 → 模型配置」与「后台管理 → 系统配置」页管理,避免同一 Key 在两处维护。

设计要点:
- 纯数据模块,无 DB 依赖;网关探测用 httpx 短超时(3s),失败仅返回 reachable=False;
- 预算汇总按 catalog 中 ``free_tokens_per_month`` 累加(omniroute 取聚合估算值 1.53B);
- ``task_affinity`` 标注每个 provider 适合的 AUX 任务类型,供路由优化参考(当前路由仍按 priority);
- ``get_provider_enabled_state`` 返回 ``tuple[bool, str]``:(enabled, masked_key),
  OmniRoute 为 keyless 网关,启用由 ``settings.omniroute_enabled`` 标志 + base_url 决定。

详见 ``.trae/documents/omniroute-free-models-integration.md``。
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from common.config import settings

logger = logging.getLogger(__name__)

# 网关探测超时(秒):短超时避免阻塞 API 响应
_GATEWAY_PROBE_TIMEOUT = 3.0


# ---------------- 免费模型目录 ----------------

# 每项字段:
# - provider: 与 KeyStore / ModelRouter 配置名一致(omniroute / groq / ... )
# - category: aggregator / global_model(对应 KeyCategory)
# - label: 展示名
# - base_url: 默认端点(可被 KeyStore 覆盖)
# - default_model: 默认模型名(OmniRoute 用 combo)
# - free_tokens_per_month: 月免费 token 估算(用于预算条;None 表示未公开额度)
# - free_tier_desc: 免费层描述(中文,前端展示)
# - tos: ToS 标签(personal_commercial / personal_only / proxy_caution / keyless / unknown)
# - priority: AUX 路由优先级(与 model_router._load_configs 对齐,数字小优先)
# - task_affinity: 适合的 AUX 任务类型列表(参考,实际路由按 priority)
# - rpm / tpm: 本端限流(与 settings 对齐)
# - keyless: 是否无需 Key(OmniRoute / llm7 = True,其余 False)
# - apply_url: 申请地址(KeyStore MODEL_KEY_CONFIG 同步)
# - models: 可选模型列表(展示用)
# - featured: 前端置顶展示
FREE_MODEL_CATALOG: list[dict[str, Any]] = [
    # ================= OmniRoute 元聚合器(最高 AUX 优先级)=================
    {
        "provider": "omniroute",
        "category": "aggregator",
        "label": "OmniRoute 网关",
        "base_url": "http://omniroute:20128/v1",
        "default_model": "auto",
        "free_tokens_per_month": 1_530_000_000,  # ~1.53B 免费文档化 token
        "free_tier_desc": "460+ 免费模型 / 90+ 免费层聚合,内置 4 级 fallback + 熔断 + RTK 压缩",
        "tos": "self_hosted",  # 自托管,ToS 取决于上游 provider
        "priority": 5,
        "task_affinity": ["aux_summary", "aux_translate", "aux_sentiment_filter",
                          "aux_embedding", "aux_text_preprocess"],
        "rpm": 60,
        "tpm": 1_000_000,
        "keyless": True,  # README 明确:全新安装零配置 auto 立即可用,master key 可选
        "apply_url": "http://localhost:20128",  # 宿主面板端口(OMNIROUTE_PORT=20128,与容器内一致,第三方网关默认)
        "models": ["auto", "auto/fast", "auto/cheap", "auto/coding"],
        "featured": True,  # 前端置顶展示
    },
    # ================= 6 个直连免费 provider(网关冗余)=================
    {
        "provider": "groq",
        "category": "global_model",
        "label": "Groq",
        "base_url": "https://api.groq.com/openai/v1",
        "default_model": "llama-3.1-8b-instant",
        "free_tokens_per_month": 117_000_000,  # ~117M 免费 token/月
        "free_tier_desc": "LPU 超低延迟,~117M 免费 token/月,ToS 允许个人/商业",
        "tos": "personal_commercial",
        "priority": 11,
        "task_affinity": ["aux_sentiment_filter", "aux_translate"],
        "rpm": 30,
        "tpm": 30_000,
        "keyless": False,
        "apply_url": "https://console.groq.com/keys",
        "models": ["llama-3.1-8b-instant", "llama-3.3-70b-versatile", "mixtral-8x7b-32768"],
        "featured": False,
    },
    {
        "provider": "cerebras",
        "category": "global_model",
        "label": "Cerebras",
        "base_url": "https://api.cerebras.ai/v1",
        "default_model": "llama3.1-8b",
        "free_tokens_per_month": 10_000_000,  # 估算,免费层
        "free_tier_desc": "Wafer-Scale Engine 超低延迟,免费层有限",
        "tos": "personal_commercial",
        "priority": 12,
        "task_affinity": ["aux_sentiment_filter", "aux_translate"],
        "rpm": 30,
        "tpm": 30_000,
        "keyless": False,
        "apply_url": "https://cloud.cerebras.ai/",
        "models": ["llama3.1-8b", "llama3.1-70b"],
        "featured": False,
    },
    {
        "provider": "sambanova",
        "category": "global_model",
        "label": "SambaNova",
        "base_url": "https://api.sambanova.ai/v1",
        "default_model": "Meta-Llama-3.1-8B-Instruct",
        "free_tokens_per_month": 10_000_000,  # 估算
        "free_tier_desc": "RDU 加速,免费层有限",
        "tos": "personal_commercial",
        "priority": 13,
        "task_affinity": ["aux_summary", "aux_translate"],
        "rpm": 30,
        "tpm": 30_000,
        "keyless": False,
        "apply_url": "https://cloud.sambanova.ai/",
        "models": ["Meta-Llama-3.1-8B-Instruct", "Meta-Llama-3.1-70B-Instruct"],
        "featured": False,
    },
    {
        "provider": "mistral",
        "category": "global_model",
        "label": "Mistral",
        "base_url": "https://api.mistral.ai/v1",
        "default_model": "mistral-small-latest",
        "free_tokens_per_month": 500_000,  # ~500K token/月
        "free_tier_desc": "多语言支持,免费层 ~500K token/月",
        "tos": "personal_commercial",
        "priority": 14,
        "task_affinity": ["aux_translate", "aux_summary"],
        "rpm": 30,
        "tpm": 50_000,
        "keyless": False,
        "apply_url": "https://console.mistral.ai/api-keys",
        "models": ["mistral-small-latest", "mistral-large-latest", "open-mistral-nemo"],
        "featured": False,
    },
    {
        "provider": "llm7",
        "category": "global_model",
        "label": "LLM7",
        "base_url": "https://api.llm7.io/v1",
        "default_model": "gpt-4o-mini",
        "free_tokens_per_month": None,  # 未公开额度
        "free_tier_desc": "keyless 免费网关,接受任意 key,无额度限制(可能限速)",
        "tos": "keyless",
        "priority": 15,
        "task_affinity": ["aux_summary", "aux_text_preprocess"],
        "rpm": 30,
        "tpm": 30_000,
        "keyless": True,
        "apply_url": "https://llm7.io",
        "models": ["gpt-4o-mini", "gpt-4.1-mini"],
        "featured": False,
    },
    {
        "provider": "cloudflare_ai",
        "category": "global_model",
        "label": "Cloudflare Workers AI",
        "base_url": "https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1",
        "default_model": "@cf/meta/llama-3.1-8b-instruct",
        "free_tokens_per_month": 10_000_000,  # 10K 神经元/天换算
        "free_tier_desc": "10K 神经元/天,ToS 含 proxy 谨慎条款,默认不启用",
        "tos": "proxy_caution",
        "priority": 16,
        "task_affinity": ["aux_summary", "aux_text_preprocess"],
        "rpm": 30,
        "tpm": 30_000,
        "keyless": False,
        "apply_url": "https://dash.cloudflare.com/",
        "models": ["@cf/meta/llama-3.1-8b-instruct", "@cf/meta/llama-3.1-70b-instruct"],
        "featured": False,
    },
]


# ---------------- 查询接口 ----------------


def get_catalog() -> list[dict[str, Any]]:
    """返回完整免费模型目录(深拷贝避免外部修改)。"""
    return [dict(item) for item in FREE_MODEL_CATALOG]


def get_catalog_entry(provider: str) -> dict[str, Any] | None:
    """按 provider 名查询单条目录项。"""
    for item in FREE_MODEL_CATALOG:
        if item["provider"] == provider:
            return dict(item)
    return None


def get_provider_enabled_state(provider: str) -> tuple[bool, str]:
    """从 KeyStore / settings 查询某 provider 的(启用状态, 脱敏 Key)。

    返回 ``tuple[enabled, masked_key]``:
    - **omniroute**(keyless 网关):启用由 ``settings.omniroute_enabled`` 标志 + base_url
      决定(默认 True,一键开箱即用);master key 可选,仅用于脱敏展示(空表示未配置,
      仍 keyless 可用)。
    - **llm7**(keyless):启用由 base_url 条目决定;api_key 默认 "free" 占位。
    - 其余直连 provider:启用由 api_key 条目 enabled 且非空决定。

    任何异常返回 ``(False, "")``(降级安全)。
    """
    try:
        from admin.key_store import KeyCategory, KeyStore

        store = KeyStore.get_instance()

        # OmniRoute keyless 网关:启用由运行时标志 + base_url 决定(不依赖 master key)
        if provider == "omniroute":
            enabled = bool(
                getattr(settings, "omniroute_enabled", True)
                and settings.omniroute_base_url
            )
            # master key 可选:仅用于脱敏展示(空表示未配置,仍 keyless 可用)
            entry = store.get_key(KeyCategory.AGGREGATOR, "omniroute", "api_key")
            masked_key = entry.masked_value() if entry is not None else ""
            return enabled, masked_key

        category_map = {
            "groq": KeyCategory.GLOBAL_MODEL,
            "cerebras": KeyCategory.GLOBAL_MODEL,
            "sambanova": KeyCategory.GLOBAL_MODEL,
            "mistral": KeyCategory.GLOBAL_MODEL,
            "llm7": KeyCategory.GLOBAL_MODEL,
            "cloudflare_ai": KeyCategory.GLOBAL_MODEL,
        }
        category = category_map.get(provider)
        if category is None:
            return False, ""

        # llm7 keyless:启用看 base_url;api_key 默认 "free" 占位
        if provider == "llm7":
            base_entry = store.get_key(category, provider, "base_url")
            enabled = (
                base_entry is not None
                and base_entry.enabled
                and bool(base_entry.encrypted_value)
            )
            masked_key = base_entry.masked_value() if base_entry is not None else ""
            return enabled, masked_key

        # 其余直连 provider:启用看 api_key
        entry = store.get_key(category, provider, "api_key")
        if entry is None:
            return False, ""
        enabled = entry.enabled and bool(entry.encrypted_value)
        return enabled, entry.masked_value()
    except Exception as exc:  # noqa: BLE001 - 状态查询失败不阻塞
        logger.warning("[free_model_catalog] 查询 %s 启用状态失败: %s", provider, exc)
        return False, ""


async def get_gateway_status() -> dict[str, Any]:
    """探测 OmniRoute 网关可达性(GET /v1/models,3s 超时)。

    返回:
        ``{reachable, base_url, models_count, latency_ms, error}``
    可达性仅作展示参考,不影响 ModelRouter 路由(路由按 settings.omniroute_enabled 判断)。
    """
    base_url = settings.omniroute_base_url or "http://omniroute:20128/v1"
    url = f"{base_url.rstrip('/')}/models"
    headers = {}
    if settings.omniroute_api_key:
        headers["Authorization"] = f"Bearer {settings.omniroute_api_key}"

    try:
        async with httpx.AsyncClient(timeout=_GATEWAY_PROBE_TIMEOUT) as client:
            resp = await client.get(url, headers=headers)
        if resp.status_code < 400:
            data = resp.json()
            models = data.get("data") or data.get("models") or []
            return {
                "reachable": True,
                "base_url": base_url,
                "models_count": len(models) if isinstance(models, list) else 0,
                "latency_ms": int(resp.elapsed.total_seconds() * 1000),
                "error": None,
            }
        return {
            "reachable": False,
            "base_url": base_url,
            "models_count": 0,
            "latency_ms": int(resp.elapsed.total_seconds() * 1000),
            "error": f"HTTP {resp.status_code}: {resp.text[:120]}",
        }
    except Exception as exc:  # noqa: BLE001 - 探测失败不阻塞
        return {
            "reachable": False,
            "base_url": base_url,
            "models_count": 0,
            "latency_ms": 0,
            "error": f"{exc.__class__.__name__}"[:80],
        }


def estimate_free_budget() -> dict[str, Any]:
    """汇总 catalog 月免费 token 预算。

    返回:
        ``{total_tokens_per_month, configured_tokens_per_month, by_provider}``
    - total: 全部 catalog 项之和(None 视为 0);
    - configured: 仅已启用 provider 之和;
    - by_provider: 每项 {provider, label, tokens, enabled}。
    """
    by_provider: list[dict[str, Any]] = []
    total = 0
    configured = 0
    for item in FREE_MODEL_CATALOG:
        tokens = item.get("free_tokens_per_month") or 0
        total += tokens
        enabled, _masked = get_provider_enabled_state(item["provider"])
        if enabled:
            configured += tokens
        by_provider.append({
            "provider": item["provider"],
            "label": item["label"],
            "tokens_per_month": tokens,
            "enabled": enabled,
            "featured": item.get("featured", False),
        })
    return {
        "total_tokens_per_month": total,
        "configured_tokens_per_month": configured,
        "by_provider": by_provider,
    }


def get_catalog_with_status() -> list[dict[str, Any]]:
    """返回目录并附加每项的实时启用状态(供前端渲染卡片 + 启停开关)。

    每项追加字段:
    - ``enabled``: provider 启用状态(OmniRoute 看 settings.omniroute_enabled;其余看 KeyStore);
    - ``masked_key``: 脱敏 Key(空串表示未配置;OmniRoute keyless 时为空仍可用)。
    """
    result: list[dict[str, Any]] = []
    for item in FREE_MODEL_CATALOG:
        provider = item["provider"]
        enabled, masked_key = get_provider_enabled_state(provider)
        result.append(dict(item, enabled=enabled, masked_key=masked_key))
    return result


__all__ = [
    "FREE_MODEL_CATALOG",
    "get_catalog",
    "get_catalog_entry",
    "get_provider_enabled_state",
    "get_gateway_status",
    "estimate_free_budget",
    "get_catalog_with_status",
]
