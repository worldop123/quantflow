"""API Key 管理路由 — 从 admin/routes.py 拆分而来。

QF-P3-3c(2026-07-26):原 admin/routes.py 3510 行 / 56 端点过大,按资源域拆分。
本模块独立挂载到 admin_router,prefix 保持空(由聚合点统一加 /api/v1/admin)。

全量 API Key 集中存储(38 项,8 大类:交易所 / 中国版模型 / 国际版模型 /
聚合器 / 本地模型 / 加密数据源 / 股票宏观数据源 / 通知渠道)。所有敏感值
经 KMS Fernet 加密存储,响应中仅返回脱敏值;编辑用 "***" 占位合并更新。

重要:路由注册顺序敏感 —— ``/keys/config``、``/keys/health`` 等静态路径必须
注册在 ``/keys/{category}`` 动态路径之前,否则会被 ``{category}`` 路径参数
误匹配。FastAPI 按注册顺序匹配路由。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from admin.dependencies import require_admin
from common.db import get_db
from common.models import User
from saas.dependencies import get_current_user

from ._shared import (
    KeyActionResponse,
    KeyCategoryListResponse,
    KeyEntryRead,
    KeyHealthReportRead,
    KeyHealthResponse,
    KeyHealthScanResponse,
    KeyStoreResponse,
    KeyTestResult,
    KeyUpdatePayload,
    _require_confirm,
    _write_admin_audit,
)

router = APIRouter()


# ---------------- 本地辅助函数 ----------------


def _entry_to_read(entry: Any) -> KeyEntryRead:
    """KeyEntry -> KeyEntryRead(脱敏,剔除密文)。"""
    return KeyEntryRead(
        category=entry.category.value if hasattr(entry.category, "value") else str(entry.category),
        provider=entry.provider,
        field_name=entry.field_name,
        masked_value=entry.masked_value(),
        enabled=entry.enabled,
        last_tested=entry.last_tested,
        last_updated=entry.last_updated,
        test_status=entry.test_status,
    )


def _resolve_category(category: str) -> Any:
    """字符串 -> KeyCategory 枚举,非法时 400。"""
    from admin.key_store import KeyCategory

    try:
        return KeyCategory(category)
    except ValueError:
        valid = [c.value for c in KeyCategory]
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"非法分类: {category},可选 {valid}",
        )


# ---------------- 全量 Key 查询 ----------------


@router.get("/keys", response_model=KeyStoreResponse)
async def list_all_keys(
    admin: User = Depends(require_admin),
) -> KeyStoreResponse:
    """返回全部 Key(按分类组织,脱敏显示)。"""
    from admin.key_health import KeyHealthChecker
    from admin.key_store import KeyStore

    store = KeyStore.get_instance()
    all_keys = store.get_all_keys()
    categories: dict[str, list[KeyEntryRead]] = {}
    summary: dict[str, Any] = {
        "total": 0,
        "enabled": 0,
        "disabled": 0,
        "missing": 0,
        "ok": 0,
        "fail": 0,
        "untested": 0,
        "by_category": {},
    }
    for cat, entries in all_keys.items():
        items = [_entry_to_read(e) for e in entries]
        categories[cat.value] = items
        cat_summary = {
            "total": len(items),
            "enabled": sum(1 for e in items if e.enabled),
            "disabled": sum(1 for e in items if not e.enabled),
            "missing": sum(1 for e in items if e.test_status == "missing"),
            "ok": sum(1 for e in items if e.test_status == "ok"),
            "fail": sum(1 for e in items if e.test_status == "fail"),
            "untested": sum(1 for e in items if e.test_status == "untested"),
        }
        summary["by_category"][cat.value] = cat_summary
        for k in ("total", "enabled", "disabled", "missing", "ok", "fail", "untested"):
            summary[k] += cat_summary[k]
    # 接入 KeyHealthChecker 真实健康度数据(替代占位)
    health = KeyHealthChecker.get_instance().check_all()
    return KeyStoreResponse(
        categories=categories,
        total=summary["total"],
        summary=summary,
        health_summary={
            "red": health["summary"].get("red", 0),
            "yellow": health["summary"].get("yellow", 0),
            "green": health["summary"].get("green", 0),
            "by_category": health["by_category"],
            "reports": health["reports"],
        },
    )


# ---------------- Key 字段配置 ----------------
# 注意:本端点必须注册在 /keys/{category} 之前,否则 /keys/config 会被
# {category} 路径参数匹配。FastAPI 按注册顺序匹配路由。
# Key 字段定义为公开信息(非敏感),对已认证用户开放(非仅 admin)。


@router.get("/keys/config")
async def get_key_config(
    category: str = Query("", description="exchange / model"),
    provider: str = Query("", description="okx / binance / deepseek / ..."),
    user: User = Depends(get_current_user),
) -> dict:
    """返回指定交易所/模型供应商的 Key 字段配置(供前端动态生成表单)。

    Key 字段定义为公开信息,对已认证用户开放(非仅 admin)。
    """
    from admin.key_store import get_exchange_key_config, get_model_key_config

    if category == "exchange":
        return get_exchange_key_config(provider)
    elif category == "model":
        return get_model_key_config(provider)
    return {"error": "invalid category"}


# ---------------- Key 健康度检测 ----------------
# 注意:本组端点必须注册在 /keys/{category} 之前,否则 /keys/health 会被
# {category} 路径参数匹配。FastAPI 按注册顺序匹配路由。


@router.get("/keys/health", response_model=KeyHealthResponse)
async def get_keys_health(
    admin: User = Depends(require_admin),
) -> KeyHealthResponse:
    """返回 Key 健康度报告(reports + summary + by_category)。"""
    from admin.key_health import KeyHealthChecker

    result = KeyHealthChecker.get_instance().check_all()
    return KeyHealthResponse(
        reports=[KeyHealthReportRead(**r) for r in result["reports"]],
        summary=result["summary"],
        by_category=result["by_category"],
    )


@router.get("/keys/health/export")
async def export_keys_health(
    format: str = Query("markdown", description="导出格式:markdown | json"),
    admin: User = Depends(require_admin),
) -> Response:
    """导出 Key 缺口报告(Markdown 文件下载 / JSON 弹窗展示)。"""
    from fastapi.responses import JSONResponse, PlainTextResponse

    from admin.key_health import KeyHealthChecker

    fmt = (format or "markdown").lower().strip()
    checker = KeyHealthChecker.get_instance()
    if fmt == "json":
        data = checker.get_gap_report(format="json")
        return JSONResponse(data)
    if fmt == "markdown":
        md = checker.get_gap_report(format="markdown")
        if not isinstance(md, str):
            md = str(md)
        return PlainTextResponse(
            md,
            media_type="text/markdown; charset=utf-8",
            headers={
                "Content-Disposition": (
                    'attachment; filename="key-health-report.md"'
                ),
            },
        )
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail=f"不支持的导出格式: {format}(可选 markdown / json)",
    )


@router.post("/keys/health/scan", response_model=KeyHealthScanResponse)
async def scan_keys_health(
    request: Request,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> KeyHealthScanResponse:
    """手动触发 Key 健康度扫描并告警(require_admin)。

    扫描结果同步返回;告警推送在后台进行(不阻塞响应)。
    """
    from admin.key_health import KeyHealthChecker

    checker = KeyHealthChecker.get_instance()
    result = await checker.scan_and_alert()
    # 同步返回完整报告(便于前端刷新展示)
    full = checker.check_all()
    await _write_admin_audit(
        session,
        admin_user=admin,
        action="key_health.scan",
        resource_type="api_key_health",
        resource_id=None,
        detail={
            "red": result.get("red", 0),
            "yellow": result.get("yellow", 0),
            "green": result.get("green", 0),
            "alerted_admins": result.get("alerted_admins", 0),
        },
        request=request,
    )
    await session.commit()
    return KeyHealthScanResponse(
        red=result.get("red", 0),
        yellow=result.get("yellow", 0),
        green=result.get("green", 0),
        alerted_admins=result.get("alerted_admins", 0),
        summary=full["summary"],
        by_category=full["by_category"],
    )


# ---------------- 按分类 / 单 Key 操作 ----------------


@router.get("/keys/{category}", response_model=KeyCategoryListResponse)
async def list_keys_by_category(
    category: str,
    admin: User = Depends(require_admin),
) -> KeyCategoryListResponse:
    """按分类返回 Key 列表(脱敏)。"""
    from admin.key_store import KeyStore

    cat = _resolve_category(category)
    store = KeyStore.get_instance()
    entries = store.get_keys_by_category(cat)
    items = [_entry_to_read(e) for e in entries]
    return KeyCategoryListResponse(
        category=cat.value,
        items=items,
        total=len(items),
    )


@router.put(
    "/keys/{category}/{provider}/{field}",
    response_model=KeyEntryRead,
)
async def update_key(
    category: str,
    provider: str,
    field: str,
    payload: KeyUpdatePayload,
    request: Request,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> KeyEntryRead:
    """更新 Key(合并更新:识别 ***占位 与 Fernet 密文,保留已存储值)。

    编辑时前端回传 "***" 表示未变更,后端保留已存储的加密值;
    新明文加密落库;空串清空字段。操作记录审计日志(不含明文)。
    """
    from admin.key_store import KeyStore

    cat = _resolve_category(category)
    store = KeyStore.get_instance()
    entry = store.update_key(cat, provider, field, payload.value, payload.enabled)
    if entry is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Key 不存在: {category}/{provider}/{field}",
        )
    await _write_admin_audit(
        session,
        admin_user=admin,
        action="key.update",
        resource_type="api_key",
        resource_id=f"{category}/{provider}/{field}",
        detail={
            "category": category,
            "provider": provider,
            "field": field,
            "enabled": entry.enabled,
            "value_changed": payload.value not in ("***",)
            and not payload.value.startswith("gAAAAA"),
        },
        request=request,
    )
    await session.commit()
    return _entry_to_read(entry)


@router.post(
    "/keys/{category}/{provider}/{field}/test",
    response_model=KeyTestResult,
)
async def test_key(
    category: str,
    provider: str,
    field: str,
    admin: User = Depends(require_admin),
) -> KeyTestResult:
    """测试 Key 连通性(调真实 API,10s 超时,失败不阻塞)。"""
    from admin.key_store import KeyStore

    cat = _resolve_category(category)
    store = KeyStore.get_instance()
    result = await store.test_key(cat, provider, field)
    entry = store.get_key(cat, provider, field)
    return KeyTestResult(
        success=result["success"],
        latency_ms=result["latency_ms"],
        error=result["error"],
        last_tested=entry.last_tested if entry else None,
    )


@router.post(
    "/keys/{category}/{provider}/{field}/enable",
    response_model=KeyActionResponse,
)
async def enable_key(
    category: str,
    provider: str,
    field: str,
    request: Request,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> KeyActionResponse:
    """启用 Key。"""
    from admin.key_store import KeyStore

    cat = _resolve_category(category)
    store = KeyStore.get_instance()
    entry = store.set_enabled(cat, provider, field, True)
    if entry is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Key 不存在: {category}/{provider}/{field}",
        )
    await _write_admin_audit(
        session,
        admin_user=admin,
        action="key.enable",
        resource_type="api_key",
        resource_id=f"{category}/{provider}/{field}",
        detail={"category": category, "provider": provider, "field": field},
        request=request,
    )
    await session.commit()
    return KeyActionResponse(
        category=cat.value,
        provider=provider,
        field_name=field,
        action="enable",
        success=True,
    )


@router.post(
    "/keys/{category}/{provider}/{field}/disable",
    response_model=KeyActionResponse,
)
async def disable_key(
    category: str,
    provider: str,
    field: str,
    request: Request,
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> KeyActionResponse:
    """禁用 Key。"""
    from admin.key_store import KeyStore

    cat = _resolve_category(category)
    store = KeyStore.get_instance()
    entry = store.set_enabled(cat, provider, field, False)
    if entry is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Key 不存在: {category}/{provider}/{field}",
        )
    await _write_admin_audit(
        session,
        admin_user=admin,
        action="key.disable",
        resource_type="api_key",
        resource_id=f"{category}/{provider}/{field}",
        detail={"category": category, "provider": provider, "field": field},
        request=request,
    )
    await session.commit()
    return KeyActionResponse(
        category=cat.value,
        provider=provider,
        field_name=field,
        action="disable",
        success=True,
    )


@router.delete(
    "/keys/{category}/{provider}/{field}",
    response_model=KeyActionResponse,
)
async def delete_key(
    category: str,
    provider: str,
    field: str,
    request: Request,
    confirm: bool = Query(
        False, description="危险操作,需 ?confirm=true 二次确认"
    ),
    admin: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> KeyActionResponse:
    """删除 Key(危险操作,需 ?confirm=true 二次确认)。"""
    from admin.key_store import KeyStore

    _require_confirm(confirm, "删除 Key")
    cat = _resolve_category(category)
    store = KeyStore.get_instance()
    ok = store.delete_key(cat, provider, field)
    if not ok:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Key 不存在: {category}/{provider}/{field}",
        )
    await _write_admin_audit(
        session,
        admin_user=admin,
        action="key.delete",
        resource_type="api_key",
        resource_id=f"{category}/{provider}/{field}",
        detail={"category": category, "provider": provider, "field": field},
        request=request,
    )
    await session.commit()
    return KeyActionResponse(
        category=cat.value,
        provider=provider,
        field_name=field,
        action="delete",
        success=True,
    )
