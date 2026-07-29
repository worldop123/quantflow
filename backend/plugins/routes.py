"""插件管理路由:列表 / 详情 / 热重载 / 启用 / 禁用 / 热加载 / 类型 / 注册表。

路由前缀 ``/api/v1/plugins``(由 ``main.py`` 挂载):
- GET  /                  列出全部已注册插件(含未加载,?type= 过滤 + 分页)
- GET  /types             列出全部插件类型(12 类)
- GET  /registry          插件注册表(市场浏览,?type= / ?q= 搜索)
- GET  /{name}            插件详情
- POST /reload            热加载插件(指定 .py 文件路径,无需重启服务)
- POST /{name}/reload     热重载(先卸载再重新加载,仅 tenant_admin)
- POST /{name}/enable     启用(等价于 reload 加载,仅 tenant_admin)
- POST /{name}/disable    禁用(等价于 unload 卸载,仅 tenant_admin)
- DELETE /{name}          卸载(hot_unload,清理注册 + 停止 worker,仅 tenant_admin)

路由顺序注意:``/types`` / ``/registry`` / ``/reload`` 必须在 ``/{name}`` 之前
声明,否则会被 ``{name}`` 路径参数捕获。

说明:``PluginManager`` 无原生 enable/disable 开关,此处以 reload/unload 语义
近似实现——enable=加载(或重新加载),disable=卸载(stop + 移除实例)。插件元数据
``PluginMetadata`` 不可变,故 enabled 字段由"是否已加载实例"推导,而非持久标志。

所有路由需 JWT 鉴权 + 租户上下文;reload/enable/disable/delete 为管理操作,仅 tenant_admin。
"""

from __future__ import annotations

import io
import logging
import uuid
import zipfile
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from common.db import get_db
from common.models import (
    PluginSubmission,
    PluginSubmissionStatus,
    Role,
    TenantPluginInstallation,
    User,
)
from plugins.base import PluginBase, PluginMetadata
from plugins.manager import PluginManager, get_plugin_manager
from plugins.registry import get_registry
from saas.dependencies import require_role

logger = logging.getLogger(__name__)

plugins_router = APIRouter()


# ---------------- 响应模型 ----------------


class PluginRead(BaseModel):
    """插件信息(元数据 + 运行态 + 加载错误 + 租户安装态)。"""

    name: str
    type: str
    version: str
    description: str = ""
    author: str = ""
    dependencies: list[str] = Field(default_factory=list)
    config_schema: dict[str, Any] = Field(default_factory=dict)
    # SD-4:前端 UI 扩展点插槽(仅 ui_component 类型插件非空)
    ui_slots: list[str] = Field(default_factory=list)
    # running / stopped / error / pending / initializing / not_loaded
    state: str
    # 是否已加载为共享实例(便于前端区分"已启用"与"仅注册")
    enabled: bool
    # 加载失败时的错误信息(无错误为 None)
    error: str | None = None
    # QF-P0-2:当前租户是否已安装(从 TenantPluginInstallation 合并)
    installed: bool = False
    # QF-P0-2:当前租户保存的运行配置(从 TenantPluginInstallation 合并)
    config: dict[str, Any] = Field(default_factory=dict)
    # ASO-4.1:租户当前安装的版本(从 TenantPluginInstallation.version 合并);
    # 为 None 表示未指定版本(回退到元数据 version,即上面字段)。
    installed_version: str | None = None


class PluginActionResponse(BaseModel):
    """reload / enable / disable / delete 操作结果。"""

    name: str
    state: str
    enabled: bool
    success: bool
    error: str | None = None


class PluginListResponse(BaseModel):
    """插件列表(分页)。"""

    items: list[PluginRead]
    total: int
    page: int
    page_size: int


class PluginTypeResponse(BaseModel):
    """插件类型列表。"""

    types: list[str]
    count: int


class PluginRegistryItem(BaseModel):
    """注册表项(元数据 + 来源 + 租户安装态)。"""

    name: str
    type: str
    version: str
    description: str = ""
    author: str = ""
    dependencies: list[str] = Field(default_factory=list)
    config_schema: dict[str, Any] = Field(default_factory=dict)
    # SD-4:前端 UI 扩展点插槽
    ui_slots: list[str] = Field(default_factory=list)
    source: str = ""  # builtin / entry_point / hot_reload
    # QF-P0-2:当前租户的安装态(从 TenantPluginInstallation 合并)
    installed: bool = False
    enabled: bool = False
    config: dict[str, Any] = Field(default_factory=dict)


class PluginRegistryResponse(BaseModel):
    """注册表浏览响应(分页)。"""

    items: list[PluginRegistryItem]
    total: int
    page: int
    page_size: int


class HotReloadRequest(BaseModel):
    """热加载请求(指定 .py 文件路径)。"""

    plugin_path: str = Field(..., description="插件文件路径(.py),相对 CWD 或绝对路径")
    config: dict[str, Any] = Field(default_factory=dict, description="注入配置")


class HotReloadResponse(BaseModel):
    """热加载响应。"""

    success: bool
    plugin_id: str | None = None
    error: str | None = None


# ---------------- QF-P0-2:租户级插件安装/启用/配置(持久化) ----------------


class InstallRequest(BaseModel):
    """安装插件请求(携带初始配置 + 可选版本,ASO-4.1)。"""

    config: dict[str, Any] = Field(default_factory=dict)
    # ASO-4.1:指定要安装的已发布版本号;不传则安装 PluginManager 当前加载的实例版本。
    version: str | None = Field(
        default=None,
        description="要安装的已发布版本号(对应 PluginSubmission.version);不传则用当前加载版本。",
    )


class EnabledRequest(BaseModel):
    """启用/禁用插件请求。"""

    enabled: bool


class ConfigUpdateRequest(BaseModel):
    """更新插件配置请求。"""

    config: dict[str, Any] = Field(default_factory=dict)


