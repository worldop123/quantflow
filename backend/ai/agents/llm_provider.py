"""LLM 供应商抽象层。

统一封装 DeepSeek / 通义千问 / 智谱 GLM / OpenAI / Claude 五大模型供应商,
对外提供统一的 ``async chat`` 接口。所有供应商均通过 httpx 异步调用各自的
Chat Completions API(前四家为 OpenAI 兼容,Claude 为原生 Messages API),
**绝不 mock 决策**:无 API Key 时抛出明确的 ``RuntimeError``,绝不返回假数据。

设计要点:
- ``LLMResponse``:统一返回结构(content / model / usage / latency_ms / raw);
- ``LLMProvider``:抽象基类,提供 OpenAI 兼容调用的共享实现 ``_openai_compat_chat``;
- 各具体 Provider 只需声明 ``base_url`` / ``api_key`` / 请求头差异;
- ``get_provider(model_name)``:按模型名前缀路由到对应 Provider 实例;
- 支持 JSON 模式(structured output):OpenAI 兼容供应商透传 ``response_format``;
  Claude 无原生 JSON 模式,由调用方在 prompt 中约束并通过 ``extract_json`` 解析。
"""

from __future__ import annotations

import json
import logging
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

import httpx

from common.config import settings

logger = logging.getLogger(__name__)

# LLM 调用超时(秒):大模型推理较慢,留足时间;连接建立 10s
_LLM_TIMEOUT = httpx.Timeout(120.0, connect=10.0)
# Claude Messages API 固定版本头
_CLAUDE_API_VERSION = "2023-06-01"


# ---------------- 统一响应结构 ----------------


@dataclass
class LLMResponse:
    """LLM 调用的统一返回结构。

    Attributes:
        content: 模型输出的文本内容(可能为 JSON 字符串)。
        model: 实际使用的模型名(回显请求中的 model 字段)。
        usage: token 用量,含 prompt_tokens / completion_tokens / total_tokens。
        latency_ms: 本次调用耗时(毫秒)。
        raw: 供应商原始响应字典(调试 / 审计用)。
    """

    content: str
    model: str
    usage: dict[str, int] = field(default_factory=dict)
    latency_ms: int = 0
    raw: dict[str, Any] = field(default_factory=dict)


# ---------------- 抽象基类 ----------------


