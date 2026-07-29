"""语义缓存(Redis 后端,精确 hash 命中)。

缓存 ``CORE_DECISION`` / ``CORE_ANALYSIS`` 的 DeepSeek 响应,避免相同上下文
重复调用 DeepSeek,节省 token 配额。行情类决策时效性强,默认 TTL 1 小时,可配;
对实时性要求高的(trader / risk)由调用方不调用 ``get`` / ``set`` 实现禁用。

当前实现为**精确 hash 缓存**(``sha256(task_type + system + user)``)。
基于 Embedding 的语义相似缓存(用免费模型 ``AUX_EMBEDDING`` 算 prompt 向量,
余弦相似 >0.95 命中)作为 TODO,避免过度设计。

Redis 不可用时不阻断决策:``get`` 返回 None,``set`` 静默跳过。
"""

from __future__ import annotations

import hashlib
import json
import logging

from ai.agents.llm_provider import LLMResponse
from ai.agents.model_router import TaskType
from common.config import settings
from common.redis_client import get_redis

logger = logging.getLogger(__name__)

_CACHE_PREFIX = "semcache"
# 默认可缓存的任务类型(核心分析:分析师 / 辩论角色)
_CACHEABLE_DEFAULT = frozenset({TaskType.CORE_ANALYSIS})


def _build_key(task_type: TaskType, system_prompt: str, user_prompt: str) -> str:
    """构造缓存 key:``semcache:{task_type}:{sha256}``。"""
    raw = f"{task_type.value}\n{system_prompt}\n{user_prompt}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return f"{_CACHE_PREFIX}:{task_type.value}:{digest}"


class SemanticCache:
    """Redis 后端的语义缓存(精确 hash 命中)。

    缓存策略:
    - 仅缓存 ``CORE_ANALYSIS``(分析师 / 辩论);
    - ``CORE_DECISION``(trader / risk)默认不缓存,除非显式开启
      ``deepseek_cache_enabled``(实时性高,默认关);
    - 其他 ``AUX_*`` 不缓存。
    """

    def __init__(self) -> None:
        self._redis = get_redis()

    def _cacheable(self, task_type: TaskType) -> bool:
        if not settings.semantic_cache_enabled:
            return False
        if task_type in _CACHEABLE_DEFAULT:
            return True
        if task_type == TaskType.CORE_DECISION:
            # 核心决策(实时性高)默认不缓存,除非显式开启
            return bool(settings.deepseek_cache_enabled)
        return False

    async def get(
        self,
        task_type: TaskType,
        system_prompt: str,
        user_prompt: str,
        ttl: int | None = None,  # noqa: ARG002 - 读取时 ttl 不参与,保留以对齐接口
    ) -> LLMResponse | None:
        """命中返回缓存的 ``LLMResponse``,未命中 / 不可缓存返回 ``None``。"""
        if not self._cacheable(task_type):
            return None
        key = _build_key(task_type, system_prompt, user_prompt)
        try:
            raw = await self._redis.get(key)
        except Exception as exc:  # noqa: BLE001 - Redis 不可用不阻断决策
            logger.debug("[semcache] 读取缓存失败 key=%s: %s", key, exc)
            return None
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return None
        try:
            resp = LLMResponse(
                content=str(data.get("content", "")),
                model=str(data.get("model", "")),
                usage=dict(data.get("usage") or {}),
                latency_ms=int(data.get("latency_ms", 0)),
                raw=dict(data.get("raw") or {}),
            )
        except Exception:  # noqa: BLE001 - 缓存结构异常视为未命中
            return None
        logger.debug("[semcache] 命中缓存 key=%s", key)
        return resp

    async def set(
        self,
        task_type: TaskType,
        system_prompt: str,
        user_prompt: str,
        response: LLMResponse,
        ttl: int | None = None,
    ) -> None:
        """写缓存(不可缓存任务静默跳过)。"""
        if not self._cacheable(task_type):
            return
        key = _build_key(task_type, system_prompt, user_prompt)
        payload = {
            "content": response.content,
            "model": response.model,
            "usage": response.usage,
            "latency_ms": response.latency_ms,
            "raw": response.raw,
        }
        expire = ttl if ttl is not None else settings.semantic_cache_ttl_sec
        try:
            await self._redis.set(
                key, json.dumps(payload, ensure_ascii=False), ex=expire
            )
        except Exception as exc:  # noqa: BLE001 - Redis 不可用不阻断决策
            logger.debug("[semcache] 写缓存失败 key=%s: %s", key, exc)


# TODO: 基于 Embedding 的语义相似缓存——用免费模型(AUX_EMBEDDING)算 prompt 向量,
#       余弦相似 >0.95 命中。当前仅精确 hash 命中,避免过度设计。


__all__ = ["SemanticCache"]