class InstallationRead(BaseModel):
    """租户插件安装记录(持久化状态 + 运行态)。

    前端 ``InstalledPlugin`` 契约对应:plugin_name/enabled/config/version 为持久化字段,
    installed/state/error 为运行态派生(来自 PluginManager 实例)。
    """

    plugin_name: str
    enabled: bool
    config: dict[str, Any] = Field(default_factory=dict)
    # ASO-4.1:租户当前安装的插件版本(可能为 None,表示未指定版本)
    version: str | None = None
    # 是否已加载为运行实例
    installed: bool
    # running/stopped/error/not_loaded
    state: str
    error: str | None = None


# ---------------- 辅助 ----------------


def _meta_to_dict(meta: PluginMetadata) -> dict[str, Any]:
    """PluginMetadata dataclass -> dict(便于字段读取)。"""
    return {
        "name": meta.name,
        "type": meta.type.value if hasattr(meta.type, "value") else str(meta.type),
        "version": meta.version,
        "description": meta.description,
        "author": meta.author,
        "dependencies": list(meta.dependencies),
        "config_schema": dict(meta.config_schema or {}),
        "ui_slots": list(meta.ui_slots or []),
    }


def _plugin_to_read(
    manager: PluginManager,
    name: str,
    meta: PluginMetadata | None,
    installation: TenantPluginInstallation | None = None,
) -> PluginRead:
    """根据插件名 + 元数据(可能来自类或实例)+ 租户安装记录组装 PluginRead。

    QF-P0-2:若传入 installation,合并 installed=True 与 config(租户保存的配置)。
    """
    instance = manager.get_plugin(name)
    if meta is None and instance is not None:
        meta = instance.metadata
    if meta is None:
        # 元数据缺失(理论上不会,register 时已校验),给出兜底
        return PluginRead(
            name=name,
            type="unknown",
            version="0.0.0",
            state="error",
            enabled=False,
            error="元数据缺失",
        )

    base = _meta_to_dict(meta)
    if instance is not None:
        state = instance.state.value if hasattr(instance.state, "value") else str(instance.state)
        running = True
    else:
        # 未加载:若曾加载失败,展示 error 态;否则标记 not_loaded
        err = manager.load_error(name)
        state = "error" if err else "not_loaded"
        running = False
    # QF-P0-2:enabled 语义对齐前端"用户启用偏好":
    # - 有安装记录:取 installation.enabled(用户是否启用,跨重启持久化)
    # - 无安装记录:回退到"是否已加载运行实例"(系统默认加载的内置插件)
    if installation is not None:
        enabled = installation.enabled
    else:
        enabled = running
    return PluginRead(
        name=base["name"],
        type=base["type"],
        version=base["version"],
        description=base["description"],
        author=base["author"],
        dependencies=base["dependencies"],
        config_schema=base["config_schema"],
        ui_slots=base["ui_slots"],
        state=state,
        enabled=enabled,
        error=manager.load_error(name),
        installed=installation is not None,
        config=dict(installation.config or {}) if installation is not None else {},
        # ASO-4.1:租户当前安装的版本(可能为 None,前端据此显示"已安装 vX.Y.Z")
        installed_version=installation.version if installation is not None else None,
    )


def _get_meta_by_name(manager: PluginManager, name: str) -> PluginMetadata | None:
    """按名取元数据:优先已加载实例,其次已注册类。"""
    instance = manager.get_plugin(name)
    if instance is not None:
        return instance.metadata
    cls = manager.get_plugin_class(name)
    if cls is None:
        return None
    meta = getattr(cls, "metadata", None)
    return meta if isinstance(meta, PluginMetadata) else None


def _not_found(name: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=f"插件不存在: {name}",
    )


def _meta_to_registry_item(
    meta: PluginMetadata, source: str = ""
) -> PluginRegistryItem:
    """PluginMetadata -> PluginRegistryItem。"""
    base = _meta_to_dict(meta)
    return PluginRegistryItem(
        name=base["name"],
        type=base["type"],
        version=base["version"],
        description=base["description"],
        author=base["author"],
        dependencies=base["dependencies"],
        config_schema=base["config_schema"],
        ui_slots=base["ui_slots"],
        source=source,
    )


def _installation_to_read(
    manager: PluginManager, inst: TenantPluginInstallation
) -> InstallationRead:
    """将持久化安装记录 + 运行态实例组装为 InstallationRead。

    持久化字段(plugin_name/enabled/config/version)取自 DB 记录,
    运行态字段(installed/state/error)取自 PluginManager 实例表。
    """
    instance = manager.get_plugin(inst.plugin_name)
    if instance is not None:
        state = (
            instance.state.value
            if hasattr(instance.state, "value")
            else str(instance.state)
        )
        installed = True
    else:
        err = manager.load_error(inst.plugin_name)
        state = "error" if err else "not_loaded"
        installed = False
    # ASO-4.1:优先返回持久化的 version;若为空且实例已加载,回退到实例元数据版本
    version = inst.version
    if not version and instance is not None:
        try:
            version = instance.metadata.version
        except Exception:  # noqa: BLE001 - 元数据访问兜底
            version = None
    return InstallationRead(
        plugin_name=inst.plugin_name,
        enabled=inst.enabled,
        config=dict(inst.config or {}),
        version=version,
        installed=installed,
        state=state,
        error=manager.load_error(inst.plugin_name),
    )


async def _load_tenant_install_map(
    session: AsyncSession, tenant_id: uuid.UUID
) -> dict[str, TenantPluginInstallation]:
    """加载当前租户的全部插件安装记录,按 plugin_name 索引。

    QF-P0-2:供 list_plugins / browse_registry / get_plugin 合并安装态,
    使前端市场页与已安装页能区分"已安装"与"仅注册"。
    """
    q = select(TenantPluginInstallation).where(
        TenantPluginInstallation.tenant_id == tenant_id
    )
    rows = (await session.execute(q)).scalars().all()
    return {r.plugin_name: r for r in rows}