class LLMProvider(ABC):
    """LLM 供应商抽象基类。

    子类需实现 ``chat`` 方法。OpenAI 兼容供应商可复用 ``_openai_compat_chat``。
    """

    @abstractmethod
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
        """调用 LLM 完成一次对话。

        Args:
            messages: OpenAI 格式消息列表,[{"role": "system"|"user"|"assistant",
                "content": "..."}]。
            model: 模型名(如 ``deepseek-v4-flash``)。
            temperature: 采样温度。
            max_tokens: 最大生成 token 数(None 表示供应商默认)。
            response_format: 结构化输出约束(如 ``{"type": "json_object"}``)。
                不支持的供应商会忽略该参数(由调用方在 prompt 中约束)。
            **kwargs: 透传给供应商的其他参数。
        """

    # ---- 共享:OpenAI 兼容调用 ----

    @staticmethod
    async def _openai_compat_chat(
        *,
        base_url: str,
        api_key: str,
        provider_name: str,
        messages: list[dict[str, Any]],
        model: str,
        temperature: float,
        max_tokens: int | None,
        response_format: dict[str, Any] | None,
        **kwargs: Any,
    ) -> LLMResponse:
        """OpenAI 兼容 Chat Completions 调用(DeepSeek/Qwen/Zhipu/OpenAI 共用)。

        无 API Key 时抛 ``RuntimeError``,绝不返回假数据。
        """
        if not api_key:
            raise RuntimeError(
                f"{provider_name} API Key 未配置,无法发起真实 LLM 调用。"
                f"请在 .env 中设置对应的 *_API_KEY 环境变量。"
            )

        url = f"{base_url.rstrip('/')}/chat/completions"
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "stream": False,
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if response_format is not None:
            payload["response_format"] = response_format
        # 透传额外参数(如 top_p),但不覆盖已设字段
        for k, v in kwargs.items():
            payload.setdefault(k, v)

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

        start = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=_LLM_TIMEOUT) as client:
                resp = await client.post(url, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise RuntimeError(f"{provider_name} LLM 调用网络异常: {exc}") from exc
        latency_ms = int((time.perf_counter() - start) * 1000)

        if resp.status_code >= 400:
            raise RuntimeError(
                f"{provider_name} LLM 调用失败 HTTP {resp.status_code}: "
                f"{resp.text[:500]}"
            )

        data = resp.json()
        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError(f"{provider_name} LLM 返回空 choices: {data}")
        content = choices[0].get("message", {}).get("content", "") or ""
        raw_usage = data.get("usage") or {}
        usage = {
            "prompt_tokens": int(raw_usage.get("prompt_tokens", 0)),
            "completion_tokens": int(raw_usage.get("completion_tokens", 0)),
            "total_tokens": int(
                raw_usage.get("total_tokens")
                or (
                    int(raw_usage.get("prompt_tokens", 0))
                    + int(raw_usage.get("completion_tokens", 0))
                )
            ),
        }
        return LLMResponse(
            content=content,
            model=data.get("model", model),
            usage=usage,
            latency_ms=latency_ms,
            raw=data,
        )

    # ---- 共享:Claude 原生 Messages API 调用 ----

    @staticmethod
    async def _claude_messages_chat(
        *,
        base_url: str,
        api_key: str,
        provider_name: str,
        messages: list[dict[str, Any]],
        model: str,
        temperature: float,
        max_tokens: int | None,
        **kwargs: Any,
    ) -> LLMResponse:
        """Anthropic Claude 原生 Messages API 调用(可复用于自定义 Claude 接口端点)。

        Claude API 格式与 OpenAI 不同:
        - ``system`` 角色提升为顶层 ``system`` 参数,不放在 messages 中;
        - messages 仅含 user / assistant;
        - ``max_tokens`` 必填;
        - 不支持 ``response_format``,JSON 输出由 prompt 约束。

        无 API Key 时抛 ``RuntimeError``,绝不返回假数据。
        """
        if not api_key:
            raise RuntimeError(
                f"{provider_name} API Key 未配置,无法发起真实 LLM 调用。"
                f"请在 .env 或 KeyStore 中设置对应的 API Key。"
            )

        # OpenAI 风格 messages → Claude 格式:system 提升到顶层
        system_parts: list[str] = []
        claude_messages: list[dict[str, Any]] = []
        for msg in messages:
            role = msg.get("role", "user")
            content = msg.get("content", "")
            if role == "system":
                if content:
                    system_parts.append(str(content))
            else:
                # Claude 仅接受 user / assistant
                claude_messages.append(
                    {"role": role if role in ("user", "assistant") else "user", "content": content}
                )
        if not claude_messages:
            raise RuntimeError(f"{provider_name} 调用缺少 user/assistant 消息")

        url = f"{base_url.rstrip('/')}/messages"
        payload: dict[str, Any] = {
            "model": model,
            "messages": claude_messages,
            "max_tokens": max_tokens or 4096,  # Claude 必填
            "temperature": temperature,
            "stream": False,
        }
        if system_parts:
            payload["system"] = "\n\n".join(system_parts)
        for k, v in kwargs.items():
            payload.setdefault(k, v)

        headers = {
            "x-api-key": api_key,
            "anthropic-version": _CLAUDE_API_VERSION,
            "Content-Type": "application/json",
        }

        start = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=_LLM_TIMEOUT) as client:
                resp = await client.post(url, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise RuntimeError(f"{provider_name} LLM 调用网络异常: {exc}") from exc
        latency_ms = int((time.perf_counter() - start) * 1000)

        if resp.status_code >= 400:
            raise RuntimeError(
                f"{provider_name} LLM 调用失败 HTTP {resp.status_code}: {resp.text[:500]}"
            )

        data = resp.json()
        # Claude 响应:content 为 [{type: text, text: ...}] 列表
        content_blocks = data.get("content") or []
        content = "".join(
            block.get("text", "")
            for block in content_blocks
            if block.get("type") == "text"
        )
        raw_usage = data.get("usage") or {}
        prompt_tokens = int(raw_usage.get("input_tokens", 0))
        completion_tokens = int(raw_usage.get("output_tokens", 0))
        usage = {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        }
        return LLMResponse(
            content=content,
            model=data.get("model", model),
            usage=usage,
            latency_ms=latency_ms,
            raw=data,
        )


# ---------------- 具体供应商 ----------------


class DeepSeekProvider(LLMProvider):
    """DeepSeek(https://api.deepseek.com/v1),OpenAI 兼容。"""

    BASE_URL = "https://api.deepseek.com/v1"

    def __init__(self, api_key: str | None = None) -> None:
        self._api_key = api_key or settings.deepseek_api_key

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
            base_url=self.BASE_URL,
            api_key=self._api_key,
            provider_name="DeepSeek",
            messages=messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=response_format,
            **kwargs,
        )


