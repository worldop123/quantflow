"""策略与插件管理路由 — 从 admin/routes.py 拆分而来。

QF-P3-3c(2026-07-26):原 admin/routes.py 3510 行 / 56 端点过大,按资源域拆分。
本模块独立挂载到 admin_router,prefix 保持空(由聚合点统一加 /api/v1/admin)。
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from admin.dependencies import require_admin
from common.db import get_db
from common.models import Trader, User
from common.rls import bypass_rls
from plugins.base import PluginType
from plugins.manager import PluginManager, get_plugin_manager

from ._shared import _enum_val

logger = logging.getLogger(__name__)

router = APIRouter()


def _strategy_category(meta) -> str:
    """从插件元数据推断策略类别。"""
    name = (meta.name or "").lower()
    if "grid" in name:
        return "网格策略"
    if "dca" in name:
        return "定投策略"
    if "trend" in name:
        return "趋势策略"
    if "arbitrage" in name:
        return "套利策略"
    if "rl" in name or "reinforce" in name:
        return "强化学习"
    if "ai" in name or "agent" in name or "adaptive" in name:
        return "AI策略"
    return "其他"


@router.get("/strategies")
async def list_strategies(
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
    plugin_manager: PluginManager = Depends(get_plugin_manager),
) -> dict[str, Any]:
    """全部策略列表(跨租户,按 strategy_plugin 聚合统计 + PluginManager 元数据)。"""
    await bypass_rls(session)

    # 1. 从 DB 聚合交易员使用数
    count_rows = (
        await session.execute(
            select(
                Trader.strategy_plugin,
                func.count(Trader.id).label("count"),
            )
            .where(Trader.strategy_plugin.isnot(None))
            .group_by(Trader.strategy_plugin)
        )
    ).all()
    trader_counts: dict[str, int] = {r.strategy_plugin: r.count for r in count_rows}

    # 2. 从 PluginManager 获取所有已注册策略插件元数据
    items: list[dict[str, Any]] = []
    registered_names = set(plugin_manager.list_registered())

    # 先处理 PluginManager 中已注册的策略
    for name in sorted(registered_names):
        plugin_cls = plugin_manager.get_plugin_class(name)
        meta = getattr(plugin_cls, "metadata", None)
        if meta is None:
            continue
        # 只包含策略类型插件
        plugin_type = _enum_val(meta.type) if meta else ""
        if plugin_type != PluginType.strategy.value:
            continue
        instance = plugin_manager.get_plugin(name)
        config_schema = getattr(meta, "config_schema", {}) or {}
        default_config = {}
        if isinstance(config_schema, dict) and "properties" in config_schema:
            for k, v in (config_schema.get("properties") or {}).items():
                if isinstance(v, dict) and "default" in v:
                    default_config[k] = v["default"]
        items.append(
            {
                "id": name,
                "strategy_plugin": name,
                "name": (meta.display_name or meta.name or name),
                "version": meta.version or "",
                "author": meta.author or "QuantFlow",
                "category": _strategy_category(meta),
                "tags": list(getattr(meta, "tags", []) or []),
                "description": meta.description or "",
                "config_schema": config_schema,
                "default_config": default_config,
                "trader_count": trader_counts.get(name, 0),
                "enabled": instance is not None,
            }
        )

    # 补充 DB 中有但 PluginManager 未注册的策略(可能是已卸载/自定义)
    for sp_name, count in trader_counts.items():
        if sp_name and sp_name not in registered_names:
            items.append(
                {
                    "id": sp_name,
                    "strategy_plugin": sp_name,
                    "name": sp_name,
                    "version": "",
                    "author": "",
                    "category": "自定义",
                    "tags": [],
                    "description": "自定义策略(未在插件注册表中)",
                    "config_schema": {},
                    "default_config": {},
                    "trader_count": count,
                    "enabled": False,
                }
            )

    return {"items": items, "total": len(items)}


@router.post("/strategies/{strategy_id}/enable")
async def enable_strategy(
    strategy_id: str,
    admin: User = Depends(require_admin),
    plugin_manager: PluginManager = Depends(get_plugin_manager),
) -> dict[str, Any]:
    """启用策略插件(全局加载运行实例)。"""
    registered = plugin_manager.list_registered()
    if strategy_id not in registered:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"策略插件不存在: {strategy_id}",
        )
    if plugin_manager.get_plugin(strategy_id) is not None:
        return {"id": strategy_id, "status": "enabled", "message": "策略已启用"}
    try:
        await plugin_manager.reload(strategy_id, config={})
        logger.info("管理员 %s 启用策略插件: %s", admin.email, strategy_id)
        return {"id": strategy_id, "status": "enabled", "message": "策略已启用并加载"}
    except Exception as exc:
        logger.exception("启用策略 %s 失败: %s", strategy_id, exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"启用策略失败: {exc}",
        ) from exc


@router.post("/strategies/{strategy_id}/disable")
async def disable_strategy(
    strategy_id: str,
    admin: User = Depends(require_admin),
    plugin_manager: PluginManager = Depends(get_plugin_manager),
) -> dict[str, Any]:
    """禁用策略插件(全局卸载运行实例)。"""
    registered = plugin_manager.list_registered()
    if strategy_id not in registered:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"策略插件不存在: {strategy_id}",
        )
    if plugin_manager.get_plugin(strategy_id) is None:
        return {"id": strategy_id, "status": "disabled", "message": "策略已禁用"}
    try:
        ok = await plugin_manager.unload(strategy_id)
        logger.info("管理员 %s 禁用策略插件: %s (result=%s)", admin.email, strategy_id, ok)
        return {"id": strategy_id, "status": "disabled", "message": "策略已卸载"}
    except Exception as exc:
        logger.exception("禁用策略 %s 失败: %s", strategy_id, exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"禁用策略失败: {exc}",
        ) from exc


@router.get("/plugins")
async def list_plugins(
    admin: User = Depends(require_admin),
    plugin_manager: PluginManager = Depends(get_plugin_manager),
) -> dict[str, Any]:
    """插件管理(代理 PluginManager,返回全局已注册插件列表)。"""
    items = []
    for name in plugin_manager.list_registered():
        plugin_cls = plugin_manager.get_plugin_class(name)
        meta = getattr(plugin_cls, "metadata", None)
        instance = plugin_manager.get_plugin(name)
        error = plugin_manager.load_error(name)
        plugin_type = _enum_val(meta.type) if meta else "unknown"
        items.append(
            {
                "name": name,
                "type": plugin_type,
                "version": meta.version if meta else "",
                "description": meta.description if meta else "",
                "author": meta.author if meta else "",
                "category": _strategy_category(meta) if plugin_type == PluginType.strategy.value else plugin_type,
                "enabled": instance is not None,
                "state": "running" if instance is not None else "stopped",
                "error": error,
            }
        )
    return {"items": items, "total": len(items)}