# ---------------- 路由 ----------------
# 注意:/types / /registry / /reload 必须在 /{name} 之前声明,
# 否则会被 /{name} 路径参数捕获(name="types" / "registry" / "reload")。


@plugins_router.get("/types", response_model=PluginTypeResponse)
async def list_plugin_types(
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)
    ),
) -> PluginTypeResponse:
    """列出全部插件类型(12 类,按 PluginType 枚举顺序)。"""
    registry = get_registry()
    types = registry.list_types()
    return PluginTypeResponse(types=types, count=len(types))


@plugins_router.get("/registry", response_model=PluginRegistryResponse)
async def browse_registry(
    type: str | None = Query(None, description="按类型过滤(如 connector / strategy)"),
    q: str | None = Query(None, description="搜索关键词(匹配 name / description / author)"),
    page: int = Query(1, ge=1, description="页码(从 1 起)"),
    page_size: int = Query(50, ge=1, le=500, description="每页数量"),
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)
    ),
    session: AsyncSession = Depends(get_db),
) -> PluginRegistryResponse:
    """插件注册表浏览(市场):支持按类型过滤、关键词搜索、分页。

    数据源:``PluginRegistry`` 收集的全部插件元数据(含内置 + entry_points + 热加载)。
    QF-P0-2:合并当前租户的安装态(installed/enabled/config),供前端市场页展示。
    """
    registry = get_registry()
    if q:
        metas = registry.search_plugins(q)
    else:
        metas = registry.list_plugins(type)
    total = len(metas)
    start = (page - 1) * page_size
    end = start + page_size
    paged = metas[start:end]
    # 合并当前租户的安装记录
    install_map = await _load_tenant_install_map(session, user.tenant_id)
    items: list[PluginRegistryItem] = []
    for m in paged:
        item = _meta_to_registry_item(m, registry.get_source(m.name) or "")
        inst = install_map.get(m.name)
        if inst is not None:
            item.installed = True
            item.enabled = inst.enabled
            item.config = dict(inst.config or {})
        items.append(item)
    return PluginRegistryResponse(
        items=items, total=total, page=page, page_size=page_size
    )


@plugins_router.post("/reload", response_model=HotReloadResponse)
async def hot_reload_plugin(
    payload: HotReloadRequest,
    user: User = Depends(require_role(Role.tenant_admin)),
) -> HotReloadResponse:
    """热加载插件(从指定 .py 文件路径动态导入并加载,无需重启服务)。

    需 tenant_admin。文件路径不存在 / 非插件文件 / 初始化失败时返回 success=False,
    不抛异常(隔离降级,不影响核心系统)。
    """
    manager = get_plugin_manager()
    try:
        plugin_id = await manager.hot_reload(payload.plugin_path, payload.config or None)
    except Exception as exc:  # noqa: BLE001 - 隔离
        logger.exception("热加载 %s 异常: %s", payload.plugin_path, exc)
        return HotReloadResponse(success=False, plugin_id=None, error=str(exc))
    if plugin_id is None:
        err = manager.load_error(payload.plugin_path) or "热加载失败(详见服务日志)"
        return HotReloadResponse(success=False, plugin_id=None, error=err)
    # 同步登记到 registry(便于市场浏览)
    meta = _get_meta_by_name(manager, plugin_id)
    if meta is not None:
        registry = get_registry()
        registry.register_metadata(meta, source="hot_reload")
    return HotReloadResponse(success=True, plugin_id=plugin_id, error=None)


@plugins_router.get("", response_model=PluginListResponse)
async def list_plugins(
    type: str | None = Query(None, description="按类型过滤(如 connector / strategy)"),
    page: int = Query(1, ge=1, description="页码(从 1 起)"),
    page_size: int = Query(50, ge=1, le=500, description="每页数量"),
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)
    ),
    session: AsyncSession = Depends(get_db),
) -> PluginListResponse:
    """列出全部已注册插件(含已加载与未加载),支持按类型过滤与分页。

    遍历 ``list_registered()``(已注册类名集合),逐个组装元信息 + 运行态。
    QF-P0-2:合并当前租户的安装态(installed/config),供前端"我的插件"展示。
    """
    manager = get_plugin_manager()
    names = manager.list_registered()
    install_map = await _load_tenant_install_map(session, user.tenant_id)
    # 组装列表
    reads: list[PluginRead] = [
        _plugin_to_read(
            manager,
            n,
            _get_meta_by_name(manager, n),
            install_map.get(n),
        )
        for n in names
    ]
    # 类型过滤
    if type is not None:
        reads = [r for r in reads if r.type == type]
    total = len(reads)
    start = (page - 1) * page_size
    end = start + page_size
    paged = reads[start:end]
    return PluginListResponse(items=paged, total=total, page=page, page_size=page_size)


# ---------------- 类型化清单:strategy / connector / ai_engine ----------------
# 前端"创建交易员"等表单需要分类的插件清单(含 category / default_params /
# trade_types / llm_models 等类型化字段),而非通用 PluginRead。这三个端点在
# ``/{name}`` 路径参数路由之前声明,避免被捕获。


def _strategy_default_params(config_schema: dict[str, Any]) -> dict[str, Any]:
    """从 config_schema 的 properties.default 动态派生默认参数。"""
    props = (config_schema or {}).get("properties", {}) if isinstance(config_schema, dict) else {}
    defaults: dict[str, Any] = {}
    for key, spec in props.items():
        if isinstance(spec, dict) and "default" in spec:
            defaults[key] = spec["default"]
    return defaults


