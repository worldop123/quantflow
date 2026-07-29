"""策略自进化路由(16 / 17 / 18):RL 训练 / GA 寻优 / 进化日志 / 灰度晋升。

路由前缀由 ``main.py`` 挂载到 ``/api/v1/evolution``:
- POST /rl/train       触发 RL 在线训练 + 验证 + 灰度晋升
- POST /ga/optimize    触发 GA 参数寻优 + 验证 + 灰度上线
- GET  /logs           查询进化日志(分页 / 过滤)
- POST /promote        手动晋升灰度版本(canary → promoted)

权限:写操作(训练 / 寻优 / 晋升)需 tenant_admin / trader / risk 角色;
日志查询任何已认证用户可读。所有操作均在租户上下文(RLS)下进行。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ai.evolution.ga_optimizer import (
    ParamSpec,
    grid_strategy_param_space,
    rl_env_param_space,
    trend_strategy_param_space,
)
from ai.evolution.orchestrator import EvolutionOrchestrator
from ai.rl.gym_env import CryptoTradingEnv, compute_performance_metrics
from ai.rules.base_strategy import BaseStrategy
from common.config import settings
from common.db import get_db
from common.models import EvolutionLog, Role, StrategyVersion, User
from saas.dependencies import get_current_tenant, require_role

evolution_router = APIRouter()


# ---------------- schemas ----------------


class RLTrainRequest(BaseModel):
    """RL 训练请求。"""

    trader_id: str = Field(..., description="交易员 ID(用于隔离模型存盘目录)")
    strategy_id: str = Field(..., description="策略标识,如 rl_ppo_btc")
    exchange: str = Field("binance", description="交易所标识")
    symbol: str = Field("BTC/USDT", description="交易对")
    timeframe: str = Field(settings.default_analysis_timeframe, description="K 线周期"),
    limit: int = Field(1000, ge=50, le=10000, description="K 线回看长度")
    algorithm: str = Field("ppo", description="算法:ppo / sac")
    total_timesteps: int = Field(100_000, ge=1000, description="训练步数")
    use_ccxt: bool = Field(False, description="强制用 CCXT 拉取(忽略 DB)")
    is_testnet: bool = Field(False, description="CCXT testnet")
    env_kwargs: dict[str, Any] = Field(
        default_factory=dict, description="CryptoTradingEnv 参数(window/fee_rate 等)"
    )
    seed: int | None = Field(None, description="随机种子")


class KlinesSource(BaseModel):
    """GA 寻优回测的 K 线来源(真实历史 K 线)。"""

    exchange: str = Field("binance")
    symbol: str = Field("BTC/USDT")
    timeframe: str = Field(settings.default_analysis_timeframe)
    limit: int = Field(1000, ge=50, le=10000)
    use_ccxt: bool = Field(False)


class GAOptimizeRequest(BaseModel):
    """GA 参数寻优请求。"""

    strategy_id: str = Field(..., description="策略标识")
    preset: str | None = Field(
        None, description="预置参数空间:trend / grid / rl_env(与 param_specs 二选一)"
    )
    klines_source: KlinesSource = Field(default_factory=KlinesSource)
    trader_id: str | None = Field(None, description="交易员 ID(可选)")
    seed: int | None = Field(None)


class PromoteRequest(BaseModel):
    """手动灰度晋升请求。"""

    strategy_id: str = Field(..., description="策略标识")
    version: int | None = Field(
        None, description="指定版本号;空则晋升该策略最新 canary 版本"
    )
    traffic_pct: float = Field(
        100.0, ge=0.0, le=100.0, description="晋升后流量百分比(默认 100%)"
    )


class EvolutionLogRead(BaseModel):
    """进化日志条目。"""

    id: uuid.UUID
    type: str
    status: str
    approved: bool
    trader_id: uuid.UUID | None = None
    before_metrics: dict[str, Any]
    after_metrics: dict[str, Any]
    detail: dict[str, Any]
    created_at: datetime


# ---------------- 辅助:趋势策略回测函数(GA 寻优用) ----------------


def _trend_backtest_fn(klines: list[list[float]]):
    """构造趋势(MA 金叉死叉 long/flat)回测函数,供 GA 寻优。

    基于 ``BaseStrategy.sma / ema`` 计算快慢均线,快线在慢线之上时持有多头,
    否则空仓;考虑换手手续费。返回 ``compute_performance_metrics`` 指标。
    回测使用真实历史 K 线(由调用方从 TimescaleDB / CCXT 拉取)。
    """

    closes = [float(k[4]) for k in klines if len(k) >= 5]
    n = len(closes)
    # 手续费率(单边),与 RL 环境默认一致
    fee_rate = 0.001

    def _backtest(params: dict[str, Any]) -> dict[str, float]:
        fast_period = int(params.get("fast_period", 10))
        slow_period = int(params.get("slow_period", 30))
        ma_type = str(params.get("ma_type", "ema"))
        if slow_period <= fast_period or slow_period < 2 or fast_period < 1:
            return {"sharpe": 0.0, "max_drawdown": 1.0, "total_return": -1.0, "win_rate": 0.0}
        if n < slow_period + 2:
            return {"sharpe": 0.0, "max_drawdown": 0.0, "total_return": 0.0, "win_rate": 0.0}

        # 逐根计算快慢线,生成持仓信号(基于截至 t-1 的数据,避免未来函数)
        position: float = 0.0
        equity = 1.0
        net_curve: list[float] = [equity]
        for t in range(slow_period, n):
            hist = closes[:t]  # 截至上一根收盘
            if ma_type == "sma":
                fast = BaseStrategy.sma(hist, fast_period)
                slow = BaseStrategy.sma(hist, slow_period)
            else:
                fast = BaseStrategy.ema(hist, fast_period)
                slow = BaseStrategy.ema(hist, slow_period)
            if fast is None or slow is None:
                net_curve.append(equity)
                continue
            target = 1.0 if fast > slow else 0.0
            # 换手手续费
            if target != position:
                equity *= (1.0 - fee_rate * abs(target - position))
                position = target
            ret = (closes[t] / closes[t - 1] - 1.0) if closes[t - 1] > 0 else 0.0
            equity *= (1.0 + position * ret)
            net_curve.append(equity)
        return compute_performance_metrics(net_curve, 1.0)

    return _backtest


def _preset_param_space(preset: str) -> list[ParamSpec]:
    """按预置名返回参数空间。"""
    if preset == "trend":
        return trend_strategy_param_space()
    if preset == "grid":
        return grid_strategy_param_space()
    if preset == "rl_env":
        return rl_env_param_space()
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail=f"未知 preset: {preset}(可选 trend / grid / rl_env)",
    )


# ---------------- 路由 ----------------


@evolution_router.post("/rl/train", response_model=dict)
async def rl_train(
    req: RLTrainRequest,
    user: User = Depends(require_role(Role.tenant_admin, Role.trader, Role.risk)),
) -> dict[str, Any]:
    """触发 RL 在线训练 + walk-forward 验证 + 灰度晋升(16.2 / 16.3)。

    使用真实历史 K 线(TimescaleDB / CCXT)训练 PPO / SAC,验证通过后灰度上线。
    """
    orchestrator = EvolutionOrchestrator()
    outcome = await orchestrator.run_rl_evolution(
        tenant_id=user.tenant_id,
        trader_id=req.trader_id,
        strategy_id=req.strategy_id,
        exchange=req.exchange,
        symbol=req.symbol,
        timeframe=req.timeframe,
        limit=req.limit,
        algorithm=req.algorithm,
        total_timesteps=req.total_timesteps,
        use_ccxt=req.use_ccxt,
        is_testnet=req.is_testnet,
        env_kwargs=req.env_kwargs or None,
        seed=req.seed,
    )
    return {
        "path": outcome.path,
        "status": outcome.status,
        "approved": outcome.approved,
        "reason": outcome.reason,
        "detail": outcome.detail,
        "evolution_log_id": str(outcome.evolution_log_id) if outcome.evolution_log_id else None,
    }


@evolution_router.post("/ga/optimize", response_model=dict)
async def ga_optimize(
    req: GAOptimizeRequest,
    user: User = Depends(require_role(Role.tenant_admin, Role.trader, Role.risk)),
) -> dict[str, Any]:
    """触发 GA 参数寻优 + walk-forward 验证 + 灰度上线(17.1 / 17.2)。

    预置 ``trend`` 参数空间时使用趋势 MA 回测函数;其他预置需调用方自行扩展。
    回测使用真实历史 K 线(从 TimescaleDB / CCXT 拉取)。
    """
    param_specs = _preset_param_space(req.preset) if req.preset else trend_strategy_param_space()

    # 拉取真实历史 K 线
    try:
        env = await CryptoTradingEnv.create(
            exchange=req.klines_source.exchange,
            symbol=req.klines_source.symbol,
            timeframe=req.klines_source.timeframe,
            limit=req.klines_source.limit,
            use_ccxt=req.klines_source.use_ccxt,
        )
    except Exception as exc:  # noqa: BLE001
        from common.errors import safe_http_detail  # H14:脱敏
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=safe_http_detail(exc, "拉取 K 线失败,请稍后重试", context="evolution.ga_optimize"),
        ) from exc
    klines = env._klines.tolist()  # noqa: SLF001 - 复用 env 已拉取的真实 K 线

    # 构造回测函数(trend 预置);其他预置暂复用趋势回测骨架
    backtest_fn = _trend_backtest_fn(klines)

    orchestrator = EvolutionOrchestrator()
    outcome = await orchestrator.run_ga_evolution(
        tenant_id=user.tenant_id,
        strategy_id=req.strategy_id,
        param_specs=param_specs,
        backtest_fn=backtest_fn,
        klines=klines,
        trader_id=req.trader_id,
        seed=req.seed,
    )
    return {
        "path": outcome.path,
        "status": outcome.status,
        "approved": outcome.approved,
        "reason": outcome.reason,
        "detail": outcome.detail,
        "evolution_log_id": str(outcome.evolution_log_id) if outcome.evolution_log_id else None,
    }


@evolution_router.get("/logs", response_model=list[EvolutionLogRead])
async def list_logs(
    type: str | None = Query(None, description="过滤:rl / ga / reflection"),
    status_filter: str | None = Query(None, alias="status", description="状态过滤"),
    trader_id: uuid.UUID | None = Query(None, description="交易员 ID 过滤"),
    limit: int = Query(50, ge=1, le=500),
    user: User = Depends(get_current_tenant),
    session: AsyncSession = Depends(get_db),
) -> list[EvolutionLog]:
    """查询进化日志(按租户隔离,支持按类型 / 状态 / 交易员过滤)。"""
    q = select(EvolutionLog).where(EvolutionLog.tenant_id == user.tenant_id)
    if type:
        q = q.where(EvolutionLog.type == type)
    if status_filter:
        q = q.where(EvolutionLog.status == status_filter)
    if trader_id:
        q = q.where(EvolutionLog.trader_id == trader_id)
    q = q.order_by(EvolutionLog.created_at.desc()).limit(limit)
    result = await session.execute(q)
    return list(result.scalars().all())


@evolution_router.post("/promote", response_model=dict)
async def promote_version(
    req: PromoteRequest,
    user: User = Depends(require_role(Role.tenant_admin, Role.risk)),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """手动晋升灰度版本(canary → promoted),设置流量百分比。

    若指定 ``version`` 则晋升该版本;否则晋升该策略最新的 canary 版本。
    """
    q = select(StrategyVersion).where(
        StrategyVersion.tenant_id == user.tenant_id,
        StrategyVersion.strategy_id == req.strategy_id,
    )
    if req.version is not None:
        q = q.where(StrategyVersion.version == req.version)
    else:
        q = q.where(StrategyVersion.status == "canary")
    q = q.order_by(StrategyVersion.version.desc()).limit(1)
    result = await session.execute(q)
    sv = result.scalars().first()
    if sv is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"未找到可晋升的策略版本(strategy={req.strategy_id}, version={req.version})",
        )
    if sv.status == "promoted" and req.version is not None:
        # 已晋升的指定版本:仅更新流量
        pass
    sv.status = "promoted"
    sv.promoted_at = datetime.now(tz=timezone.utc)
    metrics = dict(sv.metrics) if sv.metrics else {}
    metrics["traffic_pct"] = req.traffic_pct
    sv.metrics = metrics
    detail = dict(sv.detail) if sv.detail else {}
    detail["promoted_by"] = str(user.id)
    detail["promoted_traffic_pct"] = req.traffic_pct
    sv.detail = detail
    await session.commit()
    return {
        "strategy_id": sv.strategy_id,
        "version": sv.version,
        "status": sv.status,
        "traffic_pct": req.traffic_pct,
        "promoted_at": sv.promoted_at.isoformat() if sv.promoted_at else None,
    }


__all__ = ["evolution_router"]
