"""RL 预置模型路由(SD-3)。

路由前缀 ``/api/v1/rl``(由 ``main.py`` 挂载):
- GET  /preset-models   列出全部可用预置 RL 模型(BTC/ETH 1h PPO 等)

供前端交易员表单展示"预置模型可用性"与"预置/自训练"状态标识。
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from common.models import Role, User
from saas.dependencies import require_role

from ai.rl.preset import list_preset_models

logger = logging.getLogger(__name__)

rl_router = APIRouter()


class PresetModelRead(BaseModel):
    """预置模型信息(供前端展示)。"""

    symbol: str
    timeframe: str
    algorithm: str = "ppo"
    version: int = 1
    is_preset: bool = True
    total_timesteps: int = 0
    train_metrics: dict[str, Any] = Field(default_factory=dict)
    description: str = ""
    filename: str = ""


class PresetModelListResponse(BaseModel):
    """预置模型列表响应。"""

    items: list[PresetModelRead]
    total: int
    # 预置模型目录是否就绪(目录存在即 True)
    available: bool


@rl_router.get("/preset-models", response_model=PresetModelListResponse)
async def list_preset_models_endpoint(
    user: User = Depends(
        require_role(Role.tenant_admin, Role.trader, Role.risk, Role.viewer)
    ),
) -> PresetModelListResponse:
    """列出全部可用的预置 RL 模型。

    返回 ``preset_models/`` 目录下已训练的预置模型清单(BTC/ETH 1h PPO),
    供前端交易员表单展示"预置模型可用"标识。无预置模型时返回空列表 + available=False。
    """
    models = list_preset_models()
    items = [
        PresetModelRead(
            symbol=m.get("symbol", ""),
            timeframe=m.get("timeframe", ""),
            algorithm=m.get("algorithm", "ppo"),
            version=m.get("version", 1),
            is_preset=True,
            total_timesteps=m.get("total_timesteps", 0),
            train_metrics=m.get("train_metrics", {}),
            description=m.get("description", ""),
            filename=m.get("filename", ""),
        )
        for m in models
    ]
    return PresetModelListResponse(
        items=items,
        total=len(items),
        available=len(items) > 0,
    )


__all__ = ["rl_router"]