@plugins_router.get("/strategies", response_model=list[dict[str, Any]])
async def list_strategy_plugins(
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)
    ),
) -> list[dict[str, Any]]:
    """策略插件清单(类型化 manifest,2026-07-25 增强展示字段)。

    返回每个 strategy 类型插件的:
    - ``id`` / ``name``:技术 id(如 ``grid_strategy``),前后端契约键。
    - ``display_name``:中文展示名(如"网格策略"),前端下拉优先显示此字段,空则回退 name。
    - ``display_name_en``:英文展示名(如"Grid"),供英文 locale。
    - ``category``:策略分类(从 metadata.category 读,非 config_schema),空则"通用"。
    - ``description`` / ``version`` / ``config_schema`` / ``default_params``。

    2026-07-25 修复:此前 category 误从 config_schema 读取(始终为空→回退"通用"),
    且 name 返回技术 id 导致前端显示"grid_strategy·通用"。现从 metadata 读取
    display_name / display_name_en / category 三个展示字段。
    """
    _ = user
    try:
        manager = get_plugin_manager()
        out: list[dict[str, Any]] = []
        for name in manager.list_registered():
            meta = _get_meta_by_name(manager, name)
            if meta is None:
                continue
            mtype = meta.type.value if hasattr(meta.type, "value") else str(meta.type)
            if mtype != "strategy":
                continue
            config_schema = dict(meta.config_schema or {})
            # 展示字段从 metadata 读(2026-07-25 修复),空则回退
            display_name = getattr(meta, "display_name", "") or meta.name
            display_name_en = getattr(meta, "display_name_en", "") or ""
            category = getattr(meta, "category", "") or "通用"
            out.append({
                "id": meta.name,
                "name": meta.name,
                "display_name": display_name,
                "display_name_en": display_name_en,
                "description": meta.description,
                "version": meta.version,
                "category": category,
                "config_schema": config_schema,
                "default_params": _strategy_default_params(config_schema),
            })
        return out
    except Exception as exc:  # noqa: BLE001 - 隔离降级,避免 500 阻断表单初始化
        logger.exception("list_strategy_plugins 失败: %s", exc)
        return []


@plugins_router.get("/connectors", response_model=list[dict[str, Any]])
async def list_connector_plugins(
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)
    ),
) -> list[dict[str, Any]]:
    """交易所连接器清单(类型化,来自 exchange_matrix 真实能力)。

    返回每个交易所的 ``id / name / trade_types / testnet_supported``,
    非硬编码空值。2026-07-25 加 try-except 防御:exchange_matrix 导入失败时
    返回空数组(而非 500),让前端回退到内置 FALLBACK_CONNECTORS。
    """
    _ = user
    try:
        from execution.exchange_matrix import EXCHANGE_MATRIX

        out: list[dict[str, Any]] = []
        for eid, cap in EXCHANGE_MATRIX.items():
            trade_types: list[str] = []
            if cap.spot_supported:
                trade_types.append("spot")
            if cap.futures_supported:
                trade_types.append("futures")
            if cap.options_supported:
                trade_types.append("options")
            out.append({
                "id": eid,
                "name": cap.name,
                "description": f"{cap.name} 现货/合约/期权连接器",
                "trade_types": trade_types,
                "symbols": [],
                "testnet_supported": any([
                    cap.testnet_spot, cap.testnet_futures, cap.testnet_options,
                ]),
            })
        return out
    except Exception as exc:  # noqa: BLE001 - 隔离降级
        logger.exception("list_connector_plugins 失败: %s", exc)
        return []


# ---- AI 引擎模型展示名映射(2026-07-25)----
# 模型 id → (中文名, 英文名, 用途列表);用途列表决定该模型出现在哪些选择器。
# 用途键:decision(决策,要求低延迟) / analysis(分析,要求深度推理) / evolution(策略进化,要求长上下文+推理)
_AI_MODEL_DISPLAY: dict[str, tuple[str, str, list[str]]] = {
    # DeepSeek V4 系列
    "deepseek-v4-flash": ("DeepSeek V4 Flash", "DeepSeek V4 Flash", ["decision", "analysis", "evolution"]),
    "deepseek-v4-pro": ("DeepSeek V4 Pro", "DeepSeek V4 Pro", ["analysis", "evolution"]),
    # DeepSeek 旧别名(向后兼容,若 settings 仍配旧 id)
    "deepseek-chat": ("DeepSeek Chat (V3)", "DeepSeek Chat", ["decision", "analysis"]),
    "deepseek-reasoner": ("DeepSeek Reasoner (R1)", "DeepSeek Reasoner", ["analysis", "evolution"]),
}


def _model_display_name(model_id: str) -> tuple[str, str]:
    """模型 id → (中文名, 英文名);未在映射中的 id 原样返回(用户自定义模型)。"""
    entry = _AI_MODEL_DISPLAY.get(model_id)
    if entry is not None:
        return entry[0], entry[1]
    return model_id, model_id


def _model_usages(model_id: str) -> list[str]:
    """模型 id → 适用用途列表;未在映射中默认全用途(用户自定义模型不限制)。"""
    entry = _AI_MODEL_DISPLAY.get(model_id)
    if entry is not None:
        return entry[2]
    return ["decision", "analysis", "evolution"]


def _build_model_entry(model_id: str, usage: str) -> dict[str, Any]:
    """构造单个模型条目(含展示名 + 用途标签 + 描述)。"""
    zh, en = _model_display_name(model_id)
    usage_label = {"decision": "决策", "analysis": "分析", "evolution": "策略进化"}.get(usage, usage)
    return {
        "id": model_id,
        "name": zh,
        "name_en": en,
        "usage": usage,
        "usage_label": usage_label,
        "description": f"{zh} · {usage_label}用途",
    }


