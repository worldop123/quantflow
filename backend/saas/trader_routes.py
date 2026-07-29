"""AI 交易员 CRUD + 生命周期路由(补全前端 tradersApi 对应的后端接口)。

路由前缀 ``/api/v1/traders``,与 ``execution_routes`` 同前缀共存:
- 本模块:列表 / 创建 / 详情 / 修改 / 删除 / 启动 / 停止 / 暂停 / 恢复
- execution_routes:testnet-trade / orders / positions / reconcile / status

为避免端点重复,``/{trader_id}/status`` 仅保留在 execution_routes,本模块不重复。
所有路由需 JWT 鉴权 + 租户上下文(RLS 自动隔离),并对 trader.tenant_id 做显式
二次校验(防御编程,与 execution_routes 的 ``_load_trader_or_404`` 一致)。

生命周期接口委托 ``TraderEngine`` 单例:start/stop/pause/resume;创建委托
``TraderEngine.create_trader``(含租户配额校验)。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ai.trader_engine import get_trader_engine
from common.db import get_db
from common.errors import safe_http_detail, sanitize_error_detail
from common.models import (
    ApiKey,
    Exchange,
    Role,
    Trader,
    TraderRiskLevel,
    TraderStatus,
    TraderTradeType,
)
from saas.dependencies import require_role

logger = logging.getLogger(__name__)

trader_router = APIRouter(prefix="/api/v1/traders", tags=["traders"])


# ---------------- 请求 / 响应模型 ----------------


class TraderCreate(BaseModel):
    """创建交易员请求(与前端 ``TraderCreateInput`` 对齐)。

    exchange / trade_type / risk_level 由前端以字符串值传入,路由层归一为枚举
    再交给 ``TraderEngine.create_trader``。strategy_params / testnet /
    take_profit_pct / stop_loss_pct 透传到 ``Trader.config``。

    2026-07-25 新增字段(按用途三选器 + 绑定用户 API Key):
    - ``decision_model`` / ``analysis_model`` / ``evolution_model``:三个用途的
      LLM 模型选择(向后兼容旧 ``llm_model`` 字段,旧字段保留但优先级低于新字段);
    - ``api_key_id``:绑定用户自己的 API Key;若提供,则 ``testnet`` 由该 Key 的
      ``is_testnet`` 推导(忽略 payload.testnet);若未提供,回退到旧版行为
      (按 tenant+exchange+testnet 取最新 Key)。
    """

    name: str = Field(min_length=1, max_length=128)
    exchange: str
    trade_type: str
    symbols: list[str] = Field(min_length=1)
    strategy_plugin: str
    strategy_params: dict[str, Any] = Field(default_factory=dict)
    ai_engine_plugin: str | None = None
    llm_model: str | None = None  # 向后兼容旧前端
    # 新版按用途分三个模型选择器(2026-07-25)
    decision_model: str | None = None
    analysis_model: str | None = None
    evolution_model: str | None = None
    # 绑定的用户 API Key id(2026-07-25);为空则回退旧版按租户+交易所+testnet 取最新
    api_key_id: uuid.UUID | None = None
    risk_level: str = TraderRiskLevel.medium.value
    capital_usd: float = Field(gt=0)
    testnet: bool = False  # 旧前端兼容;api_key_id 非空时由 Key 推导,忽略本字段
    take_profit_pct: float | None = None
    stop_loss_pct: float | None = None
    auto_start: bool = False
    # 2026-07-27:K 线时间段 + 投喂根数配置(用户要求 AI 添加交易员时可配 K 线周期)。
    # kline_timeframes:
    #   - None/[]: 回退策略默认(通常 ["1m","1h"])
    #   - ["auto"]: AI 全自动决策(orchestrator 按波动率/币种特征动态选周期)
    #   - ["all"]: 全部标准时间段(1m/3m/5m/15m/30m/1h/2h/4h/6h/8h/12h/1d/3d/1w/1M)
    #   - ["1m","1h",...]: 手动指定具体周期组合
    # kline_limit: 每个 timeframe 投喂的 K 线根数(默认 300,范围 50~2000)
    kline_timeframes: list[str] | None = None
    kline_limit: int | None = Field(default=None, ge=50, le=2000)


class TraderUpdate(BaseModel):
    """修改交易员配置请求(部分更新,仅允许改可变字段)。

    exchange / trade_type / strategy_plugin 等核心字段一经创建不可改(改它们
    等价于换一个交易员,应重建);此处仅放开 name / risk_level / capital_usd /
    config(策略参数 / 止盈止损 / 模拟盘) / 模型选择器 / API Key 等运行期可调字段。
    """

    name: str | None = Field(default=None, min_length=1, max_length=128)
    risk_level: str | None = None
    capital_usd: float | None = Field(default=None, gt=0)
    strategy_params: dict[str, Any] | None = None
    testnet: bool | None = None
    take_profit_pct: float | None = None
    stop_loss_pct: float | None = None
    # 2026-07-25:模型选择器 + API Key 可运行期切换
    decision_model: str | None = None
    analysis_model: str | None = None
    evolution_model: str | None = None
    api_key_id: uuid.UUID | None = None


class TraderRead(BaseModel):
    """交易员响应(与前端 ``Trader`` 接口对齐,枚举/Decimal 序列化为值)。"""

    id: str
    name: str
    exchange: str
    trade_type: str
    symbols: list[str]
    strategy_plugin: str
    ai_engine_plugin: str | None = None
    llm_model: str | None = None  # 向后兼容(= decision_model)
    # 2026-07-25:按用途分三个模型选择器
    decision_model: str | None = None
    analysis_model: str | None = None
    evolution_model: str | None = None
    # 2026-07-25:绑定的用户 API Key 信息(label + testnet 从 Key 推导)
    api_key_id: str | None = None
    api_key_label: str | None = None
    risk_level: str
    capital_usd: float
    status: str
    testnet: bool = False  # 由 api_key_id 推导;无 Key 时回退 config.is_testnet
    take_profit_pct: float | None = None
    stop_loss_pct: float | None = None
    created_at: str = ""
    updated_at: str = ""


# 注:前端 tradersApi.list() 期望裸数组 Trader[](用 Array.isArray 判定),
# 故列表端点直接返回 list[TraderRead] 而非分页信封;分页仍通过 page/page_size
# 查询参数支持,便于未来前端升级为分页组件。


# ---------------- 辅助:枚举归一 ----------------


def _to_exchange(value: str) -> Exchange:
    """字符串 -> Exchange 枚举(大小写不敏感,前端可能传 "Binance")。"""
    try:
        return Exchange(value.lower())
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"不支持的交易所: {value}",
        ) from exc


def _to_trade_type(value: str) -> TraderTradeType:
    try:
        return TraderTradeType(value.lower())
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"不支持的交易类型: {value}",
        ) from exc


def _to_risk_level(value: str) -> TraderRiskLevel:
    try:
        return TraderRiskLevel(value.lower())
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"不支持的风险等级: {value}",
        ) from exc


def _enum_val(v: Any) -> str:
    """枚举 -> 字符串值(非枚举原样返回)。"""
    return v.value if hasattr(v, "value") else str(v)


# ---------------- 辅助:加载 + 序列化 ----------------


async def _load_trader_or_404(
    session: AsyncSession,
    trader_id: uuid.UUID,
    tenant_id: uuid.UUID,
) -> Trader:
    """加载交易员,RLS 已按 tenant_id 隔离;不存在或跨租户则 404。"""
    result = await session.execute(select(Trader).where(Trader.id == trader_id))
    trader = result.scalar_one_or_none()
    if trader is None or trader.tenant_id != tenant_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="交易员不存在或无权访问",
        )
    return trader


def _trader_to_read(t: Trader, api_key: ApiKey | None = None) -> TraderRead:
    """Trader ORM -> TraderRead(testnet / 止盈止损 从 config / api_key 推导)。

    Args:
        t: Trader ORM 行。
        api_key: 可选,调用方预查的关联 ApiKey(避免 N+1,列表场景由调用方批量预查
            后传入);为 None 时仅返回 ``api_key_id``,label 留空。

    2026-07-25 新增字段推导:
    - ``decision_model`` / ``analysis_model`` / ``evolution_model``:从新列直接读;
      ``llm_model`` 向后兼容旧前端,优先取 ``decision_model``,空则回退旧 ``llm_model``。
    - ``api_key_id`` / ``api_key_label``:从绑定关系读;``testnet`` 优先从 api_key
      的 ``is_testnet`` 推导(绑了 Key 就以 Key 为准),无 Key 时回退 config.is_testnet。
    """
    cfg = t.config or {}
    decision_model = getattr(t, "decision_model", None)
    analysis_model = getattr(t, "analysis_model", None)
    evolution_model = getattr(t, "evolution_model", None)
    api_key_id_val = getattr(t, "api_key_id", None)
    # testnet 推导:绑了 Key 以 Key 为准,否则回退 config
    if api_key is not None:
        is_testnet = bool(api_key.is_testnet)
        api_key_label = api_key.label
    else:
        is_testnet = bool(cfg.get("is_testnet", False))
        api_key_label = None
    return TraderRead(
        id=str(t.id),
        name=t.name,
        exchange=_enum_val(t.exchange),
        trade_type=_enum_val(t.trade_type),
        symbols=list(t.symbols or []),
        strategy_plugin=t.strategy_plugin,
        ai_engine_plugin=t.ai_engine_plugin,
        # 向后兼容旧前端:llm_model 优先取 decision_model
        llm_model=decision_model or t.llm_model,
        decision_model=decision_model,
        analysis_model=analysis_model,
        evolution_model=evolution_model,
        api_key_id=str(api_key_id_val) if api_key_id_val else None,
        api_key_label=api_key_label,
        risk_level=_enum_val(t.risk_level),
        capital_usd=float(t.capital_usd),
        status=_enum_val(t.status),
        testnet=is_testnet,
        take_profit_pct=cfg.get("take_profit_pct"),
        stop_loss_pct=cfg.get("stop_loss_pct"),
        created_at=t.created_at.isoformat() if t.created_at else "",
        updated_at=t.updated_at.isoformat() if t.updated_at else "",
    )


async def _batch_load_api_keys(
    session: AsyncSession, traders: list[Trader]
) -> dict[uuid.UUID, ApiKey]:
    """批量预查 traders 绑定的 ApiKey(避免列表场景 N+1 查询)。

    返回 ``{trader.api_key_id: ApiKey}`` 映射;未绑 Key 的 trader 不在映射中。
    """
    key_ids = {
        getattr(t, "api_key_id", None)
        for t in traders
        if getattr(t, "api_key_id", None) is not None
    }
    if not key_ids:
        return {}
    result = await session.execute(select(ApiKey).where(ApiKey.id.in_(key_ids)))
    return {k.id: k for k in result.scalars().all()}


# ---------------- CRUD ----------------


@trader_router.get("", response_model=list[TraderRead])
async def list_traders(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    user=Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)
    ),
    session: AsyncSession = Depends(get_db),
) -> list[TraderRead]:
    """列出当前租户的交易员(按创建时间倒序,支持 page/page_size 分页查询参数)。

    返回裸数组以匹配前端 ``tradersApi.list()`` 的 ``Array.isArray`` 约定。
    RLS 已按 tenant_id 隔离,此处显式带 tenant_id 过滤仅为可读性 + 索引命中。
    """
    tenant_id = user.tenant_id
    result = await session.execute(
        select(Trader)
        .where(Trader.tenant_id == tenant_id)
        .order_by(Trader.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    traders = list(result.scalars().all())
    # 批量预查绑定的 ApiKey(避免 N+1,同时校验租户隔离:只取本租户的 Key)
    key_map = await _batch_load_api_keys(session, traders)
    # 过滤掉跨租户的 Key(防御:api_key_id 虽来自本租户 trader,但 Key 可能已删/换租户)
    out: list[TraderRead] = []
    for t in traders:
        api_key = None
        kid = getattr(t, "api_key_id", None)
        if kid is not None:
            api_key = key_map.get(kid)
            # 跨租户 Key 不返回(防御性,正常情况不会发生)
            if api_key is not None and api_key.tenant_id != tenant_id:
                api_key = None
        out.append(_trader_to_read(t, api_key))
    return out


@trader_router.post(
    "",
    response_model=TraderRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_trader(
    payload: TraderCreate,
    user=Depends(require_role(Role.tenant_admin, Role.trader)),
    session: AsyncSession = Depends(get_db),
) -> TraderRead:
    """创建 AI 交易员(委托 ``TraderEngine.create_trader``,含租户配额校验)。

    前端传入的 exchange / trade_type / risk_level 在此归一为枚举;strategy_params /
    止盈止损 透传到 ``Trader.config``。``auto_start=true`` 时创建后立即启动。

    2026-07-25 新增:
    - 三个模型选择器(decision/analysis/evolution)透传到 ``Trader`` 新列;
      若未提供则回退旧 ``llm_model`` 字段(向后兼容)。
    - ``api_key_id`` 非空时:校验该 Key 属于本租户 + 该交易所,并以其 ``is_testnet``
      推导 ``config.is_testnet``(忽略 payload.testnet);为空时回退 payload.testnet。
    """
    engine = get_trader_engine()

    # 解析 api_key_id(若提供,校验归属 + 推导 testnet)
    resolved_is_testnet = payload.testnet
    api_key_obj: ApiKey | None = None
    if payload.api_key_id is not None:
        key_result = await session.execute(
            select(ApiKey).where(ApiKey.id == payload.api_key_id)
        )
        api_key_obj = key_result.scalar_one_or_none()
        if api_key_obj is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="所选 API Key 不存在",
            )
        if api_key_obj.tenant_id != user.tenant_id:
            # 跨租户 Key 不允许绑定(防御性,RLS 已隔离但显式校验更安全)
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="无权绑定该 API Key",
            )
        # 校验交易所一致(避免用户绑了别的交易所的 Key)
        if _enum_val(api_key_obj.exchange).lower() != payload.exchange.lower():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"API Key 的交易所({_enum_val(api_key_obj.exchange)})与所选交易所({payload.exchange})不一致",
            )
        # 绑了 Key 就以 Key 的 is_testnet 为准
        resolved_is_testnet = bool(api_key_obj.is_testnet)

    # 三个模型选择器:未提供时回退旧 llm_model(向后兼容)
    decision_model = payload.decision_model or payload.llm_model
    analysis_model = payload.analysis_model or payload.llm_model
    evolution_model = payload.evolution_model or payload.llm_model

    config: dict[str, Any] = {
        "user_id": str(user.id),
        "name": payload.name,
        "exchange": _to_exchange(payload.exchange),
        "trade_type": _to_trade_type(payload.trade_type),
        "symbols": list(payload.symbols),
        "strategy_plugin": payload.strategy_plugin,
        "ai_engine_plugin": payload.ai_engine_plugin or None,
        "llm_model": decision_model,  # 向后兼容旧字段
        "decision_model": decision_model,
        "analysis_model": analysis_model,
        "evolution_model": evolution_model,
        "api_key_id": payload.api_key_id,
        "risk_level": _to_risk_level(payload.risk_level),
        "capital_usd": payload.capital_usd,
        "config": {
            "strategy_params": payload.strategy_params,
            "is_testnet": resolved_is_testnet,
            "take_profit_pct": payload.take_profit_pct,
            "stop_loss_pct": payload.stop_loss_pct,
            # 2026-07-27:K 线配置(顶层,供 trader_engine / orchestrator 直接读取)
            **({"kline_timeframes": payload.kline_timeframes}
               if payload.kline_timeframes else {}),
            **({"kline_limit": payload.kline_limit}
               if payload.kline_limit is not None else {}),
        },
    }

    try:
        trader = await engine.create_trader(user.tenant_id, config)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=sanitize_error_detail(exc, context="trader.create"),
        ) from exc

    if payload.auto_start:
        try:
            await engine.start_trader(trader.id)
        except Exception as exc:  # noqa: BLE001 - 启动失败不回滚创建,记录即可
            logger.warning("交易员 %s 自动启动失败: %s", trader.id, exc)
        # 2026-07-26 STAB 修复:trader 由 engine.create_trader() 在内部 session 创建并返回,
        # 脱离了 engine 的内部 session 后变为 detached 状态。route 的 session 不持有该实例,
        # 直接 session.refresh(trader) 会抛 InvalidRequestError:
        # "Instance is not persistent within this Session"(导致 500 Internal Server Error)。
        # 改为用 route session 重新查询,取最新 status(starting/running)。
        from common.models import Trader as _TraderModel  # noqa: PLC0415
        fresh_trader = await session.get(_TraderModel, trader.id)
        if fresh_trader is not None:
            trader = fresh_trader

    return _trader_to_read(trader, api_key_obj)


@trader_router.get("/{trader_id}", response_model=TraderRead)
async def get_trader(
    trader_id: uuid.UUID,
    user=Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)
    ),
    session: AsyncSession = Depends(get_db),
) -> TraderRead:
    """查询交易员详情。"""
    trader = await _load_trader_or_404(session, trader_id, user.tenant_id)
    # 预查绑定的 ApiKey(若跨租户则不返回,防御性)
    api_key_obj: ApiKey | None = None
    kid = getattr(trader, "api_key_id", None)
    if kid is not None:
        key_result = await session.execute(select(ApiKey).where(ApiKey.id == kid))
        api_key_obj = key_result.scalar_one_or_none()
        if api_key_obj is not None and api_key_obj.tenant_id != user.tenant_id:
            api_key_obj = None
    return _trader_to_read(trader, api_key_obj)


@trader_router.put("/{trader_id}", response_model=TraderRead)
async def update_trader(
    trader_id: uuid.UUID,
    payload: TraderUpdate,
    user=Depends(require_role(Role.tenant_admin, Role.trader)),
    session: AsyncSession = Depends(get_db),
) -> TraderRead:
    """修改交易员可变配置(name / risk_level / capital_usd / 策略参数 / 止盈止损 / 模拟盘 / 模型 / API Key)。

    核心字段(exchange / trade_type / strategy_plugin)不可改;运行中交易员改策略参数
    会在下一轮决策生效(worker 每轮从 trader.config 读取)。``config`` 采用合并更新,
    未提供的键保留原值。

    2026-07-25 新增:可运行期切换三个模型选择器 + 绑定 / 解绑 API Key。
    切换 API Key 时,``config.is_testnet`` 自动按新 Key 的 ``is_testnet`` 推导
    (无需前端额外传 testnet)。
    """
    trader = await _load_trader_or_404(session, trader_id, user.tenant_id)

    if payload.name is not None:
        trader.name = payload.name
    if payload.risk_level is not None:
        trader.risk_level = _to_risk_level(payload.risk_level)
    if payload.capital_usd is not None:
        trader.capital_usd = payload.capital_usd

    # 2026-07-25:模型选择器更新(可直接 setattr,新列已由迁移补齐)
    if payload.decision_model is not None:
        trader.decision_model = payload.decision_model
        # 同步旧字段 llm_model(向后兼容,Worker 旧代码可能仍读 llm_model)
        trader.llm_model = payload.decision_model
    if payload.analysis_model is not None:
        trader.analysis_model = payload.analysis_model
    if payload.evolution_model is not None:
        trader.evolution_model = payload.evolution_model

    # 2026-07-25:API Key 切换(校验归属 + 交易所一致 + 推导 testnet)
    api_key_obj: ApiKey | None = None
    if payload.api_key_id is not None:
        key_result = await session.execute(
            select(ApiKey).where(ApiKey.id == payload.api_key_id)
        )
        api_key_obj = key_result.scalar_one_or_none()
        if api_key_obj is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="所选 API Key 不存在",
            )
        if api_key_obj.tenant_id != user.tenant_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="无权绑定该 API Key",
            )
        if _enum_val(api_key_obj.exchange).lower() != _enum_val(trader.exchange).lower():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"API Key 的交易所({_enum_val(api_key_obj.exchange)})与交易员交易所({_enum_val(trader.exchange)})不一致",
            )
        trader.api_key_id = api_key_obj.id
        # 绑了 Key 就以 Key 的 is_testnet 为准(覆盖 config)
        cfg = dict(trader.config or {})
        cfg["is_testnet"] = bool(api_key_obj.is_testnet)
        trader.config = cfg
    elif payload.testnet is not None:
        # 未切换 Key 但显式传 testnet:兼容旧前端
        cfg = dict(trader.config or {})
        cfg["is_testnet"] = payload.testnet
        trader.config = cfg

    cfg = dict(trader.config or {})
    if payload.strategy_params is not None:
        cfg["strategy_params"] = payload.strategy_params
    if payload.take_profit_pct is not None:
        cfg["take_profit_pct"] = payload.take_profit_pct
    if payload.stop_loss_pct is not None:
        cfg["stop_loss_pct"] = payload.stop_loss_pct
    trader.config = cfg

    await session.commit()
    await session.refresh(trader)
    return _trader_to_read(trader, api_key_obj)


@trader_router.delete("/{trader_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_trader(
    trader_id: uuid.UUID,
    user=Depends(require_role(Role.tenant_admin)),
    session: AsyncSession = Depends(get_db),
) -> None:
    """删除交易员(仅租户管理员)。

    先停止运行中的 worker(若有),再从 DB 删除记录。关联的订单 / 持仓 / 决策日志
    由外键 ON DELETE 级联或保留为历史(取决于表定义),此处仅删 traders 行。
    """
    trader = await _load_trader_or_404(session, trader_id, user.tenant_id)

    # 先停止 worker(若运行中),释放行情订阅与协程
    if trader.status != TraderStatus.stopped:
        try:
            await get_trader_engine().stop_trader(trader_id, close_positions=False)
        except Exception as exc:  # noqa: BLE001 - 停止失败不阻断删除
            logger.warning("删除前停止交易员 %s 异常: %s", trader_id, exc)

    # stop_trader 在独立事务中改了 status,本会话需重新同步后再删
    await session.refresh(trader)
    await session.delete(trader)
    await session.commit()


# ---------------- 生命周期 ----------------


@trader_router.post("/{trader_id}/start", response_model=TraderRead)
async def start_trader(
    trader_id: uuid.UUID,
    user=Depends(require_role(Role.tenant_admin, Role.trader)),
    session: AsyncSession = Depends(get_db),
) -> TraderRead:
    """启动交易员(委托 ``TraderEngine.start_trader``)。"""
    trader = await _load_trader_or_404(session, trader_id, user.tenant_id)
    try:
        await get_trader_engine().start_trader(trader.id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=sanitize_error_detail(exc, context="trader.start"),
        ) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=safe_http_detail(exc, "交易员启动失败,请检查交易员状态与配置", context="trader.start"),
        ) from exc
    await session.refresh(trader)
    return _trader_to_read(trader)


@trader_router.post("/{trader_id}/stop", response_model=TraderRead)
async def stop_trader(
    trader_id: uuid.UUID,
    user=Depends(require_role(Role.tenant_admin, Role.trader)),
    session: AsyncSession = Depends(get_db),
) -> TraderRead:
    """停止交易员(委托 ``TraderEngine.stop_trader``)。"""
    trader = await _load_trader_or_404(session, trader_id, user.tenant_id)
    await get_trader_engine().stop_trader(trader.id, close_positions=False)
    await session.refresh(trader)
    return _trader_to_read(trader)


@trader_router.post("/{trader_id}/pause", response_model=TraderRead)
async def pause_trader(
    trader_id: uuid.UUID,
    user=Depends(require_role(Role.tenant_admin, Role.trader)),
    session: AsyncSession = Depends(get_db),
) -> TraderRead:
    """暂停交易员(委托 ``TraderEngine.pause_trader``,worker 保留但不决策)。"""
    trader = await _load_trader_or_404(session, trader_id, user.tenant_id)
    await get_trader_engine().pause_trader(trader.id)
    await session.refresh(trader)
    return _trader_to_read(trader)


@trader_router.post("/{trader_id}/resume", response_model=TraderRead)
async def resume_trader(
    trader_id: uuid.UUID,
    user=Depends(require_role(Role.tenant_admin, Role.trader)),
    session: AsyncSession = Depends(get_db),
) -> TraderRead:
    """恢复暂停的交易员(委托 ``TraderEngine.resume_trader``)。"""
    trader = await _load_trader_or_404(session, trader_id, user.tenant_id)
    await get_trader_engine().resume_trader(trader.id)
    await session.refresh(trader)
    return _trader_to_read(trader)


__all__ = ["trader_router"]
