"""短信通知渠道:抽象接口,支持阿里云 / 腾讯云 SMS provider。

``address`` 为接收手机号(如 ``+8613800138000``)。
短信服务商凭证(阿里云 AccessKey / 腾讯云 SecretId 等)为平台级全局配置,
从 ``Settings`` 读取(sms_provider / sms_api_key / sms_api_secret / sms_sign_name /
sms_template_*)。``available`` 检查全局 SMS 配置是否就绪。

config 字段(来自 channels_config["sms"],已解密):
    {"enabled": true, "address": "+8613800138000"}

使用 ``httpx`` 异步调用阿里云 dysmsapi / 腾讯云 sms API。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import time
import urllib.parse
import uuid
from typing import Any

import httpx

from common.config import settings
from notifications.notifiers import Notifier

logger = logging.getLogger(__name__)

# 阿里云短信 API 端点
_ALIYUN_SMS_ENDPOINT = "https://dysmsapi.aliyuncs.com"
# 腾讯云短信 API 端点
_TENCENT_SMS_ENDPOINT = "https://sms.tencentcloudapi.com"


class SmsNotifier(Notifier):
    """短信通知渠道(阿里云 / 腾讯云)。

    通过 ``settings.sms_provider`` 选择服务商,凭证为平台级全局配置。
    手机号来自用户通知偏好 channels_config["sms"]["address"]。
    """

    def __init__(self) -> None:
        self._http = httpx.AsyncClient(timeout=httpx.Timeout(15.0))

    @property
    def name(self) -> str:
        return "sms"

    @property
    def available(self) -> bool:
        # 依赖全局 SMS 服务商配置
        return bool(
            settings.sms_provider
            and settings.sms_api_key
            and settings.sms_api_secret
        )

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
        """向 address(手机号)发送短信。"""
        if not self.available:
            logger.warning("SMS 服务商未配置,跳过短信通知(不 mock)")
            return False
        if not address:
            logger.warning("短信通知缺少手机号 user=%s", user_id)
            return False

        provider = settings.sms_provider
        try:
            if provider == "aliyun":
                return await self._send_aliyun(address, title, text, lang)
            if provider == "tencent":
                return await self._send_tencent(address, title, text, lang)
            logger.warning("不支持的 SMS provider: %s", provider)
            return False
        except Exception as exc:  # noqa: BLE001
            logger.warning("短信发送异常 phone=%s provider=%s: %s", address, provider, exc)
            return False

    # ---------------- 阿里云短信 ----------------

    async def _send_aliyun(
        self, phone: str, title: str, text: str, lang: str
    ) -> bool:
        """阿里云 SendSms(HMAC-SHA1 签名)。"""
        # 模板参数:标题与正文摘要传入模板变量(模板需在阿里云控制台审批)
        template_param = '{"title":"' + title[:50] + '","content":"' + text[:200] + '"}'
        params: dict[str, str] = {
            "PhoneNumbers": phone,
            "SignName": settings.sms_sign_name,
            "TemplateCode": settings.sms_template_aliyun,
            "TemplateParam": template_param,
            "Action": "SendSms",
            "Version": "2017-05-25",
            "Format": "JSON",
            "AccessKeyId": settings.sms_api_key,
            "SignatureMethod": "HMAC-SHA1",
            "Timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "SignatureVersion": "1.0",
            "SignatureNonce": uuid.uuid4().hex,
            "RegionId": "cn-hangzhou",
        }
        # 计算签名:规范化请求字符串 → 特殊字符串 → HMAC-SHA1(AccessKeySecret + "&")
        sorted_params = sorted(params.items())
        canonical = "&".join(
            f"{_percent_encode(k)}={_percent_encode(v)}" for k, v in sorted_params
        )
        string_to_sign = "GET&" + _percent_encode("/") + "&" + _percent_encode(canonical)
        sign = base64.b64encode(
            hmac.new(
                (settings.sms_api_secret + "&").encode("utf-8"),
                string_to_sign.encode("utf-8"),
                digestmod=hashlib.sha1,
            ).digest()
        ).decode("ascii")
        params["Signature"] = sign

        try:
            resp = await self._http.get(_ALIYUN_SMS_ENDPOINT, params=params)
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            logger.warning("阿里云短信请求异常 phone=%s: %s", phone, exc)
            return False
        if resp.status_code != 200 or data.get("Code") != "OK":
            logger.warning(
                "阿里云短信失败 status=%s Code=%s Message=%s",
                resp.status_code, data.get("Code"), data.get("Message"),
            )
            return False
        return True

    # ---------------- 腾讯云短信 ----------------

    async def _send_tencent(
        self, phone: str, title: str, text: str, lang: str
    ) -> bool:
        """腾讯云 SendSms(TC3-HMAC-SHA256 签名)。"""
        service = "sms"
        version = "2021-01-11"
        action = "SendSms"
        timestamp = int(time.time())
        date = time.strftime("%Y-%m-%d", time.gmtime(timestamp))

        # 请求体:腾讯云要求手机号带国际区号(如 +8613800138000)
        payload: dict[str, Any] = {
            "PhoneNumberSet": [phone],
            "SmsSdkAppId": settings.sms_tencent_app_id,
            "SignName": settings.sms_sign_name,
            "TemplateId": settings.sms_template_tencent,
            "TemplateParamSet": [title[:50], text[:200]],
        }
        body = _json_compact(payload)

        # TC3-HMAC-SHA256 签名
        cred_scope = f"{date}/{service}/tc3_request"
        hashed_payload = hashlib.sha256(body.encode("utf-8")).hexdigest()
        canonical_headers = (
            f"content-type:application/json; charset=utf-8\n"
            f"host:sms.tencentcloudapi.com\n"
            f"x-tc-action:{action.lower()}\n"
        )
        signed_headers = "content-type;host;x-tc-action"
        canonical_request = (
            f"POST\n/\n\n{canonical_headers}\n{signed_headers}\n{hashed_payload}"
        )
        hashed_canonical = hashlib.sha256(canonical_request.encode("utf-8")).hexdigest()
        string_to_sign = (
            f"TC3-HMAC-SHA256\n{timestamp}\n{cred_scope}\n{hashed_canonical}"
        )
        # 派生签名密钥:SecretDate → SecretService → SecretSigning
        secret_date = _hmac_sha256(("TC3" + settings.sms_api_secret).encode("utf-8"), date)
        secret_service = _hmac_sha256(secret_date, service)
        secret_signing = _hmac_sha256(secret_service, "tc3_request")
        signature = _hmac_sha256(secret_signing, string_to_sign).hex()
        authorization = (
            f"TC3-HMAC-SHA256 "
            f"Credential={settings.sms_api_key}/{cred_scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        )

        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "Host": "sms.tencentcloudapi.com",
            "X-TC-Action": action,
            "X-TC-Version": version,
            "X-TC-Timestamp": str(timestamp),
            "Authorization": authorization,
        }
        try:
            resp = await self._http.post(
                _TENCENT_SMS_ENDPOINT, content=body, headers=headers
            )
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            logger.warning("腾讯云短信请求异常 phone=%s: %s", phone, exc)
            return False
        resp_body = data.get("Response", {})
        if resp.status_code != 200 or resp_body.get("Error"):
            err = resp_body.get("Error", {})
            logger.warning(
                "腾讯云短信失败 status=%s Code=%s Message=%s",
                resp.status_code, err.get("Code"), err.get("Message"),
            )
            return False
        return True

    async def close(self) -> None:
        await self._http.aclose()


# ---------------- 内部辅助:签名编码 ----------------


def _percent_encode(value: str) -> str:
    """阿里云 POP API 百分号编码规则(不编码 ~)。"""
    return urllib.parse.quote(str(value), safe="~")


def _hmac_sha256(key: bytes, msg: str) -> bytes:
    """HMAC-SHA256(返回 bytes)。"""
    return hmac.new(key, msg.encode("utf-8"), digestmod=hashlib.sha256).digest()


def _json_compact(obj: Any) -> str:
    """紧凑 JSON 序列化(无空格,保证签名一致)。"""
    import json
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)


__all__ = ["SmsNotifier"]
