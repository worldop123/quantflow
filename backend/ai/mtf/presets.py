"""多周期组合预设:保存 / 加载 / 列出常用周期组合(存 Redis)。

不同交易员可配置不同周期组合(如短线交易员用 ["1m","5m","15m","1h"],
长线交易员用 ["4h","1d","1w"])。预设以 JSON 存 Redis,键为
``mtf:preset:{tenant_id}:{preset_name}``,全局预设键为 ``mtf:preset:builtin:{name}``。

降级:Redis 不可用时仅返回内置预设,不抛错。
"""

from __future__ import annotations

import json
import logging

logger = logging.getLogger(__name__)

# 内置预设(开箱即用)
BUILTIN_PRESETS: dict[str, list[str]] = {
    # 短线:分钟级 + 小时级
    "scalper": ["1m", "5m", "15m", "1h"],
    # 日内:分钟级 + 小时级 + 日级
    "intraday": ["5m", "15m", "1h", "4h", "1d"],
    # 波段:小时级 + 日级 + 周级
    "swing": ["1h", "4h", "1d", "1w"],
    # 长线:日级 + 周级 + 月级
    "position": ["1d", "1w", "1M"],
    # 全周期(默认)
    "full": ["1m", "5m", "15m", "1h", "4h", "1d"],
}

# 默认预设(未指定时使用)
DEFAULT_PRESET_NAME: str = "full"

# Redis 键前缀
_REDIS_KEY_TENANT = "mtf:preset:tenant:{tenant_id}:{name}"
_REDIS_KEY_BUILTIN = "mtf:preset:builtin:{name}"


# ---------------- 内置预设查询 ----------------


def list_builtin_presets() -> dict[str, list[str]]:
    """返回所有内置预设(深拷贝,避免外部修改)。"""
    return {name: list(tfs) for name, tfs in BUILTIN_PRESETS.items()}


def get_builtin_preset(name: str) -> list[str] | None:
    """按名称获取内置预设;不存在返回 None。"""
    tfs = BUILTIN_PRESETS.get(name)
    return list(tfs) if tfs is not None else None


# ---------------- Redis 存取(交易员自定义) ----------------


async def save_preset(
    tenant_id: str,
    name: str,
    timeframes: list[str],
) -> bool:
    """保存交易员自定义周期组合到 Redis。

    Args:
        tenant_id: 租户 ID。
        name: 预设名(同租户下唯一)。
        timeframes: 周期列表,如 ``["5m", "15m", "1h"]``。

    Returns:
        True=保存成功;False=Redis 不可用或失败。
    """
    try:
        from common.redis_client import get_redis

        redis = get_redis()
        key = _REDIS_KEY_TENANT.format(tenant_id=tenant_id, name=name)
        await redis.set(key, json.dumps({"timeframes": list(timeframes)}))
        return True
    except Exception as exc:  # noqa: BLE001 - Redis 不可用降级
        logger.debug("[mtf.presets] 保存预设失败 tenant=%s name=%s: %s", tenant_id, name, exc)
        return False


async def load_preset(
    tenant_id: str,
    name: str,
) -> list[str] | None:
    """从 Redis 加载交易员自定义预设;不存在或 Redis 不可用返回 None。"""
    try:
        from common.redis_client import get_redis

        redis = get_redis()
        key = _REDIS_KEY_TENANT.format(tenant_id=tenant_id, name=name)
        raw = await redis.get(key)
        if not raw:
            return None
        data = json.loads(raw)
        tfs = data.get("timeframes") or []
        return [str(t) for t in tfs if t]
    except Exception as exc:  # noqa: BLE001
        logger.debug("[mtf.presets] 加载预设失败 tenant=%s name=%s: %s", tenant_id, name, exc)
        return None


