"""H14(2026-07-26):异常详情脱敏统一入口。

将内部异常详情(SQL/路径/Key 片段/堆栈)从 HTTPException.detail 中剥离,
仅返回用户可理解的安全消息,完整异常由 ``logger.exception`` 记录到日志。

设计原则:
- ``ValueError`` / ``KeyError`` 等业务校验异常的 message 是面向用户的
  (如 "slug 已存在: xxx"),可安全透传;
- 数据库 / 网络 / 序列化等内部异常的 message 含敏感信息
  (如 psycopg2 的 SQL 片段、文件路径、connection string),必须脱敏;
- 全部异常均 ``logger.exception`` 记录完整 traceback,便于运维排查;
- 调用方在 ``raise HTTPException`` 前调用本函数,传入原始异常与上下文。
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

# 安全透传的异常类型(业务校验,面向用户)
_SAFE_EXCEPTION_TYPES: tuple[type[BaseException], ...] = (
    ValueError,
    KeyError,
    LookupError,
    ArithmeticError,
)

# 脱敏后的通用消息
_GENERIC_MESSAGE = "操作失败,请稍后重试或联系管理员"


def sanitize_error_detail(
    exc: BaseException,
    user_message: str | None = None,
    *,
    context: str = "",
) -> str:
    """根据异常类型返回安全的 HTTPException detail。

    Args:
        exc: 捕获的原始异常。
        user_message: 自定义用户消息前缀(如 "下单失败")。为 None 时:
            - 安全异常透传 str(exc)
            - 内部异常返回通用消息。
        context: 日志上下文(如路由名 / 操作名),仅写入日志不回传客户端。

    Returns:
        安全的 detail 字符串(可安全回传客户端)。

    完整异常始终通过 ``logger.exception`` 记录。
    """
    # 完整异常记录日志(含 traceback),便于运维排查
    if context:
        logger.exception("%s 失败: %s", context, exc)
    else:
        logger.exception("请求处理异常: %s", exc)

    # 安全异常:业务校验,面向用户,可透传(但仍截断超长 message)
    if isinstance(exc, _SAFE_EXCEPTION_TYPES):
        msg = str(exc)
        # 截断超长 message(>500 字符可能含意外内容)
        if len(msg) > 500:
            msg = msg[:500] + "..."
        if user_message:
            return f"{user_message}: {msg}" if msg else user_message
        return msg or _GENERIC_MESSAGE

    # 内部异常(DB/网络/序列化等):返回通用消息,不泄露内部细节
    if user_message:
        return user_message
    return _GENERIC_MESSAGE


def safe_http_detail(
    exc: BaseException,
    default_message: str,
    *,
    context: str = "",
) -> str:
    """便捷封装:返回安全的 detail,默认使用 default_message。

    与 ``sanitize_error_detail`` 的区别:始终使用 ``default_message`` 作为
    用户消息(不透传异常 message),适用于任何异常类型。用于需要固定提示的场景
    (如 "下单失败,请稍后重试")。
    """
    if context:
        logger.exception("%s 失败: %s", context, exc)
    else:
        logger.exception("请求处理异常: %s", exc)
    return default_message


__all__ = ["sanitize_error_detail", "safe_http_detail"]