@plugins_router.get("/ai-engines", response_model=list[dict[str, Any]])
async def list_ai_engine_plugins(
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)
    ),
) -> list[dict[str, Any]]:
    """AI 引擎清单(2026-07-25 重构:按用途 decision/analysis/evolution 分组返回模型)。

    返回结构(每个引擎):
    - ``id`` / ``name`` / ``description``:引擎信息。
    - ``llm_models``:扁平模型 id 列表(向后兼容旧前端)。
    - ``models_by_usage``:按用途分组的模型清单,供前端渲染三个独立选择器:
        {
          "decision":  [{id, name, name_en, usage, usage_label, description}, ...],
          "analysis":  [...],
          "evolution": [...],
        }
    用途说明:
    - decision(决策):要求低延迟,推荐 Flash 类模型;Pro 也可用。
    - analysis(分析):要求深度推理,推荐 Pro/Reasoner 类模型。
    - evolution(策略进化):要求长上下文 + 推理,推荐 Pro/Reasoner 类模型。

    2026-07-25 修复:此前仅返回扁平 llm_models,前端只能选单一模型且标签为
    "LLM 模型"看不懂;现按用途分组,前端渲染"决策模型/分析模型/策略进化模型"三选器。
    """
    _ = user
    try:
        from common.config import settings

        engines: list[dict[str, Any]] = []

        # ---- DeepSeek(默认引擎,Flash 决策 + Pro 分析/进化)----
        deepseek_models: list[str] = []
        if settings.deepseek_api_key:
            flash = settings.deepseek_flash_model
            pro = settings.deepseek_pro_model
            # 去重保序
            seen: set[str] = set()
            for m in [flash, pro]:
                if m and m not in seen:
                    deepseek_models.append(m)
                    seen.add(m)

        # 按 usage 分组构造模型清单
        ds_by_usage: dict[str, list[dict[str, Any]]] = {
            "decision": [], "analysis": [], "evolution": [],
        }
        for mid in deepseek_models:
            for usage in _model_usages(mid):
                ds_by_usage[usage].append(_build_model_entry(mid, usage))

        engines.append({
            "id": "deepseek",
            "name": "DeepSeek",
            "description": "DeepSeek 大模型决策引擎(Flash 快速决策 + Pro 深度分析与策略进化)",
            "llm_models": deepseek_models,  # 向后兼容
            "models_by_usage": ds_by_usage,
        })

        # ---- 自定义 LLM(若配置,归入全用途)----
        custom_url = getattr(settings, "custom_llm_base_url", "") or ""
        custom_key = getattr(settings, "custom_llm_api_key", "") or ""
        custom_model = getattr(settings, "custom_llm_model", "") or ""
        if custom_url and custom_key and custom_model:
            custom_by_usage: dict[str, list[dict[str, Any]]] = {}
            for usage in ["decision", "analysis", "evolution"]:
                custom_by_usage[usage] = [_build_model_entry(custom_model, usage)]
            engines.append({
                "id": "custom_llm",
                "name": "自定义 LLM",
                "description": "用户自定义 OpenAI/Claude 接口兼容模型(可用于全部用途)",
                "llm_models": [custom_model],
                "models_by_usage": custom_by_usage,
            })

        return engines
    except Exception as exc:  # noqa: BLE001 - 隔离降级
        logger.exception("list_ai_engine_plugins 失败: %s", exc)
        return []


# ---------------- 开发者资源(文档 / 示例模板) ----------------
#
# 2026-07-28(3role-e2e S-6):插件开发文档与示例模板此前只存在于仓库磁盘
# (backend/docs/*.md、scripts/plugin-templates/*),开发者门户无任何入口,
# 用户"插件开发文档都要全面"的需求无法落地。此处把资源以只读 API 暴露:
# - GET /dev/docs                  文档清单(文件名 + 标题)
# - GET /dev/docs/{filename}      文档 Markdown 原文
# - GET /dev/templates            示例模板清单(含文件列表)
# - GET /dev/templates/{name}/download  模板目录打包 zip 下载
# 安全:文件名严格白名单(拒绝路径分隔符 / ..),目录不存在时返回空清单而非 500。

_DOCS_DIR = Path(__file__).resolve().parent.parent / "docs"
_TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "plugin_templates"

# 文档文件名 → 展示标题(未列出的用文件名兜底)
_DOC_TITLES: dict[str, str] = {
    "plugin-development.md": "插件开发指南",
    "plugin-api-reference.md": "插件 API 参考",
}


def _safe_filename(filename: str) -> str:
    """校验纯文件名(防路径穿越)。非法时抛 400。"""
    if not filename or "/" in filename or "\\" in filename or ".." in filename:
        raise HTTPException(status_code=400, detail="非法文件名")
    return filename


class DevDocItem(BaseModel):
    """开发文档清单项。"""

    filename: str
    title: str
    size_bytes: int


class DevDocContent(BaseModel):
    """开发文档内容。"""

    filename: str
    title: str
    content: str


class DevTemplateItem(BaseModel):
    """示例模板清单项。"""

    name: str
    files: list[str]
    readme_excerpt: str = ""


@plugins_router.get("/dev/docs", response_model=list[DevDocItem])
async def list_dev_docs(
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer, Role.developer)
    ),
) -> list[DevDocItem]:
    """列出全部插件开发文档(docs/*.md)。"""
    if not _DOCS_DIR.is_dir():
        return []
    items: list[DevDocItem] = []
    for path in sorted(_DOCS_DIR.glob("*.md")):
        items.append(
            DevDocItem(
                filename=path.name,
                title=_DOC_TITLES.get(path.name, path.stem),
                size_bytes=path.stat().st_size,
            )
        )
    return items


@plugins_router.get("/dev/docs/{filename}", response_model=DevDocContent)
async def get_dev_doc(
    filename: str,
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer, Role.developer)
    ),
) -> DevDocContent:
    """读取指定开发文档的 Markdown 原文。"""
    _safe_filename(filename)
    path = _DOCS_DIR / filename
    if not path.is_file() or path.suffix != ".md":
        raise HTTPException(status_code=404, detail=f"文档不存在: {filename}")
    return DevDocContent(
        filename=filename,
        title=_DOC_TITLES.get(filename, path.stem),
        content=path.read_text(encoding="utf-8"),
    )


