"""多模型智能路由与限流。

核心原则(用户明确澄清):
- **核心决策 / 分析始终由 DeepSeek 承担**(``CORE_DECISION`` / ``CORE_ANALYSIS``),
  即使 DeepSeek 限流也返回它并排队等待,绝不降级到免费模型。
- **辅助任务**(摘要 / 翻译 / 情感初筛 / Embedding / 文本预处理)优先路由到免费模型,
  按 priority 遍历;限流 / 失败时降级到下一个免费模型;全部不可用时返回 ``None``
  (调用方本地降级)。**绝不把辅助任务上抛给 DeepSeek**,避免占用 DeepSeek 配额。

设计要点:
- ``TaskType``:任务类型枚举,决定路由到核心(DeepSeek)还是免费模型;
- ``ModelConfig``:单模型配置(provider / base_url / api_key / 默认模型 / rpm / tpm / priority / enabled);
- ``SlidingWindowLimiter``:按 RPM + TPM 双限制的滑动窗口限流器,async 安全;
- ``ModelRouter``:单例,加载全部模型配置并建限流器,提供 ``route`` / ``call`` / ``acquire_core``。

DeepSeek 作为 CORE 模型同样走限流器(避免租户超额),但 CORE 不降级到免费模型。
无 API Key 时免费模型 ``enabled=False`` 不启用;DeepSeek 无 Key 时 CORE 调用抛 ``RuntimeError``
(沿用 ``llm_provider`` 行为,绝不 mock)。
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections import deque
from dataclasses import dataclass
from enum import Enum
from typing import Any

from ai.agents.llm_provider import (
    CerebrasProvider,
    CloudflareAIProvider,
    DeepSeekProvider,
    GroqProvider,
    LLM7Provider,
    LLMProvider,
    LLMResponse,
    MistralProvider,
    OmniRouteProvider,
    QwenProvider,
    SambaNovaProvider,
    ZhipuProvider,
)
from ai.agents.metrics import ModelMetrics
from common.config import settings

logger = logging.getLogger(__name__)

# 连续失败阈值与熔断时长(秒)
_CIRCUIT_FAILURE_THRESHOLD = 3
_CIRCUIT_OPEN_SEC = 60
# 限流等待轮询间隔(秒)
_ACQUIRE_POLL_SEC = 0.1
# 限流滑动窗口(秒)
_WINDOW_SEC = 60

# ModelConfig.name → 用户自定义 Key 的 provider 标识映射
# (DeepSeek 双模型共享同一 provider Key;mimo / siliconflow / kimi / agnes / qwen / zhipu 各自独立;
#  2026-07-24 集成:omniroute + 6 直连免费 provider 各自独立)
_PROVIDER_KEY_MAP: dict[str, str] = {
    "deepseek_flash": "deepseek",
    "deepseek_pro": "deepseek",
    "deepseek": "deepseek",
    "mimo": "mimo",
    "siliconflow": "siliconflow",
    "kimi": "kimi",
    "agnes": "agnes",
    "qwen": "qwen",
    "zhipu": "zhipu",
    # ---- 免费模型网关 + 6 直连(2026-07-24 集成)----
    "omniroute": "omniroute",
    "groq": "groq",
    "cerebras": "cerebras",
    "sambanova": "sambanova",
    "mistral": "mistral",
    "llm7": "llm7",
    "cloudflare_ai": "cloudflare_ai",
}


class TaskType(str, Enum):
    """任务类型,决定路由到核心(DeepSeek)还是免费模型。

    DeepSeek 双模型策略(用户明确要求):
    - V4-Flash:高频交易决策(速度极快,高性价比),用于 CORE_DECISION;
    - V4-Pro:深度推理与高精度策略进化,用于 CORE_ANALYSIS / CORE_EVOLUTION;
    - 全局用户可自定义设置具体模型名(不固定)。
    """

    CORE_DECISION = "core_decision"  # 高频交易决策,V4-Flash(快速)
    CORE_ANALYSIS = "core_analysis"  # 深度分析 / 辩论,V4-Pro(高精度)
    CORE_EVOLUTION = "core_evolution"  # 策略进化 / RL / GA,V4-Pro(深度推理)
    AUX_SUMMARY = "aux_summary"  # 摘要(新闻 / 社媒),免费模型
    AUX_TRANSLATE = "aux_translate"  # 翻译,免费模型
    AUX_SENTIMENT_FILTER = "aux_sentiment_filter"  # 情感初筛,免费模型
    AUX_EMBEDDING = "aux_embedding"  # 向量化,免费模型
    AUX_TEXT_PREPROCESS = "aux_text_preprocess"  # 文本预处理,免费模型
    # Solo-016 S-7:数据整理模型(agnes 默认,admin 可配),决策前整理/摘要市场+新闻+链上数据
    AUX_DATA_PREPARATION = "aux_data_preparation"  # 数据整理,免费模型(默认 agnes)


# 核心任务集合(CORE_* 始终路由到 DeepSeek)
_CORE_TASKS = frozenset({
    TaskType.CORE_DECISION,
    TaskType.CORE_ANALYSIS,
    TaskType.CORE_EVOLUTION,
})

# V4-Flash 任务(高频交易决策,快速响应)
_FLASH_TASKS = frozenset({TaskType.CORE_DECISION})
# V4-Pro 任务(深度推理 / 策略进化,高精度)
_PRO_TASKS = frozenset({TaskType.CORE_ANALYSIS, TaskType.CORE_EVOLUTION})


@dataclass
class ModelConfig:
    """单个模型配置(供路由器选择)。

    Attributes:
        name: 配置名(deepseek / mimo / siliconflow / kimi / agnes / qwen / zhipu)。
        provider: ``LLMProvider`` 实例(``LOCAL_FALLBACK`` 时为 None)。
        base_url: 供应商 API base_url。
        api_key: API Key(留空表示未配置)。
        default_model: 默认模型名。
        rpm: 每分钟最大请求数。
        tpm: 每分钟最大 token 数。
        priority: 优先级,数字小优先(免费模型间排序用)。
        enabled: 是否启用(无 Key / 无 base_url 时 False)。
        is_core: 是否核心模型(DeepSeek)。
    """

    name: str
    provider: LLMProvider | None
    base_url: str
    api_key: str
    default_model: str
    rpm: int
    tpm: int
    priority: int
    enabled: bool
    is_core: bool = False


# 本地降级哨兵配置(route 全部免费模型不可用时返回)
LOCAL_FALLBACK = ModelConfig(
    name="LOCAL_FALLBACK",
    provider=None,
    base_url="",
    api_key="",
    default_model="",
    rpm=0,
    tpm=0,
    priority=999,
    enabled=False,
    is_core=False,
)


class SlidingWindowLimiter:
    """滑动窗口限流器(RPM + TPM 双限制,async 安全)。

    维护最近 ``_WINDOW_SEC``(60s)内的请求事件 ``(timestamp, tokens)``,
    同时约束请求数(RPM)与 token 数(TPM)。每个模型实例一个限流器。

    - ``try_acquire(tokens)``:非阻塞,超限立即返回 False(用于 AUX 选路降级);
    - ``acquire(tokens)``:阻塞,超限时轮询等待直至可用(用于 CORE DeepSeek 排队);
    - ``peek_available()``:探测当前是否还有 RPM 余量(不消耗配额,用于 route 选路)。
    """

    def __init__(self, rpm: int, tpm: int, window_sec: int = _WINDOW_SEC) -> None:
        self._rpm = rpm
        self._tpm = tpm
        self._window = window_sec
        self._events: deque[tuple[float, int]] = deque()
        self._lock = asyncio.Lock()

    def _prune(self, now: float) -> None:
        cutoff = now - self._window
        while self._events and self._events[0][0] < cutoff:
            self._events.popleft()

    def _would_fit(self, tokens: int) -> bool:
        now = time.monotonic()
        self._prune(now)
        if len(self._events) + 1 > self._rpm:
            return False
        total = sum(t for _, t in self._events)
        if total + tokens > self._tpm:
            return False
        return True

    async def try_acquire(self, tokens_estimated: int) -> bool:
        """非阻塞获取:超限立即返回 False。"""
        tokens = max(1, tokens_estimated)
        async with self._lock:
            if self._would_fit(tokens):
                self._events.append((time.monotonic(), tokens))
                return True
            return False

    async def acquire(self, tokens_estimated: int) -> None:
        """阻塞获取:超限时轮询等待直至可用(用于 CORE DeepSeek 排队)。"""
        tokens = max(1, tokens_estimated)
        while True:
            async with self._lock:
                if self._would_fit(tokens):
                    self._events.append((time.monotonic(), tokens))
                    return
            await asyncio.sleep(_ACQUIRE_POLL_SEC)

    async def peek_available(self) -> bool:
        """探测当前是否还有 RPM 余量(不消耗配额,用于 route 选路)。"""
        async with self._lock:
            now = time.monotonic()
            self._prune(now)
            return len(self._events) < self._rpm


class _OpenAICompatProvider(LLMProvider):
    """通用 OpenAI 兼容 Provider(Mimo / SiliconFlow / Kimi / Agnes 复用)。

    复用 ``LLMProvider._openai_compat_chat`` 共享实现,仅参数化 base_url / api_key /
    provider_name,不重写既有 Provider。无 Key 时由 ``_openai_compat_chat`` 抛 RuntimeError。
    """

    def __init__(self, base_url: str, api_key: str, provider_name: str) -> None:
        self._base_url = base_url
        self._api_key = api_key
        self._provider_name = provider_name

    async def chat(
        self,
        messages: list[dict[str, Any]],
        model: str,
        temperature: float = 0.7,
        *,
        max_tokens: int | None = None,
        response_format: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> LLMResponse:
        return await self._openai_compat_chat(
            base_url=self._base_url,
            api_key=self._api_key,
            provider_name=self._provider_name,
            messages=messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=response_format,
            **kwargs,
        )


def estimate_tokens(messages: list[dict[str, Any]]) -> int:
    """粗略估算 prompt token 数。

    中文约 1.5 字 / token,英文约 4 字符 / token,折中按 3 字符 / token 估算,
    保守取上界。至少返回 1。
    """
    total_chars = 0
    for m in messages:
        content = m.get("content", "")
        if isinstance(content, str):
            total_chars += len(content)
        else:
            total_chars += len(str(content))
    return max(1, total_chars // 3)


class ModelRouter:
    """多模型智能路由单例。

    从 settings 加载 DeepSeek(核心)+ 免费模型(辅助)配置,按 priority 排序,
    每个模型建独立限流器。提供 ``route`` / ``call`` / ``acquire_core`` 接口。
    """

    _instance: "ModelRouter | None" = None

    def __new__(cls) -> "ModelRouter":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False  # type: ignore[attr-defined]
        return cls._instance

    def __init__(self) -> None:
        if getattr(self, "_initialized", False):
            return
        self._initialized = True  # type: ignore[attr-defined]
        self._configs: list[ModelConfig] = self._load_configs()
        # 每个模型建限流器
        self._limiters: dict[str, SlidingWindowLimiter] = {
            c.name: SlidingWindowLimiter(c.rpm, c.tpm) for c in self._configs
        }
        # DeepSeek 核心限流器(用于 acquire_core,默认用 Flash 的限流器)
        self._core_limiter = self._limiters.get("deepseek_flash") or self._limiters.get("deepseek")
        # 免费模型按 priority 升序
        self._aux_models: list[ModelConfig] = sorted(
            [c for c in self._configs if not c.is_core],
            key=lambda c: c.priority,
        )
        # DeepSeek 双模型按任务类型选择(用户可自定义模型名)
        self._flash_cfg = self._find_cfg("deepseek_flash") or self._find_cfg("deepseek")
        self._pro_cfg = self._find_cfg("deepseek_pro") or self._flash_cfg
        # 熔断状态
        self._failures: dict[str, int] = {}
        self._circuit_until: dict[str, float] = {}
        self.metrics = ModelMetrics()

    def _find_cfg(self, name: str) -> ModelConfig | None:
        """按名查找模型配置。"""
        for c in self._configs:
            if c.name == name:
                return c
        return None

    # ---------------- 配置加载 ----------------

    def _load_configs(self) -> list[ModelConfig]:
        """从 settings 加载全部模型配置。"""
        configs: list[ModelConfig] = []
        s = settings

        # ---- DeepSeek 双模型策略(用户明确要求)----
        # V4-Flash:高频交易决策(速度极快,高性价比),用于 CORE_DECISION
        # V4-Pro:深度推理与高精度策略进化,用于 CORE_ANALYSIS / CORE_EVOLUTION
        # 全局用户可自定义设置具体模型名(通过 settings.deepseek_flash_model /
        # deepseek_pro_model 覆盖默认值)
        # 2026-07-24:旧别名 deepseek-chat / deepseek-reasoner 硬性退役,
        # fallback 默认值迁移到 V4 显式模型 ID(依据:参考文档库/deepseek-v4-migration.md)。
        deepseek_flash_model = getattr(s, "deepseek_flash_model", "") or "deepseek-v4-flash"
        deepseek_pro_model = getattr(s, "deepseek_pro_model", "") or "deepseek-v4-pro"
        # 通用 fallback(兼容旧配置 llm_default_model)
        deepseek_model = (
            s.llm_default_model
            if s.llm_default_model.lower().startswith("deepseek")
            else deepseek_flash_model
        )
        # Flash 配置(高频决策,高 RPM)
        configs.append(
            ModelConfig(
                name="deepseek_flash",
                provider=DeepSeekProvider(),
                base_url=DeepSeekProvider.BASE_URL,
                api_key=s.deepseek_api_key,
                default_model=deepseek_flash_model,
                rpm=getattr(s, "deepseek_flash_rpm", s.deepseek_rpm * 2),
                tpm=getattr(s, "deepseek_flash_tpm", s.deepseek_tpm * 2),
                priority=0,
                enabled=True,
                is_core=True,
            )
        )
        # Pro 配置(深度推理,低 RPM 高质量)
        configs.append(
            ModelConfig(
                name="deepseek_pro",
                provider=DeepSeekProvider(),
                base_url=DeepSeekProvider.BASE_URL,
                api_key=s.deepseek_api_key,
                default_model=deepseek_pro_model,
                rpm=s.deepseek_rpm,
                tpm=s.deepseek_tpm,
                priority=1,
                enabled=True,
                is_core=True,
            )
        )
        # 兼容旧引用:deepseek 名称指向 Flash(决策默认)
        configs.append(
            ModelConfig(
                name="deepseek",
                provider=DeepSeekProvider(),
                base_url=DeepSeekProvider.BASE_URL,
                api_key=s.deepseek_api_key,
                default_model=deepseek_model,
                rpm=s.deepseek_rpm,
                tpm=s.deepseek_tpm,
                priority=2,
                enabled=True,
                is_core=True,
            )
        )

        # ---- 免费模型(AUX),按 priority 升序 ----

        # Mimo(小米 mimo,OpenAI 兼容)
        configs.append(
            ModelConfig(
                name="mimo",
                provider=_OpenAICompatProvider(s.mimo_base_url, s.mimo_api_key, "Mimo"),
                base_url=s.mimo_base_url,
                api_key=s.mimo_api_key,
                default_model=s.mimo_model,
                rpm=s.mimo_rpm,
                tpm=s.mimo_tpm,
                priority=10,
                enabled=bool(s.mimo_api_key and s.mimo_base_url),
                is_core=False,
            )
        )

        # SiliconFlow(硅基流动,OpenAI 兼容聚合端点)
        configs.append(
            ModelConfig(
                name="siliconflow",
                provider=_OpenAICompatProvider(
                    s.siliconflow_base_url, s.siliconflow_api_key, "SiliconFlow"
                ),
                base_url=s.siliconflow_base_url,
                api_key=s.siliconflow_api_key,
                default_model=s.siliconflow_model,
                rpm=s.siliconflow_rpm,
                tpm=s.siliconflow_tpm,
                priority=20,
                enabled=bool(s.siliconflow_api_key and s.siliconflow_base_url),
                is_core=False,
            )
        )

        # Kimi / Moonshot(OpenAI 兼容)
        configs.append(
            ModelConfig(
                name="kimi",
                provider=_OpenAICompatProvider(
                    s.kimi_base_url, s.kimi_api_key, "Kimi(Moonshot)"
                ),
                base_url=s.kimi_base_url,
                api_key=s.kimi_api_key,
                default_model=s.kimi_model,
                rpm=s.kimi_rpm,
                tpm=s.kimi_tpm,
                priority=30,
                enabled=bool(s.kimi_api_key and s.kimi_base_url),
                is_core=False,
            )
        )

        # Agnes(用户未提供 base_url,留空则不启用)
        # 待用户在 .env 补充 AGNES_BASE_URL 后启用
        if s.agnes_base_url:
            configs.append(
                ModelConfig(
                    name="agnes",
                    provider=_OpenAICompatProvider(
                        s.agnes_base_url, s.agnes_api_key, "Agnes"
                    ),
                    base_url=s.agnes_base_url,
                    api_key=s.agnes_api_key,
                    default_model=s.agnes_model,
                    rpm=s.agnes_rpm,
                    tpm=s.agnes_tpm,
                    priority=40,
                    enabled=bool(s.agnes_api_key),
                    is_core=False,
                )
            )
        else:
            logger.info("AGNES_BASE_URL 未配置,Agnes 模型未启用(待用户补充)")

        # ---- OmniRoute 免费模型网关 + 6 直连免费 provider(2026-07-24 集成)----
        # 设计依据:.trae/documents/omniroute-free-models-integration.md
        # omniroute 作为「元聚合器」优先级最高(priority=5),内置 460+ 免费模型的
        # fallback / 熔断 / 限流堆叠 / RTK+Caveman 压缩,本端设宽 RPM(60)避免误杀。
        # 6 直连 provider 作为网关宕机时的冗余,按延迟 / 适用场景排序:
        # groq(11)/cerebras(12)/sambanova(13)超低延迟,适合 AUX_SENTIMENT_FILTER;
        # mistral(14)/llm7(15)/cloudflare_ai(16)通用辅助兜底。
        # 启用条件:omniroute 需 master key + enabled 标志;直连需 api_key(llm7 例外,keyless)。

        # OmniRoute 网关(最高 AUX 优先级,元聚合器)
        # enabled 仅需 base_url:OmniRoute 是 keyless 网关,全新安装零配置 ``auto`` 立即可用
        # (README 明确:无需任何 key/注册)。master key 可选(用于面板鉴权 / 解锁付费 provider),
        # 留空时网关仍以 keyless 免费模型工作(OmniRouteProvider 无 key 时不发送 Authorization 头)。
        # 故一键部署 ``docker compose up`` 起 omniroute 服务后,base_url 已默认指向该服务,
        # 立即纳入 AUX 路由,无需任何手动配置。
        configs.append(
            ModelConfig(
                name="omniroute",
                provider=OmniRouteProvider(),
                base_url=s.omniroute_base_url,
                api_key=s.omniroute_api_key,
                default_model=s.omniroute_model,
                rpm=s.omniroute_rpm,
                tpm=s.omniroute_tpm,
                priority=5,
                enabled=bool(getattr(s, "omniroute_enabled", True) and s.omniroute_base_url),
                is_core=False,
            )
        )

        # Groq(LPU 超低延迟,~117M 免费 token/月)
        configs.append(
            ModelConfig(
                name="groq",
                provider=GroqProvider(),
                base_url=GroqProvider.BASE_URL,
                api_key=s.groq_api_key,
                default_model=s.groq_model,
                rpm=s.groq_rpm,
                tpm=s.groq_tpm,
                priority=11,
                enabled=bool(s.groq_api_key),
                is_core=False,
            )
        )

        # Cerebras(Wafer-Scale Engine 超低延迟)
        configs.append(
            ModelConfig(
                name="cerebras",
                provider=CerebrasProvider(),
                base_url=CerebrasProvider.BASE_URL,
                api_key=s.cerebras_api_key,
                default_model=s.cerebras_model,
                rpm=s.cerebras_rpm,
                tpm=s.cerebras_tpm,
                priority=12,
                enabled=bool(s.cerebras_api_key),
                is_core=False,
            )
        )

        # SambaNova(RDU 加速)
        configs.append(
            ModelConfig(
                name="sambanova",
                provider=SambaNovaProvider(),
                base_url=SambaNovaProvider.BASE_URL,
                api_key=s.sambanova_api_key,
                default_model=s.sambanova_model,
                rpm=s.sambanova_rpm,
                tpm=s.sambanova_tpm,
                priority=13,
                enabled=bool(s.sambanova_api_key),
                is_core=False,
            )
        )

        # Mistral(多语言,免费层 ~500K token/月)
        configs.append(
            ModelConfig(
                name="mistral",
                provider=MistralProvider(),
                base_url=MistralProvider.BASE_URL,
                api_key=s.mistral_api_key,
                default_model=s.mistral_model,
                rpm=s.mistral_rpm,
                tpm=s.mistral_tpm,
                priority=14,
                enabled=bool(s.mistral_api_key),
                is_core=False,
            )
        )

        # LLM7(免费代理;2026-07-27 起需真实 API key,keyless 已失效)
        configs.append(
            ModelConfig(
                name="llm7",
                provider=LLM7Provider(),
                base_url=LLM7Provider.BASE_URL,
                api_key=s.llm7_api_key,
                default_model=s.llm7_model,
                rpm=s.llm7_rpm,
                tpm=s.llm7_tpm,
                priority=15,
                # 2026-07-27:keyless 已失效(HTTP 401),需真实 key 才启用
                enabled=bool(s.llm7_base_url and s.llm7_api_key),
                is_core=False,
            )
        )

        # Cloudflare Workers AI(免费层 10K 神经元/天,ToS 含 proxy 谨慎条款)
        configs.append(
            ModelConfig(
                name="cloudflare_ai",
                provider=CloudflareAIProvider(),
                base_url=s.cloudflare_ai_base_url,
                api_key=s.cloudflare_ai_api_key,
                default_model=s.cloudflare_ai_model,
                rpm=s.cloudflare_ai_rpm,
                tpm=s.cloudflare_ai_tpm,
                priority=16,
                # ToS 谨慎,默认不启用,由 admin 显式开启
                enabled=bool(s.cloudflare_ai_api_key and s.cloudflare_ai_base_url),
                is_core=False,
            )
        )

        # Qwen(复用现有 QwenProvider,DashScope 兼容端点)
        configs.append(
            ModelConfig(
                name="qwen",
                provider=QwenProvider(),
                base_url=QwenProvider.BASE_URL,
                api_key=s.qwen_api_key,
                default_model="qwen-max",
                rpm=s.qwen_rpm,
                tpm=s.qwen_tpm,
                priority=50,
                enabled=bool(s.qwen_api_key),
                is_core=False,
            )
        )

        # 智谱 GLM(复用现有 ZhipuProvider)
        configs.append(
            ModelConfig(
                name="zhipu",
                provider=ZhipuProvider(),
                base_url=ZhipuProvider.BASE_URL,
                api_key=s.zhipu_api_key,
                default_model="glm-4",
                rpm=s.zhipu_rpm,
                tpm=s.zhipu_tpm,
                priority=60,
                enabled=bool(s.zhipu_api_key),
                is_core=False,
            )
        )

        # ---- 自定义模型端点 (SC-5:用户接入任意 OpenAI 兼容 / Claude 接口模型) ----
        # enabled 仅当显式开启且 base_url + api_key + model 均配置时生效。
        # KeyStore 启动同步 settings 后自动可用(支持热更新)。
        custom_enabled = bool(
            getattr(s, "custom_llm_enabled", False)
            and getattr(s, "custom_llm_base_url", "")
            and getattr(s, "custom_llm_api_key", "")
            and getattr(s, "custom_llm_model", "")
        )
        if custom_enabled:
            from ai.agents.llm_provider import CustomLLMProvider

            configs.append(
                ModelConfig(
                    name="custom_llm",
                    provider=CustomLLMProvider(
                        base_url=s.custom_llm_base_url,
                        api_key=s.custom_llm_api_key,
                        interface=s.custom_llm_interface,
                        name=s.custom_llm_name or "Custom",
                    ),
                    base_url=s.custom_llm_base_url,
                    api_key=s.custom_llm_api_key,
                    default_model=s.custom_llm_model,
                    rpm=getattr(s, "custom_llm_rpm", 60),
                    tpm=getattr(s, "custom_llm_tpm", 500000),
                    priority=70,
                    enabled=True,
                    is_core=False,
                )
            )
        return configs

    # ---------------- 路由 ----------------

    async def route(
        self,
        task_type: TaskType,
        *,
        user_id: uuid.UUID | None = None,
    ) -> tuple[LLMProvider | None, str, ModelConfig]:
        """按任务类型返回 ``(provider, model_name, config)``。

        - CORE_*:强制返回 DeepSeek(即使限流也返回它,调用方自行排队等待)。
        - AUX_*:按 priority 遍历免费模型,跳过限流 / 禁用 / 熔断的,返回首个可用;
          全部不可用时返回 ``(None, "", LOCAL_FALLBACK)``。

        用户 Key 优先:传入 ``user_id`` 时先查 ``UserConfig.model_config``
        中该用户自定义的模型 Key;若对应 provider 有用户 Key,则用用户 Key 构造
        provider 返回;若无则 fallback 到系统级 KeyStore 的 Key,二者各自独立、互不覆盖。

        Note:
            ``route`` 仅探测余量不消耗配额(用 ``peek_available``);实际消耗由
            ``call`` 的 ``try_acquire`` 完成。两者间存在竞态,``call`` 会自行处理。
        """
        user_keys = await self._load_user_model_keys(user_id)

        if task_type in _CORE_TASKS:
            # DeepSeek 双模型策略:
            # - CORE_DECISION(高频交易决策)-> V4-Flash(快速)
            # - CORE_ANALYSIS / CORE_EVOLUTION(深度推理 / 策略进化)-> V4-Pro(高精度)
            cfg = self._flash_cfg if task_type in _FLASH_TASKS else self._pro_cfg
            cfg = self._maybe_apply_user_key(cfg, user_keys)
            return cfg.provider, cfg.default_model, cfg

        # Solo-016 S-7:数据整理任务优先用 admin 配置的 provider(默认 agnes)
        if task_type == TaskType.AUX_DATA_PREPARATION:
            cfg = self._find_aux_by_name(settings.data_preparation_provider)
            if cfg is not None and cfg.enabled and not self._is_circuit_open(cfg.name):
                limiter = self._limiters.get(cfg.name)
                if limiter is not None and await limiter.peek_available():
                    # 用 admin 配置的模型名覆盖默认模型(支持热切换)
                    import dataclasses as _dc
                    cfg = _dc.replace(cfg, default_model=settings.data_preparation_model)
                    cfg = self._maybe_apply_user_key(cfg, user_keys)
                    return cfg.provider, settings.data_preparation_model, cfg
            # 配置的 provider 不可用 → 回退到通用 AUX 优先级遍历(下方逻辑)

        # AUX:遍历免费模型
        for cfg in self._aux_models:
            if not cfg.enabled:
                continue
            if self._is_circuit_open(cfg.name):
                continue
            limiter = self._limiters.get(cfg.name)
            if limiter is None:
                continue
            if not await limiter.peek_available():
                self.metrics.update(
                    model=cfg.default_model,
                    task_type=task_type.value,
                    status="ratelimited",
                )
                continue
            cfg = self._maybe_apply_user_key(cfg, user_keys)
            return cfg.provider, cfg.default_model, cfg
        return None, "", LOCAL_FALLBACK

    # ---------------- 用户自定义 Key ----------------

    async def _load_user_model_keys(
        self, user_id: uuid.UUID | None
    ) -> dict[str, str]:
        """加载用户全部自定义模型 Key(明文),``user_id`` 为 None 时返回空 dict。

        失败时仅日志并返回空 dict(降级到系统 Key,不阻断路由)。
        """
        if user_id is None:
            return {}
        try:
            from common.db import AsyncSessionLocal
            from saas.user_config_service import get_all_user_model_keys

            async with AsyncSessionLocal() as session:
                return await get_all_user_model_keys(session, user_id)
        except Exception as exc:  # noqa: BLE001 - 用户 Key 加载失败不阻断,回退系统 Key
            logger.warning(
                "[router] 加载用户 %s 自定义模型 Key 失败,回退系统级 Key: %s",
                user_id,
                exc,
            )
            return {}

    def _maybe_apply_user_key(
        self, cfg: ModelConfig, user_keys: dict[str, str]
    ) -> ModelConfig:
        """若用户为该 provider 配置了自定义 Key,返回用用户 Key 构造的新配置;
        否则原样返回系统配置(fallback)。"""
        if not user_keys:
            return cfg
        provider_name = _PROVIDER_KEY_MAP.get(cfg.name, cfg.name)
        user_key = user_keys.get(provider_name)
        if not user_key:
            return cfg
        new_provider = self._build_user_provider(cfg.name, cfg.base_url, user_key)
        if new_provider is None:
            return cfg
        return ModelConfig(
            name=cfg.name,
            provider=new_provider,
            base_url=cfg.base_url,
            api_key=user_key,
            default_model=cfg.default_model,
            rpm=cfg.rpm,
            tpm=cfg.tpm,
            priority=cfg.priority,
            enabled=True,
            is_core=cfg.is_core,
        )

    def _build_user_provider(
        self, name: str, base_url: str, api_key: str
    ) -> LLMProvider | None:
        """用用户 Key 构造对应 LLMProvider 实例。

        DeepSeek / Qwen / Zhipu 复用既有 Provider(支持 api_key 入参);
        OpenAI 兼容(mimo / siliconflow / kimi / agnes)用 ``_OpenAICompatProvider``;
        免费模型网关 + 6 直连(2026-07-24 集成)用各自 Provider 类
        (omniroute / groq / cerebras / sambanova / mistral / llm7 / cloudflare_ai)。
        无法识别的 provider 返回 None(调用方回退系统配置)。
        """
        if name in ("deepseek_flash", "deepseek_pro", "deepseek"):
            return DeepSeekProvider(api_key)
        if name == "qwen":
            return QwenProvider(api_key)
        if name == "zhipu":
            return ZhipuProvider(api_key)
        if name in ("mimo", "siliconflow", "kimi", "agnes"):
            return _OpenAICompatProvider(base_url, api_key, name)
        # ---- 免费模型网关 + 6 直连(2026-07-24 集成)----
        if name == "omniroute":
            # OmniRoute 支持用户覆盖 base_url + master key(指向自己的网关实例)
            return OmniRouteProvider(api_key=api_key, base_url=base_url)
        if name == "groq":
            return GroqProvider(api_key)
        if name == "cerebras":
            return CerebrasProvider(api_key)
        if name == "sambanova":
            return SambaNovaProvider(api_key)
        if name == "mistral":
            return MistralProvider(api_key)
        if name == "llm7":
            return LLM7Provider(api_key)
        if name == "cloudflare_ai":
            # Cloudflare base_url 含 account_id 模板,用户需提供完整 base_url
            return CloudflareAIProvider(api_key=api_key, base_url=base_url)
        return None

    # ---------------- 调用(封装路由 + 限流 + 降级 + 指标) ----------------

    async def call(
        self,
        task_type: TaskType,
        messages: list[dict[str, Any]],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        response_format: dict[str, Any] | None = None,
        user_id: uuid.UUID | None = None,
        **kwargs: Any,
    ) -> LLMResponse | None:
        """封装「路由 → 限流 → 调用 → 失败降级 → 记指标」。

        - CORE_*:调用 DeepSeek,失败抛错(核心不可降级)。
        - AUX_*:按优先级遍历免费模型,失败 / 限流自动尝试下一个;
          全部失败返回 ``None``(调用方本地降级)。**绝不把辅助任务上抛给 DeepSeek**。

        用户 Key 优先:传入 ``user_id`` 时,优先用该用户自定义模型 Key
        调用(若已配置);无则 fallback 到系统级 KeyStore 的 Key,二者隔离。

        Returns:
            ``LLMResponse``;AUX 全部不可用时返回 ``None``。CORE 失败时抛异常。
        """
        temp = settings.llm_temperature if temperature is None else temperature
        user_keys = await self._load_user_model_keys(user_id)
        if task_type in _CORE_TASKS:
            return await self._call_core(
                task_type, messages, temp, max_tokens, response_format,
                user_keys=user_keys, **kwargs,
            )
        return await self._call_aux(
            task_type, messages, temp, max_tokens, response_format,
            user_keys=user_keys, **kwargs,
        )

    async def _call_core(
        self,
        task_type: TaskType,
        messages: list[dict[str, Any]],
        temperature: float,
        max_tokens: int | None,
        response_format: dict[str, Any] | None,
        *,
        user_keys: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> LLMResponse:
        """核心调用:DeepSeek 双模型,排队等待限流,失败抛错(不降级)。

        - CORE_DECISION(高频交易决策)-> V4-Flash(快速)
        - CORE_ANALYSIS / CORE_EVOLUTION(深度推理)-> V4-Pro(高精度)

        传入 ``user_keys`` 时优先用用户自定义 DeepSeek Key,无则用系统 Key。
        """
        cfg = self._flash_cfg if task_type in _FLASH_TASKS else self._pro_cfg
        cfg = self._maybe_apply_user_key(cfg, user_keys or {})
        assert cfg.provider is not None  # CORE 一定有 provider
        tokens_est = estimate_tokens(messages)
        # 核心排队等待限流(阻塞,不降级)
        limiter = self._limiters.get(cfg.name) or self._core_limiter
        if limiter is not None:
            await limiter.acquire(tokens_est)
        # 注入 DeepSeek V4 thinking_mode(可配置,依据:参考文档库/deepseek-v4-migration.md):
        # - Flash(CORE_DECISION)默认 thinking=disabled,还原旧 deepseek-chat 快速非思考行为;
        # - Pro(CORE_ANALYSIS/EVOLUTION)默认 thinking=enabled,还原旧 deepseek-reasoner 深度推理。
        # 调用方显式传入 thinking 时不覆盖(尊重调用方意图)。
        # QF-P1-10 修复:此处 ``s`` 未定义(NameError 阻断所有 LLM 调用),改用模块级 ``settings``。
        thinking_enabled = (
            getattr(settings, "deepseek_flash_thinking", False)
            if cfg.name == "deepseek_flash"
            else getattr(settings, "deepseek_pro_thinking", True)
            if cfg.name == "deepseek_pro"
            else None
        )
        if thinking_enabled is not None:
            kwargs.setdefault(
                "thinking", {"type": "enabled" if thinking_enabled else "disabled"}
            )
        try:
            resp = await cfg.provider.chat(
                messages,
                cfg.default_model,
                temperature,
                max_tokens=max_tokens,
                response_format=response_format,
                **kwargs,
            )
        except Exception:
            self.metrics.update(
                model=cfg.default_model,
                task_type=task_type.value,
                status="fail",
            )
            logger.exception(
                "[router] 核心 DeepSeek 调用失败(task=%s)", task_type.value
            )
            raise
        self.metrics.update(
            model=resp.model,
            task_type=task_type.value,
            status="success",
            usage=resp.usage,
            latency_ms=resp.latency_ms,
        )
        return resp

    async def _call_aux(
        self,
        task_type: TaskType,
        messages: list[dict[str, Any]],
        temperature: float,
        max_tokens: int | None,
        response_format: dict[str, Any] | None,
        *,
        user_keys: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> LLMResponse | None:
        """辅助调用:按优先级遍历免费模型,失败 / 限流降级到下一个;全部失败返回 None。

        传入 ``user_keys`` 时,对每个候选模型若用户配置了对应 provider 的 Key,
        优先用用户 Key 调用。
        """
        tokens_est = estimate_tokens(messages)
        for cfg in self._aux_models:
            if not cfg.enabled:
                continue
            if self._is_circuit_open(cfg.name):
                continue
            limiter = self._limiters.get(cfg.name)
            if limiter is None:
                continue
            acquired = await limiter.try_acquire(tokens_est)
            if not acquired:
                self.metrics.update(
                    model=cfg.default_model,
                    task_type=task_type.value,
                    status="ratelimited",
                )
                continue
            eff_cfg = self._maybe_apply_user_key(cfg, user_keys or {})
            assert eff_cfg.provider is not None
            try:
                resp = await eff_cfg.provider.chat(
                    messages,
                    eff_cfg.default_model,
                    temperature,
                    max_tokens=max_tokens,
                    response_format=response_format,
                    **kwargs,
                )
            except Exception as exc:  # noqa: BLE001 - 单模型失败,降级下一个
                self.metrics.update(
                    model=eff_cfg.default_model,
                    task_type=task_type.value,
                    status="fail",
                )
                self._record_failure(cfg.name)
                logger.warning(
                    "[router] 辅助模型 %s 调用失败(task=%s): %s",
                    cfg.name,
                    task_type.value,
                    exc,
                )
                continue
            # 空内容检测:reasoning 模型(mimo-v2.5 / deepseek-reasoner 等)在 max_tokens
            # 不足时会把全部 token 花在 reasoning_content 而 content 为空;或上游静默失败
            # 返回空响应。空 content 对 AUX 任务无价值,视为失败降级到下一个 provider,
            # 避免调用方拿到「成功但空」的响应而错过后续可用 provider(如 siliconflow)。
            if not resp.content:
                self.metrics.update(
                    model=eff_cfg.default_model,
                    task_type=task_type.value,
                    status="empty",
                )
                self._record_failure(cfg.name)
                logger.warning(
                    "[router] 辅助模型 %s 返回空 content(task=%s, usage=%s),降级下一个",
                    cfg.name,
                    task_type.value,
                    resp.usage,
                )
                continue
            self.metrics.update(
                model=resp.model,
                task_type=task_type.value,
                status="success",
                usage=resp.usage,
                latency_ms=resp.latency_ms,
            )
            self._reset_failures(cfg.name)
            return resp
        logger.warning(
            "[router] 辅助任务 %s 全部免费模型不可用,返回 None(本地降级)",
            task_type.value,
        )
        return None

    # ---------------- 核心限流(供 orchestrator 直接用 self._provider 时调用) ----------------

    async def acquire_core(self, tokens_estimated: int) -> None:
        """阻塞获取 DeepSeek 核心限流配额。

        供 ``orchestrator`` 在直接使用 ``self._provider``(CORE DeepSeek)调用前排队等待,
        避免租户超额。CORE 不降级,超限时等待直至可用。
        """
        if self._core_limiter is None:
            return
        await self._core_limiter.acquire(tokens_estimated)

    # ---------------- 熔断 ----------------

    def _is_circuit_open(self, name: str) -> bool:
        until = self._circuit_until.get(name, 0.0)
        if until and time.monotonic() < until:
            return True
        return False

    def _find_aux_by_name(self, name: str) -> ModelConfig | None:
        """按 name 在已加载的 AUX 模型列表中查找配置(Solo-016 S-7 数据整理路由用)。"""
        if not name:
            return None
        name_lower = name.lower()
        for cfg in self._aux_models:
            if cfg.name.lower() == name_lower:
                return cfg
        return None

    def _record_failure(self, name: str) -> None:
        self._failures[name] = self._failures.get(name, 0) + 1
        if self._failures[name] >= _CIRCUIT_FAILURE_THRESHOLD:
            self._circuit_until[name] = time.monotonic() + _CIRCUIT_OPEN_SEC
            logger.warning(
                "[router] 模型 %s 连续失败 %d 次,熔断 %ds",
                name,
                self._failures[name],
                _CIRCUIT_OPEN_SEC,
            )

    def _reset_failures(self, name: str) -> None:
        self._failures[name] = 0
        self._circuit_until.pop(name, None)


def get_router() -> ModelRouter:
    """返回 ``ModelRouter`` 单例。"""
    return ModelRouter()


__all__ = [
    "TaskType",
    "ModelConfig",
    "ModelRouter",
    "SlidingWindowLimiter",
    "LOCAL_FALLBACK",
    "estimate_tokens",
    "get_router",
]
