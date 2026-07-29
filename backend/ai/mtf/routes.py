"""多周期 MTF 分析路由。

提供多周期共振分析与周期预设管理端点,全部需 JWT 鉴权 + 租户隔离
(复用 ``saas.dependencies.get_current_user``,RLS 上下文由其内置设置)。

路由前缀由 ``main.py`` 挂载到 ``/api/v1/mtf``:
- GET    /analyze              分析指定交易员的多周期共振(读 trader 配置的周期 / 交易对)
- GET    /analyze-symbol       分析指定币种的多周期共振(不依赖交易员)
- GET    /presets              列出周期预设(内置 + 租户自定义)
- POST   /presets              保存租户自定义预设
- DELETE /presets/{name}        删除租户自定义预设
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ai.mtf.analyzer import MTFAnalyzer
from ai.mtf.presets import (
    delete_preset,
    list_builtin_presets,
    list_tenant_presets,
    resolve_timeframes_async,
    save_preset,
)
from common.db import AsyncSessionLocal, get_db
from common.models import KlineRecord, Trader, User
from saas.dependencies import get_current_user

logger = logging.getLogger(__name__)

mtf_router = APIRouter()

# 各周期加载 K 线根数(与 orchestrator 默认一致)
_KLINE_LIMIT = 200


# ---------------- schemas ----------------


class PresetWrite(BaseModel):
    """租户自定义周期预设写入。"""

    name: str = Field(..., min_length=1, max_length=64, description="预设名(同租户下唯一)")
    timeframes: list[str] = Field(
        ..., min_length=1, description="周期列表,如 ['5m','15m','1h']"
    )


# ---------------- K 线加载辅助 ----------------


async def _load_klines_as_lists(
    exchange: str, symbol: str, timeframe: str, limit: int = _KLINE_LIMIT
) -> list[list[float]]:
    """从 TimescaleDB 加载指定币种 / 周期 K 线(最近 limit 根,时间正序)。

    返回 ``[open_time, open, high, low, close, volume]`` 列表(与策略层约定一致,
    供 ``MTFAnalyzer`` / ``calculate_indicators`` 直接消费)。DB 不可用时返回空列表。
    """
    if limit <= 0:
        return []
    try:
        async with AsyncSessionLocal() as session:
            result = await session.execute(
                select(KlineRecord)
                .where(
                    KlineRecord.exchange == exchange,
                    KlineRecord.symbol == symbol,
                    KlineRecord.timeframe == timeframe,
                )
                .order_by(KlineRecord.open_time.desc())
                .limit(limit)
            )
            rows = list(result.scalars().all())
    except Exception as exc:  # noqa: BLE001 - DB 不可用降级为空
        logger.warning(
            "[mtf.routes] 读取 K 线失败 %s %s %s: %s",
            exchange,
            symbol,
            timeframe,
            exc,
        )
        return []
    # 反转为时间正序
    rows.reverse()
    return [
        [r.open_time, float(r.open), float(r.high), float(r.low), float(r.close), float(r.volume)]
        for r in rows
    ]


async def _run_analysis(
    exchange: str, symbol: str, timeframes: list[str]
) -> dict[str, Any]:
    """加载多周期 K 线并执行 MTF 分析,返回 ``MTFResult.to_dict()``。"""
    per_tf_klines: dict[str, list[list[float]]] = {}
    for tf in timeframes:
        klines = await _load_klines_as_lists(exchange, symbol, tf)
        if klines:
            per_tf_klines[tf] = klines
    analyzer = MTFAnalyzer(timeframes=timeframes)
    result = analyzer.analyze(per_tf_klines)
    return result.to_dict()


def _trader_exchange(trader: Trader) -> str:
    """从 Trader 提取交易所字符串标识(Exchange 为 str 枚举)。"""
    ex = trader.exchange
    return ex.value if hasattr(ex, "value") else str(ex)


# ---------------- 分析接口 ----------------


@mtf_router.get("/analyze")
async def analyze_trader_mtf(
    trader_id: uuid.UUID = Query(..., description="交易员 ID"),
    preset_name: str | None = Query(
        None, description="周期预设名(内置 / 租户自定义),覆盖交易员配置"
    ),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """分析指定交易员绑定的交易对在多周期下的共振情况。

    周期来源优先级:``preset_name``(租户自定义 > 内置)> 交易员配置
    ``kline_timeframes`` > 默认 ``full``。交易对取该交易员 ``symbols[0]``,
    交易所取 ``trader.exchange``。
    """
    # 查询交易员(RLS 已由 get_current_user 设置租户上下文)
    result = await session.execute(select(Trader).where(Trader.id == trader_id))
    trader = result.scalar_one_or_none()
    if trader is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="交易员不存在"
        )
    if not trader.symbols:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="该交易员未配置交易对"
        )

    symbol = trader.symbols[0]
    exchange = _trader_exchange(trader)

    config = trader.config or {}
    cfg_timeframes = config.get("kline_timeframes")
    tenant_id = str(user.tenant_id)

    if preset_name:
        timeframes = await resolve_timeframes_async(None, tenant_id, preset_name)
    elif cfg_timeframes:
        timeframes = await resolve_timeframes_async(cfg_timeframes, tenant_id)
    else:
        timeframes = await resolve_timeframes_async(None, tenant_id)

    if not timeframes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="未解析出有效周期组合"
        )

    payload = await _run_analysis(exchange, symbol, timeframes)
    payload["exchange"] = exchange
    payload["symbol"] = symbol
    return payload


@mtf_router.get("/analyze-symbol")
async def analyze_symbol_mtf(
    exchange: str = Query(..., description="交易所标识,如 binance"),
    symbol: str = Query(..., description="交易对,如 BTC/USDT"),
    timeframes: str | None = Query(
        None, description='周期列表(逗号分隔,如 "1h,4h,1d")'
    ),
    preset_name: str | None = Query(None, description="周期预设名"),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """分析指定币种的多周期共振(不依赖交易员)。

    周期来源:``timeframes``(逗号分隔)优先;其次 ``preset_name``;否则默认 ``full``。
    """
    tenant_id = str(user.tenant_id)
    if timeframes:
        tf_list = [t.strip() for t in timeframes.split(",") if t.strip()]
    else:
        tf_list = await resolve_timeframes_async(None, tenant_id, preset_name)

    if not tf_list:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="未指定有效周期"
        )

    payload = await _run_analysis(exchange, symbol, tf_list)
    payload["exchange"] = exchange
    payload["symbol"] = symbol
    return payload


# ---------------- 预设管理 ----------------


@mtf_router.get("/presets")
async def list_presets(user: User = Depends(get_current_user)) -> dict[str, Any]:
    """列出周期预设:内置(scalper/intraday/swing/position/full)+ 租户自定义。"""
    builtin = list_builtin_presets()
    tenant = await list_tenant_presets(str(user.tenant_id))
    return {"builtin": builtin, "tenant": tenant}


@mtf_router.post("/presets")
async def create_preset(
    payload: PresetWrite, user: User = Depends(get_current_user)
) -> dict[str, bool]:
    """保存租户自定义周期预设(存 Redis,键含 tenant_id 隔离)。"""
    ok = await save_preset(str(user.tenant_id), payload.name, payload.timeframes)
    if not ok:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="预设保存失败(存储不可用)",
        )
    return {"ok": True}


@mtf_router.delete("/presets/{name}")
async def remove_preset(
    name: str, user: User = Depends(get_current_user)
) -> dict[str, bool]:
    """删除租户自定义周期预设(内置预设不可删)。"""
    ok = await delete_preset(str(user.tenant_id), name)
    if not ok:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="预设删除失败(存储不可用)",
        )
    return {"ok": True}


__all__ = ["mtf_router"]