@plugins_router.get("/dev/templates", response_model=list[DevTemplateItem])
async def list_dev_templates(
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer, Role.developer)
    ),
) -> list[DevTemplateItem]:
    """列出全部插件示例模板(plugin_templates/*)。"""
    if not _TEMPLATES_DIR.is_dir():
        return []
    items: list[DevTemplateItem] = []
    for tpl_dir in sorted(p for p in _TEMPLATES_DIR.iterdir() if p.is_dir()):
        files = sorted(
            str(f.relative_to(tpl_dir)) for f in tpl_dir.rglob("*") if f.is_file()
        )
        excerpt = ""
        readme = tpl_dir / "README.md"
        if readme.is_file():
            excerpt = readme.read_text(encoding="utf-8")[:200]
        items.append(DevTemplateItem(name=tpl_dir.name, files=files, readme_excerpt=excerpt))
    return items


@plugins_router.get("/dev/templates/{name}/download")
async def download_dev_template(
    name: str,
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer, Role.developer)
    ),
) -> Response:
    """把示例模板目录打包为 zip 下载(内存生成,不落盘)。"""
    _safe_filename(name)
    tpl_dir = _TEMPLATES_DIR / name
    if not tpl_dir.is_dir():
        raise HTTPException(status_code=404, detail=f"模板不存在: {name}")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in sorted(tpl_dir.rglob("*")):
            if f.is_file():
                # zip 内路径带顶层目录名,解压即得完整插件目录
                zf.write(f, arcname=str(Path(name) / f.relative_to(tpl_dir)))
    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{name}.zip"'},
    )


@plugins_router.get("/{name}", response_model=PluginRead)
async def get_plugin(
    name: str,
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)
    ),
    session: AsyncSession = Depends(get_db),
) -> PluginRead:
    """查询插件详情(含当前租户的安装态)。"""
    manager = get_plugin_manager()
    if name not in manager.list_registered():
        raise _not_found(name)
    install_map = await _load_tenant_install_map(session, user.tenant_id)
    return _plugin_to_read(
        manager, name, _get_meta_by_name(manager, name), install_map.get(name)
    )


@plugins_router.post("/{name}/reload", response_model=PluginActionResponse)
async def reload_plugin(
    name: str,
    user: User = Depends(require_role(Role.tenant_admin)),
) -> PluginActionResponse:
    """热重载插件(先卸载已加载实例,再以最新注册类重新加载)。

    需 tenant_admin。若插件类已更新(同 name 新版本),应先 ``register`` 新类再 reload。
    """
    manager = get_plugin_manager()
    if name not in manager.list_registered():
        raise _not_found(name)
    try:
        ok = await manager.reload(name)
    except Exception as exc:  # noqa: BLE001
        return PluginActionResponse(
            name=name,
            state="error",
            enabled=False,
            success=False,
            error=str(exc),
        )
    err = manager.load_error(name)
    instance: PluginBase | None = manager.get_plugin(name)
    state = (
        instance.state.value if instance is not None and hasattr(instance.state, "value")
        else ("error" if err else "not_loaded")
    )
    return PluginActionResponse(
        name=name,
        state=state,
        enabled=instance is not None,
        success=ok,
        error=err,
    )


@plugins_router.post("/{name}/enable", response_model=PluginActionResponse)
async def enable_plugin(
    name: str,
    user: User = Depends(require_role(Role.tenant_admin)),
) -> PluginActionResponse:
    """启用插件(若未加载则加载;若已加载则幂等返回成功)。

    需 tenant_admin。``PluginManager`` 无原生 enable 开关,此处以 reload 语义实现:
    已加载直接返回;未加载调用 reload 完成实例化 + 初始化 + 启动。
    """
    manager = get_plugin_manager()
    if name not in manager.list_registered():
        raise _not_found(name)

    if manager.get_plugin(name) is not None:
        instance = manager.get_plugin(name)
        state = instance.state.value if hasattr(instance.state, "value") else str(instance.state)
        return PluginActionResponse(
            name=name, state=state, enabled=True, success=True, error=None
        )

    try:
        ok = await manager.reload(name)
    except Exception as exc:  # noqa: BLE001
        return PluginActionResponse(
            name=name, state="error", enabled=False, success=False, error=str(exc)
        )
    err = manager.load_error(name)
    instance = manager.get_plugin(name)
    state = (
        instance.state.value if instance is not None and hasattr(instance.state, "value")
        else ("error" if err else "not_loaded")
    )
    return PluginActionResponse(
        name=name, state=state, enabled=instance is not None, success=ok, error=err
    )


@plugins_router.post("/{name}/disable", response_model=PluginActionResponse)
async def disable_plugin(
    name: str,
    user: User = Depends(require_role(Role.tenant_admin)),
) -> PluginActionResponse:
    """禁用插件(卸载已加载实例:调用 stop 释放资源并从实例表移除)。

    需 tenant_admin。已注册类保留(便于后续 enable 重新加载),仅移除运行实例。
    """
    manager = get_plugin_manager()
    if name not in manager.list_registered():
        raise _not_found(name)

    if manager.get_plugin(name) is None:
        # 未加载,幂等返回
        return PluginActionResponse(
            name=name, state="not_loaded", enabled=False, success=True, error=None
        )

    try:
        removed = await manager.unload(name)
    except Exception as exc:  # noqa: BLE001
        return PluginActionResponse(
            name=name, state="error", enabled=True, success=False, error=str(exc)
        )
    return PluginActionResponse(
        name=name,
        state="not_loaded" if removed else "error",
        enabled=not removed,
        success=removed,
        error=None,
    )


@plugins_router.delete("/{name}", response_model=PluginActionResponse)
async def delete_plugin(
    name: str,
    user: User = Depends(require_role(Role.tenant_admin)),
) -> PluginActionResponse:
    """卸载插件(hot_unload:停止实例 + 清理注册类 + 移除 sys.modules)。

    需 tenant_admin。与 ``disable`` 的区别:disable 仅停止实例但保留注册类
    (便于 enable 重载);delete 完全移除插件(适用于不再需要的插件)。
    """
    manager = get_plugin_manager()
    # 已注册类与已加载实例均不存在时返回 404
    if name not in manager.list_registered() and manager.get_plugin(name) is None:
        raise _not_found(name)

    try:
        removed = await manager.hot_unload(name)
    except Exception as exc:  # noqa: BLE001
        return PluginActionResponse(
            name=name, state="error", enabled=True, success=False, error=str(exc)
        )
    # 同步从 registry 移除(若来源为 hot_reload)
    registry = get_registry()
    if registry.get_source(name) == "hot_reload":
        registry.unregister(name)
    return PluginActionResponse(
        name=name,
        state="not_loaded" if removed else "error",
        enabled=False,
        success=removed,
        error=None,
    )


