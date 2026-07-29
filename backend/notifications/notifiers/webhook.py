"""通用 Webhook 通知渠道:POST JSON。

``address`` 为用户配置的 webhook URL(来自 NotificationPreference.channels_config
["webhook"]["address"])。缺失时跳过。POST 体含事件类型 / 标题 / 正文 / 时间戳 /
租户,接收方按需消费。使用 ``httpx`` 异步发送。

H11(2026-07-26):SSRF 防护 —— 校验 webhook URL scheme + 解析 IP 拒绝私网/loopback/
link-local/metadata 地址,防止服务端被诱导请求内网或云元数据服务。
"""

from __future__ import annotations

import ipaddress
import logging
import socket
import uuid
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

import httpx

from notifications.notifiers import Notifier

logger = logging.getLogger(__name__)

# H11:禁止解析到这些 IP 范围的主机(防 SSRF 打内网 / 云元数据)
# - 0.0.0.0/8:未指定地址
# - 10.0.0.0/8、172.16.0.0/12、192.168.0.0/16:私网
# - 127.0.0.0/8:loopback
# - 169.254.0.0/16:link-local(含云元数据 169.254.169.254)
# - ::1/128、fc00::/7、fe80::/10:IPv6 loopback/私网/link-local
_BLOCKED_NETWORKS: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = (
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
)

# H11:禁止的主机名(明确拒绝 localhost 变体)
_BLOCKED_HOSTNAMES: frozenset[str] = frozenset({
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
})


def _is_url_safe(url: str) -> tuple[bool, str]:
    """H11:校验 webhook URL 是否安全(防 SSRF)。

    Returns:
        (safe, reason):safe=False 时 reason 为拒绝原因。
    """
    try:
        parsed = urlparse(url)
    except Exception as exc:  # noqa: BLE001
        return False, f"URL 解析失败: {exc}"

    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        return False, f"仅允许 http/https scheme,拒绝: {scheme}"

    hostname = parsed.hostname
    if not hostname:
        return False, "URL 缺少 hostname"

    # 1. 拒绝明确禁止的主机名
    if hostname.lower() in _BLOCKED_HOSTNAMES:
        return False, f"禁止的主机名: {hostname}"

    # 2. 如果 hostname 是 IP 字面量,直接检查是否在禁止网段
    try:
        ip = ipaddress.ip_address(hostname)
    except ValueError:
        ip = None
    if ip is not None:
        for net in _BLOCKED_NETWORKS:
            if ip in net:
                return False, f"禁止的 IP 地址: {ip}({net})"
        return True, ""

    # 3. 域名:解析 DNS,检查所有解析结果是否在禁止网段
    #    注意:DNS 解析可能存在 TOCTOU(解析时安全,请求时指向内网),
    #    但 httpx 内部会重新解析。完整防护需在 httpx transport 层拦截,
    #    此处做 best-effort DNS 校验拦截绝大多数 SSRF。
    try:
        # getaddrinfo 返回 (family, type, proto, canonname, sockaddr)
        # sockaddr 对 IPv4 是 (ip, port),IPv6 是 (ip, port, flowinfo, scope_id)
        infos = socket.getaddrinfo(hostname, None)
    except socket.gaierror:
        # DNS 解析失败:允许通过,由 httpx 在请求时报错(不阻断合法域名临时 DNS 故障)
        return True, ""

    for info in infos:
        sockaddr = info[4]
        ip_str = sockaddr[0]
        try:
            resolved_ip = ipaddress.ip_address(ip_str)
        except ValueError:
            continue
        for net in _BLOCKED_NETWORKS:
            if resolved_ip in net:
                return False, (
                    f"域名 {hostname} 解析到禁止的 IP {resolved_ip}({net}),疑似 SSRF"
                )
    return True, ""


class WebhookNotifier(Notifier):
    """通用 Webhook 通知渠道(POST JSON)。"""

    def __init__(self) -> None:
        self._http = httpx.AsyncClient(timeout=httpx.Timeout(10.0))

    @property
    def name(self) -> str:
        return "webhook"

    @property
    def available(self) -> bool:
        # webhook URL 来自用户偏好(address),非全局配置,故始终视为可用
        # 实际可用性在 send 时按 address 是否存在判断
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
        """向 address(webhook URL)POST JSON 通知。

        H11:发送前校验 URL 防止 SSRF(拒绝私网/loopback/云元数据地址)。
        """
        if not address:
            logger.warning("Webhook 通知缺少 URL user=%s,跳过", user_id)
            return False

        # H11:SSRF 校验
        safe, reason = _is_url_safe(address)
        if not safe:
            logger.warning(
                "Webhook URL 被 SSRF 防护拒绝 tenant=%s user=%s url=%s reason=%s",
                tenant_id, user_id, address, reason,
            )
            return False

        body = {
            "event_type": event_type,
            "tenant_id": str(tenant_id),
            "user_id": str(user_id),
            "lang": lang,
            "title": title,
            "text": text,
            "timestamp": datetime.now(tz=timezone.utc).isoformat(),
        }
        try:
            resp = await self._http.post(address, json=body)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Webhook 通知异常 url=%s: %s", address, exc)
            return False
        if resp.status_code < 200 or resp.status_code >= 300:
            logger.warning(
                "Webhook 通知失败 url=%s status=%s", address, resp.status_code
            )
            return False
        return True

    async def close(self) -> None:
        await self._http.aclose()


__all__ = ["WebhookNotifier"]