class QwenProvider(LLMProvider):
    """通义千问(阿里云 DashScope 兼容模式),OpenAI 兼容。"""

    BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"

    def __init__(self, api_key: str | None = None) -> None:
        self._api_key = api_key or settings.qwen_api_key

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
            base_url=self.BASE_URL,
            api_key=self._api_key,
            provider_name="Qwen(通义千问)",
            messages=messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=response_format,
            **kwargs,
        )


class ZhipuProvider(LLMProvider):
    """智谱 GLM(https://open.bigmodel.cn/api/paas/v4),OpenAI 兼容。"""

    BASE_URL = "https://open.bigmodel.cn/api/paas/v4"

    def __init__(self, api_key: str | None = None) -> None:
        self._api_key = api_key or settings.zhipu_api_key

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
            base_url=self.BASE_URL,
            api_key=self._api_key,
            provider_name="Zhipu(智谱GLM)",
            messages=messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=response_format,
            **kwargs,
        )


class OpenAIProvider(LLMProvider):
    """OpenAI(https://api.openai.com/v1),OpenAI 兼容。"""

    BASE_URL = "https://api.openai.com/v1"

    def __init__(self, api_key: str | None = None) -> None:
        self._api_key = api_key or settings.openai_api_key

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
            base_url=self.BASE_URL,
            api_key=self._api_key,
            provider_name="OpenAI",
            messages=messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=response_format,
            **kwargs,
        )


class ClaudeProvider(LLMProvider):
    """Anthropic Claude(https://api.anthropic.com/v1/messages),原生 Messages API。

    Claude API 格式与 OpenAI 不同:
    - ``system`` 角色需提升为顶层 ``system`` 参数,不能放在 messages 中;
    - messages 仅含 user / assistant;
    - ``max_tokens`` 为必填项;
    - 不支持 ``response_format``,JSON 输出由 prompt 约束。

    实际调用逻辑复用基类 ``_claude_messages_chat``。
    """

    BASE_URL = "https://api.anthropic.com/v1"

    def __init__(self, api_key: str | None = None) -> None:
        self._api_key = api_key or settings.claude_api_key

    async def chat(
        self,
        messages: list[dict[str, Any]],
        model: str,
        temperature: float = 0.7,
        *,
        max_tokens: int | None = None,
        response_format: dict[str, Any] | None = None,  # noqa: ARG002 - Claude 不支持,忽略
        **kwargs: Any,
    ) -> LLMResponse:
        return await self._claude_messages_chat(
            base_url=self.BASE_URL,
            api_key=self._api_key,
            provider_name="Claude",
            messages=messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            **kwargs,
        )


# ---------------- 免费模型 Provider(OmniRoute 网关 + 6 直连,2026-07-24 集成) ----------------
# 这些 provider 全部 OpenAI 兼容,仅 BASE_URL 常量 + 默认 api_key 来源不同。
# 复用基类 ``_openai_compat_chat`` 共享实现,无 Key 时抛 RuntimeError(绝不 mock)。
# 配置归属:OmniRoute 网关属管理员级 KeyStore.AGGREGATOR;6 直连属 GLOBAL_MODEL。
# 详见 .trae/documents/omniroute-free-models-integration.md


class GroqProvider(LLMProvider):
    """Groq(LPU 超低延迟,OpenAI 兼容,~117M 免费 token/月)。

    适用:超低延迟辅助任务(AUX_SENTIMENT_FILTER / 翻译)。
    ToS 允许个人 / 商业使用(自托管场景适用)。
    """

    BASE_URL = "https://api.groq.com/openai/v1"

    def __init__(self, api_key: str | None = None) -> None:
        self._api_key = api_key or settings.groq_api_key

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
            base_url=self.BASE_URL,
            api_key=self._api_key,
            provider_name="Groq",
            messages=messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=response_format,
            **kwargs,
        )


class CerebrasProvider(LLMProvider):
    """Cerebras(Wafer-Scale Engine 超低延迟,OpenAI 兼容,免费层)。

    适用:超快响应辅助任务。
    """

    BASE_URL = "https://api.cerebras.ai/v1"

    def __init__(self, api_key: str | None = None) -> None:
        self._api_key = api_key or settings.cerebras_api_key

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
            base_url=self.BASE_URL,
            api_key=self._api_key,
            provider_name="Cerebras",
            messages=messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=response_format,
            **kwargs,
        )