# ---------------- QF-P0-2:租户级持久化安装/启用/配置端点 ----------------
# 前端契约(frontend/lib/api.ts pluginsApi):
#   POST   /api/v1/plugins/{name}/install   {config:{}}      -> InstallationRead
#   DELETE /api/v1/plugins/{name}/install                     -> PluginActionResponse
#   PATCH  /api/v1/plugins/{name}/enabled   {enabled:bool}   -> InstallationRead
#   PUT    /api/v1/plugins/{name}/config     {config:{}}      -> InstallationRead
#
# 与现有 enable/disable/delete 的区别:本组端点持久化到 TenantPluginInstallation 表,
# 服务重启后由 lifespan 自动恢复(应用保存的配置)。现有 enable/disable 为低级运行态操作,
# 不持久化(保留以兼容)。


@plugins_router.post("/{name}/install", response_model=InstallationRead)
async def install_plugin(
    name: str,
    payload: InstallRequest,
    user: User = Depends(require_role(Role.tenant_admin)),
    session: AsyncSession = Depends(get_db),
) -> InstallationRead:
    """安装插件(租户级持久化 + 加载运行实例,ASO-4.1 支持版本切换)。

    - 幂等:若租户已安装,更新配置并重新加载。
    - 若未安装:创建 TenantPluginInstallation 记录(tenant_id + plugin_name 唯一)。
    - 配置通过 ``manager.reload(name, config)`` 注入到运行实例。
    - ASO-4.1:若 ``payload.version`` 指定已发布版本,查找 ``PluginSubmission``
      (name+version+status=published)获取已发布文件路径,用 ``hot_reload``
      从该路径重新加载,使租户切换到指定版本;version 持久化到安装记录。
    - 插件未注册返回 404;指定版本未发布返回 404。
    """
    manager = get_plugin_manager()
    if name not in manager.list_registered():
        raise _not_found(name)

    # ASO-4.1:若指定 version,校验对应 PluginSubmission 存在且已发布
    target_version = payload.version
    published_file_path: str | None = None
    if target_version:
        sub_q = select(PluginSubmission).where(
            PluginSubmission.name == name,
            PluginSubmission.version == target_version,
            PluginSubmission.status == PluginSubmissionStatus.published.value,
        )
        submission = (await session.execute(sub_q)).scalar_one_or_none()
        if submission is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=(
                    f"插件 {name} 未找到已发布版本 v{target_version}。"
                    "请在市场页确认该版本已发布。"
                ),
            )
        published_file_path = submission.file_path

    q = select(TenantPluginInstallation).where(
        TenantPluginInstallation.tenant_id == user.tenant_id,
        TenantPluginInstallation.plugin_name == name,
    )
    existing = (await session.execute(q)).scalar_one_or_none()

    config = payload.config or {}
    if existing is None:
        existing = TenantPluginInstallation(
            tenant_id=user.tenant_id,
            plugin_name=name,
            enabled=True,
            config=config,
            installed_by=user.id,
            version=target_version,
        )
        session.add(existing)
    else:
        existing.enabled = True
        existing.config = config
        existing.installed_by = user.id
        existing.version = target_version
    await session.commit()
    await session.refresh(existing)

    # 加载运行实例
    # - 指定版本:hot_reload 从已发布文件路径重新加载该版本实现
    # - 未指定版本:reload 应用新配置到当前加载的实例(默认版本)
    try:
        if published_file_path:
            # hot_reload 会先卸载旧实例再从指定路径加载新版本实现
            new_plugin_id = await manager.hot_reload(published_file_path, config=config)
            if new_plugin_id is None:
                logger.warning(
                    "插件 %s 指定版本 v%s hot_reload 未返回实例,检查日志",
                    name, target_version,
                )
        else:
            await manager.reload(name, config=config)
    except Exception as exc:  # noqa: BLE001
        logger.exception("安装插件 %s v%s 时加载失败: %s", name, target_version or "默认", exc)
    return _installation_to_read(manager, existing)


@plugins_router.delete("/{name}/install", response_model=PluginActionResponse)
async def uninstall_plugin(
    name: str,
    user: User = Depends(require_role(Role.tenant_admin)),
    session: AsyncSession = Depends(get_db),
) -> PluginActionResponse:
    """卸载插件(删除租户安装记录 + 卸载运行实例)。

    幂等:安装记录不存在也返回成功。卸载运行实例失败时返回 error 态。
    """
    manager = get_plugin_manager()
    q = select(TenantPluginInstallation).where(
        TenantPluginInstallation.tenant_id == user.tenant_id,
        TenantPluginInstallation.plugin_name == name,
    )
    existing = (await session.execute(q)).scalar_one_or_none()
    if existing is not None:
        await session.delete(existing)
        await session.commit()

    # 卸载运行实例(若已加载)
    if manager.get_plugin(name) is not None:
        try:
            removed = await manager.unload(name)
        except Exception as exc:  # noqa: BLE001
            return PluginActionResponse(
                name=name, state="error", enabled=False, success=False, error=str(exc)
            )
        return PluginActionResponse(
            name=name,
            state="not_loaded" if removed else "error",
            enabled=False,
            success=removed,
            error=None,
        )
    return PluginActionResponse(
        name=name, state="not_loaded", enabled=False, success=True, error=None
    )


