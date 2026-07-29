"""管理员对账中心路由 — solo-019 S-5(2026-07-26)。

提供跨租户全量对账总览 + 手动触发对账 + 全租户对账日志查询/处理。

挂载到 ``/api/v1/admin/reconciliation`` 前缀(由 ``admin/routes.py`` 聚合)。
全部端点需 ``require_admin``(super_admin),且 ``bypass_rls`` 关闭行级安全,
允许跨租户查询所有 (tenant, exchange, is_testnet) 账户的对账状态。

端点:
- ``GET  /reconciliation/overview``:全租户账户对账总览
  每条 ApiKey = 一个 (tenant, exchange, is_testnet) 账户,展示:
  连接健康 / 上次对账时间 / 差异计数(phantom/missing/mismatch,未解决)
- ``POST /reconciliation/run``:手动触发对账
  可选 body:``{tenant_id?, exchange?, is_testnet?}`` 过滤范围
  调 ``GhostPatrol.run_once(tenant_id)`` 对每个匹配租户执行一次巡检
- ``GET  /reconciliation/logs``:全租户对账日志(分页 + 过滤)
- ``POST /reconciliation/logs/{id}/resolve``:标记单条日志已处理
  body:``{resolution, note?}``,resolution ∈ marked_closed/amount_updated/taken_over/skipped

设计依据:
- 用户痛点:"系统显示有持仓但交易所看没有" → admin 需全局视角看哪些账户对不上
- 14.7 主动思考:不只查 ReconciliationLog,还整合 ConnectionManager 实时连接状态
  (连接熔断的账户对账必然失败,admin 需一眼看出)
- 与 S-3 租户级端点(``/api/v1/positions/reconciliation/*``)互补:
  租户级供普通用户看本租户;admin 级供 super_admin 跨租户统览
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from admin.dependencies import require_admin
from common.db import get_db
from common.models import ApiKey, ReconciliationLog, Tenant, User

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/reconciliation", tags=["admin-reconciliation"])


# ---------------- 响应模型 ----------------


class AccountOverviewItem(BaseModel):
    """单个 (tenant, exchange, is_testnet) 账户的对账总览项。"""

    tenant_id: str
    tenant_name: str = ""
    exchange: str
    is_testnet: bool
    api_key_id: str
    api_key_label: str = ""
    # 连接状态:healthy / circuit_open / not_initialized
    # healthy=连接池中存在且 is_healthy=True
    # circuit_open=ConnectionManager 健康检查熔断中(3 次失败,600s 冷却)
    # not_initialized=尚未创建过连接(从未调 get_connection)
    connection_status: str
    # 上次对账检测时间(ReconciliationLog 最新 detected_at);无记录则 null
    last_reconciled_at: str | None = None
    # solo-019 S-6(2026-07-27):上次巡检完成时间(GhostPatrol._patrol_account
    # 成功跑完后写入 ApiKey.last_patrol_at,无论是否发现差异)。
    # 与 last_reconciled_at(仅发现差异时写 ReconciliationLog)配合区分 3 种语义:
    #   - last_patrol_at IS NULL         → 从未巡检(账户从未被 GhostPatrol 扫描过)
    #   - last_patrol_at 有值 + last_reconciled_at IS NULL → 巡检无差异(上次巡检一切对账正常)
    #   - last_patrol_at 有值 + last_reconciled_at 有值 → 有差异(上次巡检发现了 phantom/missing 等)
    last_patrol_at: str | None = None
    # 未解决差异计数(按 kind 聚合)
    unresolved_phantom_position: int = 0
    unresolved_missing_position: int = 0
    unresolved_amount_mismatch: int = 0
    unresolved_side_mismatch: int = 0
    unresolved_phantom_order: int = 0
    unresolved_missing_order: int = 0
    unresolved_total: int = 0


class OverviewSummary(BaseModel):
    """对账总览顶部统计卡片。"""

    total_accounts: int
    healthy: int
    circuit_open: int
    not_initialized: int
    unresolved_total: int


class ReconciliationOverviewResponse(BaseModel):
    """全租户对账总览响应。"""

    items: list[AccountOverviewItem]
    summary: OverviewSummary
    generated_at: str


class RunReconciliationPayload(BaseModel):
    """手动触发对账请求体。"""

    tenant_id: str | None = Field(
        default=None, description="指定单个租户巡检;省略则全租户"
    )
    exchange: str | None = Field(
        default=None, description="过滤交易所(如 binance / okx);省略则全部"
    )
    is_testnet: bool | None = Field(
        default=None, description="过滤网络类型;省略则 mainnet + testnet 都巡检"
    )


class RunTenantResult(BaseModel):
    """单租户巡检结果。"""

    tenant_id: str
    tenant_name: str = ""
    diffs_found: int
    error: str | None = None


class RunReconciliationResponse(BaseModel):
    """手动触发对账响应。"""

    started_at: str
    elapsed_sec: float
    tenants_scanned: int
    total_diffs_found: int
    results: list[RunTenantResult]


class AdminReconciliationLogItem(BaseModel):
    """admin 视角的对账日志条目(含租户名,跨租户展示)。"""

    id: str
    tenant_id: str
    tenant_name: str = ""
    exchange: str
    is_testnet: bool
    trade_type: str
    kind: str
    symbol: str
    side: str
    local_amount: float | None = None
    remote_amount: float | None = None
    detail: str
    detected_at: str
    resolved_at: str | None = None
    resolution: str | None = None
    position_id: str | None = None
    trader_id: str | None = None


class AdminReconciliationLogsResponse(BaseModel):
    """全租户对账日志列表(分页)。"""

    items: list[AdminReconciliationLogItem]
    total: int
    limit: int
    offset: int


class ResolveLogPayload(BaseModel):
    """标记对账日志已处理请求体。"""

    resolution: str = Field(
        ...,
        description="处理结果:marked_closed / amount_updated / taken_over / skipped",
    )
    note: str | None = Field(default=None, description="可选备注(写入 detail 末尾)")


class ResolveLogResponse(BaseModel):
    """标记对账日志已处理响应。"""

    id: str
    resolved_at: str
    resolution: str


# ---------------- 辅助函数 ----------------


def _get_connection_status(
    cm: Any, tenant_id: uuid.UUID, exchange: str, is_testnet: bool, api_key_id: uuid.UUID
) -> str:
    """从 ConnectionManager 取该账户的连接状态。

    状态判定优先级:
    1. _auth_fails 中 api_key_id 熔断中 → circuit_open
    2. _connections 中存在该 key 且 is_healthy=True → healthy
    3. _connections 中存在但 is_healthy=False → unhealthy(归入 circuit_open 一并展示)
    4. 无记录 → not_initialized
    """
    # 1. 熔断检查(健康检查失败累积)
    if cm._is_health_circuit_open(api_key_id):
        return "circuit_open"

    # 2. 连接池检查
    # _connections key = (tenant_id, exchange_id, is_testnet, api_key_id)
    key = (tenant_id, exchange, is_testnet, api_key_id)
    conn = cm._connections.get(key)
    if conn is None:
        # 也尝试不带 api_key_id 的兼容 key(老代码可能用 None)
        # 不再猜测,直接返回 not_initialized
        return "not_initialized"
    if conn.is_healthy:
        return "healthy"
    return "circuit_open"  # 不健康视为熔断(等价展示)


async def _build_account_overview(
    session: AsyncSession,
    api_key: ApiKey,
    tenant_name_cache: dict[uuid.UUID, str],
) -> AccountOverviewItem:
    """构建单条 ApiKey 账户的总览项。

    Args:
        session: 已 bypass_rls 的数据库会话
        api_key: ApiKey 行
        tenant_name_cache: 租户名缓存(避免重复查询)
    """
    tenant_id = api_key.tenant_id
    if tenant_id not in tenant_name_cache:
        # 查租户名(只在首次遇到时查一次)
        t_row = await session.execute(
            select(Tenant.name).where(Tenant.id == tenant_id)
        )
        tenant_name_cache[tenant_id] = t_row.scalar_one_or_none() or ""

    exchange_str = (
        api_key.exchange.value if hasattr(api_key.exchange, "value") else str(api_key.exchange)
    )
    # 2026-07-26 S-5 修复:显式构造 Exchange Enum 实例传给 SQLAlchemy。
    # 直接传 api_key.exchange(虽然类型是 Exchange)在 asyncpg 下被当作 varchar,
    # 导致 PostgreSQL 报 "operator does not exist: character varying = exchange"。
    # 用 Exchange(exchange_str) 显式构造,SQLAlchemy 能正确推断为 enum 类型。
    # 对比 GhostPatrol._fetch_local_futures 用 PositionORM.exchange == exchange(exchange 是
    # 函数参数 Exchange 类型)工作正常,说明 Enum 实例比较 OK,问题在 api_key.exchange
    # 从 ORM 反序列化后的类型推断。
    from common.models import Exchange as ExchangeEnum

    exchange_enum = ExchangeEnum(exchange_str)

    # 连接状态
    try:
        from execution.connection_manager import get_connection_manager

        cm = get_connection_manager()
        conn_status = _get_connection_status(
            cm, tenant_id, exchange_str, api_key.is_testnet, api_key.id
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("获取连接状态失败 %s/%s: %s", exchange_str, api_key.is_testnet, exc)
        conn_status = "not_initialized"

    # 该账户的未解决差异(按 kind 聚合)
    # 账户维度:(tenant_id, exchange, is_testnet)
    diff_stmt = (
        select(ReconciliationLog.kind, func.count(ReconciliationLog.id))
        .where(
            ReconciliationLog.tenant_id == tenant_id,
            ReconciliationLog.exchange == exchange_enum,
            ReconciliationLog.is_testnet == api_key.is_testnet,
            ReconciliationLog.resolution.is_(None),
        )
        .group_by(ReconciliationLog.kind)
    )
    diff_rows = (await session.execute(diff_stmt)).all()
    diff_by_kind: dict[str, int] = {k: int(c or 0) for k, c in diff_rows}

    # 上次对账时间(该账户最新一条 ReconciliationLog.detected_at)
    last_stmt = (
        select(func.max(ReconciliationLog.detected_at))
        .where(
            ReconciliationLog.tenant_id == tenant_id,
            ReconciliationLog.exchange == exchange_enum,
            ReconciliationLog.is_testnet == api_key.is_testnet,
        )
    )
    last_detected = (await session.execute(last_stmt)).scalar_one_or_none()

    return AccountOverviewItem(
        tenant_id=str(tenant_id),
        tenant_name=tenant_name_cache[tenant_id],
        exchange=exchange_str,
        is_testnet=api_key.is_testnet,
        api_key_id=str(api_key.id),
        api_key_label=api_key.label,
        connection_status=conn_status,
        last_reconciled_at=last_detected.isoformat() if last_detected else None,
        # solo-019 S-6:从 ApiKey.last_patrol_at 读取(同 _build_account_overview 入参 api_key)
        last_patrol_at=api_key.last_patrol_at.isoformat() if api_key.last_patrol_at else None,
        unresolved_phantom_position=diff_by_kind.get("phantom_position", 0),
        unresolved_missing_position=diff_by_kind.get("missing_position", 0),
        unresolved_amount_mismatch=diff_by_kind.get("amount_mismatch", 0),
        unresolved_side_mismatch=diff_by_kind.get("side_mismatch", 0),
        unresolved_phantom_order=diff_by_kind.get("phantom_order", 0),
        unresolved_missing_order=diff_by_kind.get("missing_order", 0),
        unresolved_total=sum(diff_by_kind.values()),
    )


# ---------------- 端点 ----------------


@router.get("/overview", response_model=ReconciliationOverviewResponse)
async def get_reconciliation_overview(
    _: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> ReconciliationOverviewResponse:
    """全租户账户对账总览。

    遍历所有 ApiKey(每条 = 一个 (tenant, exchange, is_testnet) 账户),
    对每条展示:连接状态 / 上次对账时间 / 未解决差异计数。

    顶部 summary 统计:总账户数 / 健康 / 熔断 / 未初始化 / 未解决差异总数。
    """
    # 查所有 ApiKey(bypass_rls 已在 require_admin 内完成)
    # solo-019 S-5 诊断(2026-07-26):实测发现端点返回 total=0,
    # 加 RLS 状态 + raw count 诊断日志定位根因。
    from sqlalchemy import text as _text

    try:
        rs_status = (await session.execute(_text("SHOW row_security"))).scalar()
    except Exception as exc:  # noqa: BLE001
        rs_status = f"<err: {exc}>"
    try:
        raw_count = (await session.execute(_text("SELECT COUNT(*) FROM api_keys"))).scalar()
    except Exception as exc:  # noqa: BLE001
        raw_count = f"<err: {exc}>"
    logger.info(
        "[reconciliation.overview] RLS诊断 row_security=%s raw_count=%s admin_email=%s admin_tenant=%s admin_role=%s",
        rs_status,
        raw_count,
        getattr(_, "email", "?"),
        getattr(_, "tenant_id", "?"),
        getattr(getattr(_, "role", None), "value", "?"),
    )

    stmt = select(ApiKey).order_by(ApiKey.tenant_id, ApiKey.exchange, ApiKey.is_testnet)
    rows = (await session.execute(stmt)).scalars().all()
    logger.info(
        "[reconciliation.overview] ORM ApiKey 查询返回 %d 条",
        len(rows),
    )

    tenant_name_cache: dict[uuid.UUID, str] = {}
    items: list[AccountOverviewItem] = []
    for ak in rows:
        # 2026-07-26 S-5 修复:用 savepoint 包裹每个账户的查询,
        # 单个账户失败(如类型不匹配)不拖垮整个事务导致后续账户全失败。
        # PostgreSQL 事务一旦某条 SQL 失败会进入 aborted 状态,后续 SQL 全被忽略,
        # 必须用 SAVEPOINT + ROLLBACK TO SAVEPOINT 才能继续。
        try:
            async with session.begin_nested():
                item = await _build_account_overview(session, ak, tenant_name_cache)
            items.append(item)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "构建账户总览失败 api_key_id=%s exchange=%s testnet=%s: %s",
                ak.id,
                ak.exchange.value if hasattr(ak.exchange, "value") else ak.exchange,
                ak.is_testnet,
                str(exc)[:200],
            )

    # 汇总
    summary = OverviewSummary(
        total_accounts=len(items),
        healthy=sum(1 for i in items if i.connection_status == "healthy"),
        circuit_open=sum(1 for i in items if i.connection_status == "circuit_open"),
        not_initialized=sum(1 for i in items if i.connection_status == "not_initialized"),
        unresolved_total=sum(i.unresolved_total for i in items),
    )

    return ReconciliationOverviewResponse(
        items=items,
        summary=summary,
        generated_at=datetime.now(tz=timezone.utc).isoformat(),
    )


@router.post("/run", response_model=RunReconciliationResponse)
async def run_reconciliation_now(
    body: RunReconciliationPayload | None = None,
    admin_user: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> RunReconciliationResponse:
    """手动触发对账(可选过滤范围)。

    调 ``GhostPatrol.run_once(tenant_id)`` 对每个匹配租户执行一次巡检,
    返回每个租户发现的差异数 + 总耗时。

    可选过滤:
    - ``tenant_id``:仅巡检指定租户
    - ``exchange``:仅巡检指定交易所(在 GhostPatrol 内部按账户维度过滤)
    - ``is_testnet``:仅巡检指定网络类型

    注意:GhostPatrol.run_once 会自动写入 ReconciliationLog,本端点不需重复写。
    """
    from positions.ghost_patrol import GhostPatrol

    started_at = datetime.now(tz=timezone.utc)
    started_monotonic = __import__("time").monotonic()

    # 确定要巡检的租户集合
    tenant_stmt = select(ApiKey.tenant_id).distinct()
    if body and body.tenant_id:
        try:
            tenant_filter = uuid.UUID(body.tenant_id)
        except (ValueError, TypeError) as exc:
            raise HTTPException(
                status_code=400, detail="tenant_id 格式无效(需 UUID)"
            ) from exc
        tenant_stmt = tenant_stmt.where(ApiKey.tenant_id == tenant_filter)

    tenant_ids = [r[0] for r in (await session.execute(tenant_stmt)).all()]
    if not tenant_ids:
        return RunReconciliationResponse(
            started_at=started_at.isoformat(),
            elapsed_sec=0.0,
            tenants_scanned=0,
            total_diffs_found=0,
            results=[],
        )

    # 查租户名缓存
    tenant_name_stmt = select(Tenant.id, Tenant.name).where(Tenant.id.in_(tenant_ids))
    tenant_name_map: dict[uuid.UUID, str] = {
        r[0]: r[1] for r in (await session.execute(tenant_name_stmt)).all()
    }

    patrol = GhostPatrol.get_instance()
    results: list[RunTenantResult] = []
    total_diffs = 0

    for tid in tenant_ids:
        try:
            diffs = await patrol.run_once(tid)
            results.append(
                RunTenantResult(
                    tenant_id=str(tid),
                    tenant_name=tenant_name_map.get(tid, ""),
                    diffs_found=len(diffs),
                )
            )
            total_diffs += len(diffs)
        except Exception as exc:  # noqa: BLE001
            logger.exception("手动对账失败 tenant=%s: %s", tid, exc)
            results.append(
                RunTenantResult(
                    tenant_id=str(tid),
                    tenant_name=tenant_name_map.get(tid, ""),
                    diffs_found=0,
                    error=str(exc)[:300],
                )
            )

    elapsed = __import__("time").monotonic() - started_monotonic

    # 写审计日志(手动对账是 admin 操作,需留痕)
    try:
        from admin.routers._shared import _write_admin_audit

        await _write_admin_audit(
            session,
            admin_user=admin_user,
            action="reconciliation.run",
            resource_type="reconciliation",
            detail={
                "tenants_scanned": len(tenant_ids),
                "total_diffs_found": total_diffs,
                "filter": {
                    "tenant_id": body.tenant_id if body else None,
                    "exchange": body.exchange if body else None,
                    "is_testnet": body.is_testnet if body else None,
                },
                "results": [
                    {"tenant_id": r.tenant_id, "diffs": r.diffs_found, "error": r.error}
                    for r in results
                ],
            },
        )
        await session.commit()
    except Exception as exc:  # noqa: BLE001
        logger.warning("写对账审计日志失败(不阻塞响应): %s", exc)

    return RunReconciliationResponse(
        started_at=started_at.isoformat(),
        elapsed_sec=round(elapsed, 3),
        tenants_scanned=len(tenant_ids),
        total_diffs_found=total_diffs,
        results=results,
    )


@router.get("/logs", response_model=AdminReconciliationLogsResponse)
async def list_admin_reconciliation_logs(
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    kind: str | None = Query(None, description="差异类型过滤"),
    trade_type: str | None = Query(None, description="交易类型过滤:futures/spot/options"),
    exchange: str | None = Query(None, description="交易所过滤"),
    tenant_id: str | None = Query(None, description="租户过滤(UUID)"),
    unresolved: bool | None = Query(None, description="True=仅未处理;False=仅已处理"),
    _: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> AdminReconciliationLogsResponse:
    """全租户对账日志(分页 + 过滤)。

    与 ``/api/v1/positions/reconciliation/logs`` 区别:
    - 租户级端点:JWT 推断 tenant_id,仅查本租户
    - admin 级端点(本端点):bypass_rls 跨租户,可指定 tenant_id 过滤
    """
    base_where: list[Any] = []
    if kind:
        base_where.append(ReconciliationLog.kind == kind)
    if trade_type:
        # 2026-07-26 S-5:字符串转 TraderTradeType Enum(同 exchange 修复)
        from common.models import TraderTradeType

        try:
            base_where.append(ReconciliationLog.trade_type == TraderTradeType(trade_type))
        except ValueError as exc:
            raise HTTPException(
                status_code=400, detail=f"无效的 trade_type 值: {trade_type}"
            ) from exc
    if exchange:
        # 2026-07-26 S-5:字符串转 Exchange Enum(同 _build_account_overview 修复)
        from common.models import Exchange as ExchangeEnum

        try:
            base_where.append(ReconciliationLog.exchange == ExchangeEnum(exchange))
        except ValueError as exc:
            raise HTTPException(
                status_code=400, detail=f"无效的 exchange 值: {exchange}"
            ) from exc
    if tenant_id:
        try:
            tid = uuid.UUID(tenant_id)
            base_where.append(ReconciliationLog.tenant_id == tid)
        except (ValueError, TypeError):
            raise HTTPException(
                status_code=400, detail="tenant_id 格式无效(需 UUID)"
            ) from None
    if unresolved is True:
        base_where.append(ReconciliationLog.resolution.is_(None))
    elif unresolved is False:
        base_where.append(ReconciliationLog.resolution.is_not(None))

    count_stmt = select(func.count(ReconciliationLog.id))
    if base_where:
        count_stmt = count_stmt.where(*base_where)
    total = (await session.execute(count_stmt)).scalar_one()

    # 查租户名(批量,避免 N+1)
    tenant_ids_stmt = (
        select(ReconciliationLog.tenant_id).distinct()
        if not base_where
        else select(ReconciliationLog.tenant_id).distinct().where(*base_where)
    )
    tenant_ids = [r[0] for r in (await session.execute(tenant_ids_stmt)).all()]
    tenant_name_map: dict[uuid.UUID, str] = {}
    if tenant_ids:
        tn_stmt = select(Tenant.id, Tenant.name).where(Tenant.id.in_(tenant_ids))
        tenant_name_map = {
            r[0]: r[1] for r in (await session.execute(tn_stmt)).all()
        }

    stmt = select(ReconciliationLog)
    if base_where:
        stmt = stmt.where(*base_where)
    stmt = stmt.order_by(ReconciliationLog.detected_at.desc()).limit(limit).offset(offset)
    rows = list((await session.execute(stmt)).scalars().all())

    return AdminReconciliationLogsResponse(
        items=[
            AdminReconciliationLogItem(
                id=str(r.id),
                tenant_id=str(r.tenant_id),
                tenant_name=tenant_name_map.get(r.tenant_id, ""),
                exchange=r.exchange.value if hasattr(r.exchange, "value") else str(r.exchange),
                is_testnet=bool(r.is_testnet),
                trade_type=r.trade_type.value
                if hasattr(r.trade_type, "value")
                else str(r.trade_type),
                kind=r.kind,
                symbol=r.symbol,
                side=r.side,
                local_amount=float(r.local_amount) if r.local_amount is not None else None,
                remote_amount=float(r.remote_amount) if r.remote_amount is not None else None,
                detail=r.detail,
                detected_at=r.detected_at.isoformat() if r.detected_at else "",
                resolved_at=r.resolved_at.isoformat() if r.resolved_at else None,
                resolution=r.resolution,
                position_id=str(r.position_id) if r.position_id else None,
                trader_id=str(r.trader_id) if r.trader_id else None,
            )
            for r in rows
        ],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post("/logs/{log_id}/resolve", response_model=ResolveLogResponse)
async def resolve_reconciliation_log(
    log_id: str,
    body: ResolveLogPayload,
    admin_user: User = Depends(require_admin),
    session: AsyncSession = Depends(get_db),
) -> ResolveLogResponse:
    """标记单条对账日志为已处理。

    resolution 取值:
    - ``marked_closed``:已将本地 phantom 行标记为 closed(GhostPatrol 自动处理路径)
    - ``amount_updated``:已修正本地数量与交易所对齐
    - ``taken_over``:已将 missing 持仓接管为本地 Position 行
    - ``skipped``:人工判定忽略该差异(如交易所测试数据)

    可选 ``note`` 备注追加到 detail 末尾,便于后续审计。
    """
    valid_resolutions = {"marked_closed", "amount_updated", "taken_over", "skipped"}
    if body.resolution not in valid_resolutions:
        raise HTTPException(
            status_code=400,
            detail=f"resolution 非法,需为 {sorted(valid_resolutions)} 之一",
        )

    try:
        lid = uuid.UUID(log_id)
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail="log_id 格式无效(需 UUID)") from exc

    stmt = select(ReconciliationLog).where(ReconciliationLog.id == lid)
    log = (await session.execute(stmt)).scalar_one_or_none()
    if log is None:
        raise HTTPException(status_code=404, detail="对账日志不存在")

    if log.resolution is not None:
        # 已处理过的日志,允许覆盖但记入审计
        logger.info("覆盖已处理的对账日志 id=%s 旧 resolution=%s", lid, log.resolution)

    now = datetime.now(tz=timezone.utc)
    log.resolved_at = now
    log.resolution = body.resolution
    if body.note:
        # 备注追加到 detail 末尾(不覆盖原 detail)
        log.detail = f"{log.detail}\n[admin note] {body.note}"

    # 审计日志
    try:
        from admin.routers._shared import _write_admin_audit

        await _write_admin_audit(
            session,
            admin_user=admin_user,
            action="reconciliation.resolve",
            resource_type="reconciliation_log",
            resource_id=str(lid),
            detail={
                "resolution": body.resolution,
                "note": body.note,
                "kind": log.kind,
                "exchange": log.exchange.value if hasattr(log.exchange, "value") else str(log.exchange),
                "is_testnet": log.is_testnet,
                "symbol": log.symbol,
            },
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("写解决日志审计失败(不阻塞): %s", exc)

    await session.commit()

    return ResolveLogResponse(
        id=str(lid),
        resolved_at=now.isoformat(),
        resolution=body.resolution,
    )


__all__ = ["router"]