class SambaNovaProvider(LLMProvider):
    """SambaNova(RDU 加速,OpenAI 兼容,免费层)。

    适用:中等复杂度辅助任务。
    """

    BASE_URL = "https://api.sambanova.ai/v1"

    def __init__(self, api_key: str | None = None) -> None:
        self._api_key = api_key or settings.sambanova_api_key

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
            base_url=self.BASE_URL,
            api_key=self._api_key,
            provider_name="SambaNova",
            messages=messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=response_format,
            **kwargs,
        )


class MistralProvider(LLMProvider):
    """Mistral La Plateforme(OpenAI 兼容,免费层 ~500K token/月)。

    适用:多语言辅助任务。
    """

    BASE_URL = "https://api.mistral.ai/v1"

    def __init__(self, api_key: str | None = None) -> None:
        self._api_key = api_key or settings.mistral_api_key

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
            base_url=self.BASE_URL,
            api_key=self._api_key,
            provider_name="Mistral",
            messages=messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=response_format,
            **kwargs,
        )


class LLM7Provider(LLMProvider):
    """LLM7(keyless 免费 OpenAI 兼容网关,默认 api_key="free")。

    适用:无 Key 降级兜底(本系统仍按 KeyStore 统一管理,settings.llm7_api_key 默认 "free")。
    """

    BASE_URL = "https://api.llm7.io/v1"

    def __init__(self, api_key: str | None = None) -> None:
        # llm7 接受任意 key,默认 "free" 占位避免 _openai_compat_chat 抛错
        self._api_key = api_key or settings.llm7_api_key or "free"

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
            base_url=self.BASE_URL,
            api_key=self._api_key,
            provider_name="LLM7",
            messages=messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=response_format,
            **kwargs,
        )


class CloudflareAIProvider(LLMProvider):
    """Cloudflare Workers AI(OpenAI 兼容,免费层 10K 神经元/天)。

    适用:辅助任务;ToS 含 proxy 谨慎条款,catalog 标注,默认 enabled=False 由 admin 决定。
    """

    BASE_URL = (
        "https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1"
    )

    def __init__(self, api_key: str | None = None, base_url: str | None = None) -> None:
        self._api_key = api_key or settings.cloudflare_ai_api_key
        # 支持 base_url 覆盖(含 account_id 模板时由调用方填充)
        self._base_url = base_url or settings.cloudflare_ai_base_url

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
            provider_name="CloudflareAI",
            messages=messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=response_format,
            **kwargs,
        )