@plugins_router.patch("/{name}/enabled", response_model=InstallationRead)
async def set_plugin_enabled(
    name: str,
    payload: EnabledRequest,
    user: User = Depends(require_role(Role.tenant_admin)),
    session: AsyncSession = Depends(get_db),
) -> InstallationRead:
    """启用/禁用插件(更新持久化状态 + 加载/卸载运行实例)。

    - enabled=True:若未加载则 reload 加载(应用保存的配置)。
    - enabled=False:若已加载则 unload 卸载。
    - 未安装记录时:启用自动创建安装记录,禁用幂等返回 not_loaded。
    """
    manager = get_plugin_manager()
    if name not in manager.list_registered():
        raise _not_found(name)

    q = select(TenantPluginInstallation).where(
        TenantPluginInstallation.tenant_id == user.tenant_id,
        TenantPluginInstallation.plugin_name == name,
    )
    existing = (await session.execute(q)).scalar_one_or_none()
    if existing is None:
        if not payload.enabled:
            # 未安装且禁用:幂等返回
            return InstallationRead(
                plugin_name=name,
                enabled=False,
                config={},
                installed=False,
                state="not_loaded",
                error=None,
            )
        existing = TenantPluginInstallation(
            tenant_id=user.tenant_id,
            plugin_name=name,
            enabled=True,
            config={},
            installed_by=user.id,
        )
        session.add(existing)
    else:
        existing.enabled = payload.enabled
    await session.commit()
    await session.refresh(existing)

    # 同步运行实例状态
    try:
        if payload.enabled:
            if manager.get_plugin(name) is None:
                await manager.reload(name, config=dict(existing.config or {}))
        else:
            if manager.get_plugin(name) is not None:
                await manager.unload(name)
    except Exception as exc:  # noqa: BLE001
        logger.exception(
            "切换插件 %s enabled=%s 失败: %s", name, payload.enabled, exc
        )
    return _installation_to_read(manager, existing)


@plugins_router.put("/{name}/config", response_model=InstallationRead)
async def update_plugin_config(
    name: str,
    payload: ConfigUpdateRequest,
    user: User = Depends(require_role(Role.tenant_admin)),
    session: AsyncSession = Depends(get_db),
) -> InstallationRead:
    """更新插件配置(持久化 + 重新加载以应用新配置)。

    - 未安装记录时自动创建(enabled=True)。
    - 若插件已启用且已加载,reload 应用新配置;未加载则不主动加载(等 enable 触发)。
    """
    manager = get_plugin_manager()
    if name not in manager.list_registered():
        raise _not_found(name)

    q = select(TenantPluginInstallation).where(
        TenantPluginInstallation.tenant_id == user.tenant_id,
        TenantPluginInstallation.plugin_name == name,
    )
    existing = (await session.execute(q)).scalar_one_or_none()
    new_config = payload.config or {}
    if existing is None:
        existing = TenantPluginInstallation(
            tenant_id=user.tenant_id,
            plugin_name=name,
            enabled=True,
            config=new_config,
            installed_by=user.id,
        )
        session.add(existing)
    else:
        existing.config = new_config
    await session.commit()
    await session.refresh(existing)

    # 重新加载以应用新配置(若已启用且已加载)
    if existing.enabled and manager.get_plugin(name) is not None:
        try:
            await manager.reload(name, config=dict(existing.config or {}))
        except Exception as exc:  # noqa: BLE001
            logger.exception("更新插件 %s 配置后重载失败: %s", name, exc)
    return _installation_to_read(manager, existing)


# ---------------- ASO-2.4:插件配置读取(供前端动态渲染表单) ----------------


class PluginConfigRead(BaseModel):
    """插件配置视图(供前端基于 config_schema 动态渲染表单)。

    返回插件的 ``config_schema``(JSON Schema,定义可调参数)+ 当前租户
    保存的 ``config``(实际值)+ 安装/启用状态。前端 ``PluginConfigForm``
    组件据此渲染表单(复用 ``VisualConfigEditor``),保存时调用
    ``PUT /api/v1/plugins/{name}/config``(QF-P0-2)。
    """

    plugin_name: str
    config_schema: dict[str, Any] = Field(default_factory=dict)
    config: dict[str, Any] = Field(default_factory=dict)
    installed: bool = False
    enabled: bool = False


@plugins_router.get("/{name}/config", response_model=PluginConfigRead)
async def get_plugin_config(
    name: str,
    user: User = Depends(require_role(Role.tenant_admin, Role.super_admin)),
    session: AsyncSession = Depends(get_db),
) -> PluginConfigRead:
    """读取插件配置 schema 与当前值。

    返回:
    - ``config_schema``: 插件 ``PluginMetadata.config_schema``(JSON Schema),
      供前端动态渲染配置表单字段(类型/默认值/选项/min/max);
    - ``config``: 当前租户已保存的配置值(从 ``TenantPluginInstallation.config``);
    - ``installed`` / ``enabled``: 安装与启用状态。

    未安装时返回空 config 与 installed=False,前端可据此显示"安装后可配置"提示。
    """
    manager = get_plugin_manager()
    if name not in manager.list_registered():
        raise _not_found(name)

    # 从注册表获取 metadata.config_schema(不可变,注册时确定)
    registry = get_registry()
    meta = registry.get_plugin_info(name)
    config_schema = dict(meta.config_schema) if meta and meta.config_schema else {}

    # 从租户安装记录获取当前 config
    q = select(TenantPluginInstallation).where(
        TenantPluginInstallation.tenant_id == user.tenant_id,
        TenantPluginInstallation.plugin_name == name,
    )
    existing = (await session.execute(q)).scalar_one_or_none()
    if existing is None:
        return PluginConfigRead(
            plugin_name=name,
            config_schema=config_schema,
            config={},
            installed=False,
            enabled=False,
        )
    return PluginConfigRead(
        plugin_name=name,
        config_schema=config_schema,
        config=dict(existing.config or {}),
        installed=True,
        enabled=existing.enabled,
    )


__all__ = ["plugins_router"]
