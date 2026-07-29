"""免费模型目录与网关管理路由。

挂载到 ``/api/v1/free-models`` 前缀:
- GET /                免费模型目录 + OmniRoute 网关可达性 + 预算汇总(任意认证用户可读)
- GET /gateway         仅返回 OmniRoute 网关状态(轻量探测)
- POST /{provider}/test  测试某 provider 连通性(复用 KeyStore.test_key,tenant_admin)
- PATCH /{provider}/enabled  切换 KeyStore enabled(触发热更新,tenant_admin)

鉴权:读取接口任意认证用户可访问;测试 / 启停需 tenant_admin 角色(与管理端一致)。
所有操作落审计日志(admin 路由风格)。

详见 ``.trae/documents/omniroute-free-models-integration.md``。
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from ai.agents.free_model_catalog import (
    estimate_free_budget,
    get_catalog_with_status,
    get_gateway_status,
)
from admin.key_store import KeyCategory, KeyStore
from common.config import settings
from common.models import Role, User
from saas.dependencies import get_current_tenant, require_role

logger = logging.getLogger(__name__)

free_models_router = APIRouter()


# ---------------- schemas ----------------


class GatewayStatus(BaseModel):
    """OmniRoute 网关探测结果。"""

    reachable: bool
    base_url: str
    models_count: int = 0
    latency_ms: int = 0
    error: str | None = None


class FreeModelItem(BaseModel):
    """目录单条(含实时启用状态 + 脱敏 Key)。"""

    provider: str
    category: str
    label: str
    base_url: str
    default_model: str
    free_tokens_per_month: int | None = None
    free_tier_desc: str = ""
    tos: str = "unknown"
    priority: int
    task_affinity: list[str] = Field(default_factory=list)
    rpm: int = 0
    tpm: int = 0
    keyless: bool = False
    apply_url: str = ""
    models: list[str] = Field(default_factory=list)
    featured: bool = False
    enabled: bool = False
    masked_key: str = ""


class FreeModelsResponse(BaseModel):
    """免费模型目录聚合响应。"""

    catalog: list[FreeModelItem]
    gateway: GatewayStatus
    budget: dict[str, Any]
    enabled_count: int


class EnabledPayload(BaseModel):
    """切换启用状态请求。"""

    enabled: bool


class TestResponse(BaseModel):
    """测试连通性响应。"""

    success: bool
    latency_ms: int = 0
    error: str | None = None


# ---------------- provider → KeyCategory 映射 ----------------

# 与 free_model_catalog.get_provider_enabled_state 一致,用于查 KeyStore 切换 enabled。
# 仅收录 7 个免费模型(OmniRoute 网关 + 6 直连免费 provider);CN 模型(Mimo/
# SiliconFlow/Kimi/Qwen/智谱/Agnes)已在「设置 → 模型配置」与「后台管理 → 系统配置」
# 页管理,此处不重复,避免 UI 堆叠(遵循项目硬约束:新功能优先并入既有页面)。
_PROVIDER_CATEGORY: dict[str, KeyCategory] = {
    "omniroute": KeyCategory.AGGREGATOR,
    "groq": KeyCategory.GLOBAL_MODEL,
    "cerebras": KeyCategory.GLOBAL_MODEL,
    "sambanova": KeyCategory.GLOBAL_MODEL,
    "mistral": KeyCategory.GLOBAL_MODEL,
    "llm7": KeyCategory.GLOBAL_MODEL,
    "cloudflare_ai": KeyCategory.GLOBAL_MODEL,
}


def _resolve_category(provider: str) -> KeyCategory:
    """解析 provider 对应的 KeyCategory,不支持时抛 404。"""
    category = _PROVIDER_CATEGORY.get(provider)
    if category is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"不支持的免费模型 provider: {provider}",
        )
    return category


def _resolve_key_field(provider: str) -> str:
    """provider 对应的 KeyStore 字段名(llm7 keyless 用 base_url,其余用 api_key)。"""
    return "base_url" if provider == "llm7" else "api_key"


# ---------------- 路由 ----------------


@free_models_router.get("", response_model=FreeModelsResponse)
async def list_free_models(
    user: User = Depends(get_current_tenant),
) -> FreeModelsResponse:
    """返回免费模型目录 + OmniRoute 网关状态 + 预算汇总。

    任意认证用户可读(展示用);启用状态与脱敏 Key 实时从 KeyStore 读取。
    """
    catalog_raw = get_catalog_with_status()
    catalog = [FreeModelItem(**item) for item in catalog_raw]
    gateway_raw = await get_gateway_status()
    gateway = GatewayStatus(**gateway_raw)
    budget = estimate_free_budget()
    enabled_count = sum(1 for c in catalog if c.enabled)
    return FreeModelsResponse(
        catalog=catalog,
        gateway=gateway,
        budget=budget,
        enabled_count=enabled_count,
    )


@free_models_router.get("/gateway", response_model=GatewayStatus)
async def get_gateway(
    user: User = Depends(get_current_tenant),
) -> GatewayStatus:
    """仅探测 OmniRoute 网关可达性(轻量,前端轮询用)。"""
    return GatewayStatus(**(await get_gateway_status()))


@free_models_router.post("/{provider}/test", response_model=TestResponse)
async def test_free_model(
    provider: str,
    user: User = Depends(require_role(Role.tenant_admin, Role.super_admin)),
) -> TestResponse:
    """测试某免费 provider 连通性。

    需要 tenant_admin / super_admin 角色。
    - omniroute(keyless):直接发起一次真实 ``auto`` 聊天调用验证全链路(无需 master key)。
    - 其余 provider:复用 KeyStore.test_key;测试前若未配置 Key 则返回明确错误。
    """
    if provider == "omniroute":
        from ai.agents.llm_provider import OmniRouteProvider

        prov = OmniRouteProvider()
        try:
            resp = await prov.chat(
                messages=[{"role": "user", "content": "ping"}],
                model=settings.omniroute_model or "auto",
                temperature=0.1,
                max_tokens=8,
            )
            return TestResponse(
                success=True,
                latency_ms=resp.latency_ms,
                error=None,
            )
        except Exception as exc:  # noqa: BLE001 - 测试失败返回错误信息,不抛 500
            return TestResponse(success=False, latency_ms=0, error=str(exc)[:300])

    category = _resolve_category(provider)
    field = _resolve_key_field(provider)
    store = KeyStore.get_instance()
    entry = store.get_key(category, provider, field)
    if entry is None or not entry.encrypted_value:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"provider {provider} 的 {field} 未配置,请先在管理端密钥仓库填写",
        )
    result = await store.test_key(category, provider, field)
    return TestResponse(
        success=bool(result.get("success")),
        latency_ms=int(result.get("latency_ms", 0)),
        error=result.get("error"),
    )


@free_models_router.patch("/{provider}/enabled", response_model=FreeModelItem)
async def set_free_model_enabled(
    provider: str,
    payload: EnabledPayload,
    user: User = Depends(require_role(Role.tenant_admin, Role.super_admin)),
) -> FreeModelItem:
    """切换某免费 provider 的启用状态(触发 KeyStore 热更新 → ModelRouter 重载)。

    需要 tenant_admin / super_admin 角色。
    - omniroute(keyless 网关):切换 ``settings.omniroute_enabled`` 运行时标志
      (master key 可选,不影响 keyless 路由;默认 True 一键开箱即用)。
    - 其余 provider:切换 api_key(或 llm7 的 base_url)条目的 enabled 标志;
      若 Key 未配置则返回 400(无法启用空 Key)。
    """
    from ai.agents.free_model_catalog import get_catalog_entry, get_provider_enabled_state

    base = get_catalog_entry(provider)
    if base is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"provider {provider} 不在免费模型目录",
        )

    if provider == "omniroute":
        # keyless 网关:切换运行时启用标志(无需 master key)
        settings.omniroute_enabled = bool(payload.enabled)
        enabled, masked_key = get_provider_enabled_state(provider)
        return FreeModelItem(**{**base, "enabled": enabled, "masked_key": masked_key})

    category = _resolve_category(provider)
    field = _resolve_key_field(provider)
    store = KeyStore.get_instance()
    entry = store.get_key(category, provider, field)

    if entry is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"provider {provider} 的 {field} 不存在于 KeyStore",
        )

    if payload.enabled and not entry.encrypted_value:
        # 启用前校验凭证已配置(llm7 keyless 亦需 base_url 非空,默认已配置)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"provider {provider} 的 {field} 未配置,无法启用",
        )

    updated = store.set_enabled(category, provider, field, payload.enabled)
    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"切换 {provider} 启用状态失败",
        )

    return FreeModelItem(
        **{
            **base,
            "enabled": bool(updated.enabled and updated.encrypted_value),
            "masked_key": updated.masked_value(),
        }
    )


__all__ = ["free_models_router"]
