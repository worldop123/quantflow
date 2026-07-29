"""风控规则集三档预设(保守 / 平衡 / 激进)。

供用户一键应用预设到租户 / 交易员,避免逐项配置风控参数。

- ``conservative`` 保守:低敞口 / 低回撤 / 低杠杆,优先保本,适合稳健用户;
- ``balanced``    平衡:现有 ``DEFAULT_RISK_CONFIG``,风险与收益平衡(系统默认);
- ``aggressive``  激进:高敞口 / 高回撤 / 高杠杆,追求高收益,适合激进用户。

设计要点:
- ``balanced`` 直接引用 ``risk.engine.DEFAULT_RISK_CONFIG``,保证与现有默认完全一致
  (向后兼容:用户未选预设时行为不变);
- 预设仅为"参数模板",应用时写入租户 / 交易户的 ``RiskConfig`` 表,后续可再自定义;
- 预设阈值集中于此,无散落魔法数字(符合代码质量红线 14.3 可控性);
- 管理员后续可在 ``/admin/risk-profiles`` 维护阈值(SC-9 对齐),用户在
  ``/dashboard/risk`` 一键应用(见规划文档第八节 8.2 分层归属)。

依据:`.trae/knowledge-base/系统默认内容研究与补充规划.md` 第 3.2 节 SD-2。
"""

from __future__ import annotations

from typing import Any

from risk.engine import DEFAULT_RISK_CONFIG


# ---------------- 预设名 ----------------

PROFILE_CONSERVATIVE: str = "conservative"
PROFILE_BALANCED: str = "balanced"
PROFILE_AGGRESSIVE: str = "aggressive"

_VALID_PROFILES: tuple[str, ...] = (
    PROFILE_CONSERVATIVE,
    PROFILE_BALANCED,
    PROFILE_AGGRESSIVE,
)


# ---------------- 预设展示元数据(中英双语,供前端展示)----------------

_PROFILE_META: dict[str, dict[str, str]] = {
    PROFILE_CONSERVATIVE: {
        "name_zh": "保守",
        "name_en": "Conservative",
        "desc_zh": "低敞口低杠杆,优先保本,适合稳健用户",
        "desc_en": "Low exposure & leverage, capital preservation first",
    },
    PROFILE_BALANCED: {
        "name_zh": "平衡",
        "name_en": "Balanced",
        "desc_zh": "风险与收益平衡,系统默认推荐",
        "desc_en": "Balanced risk/reward, system default",
    },
    PROFILE_AGGRESSIVE: {
        "name_zh": "激进",
        "name_en": "Aggressive",
        "desc_zh": "高敞口高杠杆,追求高收益,适合激进用户",
        "desc_en": "High exposure & leverage, high reward seeker",
    },
}


# ---------------- 三档预设配置 ----------------
# 字段与 risk.engine.DEFAULT_RISK_CONFIG 完全对齐;
# balanced 档直接复制 DEFAULT_RISK_CONFIG,保证向后兼容(用户未选预设时行为不变)。

RISK_PROFILES: dict[str, dict[str, Any]] = {
    PROFILE_CONSERVATIVE: {
        # 最大持仓敞口(USD):保守档 2 万
        "max_exposure_usd": 20_000.0,
        # 单仓最大亏损(USD):保守档 1 千
        "max_single_loss_usd": 1_000.0,
        # 最大总回撤百分比(%):保守档 5%
        "max_drawdown_pct": 5.0,
        # 杠杆上限(倍):保守档 2x
        "leverage_limit": 2,
        # 币种白名单:空表示不做限制
        "symbol_whitelist": [],
        # 熔断阈值:保守档回撤 8% / 敞口 3 万
        "circuit_breaker_drawdown_pct": 8.0,
        "circuit_breaker_exposure_usd": 30_000.0,
        # 熔断冷却(秒):保守档 10 分钟(更谨慎)
        "circuit_breaker_cooldown_sec": 600,
    },
    # 平衡档 = 现有默认(向后兼容)
    PROFILE_BALANCED: dict(DEFAULT_RISK_CONFIG),
    PROFILE_AGGRESSIVE: {
        # 最大持仓敞口(USD):激进档 50 万
        "max_exposure_usd": 500_000.0,
        # 单仓最大亏损(USD):激进档 2.5 万
        "max_single_loss_usd": 25_000.0,
        # 最大总回撤百分比(%):激进档 40%
        "max_drawdown_pct": 40.0,
        # 杠杆上限(倍):激进档 50x(模拟盘合约需要高杠杆)
        "leverage_limit": 50,
        "symbol_whitelist": [],
        # 熔断阈值:激进档回撤 50% / 敞口 100 万
        "circuit_breaker_drawdown_pct": 50.0,
        "circuit_breaker_exposure_usd": 1_000_000.0,
        # 熔断冷却(秒):激进档 2 分钟(快速恢复)
        "circuit_breaker_cooldown_sec": 120,
    },
}


# ---------------- 查询接口 ----------------


def list_profiles() -> list[dict[str, Any]]:
    """列出全部预设(含元数据 + 配置),供前端展示与选择。

    返回顺序:conservative → balanced → aggressive(由保守到激进)。
    """
    return [
        {
            "name": name,
            "meta": dict(_PROFILE_META[name]),
            "config": dict(cfg),
        }
        for name, cfg in RISK_PROFILES.items()
    ]


def get_profile(name: str) -> dict[str, Any] | None:
    """按名获取预设配置(返回副本,修改不影响原预设);不存在返回 None。

    Args:
        name: 预设名(``conservative`` / ``balanced`` / ``aggressive``),大小写不敏感。
    """
    key = (name or "").lower().strip()
    if key not in RISK_PROFILES:
        return None
    return dict(RISK_PROFILES[key])


def get_profile_meta(name: str) -> dict[str, str] | None:
    """按名获取预设展示元数据(中英双语);不存在返回 None。"""
    key = (name or "").lower().strip()
    return dict(_PROFILE_META[key]) if key in _PROFILE_META else None


def is_valid_profile(name: str) -> bool:
    """判断预设名是否合法(大小写不敏感)。"""
    return (name or "").lower().strip() in _VALID_PROFILES


__all__ = [
    "PROFILE_CONSERVATIVE",
    "PROFILE_BALANCED",
    "PROFILE_AGGRESSIVE",
    "RISK_PROFILES",
    "list_profiles",
    "get_profile",
    "get_profile_meta",
    "is_valid_profile",
]
