"""API Key 托管 CRUD:加密落库、脱敏列表、删除、内部明文获取。

响应与日志中只允许出现脱敏值;明文仅由执行 worker 通过 decrypt_api_key 获取。
"""

from __future__ import annotations

import logging
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from common.models import ApiKey
from saas.kms import decrypt_api_key, encrypt_api_key, mask_api_key
from saas.schemas import ApiKeyCreate, ApiKeyRead

logger = logging.getLogger(__name__)


def _to_read(obj: ApiKey) -> ApiKeyRead:
    """将 ORM 对象转为脱敏响应模型(需先解密 key 才能脱敏)。

    注:列表场景为避免逐条解密,可直接用 _to_read_masked_with 传入已解密 key。
    """
    plain_key, _, _ = decrypt_api_key(obj.encrypted_key, obj.encrypted_secret, obj.encrypted_passphrase)
    return ApiKeyRead(
        id=obj.id,
        tenant_id=obj.tenant_id,
        user_id=obj.user_id,
        exchange=obj.exchange,
        label=obj.label,
        masked_key=mask_api_key(plain_key),
        permissions=dict(obj.permissions),
        is_testnet=obj.is_testnet,
        created_at=obj.created_at,
    )


async def create_api_key(
    session: AsyncSession,
    user_id: uuid.UUID,
    tenant_id: uuid.UUID,
    payload: ApiKeyCreate,
) -> ApiKeyRead:
    """加密后落库,返回脱敏响应。"""
    enc_key, enc_secret, enc_passphrase = encrypt_api_key(
        payload.key, payload.secret, payload.passphrase
    )
    obj = ApiKey(
        tenant_id=tenant_id,
        user_id=user_id,
        exchange=payload.exchange,
        label=payload.label,
        encrypted_key=enc_key,
        encrypted_secret=enc_secret,
        encrypted_passphrase=enc_passphrase,
        permissions=payload.permissions,
        is_testnet=payload.is_testnet,
    )
    session.add(obj)
    await session.flush()
    # 用入参明文直接脱敏,避免落库后再解密
    return ApiKeyRead(
        id=obj.id,
        tenant_id=obj.tenant_id,
        user_id=obj.user_id,
        exchange=obj.exchange,
        label=obj.label,
        masked_key=mask_api_key(payload.key),
        permissions=dict(obj.permissions),
        is_testnet=obj.is_testnet,
        created_at=obj.created_at,
    )


async def list_api_keys(
    session: AsyncSession,
    tenant_id: uuid.UUID,
) -> list[ApiKeyRead]:
    """列出当前租户的全部 API Key(脱敏)。"""
    result = await session.execute(
        select(ApiKey)
        .where(ApiKey.tenant_id == tenant_id)
        .order_by(ApiKey.created_at.desc())
    )
    return [_to_read(obj) for obj in result.scalars().all()]


async def delete_api_key(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    key_id: uuid.UUID,
) -> bool:
    """删除指定 API Key(需校验租户归属)。成功返回 True。"""
    obj = await session.get(ApiKey, key_id)
    if obj is None or obj.tenant_id != tenant_id:
        return False
    await session.delete(obj)
    return True


async def get_api_key_plaintext(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    key_id: uuid.UUID,
) -> tuple[str, str, str | None]:
    """【内部】解密返回明文三元组,仅供执行 worker 调用,绝不经 HTTP 返回。

    若 key 不存在或不属于该租户,抛 ValueError。
    """
    obj = await session.get(ApiKey, key_id)
    if obj is None or obj.tenant_id != tenant_id:
        raise ValueError("API Key 不存在")
    return decrypt_api_key(obj.encrypted_key, obj.encrypted_secret, obj.encrypted_passphrase)


async def verify_api_key(
    exchange: str,
    key: str,
    secret: str,
    passphrase: str | None = None,
    is_testnet: bool = False,
) -> dict:
    """验证 API Key 有效性,返回 {valid, permissions, balance, error}。

    调用交易所 ping/余额接口验证,零 mock。
    """
    import ccxt.async_support as ccxt_async

    result: dict = {"valid": False, "permissions": [], "balance": None, "error": ""}
    try:
        exchange_class = getattr(ccxt_async, exchange)
        params: dict = {
            "apiKey": key,
            "secret": secret,
            "enableRateLimit": True,
        }
        if passphrase:
            params["password"] = passphrase
        if is_testnet:
            # 注意:binance 不在此设 sandbox,否则 isSandboxModeEnabled=True 会使
            # enable_demo_trading 抛 NotSupported(二者互斥)。binance 改在下方走 demo 分支。
            if exchange != "binance":
                params["sandbox"] = True

        inst = exchange_class(params)
        try:
            if is_testnet:
                # 按交易所差异启用 testnet/demo 模式,与 ConnectionManager._enable_testnet 一致:
                # - binance: enable_demo_trading(True)(sandbox 已弃用,见参考文档库/ccxt-binance-demo-trading.md)
                # - okx: set_sandbox_mode + x-simulated-trading 头
                # - 其余: set_sandbox_mode(True)
                if exchange == "binance":
                    inst.enable_demo_trading(True)
                elif exchange == "okx":
                    inst.set_sandbox_mode(True)
                    inst.headers["x-simulated-trading"] = "1"
                else:
                    inst.set_sandbox_mode(True)

            # 验证1: ping
            await inst.load_markets()

            # 验证2: 余额
            balance = await inst.fetch_balance()
            result["valid"] = True
            result["balance"] = {
                "total": balance.get("total", {}),
                "free": balance.get("free", {}),
            }

            # 尝试检测权限(通过查询持仓/订单)
            try:
                await inst.fetch_open_orders()
                result["permissions"].append("trade")
            except Exception as exc:  # noqa: BLE001 - 2026-07-26 CLEAN-17:此前 except:pass 静默吞所有异常,fetch_open_orders 失败(网络/限流/auth)与"无交易权限"无法区分,用户看到"无 trade 权限"实际是检测失败。改为记录 debug 日志,不影响 permissions 列表(仍不 append "trade"),但便于排查。
                logger.debug(
                    "[apikey-verify] %s fetch_open_orders 失败(可能无 trade 权限或 API 限流/网络): %s",
                    exchange, exc,
                )

        finally:
            await inst.close()
    except ccxt_async.AuthenticationError as e:
        result["error"] = f"认证失败: {e}"
    except ccxt_async.PermissionDenied as e:
        result["error"] = f"权限不足: {e}"
        result["valid"] = True
    except Exception as e:  # noqa: BLE001
        result["error"] = f"验证失败: {e}"

    return result