async def delete_preset(tenant_id: str, name: str) -> bool:
    """删除交易员自定义预设。"""
    try:
        from common.redis_client import get_redis

        redis = get_redis()
        key = _REDIS_KEY_TENANT.format(tenant_id=tenant_id, name=name)
        await redis.delete(key)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.debug("[mtf.presets] 删除预设失败 tenant=%s name=%s: %s", tenant_id, name, exc)
        return False


async def list_tenant_presets(tenant_id: str) -> dict[str, list[str]]:
    """列出该租户所有自定义预设(扫描 Redis 键)。

    Redis 不可用时返回空字典。
    """
    try:
        from common.redis_client import get_redis

        redis = get_redis()
        pattern = _REDIS_KEY_TENANT.format(tenant_id=tenant_id, name="*")
        keys = []
        async for k in redis.scan_iter(match=pattern, count=100):
            keys.append(k)
        result: dict[str, list[str]] = {}
        for k in keys:
            raw = await redis.get(k)
            if not raw:
                continue
            try:
                data = json.loads(raw)
                # 键格式 mtf:preset:tenant:{tid}:{name}
                parts = k.split(":")
                name = parts[-1] if parts else ""
                tfs = data.get("timeframes") or []
                if name and tfs:
                    result[name] = [str(t) for t in tfs if t]
            except (json.JSONDecodeError, TypeError):
                continue
        return result
    except Exception as exc:  # noqa: BLE001
        logger.debug("[mtf.presets] 列出租户预设失败 tenant=%s: %s", tenant_id, exc)
        return {}


# ---------------- 解析辅助 ----------------


def resolve_timeframes(
    requested: list[str] | str | None,
    tenant_id: str | None = None,
) -> list[str]:
    """解析周期组合:支持直接列表 / 内置预设名 / None(默认 full)。

    本函数为同步版本,仅解析内置预设;若需加载租户自定义预设,调用方应先异步
    调用 ``load_preset`` 获取列表后再传入本函数。

    Args:
        requested: 周期列表 / 内置预设名 / None。
        tenant_id: 备用(同步函数不查 Redis)。

    Returns:
        周期组合列表(至少包含一个周期)。
    """
    _ = tenant_id
    if requested is None:
        return list(BUILTIN_PRESETS[DEFAULT_PRESET_NAME])
    if isinstance(requested, str):
        # 内置预设名
        tfs = BUILTIN_PRESETS.get(requested)
        if tfs:
            return list(tfs)
        # 单个周期
        return [requested] if requested else list(BUILTIN_PRESETS[DEFAULT_PRESET_NAME])
    if isinstance(requested, list) and requested:
        return [str(t) for t in requested if t]
    return list(BUILTIN_PRESETS[DEFAULT_PRESET_NAME])


async def resolve_timeframes_async(
    requested: list[str] | str | None,
    tenant_id: str | None = None,
    preset_name: str | None = None,
) -> list[str]:
    """异步解析周期组合(支持租户自定义预设)。

    优先级:
    1. ``requested`` 为列表 → 直接返回;
    2. ``preset_name`` 非空 → 从 Redis 加载租户自定义,失败回退内置;
    3. ``requested`` 为字符串 → 视为内置预设名;
    4. 全部失败 → 默认 ``full``。
    """
    if isinstance(requested, list) and requested:
        return [str(t) for t in requested if t]

    name = preset_name or (requested if isinstance(requested, str) else None)
    if name and tenant_id:
        custom = await load_preset(tenant_id, name)
        if custom:
            return custom

    if isinstance(name, str):
        builtin = get_builtin_preset(name)
        if builtin:
            return builtin

    return list(BUILTIN_PRESETS[DEFAULT_PRESET_NAME])


__all__ = [
    "BUILTIN_PRESETS",
    "DEFAULT_PRESET_NAME",
    "list_builtin_presets",
    "get_builtin_preset",
    "save_preset",
    "load_preset",
    "delete_preset",
    "list_tenant_presets",
    "resolve_timeframes",
    "resolve_timeframes_async",
]
