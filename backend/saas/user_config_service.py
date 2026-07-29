"""用户自定义配置服务:模型 Key / 交易偏好 / 策略参数覆盖 / 通知偏好。

每用户一行(``UserConfig.user_id`` 唯一),用户级数据(无 ``tenant_id``):
所有读写均经路由层 ``get_current_user`` 鉴权后按 ``user_id`` 过滤,天然隔离。

模型 Key 安全:
- 用户自定义模型 API Key 落库前用 Fernet 加密(复用 ``saas.kms.encrypt_value``),
  存于 ``model_config["model_keys"][provider]``,日志 / 响应绝不出现明文;
- ``get_user_model_key`` 仅运行时解密返回明文,供 ``ModelRouter`` 调用模型使用;
- 对外列出时通过 ``mask_value`` 脱敏展示。
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from common.models import UserConfig
from saas.kms import decrypt_value, encrypt_value, mask_value

# UserConfig 各 JSON 字段白名单(部分更新时仅接受这些顶层键)
_ALLOWED_TOP_KEYS: frozenset[str] = frozenset(
    {
        "model_config",
        "trading_preferences",
        "strategy_overrides",
        "notification_preferences",
        "language",
        "theme",
    }
)

# 允许的主题名(与前端 lib/themes 内置主题对齐;未知值静默忽略,防注入任意 CSS 变量名)
_ALLOWED_THEMES: frozenset[str] = frozenset({"dark-trader", "midnight", "carbon"})

# 交易偏好允许的字段及其范围校验
_TRADING_FIELDS: dict[str, tuple[float, float]] = {
    "default_leverage": (1.0, 100.0),
    "default_stop_loss_pct": (0.0, 1.0),
    "default_take_profit_pct": (0.0, 1.0),
    "default_position_size_usd": (0.0, 1_000_000.0),
}

# 默认交易偏好(与 UserConfig.trading_preferences 列默认值对齐)
_DEFAULT_TRADING_PREFERENCES: dict[str, Any] = {
    "default_leverage": 1,
    "default_stop_loss_pct": 0.05,
    "default_take_profit_pct": 0.10,
    "default_position_size_usd": 100,
}

# 默认通知偏好(与 UserConfig.notification_preferences 列默认值对齐)
_DEFAULT_NOTIFICATION_PREFERENCES: dict[str, Any] = {
    "event_types": ["trade.open", "trade.close", "trader.start", "trader.stop"],
    "channels": ["in_app"],
}


async def get_user_config(session: AsyncSession, user_id: uuid.UUID) -> UserConfig:
    """获取用户自定义配置,不存在则按默认值创建。

    调用方需已通过 ``get_current_user`` 鉴权;``user_id`` 即当前登录用户。
    返回的 ``UserConfig`` 中 ``model_config.model_keys`` 仍为 Fernet 密文,
    对外响应时需经 ``to_public_dict`` 脱敏。
    """
    stmt = select(UserConfig).where(UserConfig.user_id == user_id)
    result = await session.execute(stmt)
    cfg = result.scalar_one_or_none()
    if cfg is None:
        cfg = UserConfig(
            user_id=user_id,
            model_config={},
            trading_preferences=dict(_DEFAULT_TRADING_PREFERENCES),
            strategy_overrides={},
            notification_preferences=dict(_DEFAULT_NOTIFICATION_PREFERENCES),
            language="zh",
        )
        session.add(cfg)
        await session.flush()
    return cfg


async def update_user_config(
    session: AsyncSession, user_id: uuid.UUID, partial: dict[str, Any]
) -> UserConfig:
    """部分更新用户配置(合并更新,仅接受白名单顶层键)。

    - ``model_config``:整体覆盖(仅保留 ``model_keys`` / ``default_models`` 子键,
      ``model_keys`` 中的密文保留原值,防止脱敏回传覆盖真实密钥);
    - ``trading_preferences``:按字段合并并校验范围;
    - ``strategy_overrides``:整体覆盖(自由 JSON);
    - ``notification_preferences``:按 ``event_types`` / ``channels`` 合并;
    - ``language``:仅接受 ``zh`` / ``en``。
    """
    cfg = await get_user_config(session, user_id)

    for key, value in partial.items():
        if key not in _ALLOWED_TOP_KEYS:
            continue
        if key == "model_config":
            cfg.model_config = _merge_model_config(cfg.model_config or {}, value or {})
        elif key == "trading_preferences":
            cfg.trading_preferences = _merge_trading(
                cfg.trading_preferences or dict(_DEFAULT_TRADING_PREFERENCES),
                value or {},
            )
        elif key == "strategy_overrides":
            # 策略参数覆盖为自由 JSON,整体覆盖
            cfg.strategy_overrides = dict(value) if isinstance(value, dict) else {}
        elif key == "notification_preferences":
            cfg.notification_preferences = _merge_notification(
                cfg.notification_preferences or dict(_DEFAULT_NOTIFICATION_PREFERENCES),
                value or {},
            )
        elif key == "language":
            if value in ("zh", "en"):
                cfg.language = value
        elif key == "theme":
            if isinstance(value, str) and value in _ALLOWED_THEMES:
                cfg.theme = value

    await session.flush()
    return cfg


async def set_user_model_key(
    session: AsyncSession,
    user_id: uuid.UUID,
    provider: str,
    api_key: str,
) -> UserConfig:
    """设置用户自定义模型 API Key(Fernet 加密后写入 ``model_config``)。

    ``api_key`` 为明文,落库前用 Fernet 加密;空串表示清除该 provider 的 Key。
    """
    cfg = await get_user_config(session, user_id)
    model_cfg = cfg.model_config or {}
    model_keys = dict(model_cfg.get("model_keys") or {})
    if api_key:
        model_keys[provider] = encrypt_value(api_key)
    else:
        model_keys.pop(provider, None)
    model_cfg = dict(model_cfg)
    model_cfg["model_keys"] = model_keys
    cfg.model_config = model_cfg
    await session.flush()
    return cfg


async def get_user_model_key(
    session: AsyncSession, user_id: uuid.UUID, provider: str
) -> str | None:
    """解密返回用户自定义模型 Key 明文,未设置时返回 None。

    仅供运行时 ``ModelRouter`` 调用模型使用,绝不可经 HTTP 返回。
    """
    cfg = await get_user_config(session, user_id)
    model_keys = (cfg.model_config or {}).get("model_keys") or {}
    ciphertext = model_keys.get(provider)
    if not ciphertext:
        return None
    return decrypt_value(ciphertext)


async def get_all_user_model_keys(
    session: AsyncSession, user_id: uuid.UUID
) -> dict[str, str]:
    """解密返回用户全部自定义模型 Key(明文),``{provider: plaintext}``。

    供 ``ModelRouter.route`` 一次性加载用户 Key,避免逐 provider 查询。
    无 Key 时返回空 dict。
    """
    cfg = await get_user_config(session, user_id)
    model_keys = (cfg.model_config or {}).get("model_keys") or {}
    result: dict[str, str] = {}
    for provider, ciphertext in model_keys.items():
        if not ciphertext:
            continue
        plain = decrypt_value(ciphertext)
        if plain:
            result[str(provider)] = plain
    return result


def to_public_dict(cfg: UserConfig) -> dict[str, Any]:
    """将 ``UserConfig`` 转为对外响应 dict(模型 Key 脱敏,绝不出现明文)。

    - ``model_config.model_keys``:返回 ``{provider: masked_value}``,无明文;
    - 其余字段原样返回。
    """
    model_cfg = dict(cfg.model_config or {})
    raw_keys = model_cfg.get("model_keys") or {}
    masked_keys: dict[str, str] = {}
    for provider, ciphertext in raw_keys.items():
        if not ciphertext:
            continue
        plain = decrypt_value(ciphertext)
        masked_keys[provider] = mask_value(plain)
    model_cfg["model_keys"] = masked_keys
    return {
        "user_id": str(cfg.user_id),
        "model_config": model_cfg,
        "trading_preferences": dict(cfg.trading_preferences or {}),
        "strategy_overrides": dict(cfg.strategy_overrides or {}),
        "notification_preferences": dict(cfg.notification_preferences or {}),
        "language": cfg.language,
        "theme": getattr(cfg, "theme", None) or "dark-trader",
        "updated_at": cfg.updated_at.isoformat() if cfg.updated_at else None,
    }


# ---------------- 内部合并辅助 ----------------


def _merge_model_config(
    existing: dict[str, Any], submitted: dict[str, Any]
) -> dict[str, Any]:
    """合并 model_config:保留已存储的 model_keys 密文,覆盖 default_models。

    - ``model_keys``:保留已存储值(脱敏回传的占位 / 未知结构不覆盖真实密文);
      仅当提交值为非空字符串且非密文 / 非占位时才更新(由 set_user_model_key 专门处理,
      此处整体合并时保守保留已存储密文);
    - ``default_models``:整体采用提交值。
    """
    merged = dict(existing)
    if "default_models" in submitted and isinstance(submitted["default_models"], dict):
        merged["default_models"] = dict(submitted["default_models"])
    # model_keys 不在此处整体覆盖,保留已存储密文(set_user_model_key 单独管理)
    if "model_keys" in submitted and isinstance(submitted["model_keys"], dict):
        # 仅保留 provider 标识列表,值不更新(防止脱敏值覆盖密文)
        existing_keys = dict(merged.get("model_keys") or {})
        merged["model_keys"] = existing_keys
    return merged


def _merge_trading(
    existing: dict[str, Any], submitted: dict[str, Any]
) -> dict[str, Any]:
    """合并交易偏好并校验字段范围。"""
    merged = dict(existing)
    for field, (low, high) in _TRADING_FIELDS.items():
        if field not in submitted:
            continue
        try:
            value = float(submitted[field])
        except (TypeError, ValueError):
            continue
        if value < low or value > high:
            continue
        # 杠杆与仓位取整数语义更友好,但保留原类型
        merged[field] = (
            int(value) if field in ("default_leverage", "default_position_size_usd")
            else value
        )
    return merged


def _merge_notification(
    existing: dict[str, Any], submitted: dict[str, Any]
) -> dict[str, Any]:
    """合并通知偏好(event_types / channels)。"""
    merged = dict(existing)
    if "event_types" in submitted and isinstance(submitted["event_types"], list):
        merged["event_types"] = [str(e) for e in submitted["event_types"]]
    if "channels" in submitted and isinstance(submitted["channels"], list):
        merged["channels"] = [str(c) for c in submitted["channels"]]
    return merged


__all__ = [
    "get_user_config",
    "update_user_config",
    "set_user_model_key",
    "get_user_model_key",
    "get_all_user_model_keys",
    "to_public_dict",
]
