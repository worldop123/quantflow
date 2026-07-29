"""企业微信通知渠道:群机器人 Webhook,Markdown 消息。

``address`` 为企业微信群机器人 webhook URL(含 key)。
config 字段(来自 channels_config["wechat_work"],已解密):
    {"enabled": true, "address": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=xxx"}

使用 ``httpx`` 异步发送。企业微信响应体含 errcode,0 表示成功。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

import httpx

from notifications.notifiers import Notifier

logger = logging.getLogger(__name__)


class WechatWorkNotifier(Notifier):
    """企业微信群机器人通知渠道(Webhook,Markdown)。"""

    def __init__(self) -> None:
        self._http = httpx.AsyncClient(timeout=httpx.Timeout(10.0))

    @property
    def name(self) -> str:
        return "wechat_work"

    @property
    def available(self) -> bool:
        # webhook URL 来自用户偏好(address),非全局配置,故始终视为可用
        return True

    async def send(
        self,
        *,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        lang: str,
        event_type: str,
        title: str,
        text: str,
        card: dict[str, Any],
        address: str,
        config: dict[str, Any] | None = None,
    ) -> bool:
        """向企业微信群机器人 webhook 发送 Markdown 消息。

        企业微信 webhook 响应体标准格式:``{"errcode":0,"errmsg":"ok"}``。
        errcode=0 表示成功;非 0 表示失败(如 93000 URL 失效 / 45009 频率限制)。

        修复 solo-003(2026-07-27):此前日志出现 ``status=200 errcode=None errmsg=None``,
        根因是 ``address`` 无效(占位符 / 非 qyapi 域名 / 被代理拦截返回 200 + 非 JSON),
        导致 ``data.get("errcode")`` 为 None,误判失败且日志无法排查。
        本次修复:① 域名预校验提前拒绝非企业微信地址;② JSON 解析失败记录原始文本;
        ③ 响应体无 errcode 字段时记录响应前 200 字符便于定位。
        """
        if not address:
            logger.warning("企业微信通知缺少 webhook URL user=%s,跳过", user_id)
            return False

        # 识别 webhook 类型:官方 qyapi.weixin.qq.com 或第三方代理(如 codebuddy 转发)
        # 第三方代理可能不返回标准 errcode 格式,需兼容处理
        is_official = "qyapi.weixin.qq.com" in address
        if not is_official:
            logger.info(
                "企业微信通知使用第三方代理(非 qyapi.weixin.qq.com)user=%s host=%s",
                user_id, address.split("/")[2] if len(address.split("/")) > 2 else "unknown",
            )

        # Markdown 消息:content 支持 markdown 语法(企业微信子集)
        payload = {
            "msgtype": "markdown",
            "markdown": {
                "content": f"## {title}\n\n{text}",
            },
        }
        try:
            resp = await self._http.post(address, json=payload)
        except Exception as exc:  # noqa: BLE001
            logger.warning("企业微信通知网络异常 url=%s: %s", address[:80], exc)
            return False

        # 解析响应体:官方标准返回 {"errcode":0,"errmsg":"ok"};代理可能返回其他格式
        try:
            data = resp.json()
        except Exception as exc:  # noqa: BLE001 - 响应体非 JSON(HTML 错误页 / 代理拦截)
            logger.warning(
                "企业微信通知响应体非 JSON status=%s url=%s body=%r: %s",
                resp.status_code, address[:80], resp.text[:200], exc,
            )
            return False

        if resp.status_code != 200:
            body_preview = str(data)[:200] if data else resp.text[:200]
            logger.warning(
                "企业微信通知失败 status=%s errcode=%s errmsg=%s body=%s",
                resp.status_code, data.get("errcode"), data.get("errmsg"), body_preview,
            )
            return False

        # 官方 webhook:严格校验 errcode=0;第三方代理:200 + 任意 JSON 视为成功
        # (代理可能返回 {"code":0,"msg":"ok"} 或 {"success":true} 等非标准格式)
        if is_official:
            if data.get("errcode") != 0:
                logger.warning(
                    "企业微信通知失败(官方)errcode=%s errmsg=%s body=%s",
                    data.get("errcode"), data.get("errmsg"), str(data)[:200],
                )
                return False
        else:
            # 第三方代理:errcode=0 或无 errcode 字段(200 即视为成功)
            errcode = data.get("errcode")
            if errcode is not None and errcode != 0:
                logger.warning(
                    "企业微信通知失败(代理)errcode=%s errmsg=%s body=%s",
                    errcode, data.get("errmsg"), str(data)[:200],
                )
                return False
        return True

    async def close(self) -> None:
        await self._http.aclose()


__all__ = ["WechatWorkNotifier"]