class OmniRouteProvider(LLMProvider):
    """OmniRoute 自托管 AI 网关(460+ 免费模型 / 90+ 免费层聚合)。

    一个端点 + master key(可选)解锁全部免费模型,内置 4 级 fallback / 熔断 / 限流堆叠 /
    RTK+Caveman 压缩(省 15-95% token)。combo 模型名:
    - ``auto``:自动选最优免费模型;
    - ``auto/fast``:优先延迟;
    - ``auto/cheap``:优先成本;
    - ``auto/coding``:优先代码任务。

    base_url 默认指向 docker-compose 内的 omniroute 服务(可被 .env / KeyStore 覆盖
    指向远端实例)。master key 属管理员级 KeyStore.AGGREGATOR 分类(可选,用于面板鉴权与
    解锁付费 provider;留空时网关仍以 keyless 免费模型工作——README 明确全新安装零配置
    ``auto`` 立即可用)。

    关键差异(实测):
    - keyless ``auto`` combo **仅支持流式响应**(``stream:false`` 会返回 503),故本 provider
      强制 ``stream:true`` 并解析 SSE;
    - 无 master key 时不发送 ``Authorization`` 头(keyless 直连),绝不因无 key 抛错。
    """

    BASE_URL = "http://omniroute:20128/v1"

    def __init__(self, api_key: str | None = None, base_url: str | None = None) -> None:
        self._api_key = api_key or settings.omniroute_api_key
        self._base_url = base_url or settings.omniroute_base_url or self.BASE_URL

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
        """流式调用 OmniRoute(auto combo 仅支持流式),解析 SSE 聚合为单次响应。"""
        url = f"{self._base_url.rstrip('/')}/chat/completions"
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "stream": True,  # keyless auto combo 仅支持流式(stream:false → 503)
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if response_format is not None:
            payload["response_format"] = response_format
        for k, v in kwargs.items():
            payload.setdefault(k, v)

        headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}
        # master key 可选:无 key 时 keyless 直连(不发送 Authorization 头)
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        start = time.perf_counter()
        content_parts: list[str] = []
        model_used = model
        raw_usage: dict[str, Any] = {}
        last_chunk: dict[str, Any] = {}
        # 网关侧诊断(响应头):用于判定「静默失败」与日志
        gw_provider = ""
        gw_model = ""
        try:
            async with httpx.AsyncClient(timeout=_LLM_TIMEOUT) as client:
                async with client.stream("POST", url, json=payload, headers=headers) as resp:
                    if resp.status_code >= 400:
                        body = await resp.aread()
                        raise RuntimeError(
                            f"OmniRoute LLM 调用失败 HTTP {resp.status_code}: "
                            f"{body.decode(errors='replace')[:500]}"
                        )
                    # 网关在响应头暴露路由结果(provider/model/tokens),即便流式也能拿到
                    gw_provider = resp.headers.get("x-omniroute-provider", "") or ""
                    gw_model = resp.headers.get("x-omniroute-model", "") or ""
                    if gw_model:
                        model_used = gw_model
                    async for line in resp.aiter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data)
                        except (json.JSONDecodeError, ValueError):
                            continue
                        last_chunk = chunk
                        if chunk.get("model"):
                            model_used = chunk["model"]
                        u = chunk.get("usage")
                        if u:
                            raw_usage = u
                        choices = chunk.get("choices") or []
                        if choices:
                            delta = choices[0].get("delta", {}) or {}
                            piece = delta.get("content")
                            if piece:
                                content_parts.append(piece)
        except httpx.HTTPError as exc:
            raise RuntimeError(f"OmniRoute LLM 调用网络异常: {exc}") from exc
        latency_ms = int((time.perf_counter() - start) * 1000)

        content = "".join(content_parts)
        usage = {
            "prompt_tokens": int(raw_usage.get("prompt_tokens", 0)),
            "completion_tokens": int(raw_usage.get("completion_tokens", 0)),
            "total_tokens": int(
                raw_usage.get("total_tokens")
                or (
                    int(raw_usage.get("prompt_tokens", 0))
                    + int(raw_usage.get("completion_tokens", 0))
                )
            ),
        }
        # 静默失败检测:网关返回 200 + [DONE] 但 0 token / 空内容。
        # 实测 keyless ``auto`` combo 在上游 provider(如 aug)不可用时,
        # 网关会直接以 [DONE] 结束流且 tokens_out=0 —— 既不报错也不产出。
        # 此时必须抛错,让 ModelRouter._call_aux 降级到下一个免费 provider,
        # 否则调用方会拿到空响应误以为成功。
        if not content and usage["total_tokens"] == 0:
            raise RuntimeError(
                f"OmniRoute 静默失败:网关 200 但 0 token(provider={gw_provider or '?'}, "
                f"model={gw_model or model}, combo={model})。"
                f"keyless 上游不可用,请配置 master key 或切换免费 provider。"
            )
        return LLMResponse(
            content=content,
            model=model_used,
            usage=usage,
            latency_ms=latency_ms,
            raw=last_chunk,
        )


class CustomLLMProvider(LLMProvider):
    """自定义模型端点(用户接入任意 OpenAI 兼容或 Claude 接口的模型服务)。

    支持两种接口类型(SC-5):
    - ``openai``:OpenAI 兼容 Chat Completions(base_url + /chat/completions),
      适用于 DeepSeek / 通义 / 智谱 / SiliconFlow / OpenRouter / 本地 Ollama/vLLM 等;
    - ``claude``:Anthropic 原生 Messages API(base_url + /messages),
      适用于 Claude 兼容端点。

    端点、密钥、模型名、接口类型均由 settings(KeyStore 同步)可配置,
    供用户在管理端「系统配置」页接入任意大模型服务。
    """

    def __init__(
        self,
        base_url: str,
        api_key: str,
        interface: str = "openai",
        name: str = "Custom",
    ) -> None:
        self._base_url = base_url
        self._api_key = api_key
        # 归一化接口类型:非 claude 一律按 openai 兼容处理
        self._interface = "claude" if (interface or "").lower() == "claude" else "openai"
        self._name = name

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
        if self._interface == "claude":
            # Claude 接口不支持 response_format,忽略
            return await self._claude_messages_chat(
                base_url=self._base_url,
                api_key=self._api_key,
                provider_name=self._name,
                messages=messages,
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
                **kwargs,
            )
        # OpenAI 兼容接口
        return await self._openai_compat_chat(
            base_url=self._base_url,
            api_key=self._api_key,
            provider_name=self._name,
            messages=messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=response_format,
            **kwargs,
        )


# ---------------- 工厂:按模型名路由 ----------------


# 模型名前缀 -> Provider 类
# 注意:OmniRoute combo 模型名以 "auto" / "auto/fast" 等开头,需在前缀表中显式声明,
# 否则会被默认回退到 DeepSeek。其余免费 provider 按 provider 名前缀路由。
_PROVIDER_BY_PREFIX: dict[str, type[LLMProvider]] = {
    "deepseek": DeepSeekProvider,
    "qwen": QwenProvider,
    "glm": ZhipuProvider,
    "gpt": OpenAIProvider,
    "o1": OpenAIProvider,
    "o3": OpenAIProvider,
    "claude": ClaudeProvider,
    # ---- 免费模型 provider(2026-07-24 集成)----
    "auto": OmniRouteProvider,  # OmniRoute combo: auto / auto/fast / auto/cheap / auto/coding
    "omniroute": OmniRouteProvider,
    "groq": GroqProvider,
    "cerebras": CerebrasProvider,
    "samba": SambaNovaProvider,
    "mistral": MistralProvider,
    "llm7": LLM7Provider,
    "cf-ai": CloudflareAIProvider,
    "cloudflare": CloudflareAIProvider,
}


def get_provider(model_name: str) -> LLMProvider:
    """根据模型名前缀返回对应的 LLMProvider 实例。

    匹配规则:取模型名小写,按 ``deepseek / qwen / glm / gpt / claude /
    auto(OmniRoute) / groq / cerebras / samba / mistral / llm7 / cloudflare`` 等前缀路由;
    未匹配时默认回退到 DeepSeek(主模型)。

    Args:
        model_name: 模型名,如 ``deepseek-v4-flash`` / ``qwen-max`` / ``glm-4`` /
            ``gpt-4o`` / ``claude-3-5-sonnet`` / ``auto``(OmniRoute)/
            ``llama-3.1-8b-instant``(Groq,无前缀匹配时回退 DeepSeek)。

    Returns:
        对应的 ``LLMProvider`` 实例。
    """
    name = (model_name or "").lower().strip()
    for prefix, provider_cls in _PROVIDER_BY_PREFIX.items():
        if name.startswith(prefix):
            return provider_cls()
    # 默认回退 DeepSeek(项目主模型)
    logger.debug("模型 %s 未匹配到前缀,回退到 DeepSeekProvider", model_name)
    return DeepSeekProvider()


def extract_json(content: str) -> Any:
    """从 LLM 输出中提取 JSON 对象(容错解析)。

    模型可能将 JSON 包裹在 ```json ... ``` 代码块或附加说明文字中,
    本函数尽力提取首个合法 JSON 对象 / 数组。解析失败抛 ``ValueError``。
    """
    text = content.strip()
    # 去除 markdown 代码块围栏
    if text.startswith("```"):
        # 去掉首行围栏(可能带 json 标记)
        lines = text.splitlines()
        if lines:
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    # 直接尝试整体解析
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # 回退:截取首个 {...} 或 [...] 块
    for open_ch, close_ch in (("{", "}"), ("[", "]")):
        start = text.find(open_ch)
        end = text.rfind(close_ch)
        if start != -1 and end != -1 and end > start:
            fragment = text[start : end + 1]
            try:
                return json.loads(fragment)
            except json.JSONDecodeError:
                continue
    raise ValueError(f"无法从 LLM 输出中解析 JSON: {content[:300]}")


__all__ = [
    "LLMResponse",
    "LLMProvider",
    "DeepSeekProvider",
    "QwenProvider",
    "ZhipuProvider",
    "OpenAIProvider",
    "ClaudeProvider",
    "CustomLLMProvider",
    # 免费模型 provider(2026-07-24 集成)
    "GroqProvider",
    "CerebrasProvider",
    "SambaNovaProvider",
    "MistralProvider",
    "LLM7Provider",
    "CloudflareAIProvider",
    "OmniRouteProvider",
    "get_provider",
    "extract_json",
]
