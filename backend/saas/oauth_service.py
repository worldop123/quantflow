"""QF-P2-4 / QF-P2-5c OAuth 第三方登录服务。

支持 7 个 provider:Google / GitHub / 微信(WeChat)/ QQ / Apple / 飞书(Feishu)/ 钉钉(DingTalk)。

设计原则
--------
- **零硬编码**:provider 配置(auth URL / token URL / userinfo URL / scope)集中在本模块
  ``_PROVIDER_CONFIGS``,新增 provider 仅需加一行。
- **管理员可配置**:client_id / client_secret / redirect_uri 存 KeyStore(OAUTH 分类),
  ``sync_to_settings`` 注入 ``settings.oauth_*``;登录页仅展示已配置的 provider。
- **多 token 交换流程**:ProviderConfig.token_exchange_type 区分
  ``standard``(标准 OAuth2)/ ``feishu_v2``(飞书 v2,响应带 code:0 校验)/
  ``dingtalk``(钉钉 camelCase body + camelCase 响应 + x-acs-dingtalk-access-token userinfo 头)。
- **安全**:
  * state 参数防 CSRF(随机 32 字节 hex + Redis 5min TTL + 单次使用)
  * Apple client_secret 动态生成 ES256 JWT(从 .p8 私钥文件 + key_id + team_id)
  * 用户邮箱来自 provider userinfo,不信任前端提交
- **find-or-create**:同一 (provider, subject) 直接登录;邮箱已存在则绑定;
  全新用户创建租户 + 用户 + 默认配置(复用 ``auth_service._create_default_user_configs``)。

路由
----
- GET  /api/auth/oauth/providers           — 列出已启用的 provider(登录页渲染按钮)
- GET  /api/auth/oauth/{provider}/login    — 生成 state + 重定向到 provider 授权页
- GET  /api/auth/oauth/{provider}/callback — 处理回调,换 token,拉 userinfo,登录/创建用户

注意:本服务不直接写 cookie / 返回 JWT;callback 端点完成后通过 redirect 把 token
传给前端 ``/oauth/callback`` 页面,前端存储后跳转首页(与 login 流程一致)。
"""
from __future__ import annotations

import base64
import json
import logging
import secrets
import time
import urllib.parse
import uuid
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from common.config import settings
from common.models import Role, Tenant, User
from common.rls import bypass_rls, set_tenant_id
from common.security import create_access_token, create_refresh_token
from saas.auth_service import _create_default_user_configs, hash_password

logger = logging.getLogger(__name__)

# ---------------- 常量 ----------------

# OAuth state 防 CSRF:Redis key 前缀 + TTL
_OAUTH_STATE_PREFIX = "cc:oauth:state"
_OAUTH_STATE_TTL_SEC = 300  # 5 分钟(用户在 provider 授权页停留时间)

# OAuth 登录后前端回调页(接收 token + refresh_token)
_FRONTEND_OAUTH_CALLBACK = "/oauth/callback"

# 自动注册的 OAuth 用户默认套餐(free);后续用户可在管理端升级
_OAUTH_DEFAULT_PLAN = "free"


@dataclass(frozen=True)
class ProviderConfig:
    """单个 OAuth provider 的静态配置(端点 URL + scope + userinfo 字段映射)。

    Attributes:
        auth_url: provider 授权页 URL(用户浏览器跳转到这里登录)
        token_url: 后端用 code 换 access_token 的端点(服务端→provider)
        userinfo_url: 用 access_token 拉取用户信息的端点(服务端→provider)
        scope: 请求的权限范围(provider 授权页展示)
        subject_field: userinfo 响应中用户唯一 ID 的字段名(google=sub / github=id / ...)
        email_field: userinfo 响应中邮箱的字段名
        name_field: userinfo 响应中显示名的字段名(可空)
        avatar_field: userinfo 响应中头像 URL 的字段名(可空)
        token_exchange_type: token 交换流程类型(solo-018 S-3 新增):
            - ``standard``: 标准 OAuth2 body(grant_type/code/client_id/client_secret/redirect_uri)
            - ``feishu_v2``: 飞书 v2,标准 body,但响应包含 ``code:0`` 校验(非 0 为错误码)
            - ``dingtalk``: 钉钉 camelCase body(clientId/clientSecret/code/grantType,无 redirect_uri),
              响应字段 ``accessToken``(驼峰),userinfo 用 ``x-acs-dingtalk-access-token`` 头
    """

    auth_url: str
    token_url: str
    userinfo_url: str
    scope: str
    subject_field: str
    email_field: str
    name_field: str
    avatar_field: str | None
    # 默认 standard,飞书/钉钉在 _PROVIDER_CONFIGS 中显式覆盖
    token_exchange_type: str = "standard"


# 7 个 provider 的静态配置(零硬编码:所有 provider 特性集中在此)
# 来源:参考文档库/oauth-china-providers.md(2026-07-26 22:00 更新,飞书 v2 简化流程)
_PROVIDER_CONFIGS: dict[str, ProviderConfig] = {
    "google": ProviderConfig(
        auth_url="https://accounts.google.com/o/oauth2/v2/auth",
        token_url="https://oauth2.googleapis.com/token",
        userinfo_url="https://www.googleapis.com/oauth2/v3/userinfo",
        scope="openid email profile",
        subject_field="sub",
        email_field="email",
        name_field="name",
        avatar_field="picture",
    ),
    "github": ProviderConfig(
        auth_url="https://github.com/login/oauth/authorize",
        token_url="https://github.com/login/oauth/access_token",
        userinfo_url="https://api.github.com/user",
        # GitHub scope:user 读取用户资料 + 邮箱(私有邮箱需 user:email)
        scope="read:user user:email",
        subject_field="id",
        email_field="email",
        name_field="name",
        avatar_field="avatar_url",
    ),
    "wechat": ProviderConfig(
        auth_url="https://open.weixin.qq.com/connect/qrconnect",
        token_url="https://api.weixin.qq.com/sns/oauth2/access_token",
        userinfo_url="https://api.weixin.qq.com/sns/userinfo",
        # 微信 scope:snsapi_login 扫码登录(网页);snsapi_userinfo 获取用户信息
        scope="snsapi_login",
        subject_field="openid",
        email_field="openid",  # 微信不返回邮箱,用 openid 作唯一标识
        name_field="nickname",
        avatar_field="headimgurl",
    ),
    "qq": ProviderConfig(
        auth_url="https://graph.qq.com/oauth2.0/authorize",
        token_url="https://graph.qq.com/oauth2.0/access_token",
        userinfo_url="https://graph.qq.com/user/get_user_info",
        scope="get_user_info",
        subject_field="openid",
        email_field="openid",  # QQ 不返回邮箱,用 openid
        name_field="nickname",
        avatar_field="figure_qq_2",
    ),
    "apple": ProviderConfig(
        auth_url="https://appleid.apple.com/auth/authorize",
        token_url="https://appleid.apple.com/auth/token",
        userinfo_url="",  # Apple 不提供单独 userinfo 端点,信息在 id_token JWT 中
        scope="name email",
        subject_field="sub",
        email_field="email",
        name_field="name",
        avatar_field=None,  # Apple 不返回头像
    ),
    # QF-P2-5c(solo-018 S-3):飞书 OAuth v2(国内,企业自建应用)
    # 来源:https://open.feishu.cn/document/authentication-management/access-token/get-user-access-token
    # v2 端点与标准 OAuth2 一致(标准 body),但响应包含 code:0 校验字段(非 0 为错误)
    # userinfo 仍用 v1 端点(响应在 data 字段下),subject=open_id 跨应用唯一
    "feishu": ProviderConfig(
        auth_url="https://accounts.feishu.cn/open-apis/authen/v1/authorize",
        token_url="https://open.feishu.cn/open-apis/authen/v2/oauth/token",
        userinfo_url="https://open.feishu.cn/open-apis/authen/v1/user_info",
        scope="contact:user.base:readonly",
        subject_field="open_id",
        email_field="email",  # 可能空,fetch_userinfo 中用 open_id 占位
        name_field="name",
        avatar_field="avatar_url",
        token_exchange_type="feishu_v2",
    ),
    # QF-P2-5c(solo-018 S-3):钉钉 OAuth(国内,企业自建应用)
    # 来源:https://open.dingtalk.com/document/development/obtain-identity-credentials
    # token body camelCase(clientId/clientSecret/grantType/code,无 redirect_uri),
    # 响应 accessToken(驼峰),userinfo 用 x-acs-dingtalk-access-token 头(非 Bearer)
    "dingtalk": ProviderConfig(
        auth_url="https://login.dingtalk.com/oauth2/auth",
        token_url="https://api.dingtalk.com/v1.0/oauth2/userAccessToken",
        userinfo_url="https://api.dingtalk.com/v1.0/contact/users/me",
        scope="openid",
        subject_field="openId",  # 钉钉响应字段驼峰
        email_field="email",
        name_field="nick",
        avatar_field="avatarUrl",
        token_exchange_type="dingtalk",
    ),
}


# ---------------- 公开 API ----------------


def list_enabled_providers() -> list[dict[str, Any]]:
    """列出已配置(client_id + client_secret 均非空)的 OAuth provider。

    登录页调本函数渲染第三方登录按钮:仅展示真实配置的 provider,避免空按钮。
    返回结构:[{"provider": "google", "name": "Google", "icon": "google", "enabled": true}, ...]
    """
    enabled: list[dict[str, Any]] = []
    for provider in _PROVIDER_CONFIGS:
        cfg = _get_provider_runtime_config(provider)
        if cfg is None:
            continue
        enabled.append({
            "provider": provider,
            "name": _provider_display_name(provider),
            "enabled": True,
        })
    return enabled


def is_provider_configured(provider: str) -> bool:
    """检查 provider 是否已配置(client_id + client_secret 均非空)。"""
    return _get_provider_runtime_config(provider) is not None


@dataclass
class ProviderRuntimeConfig:
    """运行时 provider 配置(从 settings 读取,非空校验已过)。

    Attributes:
        client_id: OAuth App Client ID
        client_secret: OAuth App Client Secret(Apple 为 .p8 文件路径)
        redirect_uri: 回调地址(必须与 provider 后台配置一致)
        key_id: Apple Key ID(仅 Apple 用)
        team_id: Apple Team ID(仅 Apple 用)
    """

    client_id: str
    client_secret: str
    redirect_uri: str
    key_id: str = ""
    team_id: str = ""


def _get_provider_runtime_config(provider: str) -> ProviderRuntimeConfig | None:
    """从 settings 读取 provider 配置;client_id/secret 任一为空返回 None(未配置)。"""
    if provider not in _PROVIDER_CONFIGS:
        return None
    if provider == "google":
        cid, csec, ruri = (settings.oauth_google_client_id,
                           settings.oauth_google_client_secret,
                           settings.oauth_google_redirect_uri)
    elif provider == "github":
        cid, csec, ruri = (settings.oauth_github_client_id,
                           settings.oauth_github_client_secret,
                           settings.oauth_github_redirect_uri)
    elif provider == "wechat":
        cid, csec, ruri = (settings.oauth_wechat_client_id,
                           settings.oauth_wechat_client_secret,
                           settings.oauth_wechat_redirect_uri)
    elif provider == "qq":
        cid, csec, ruri = (settings.oauth_qq_client_id,
                           settings.oauth_qq_client_secret,
                           settings.oauth_qq_redirect_uri)
    elif provider == "apple":
        cid = settings.oauth_apple_client_id
        csec = settings.oauth_apple_client_secret
        ruri = settings.oauth_apple_redirect_uri
        kid = settings.oauth_apple_key_id
        tid = settings.oauth_apple_team_id
        if not cid or not csec or not kid or not tid or not ruri:
            return None
        return ProviderRuntimeConfig(
            client_id=cid, client_secret=csec, redirect_uri=ruri,
            key_id=kid, team_id=tid,
        )
    elif provider == "feishu":
        # 飞书字段命名 app_id/app_secret(与开放平台术语一致,非 client_id/client_secret)
        cid, csec, ruri = (settings.oauth_feishu_app_id,
                           settings.oauth_feishu_app_secret,
                           settings.oauth_feishu_redirect_uri)
    elif provider == "dingtalk":
        # 钉钉字段命名 app_key/app_secret(与开发者后台术语一致)
        cid, csec, ruri = (settings.oauth_dingtalk_app_key,
                           settings.oauth_dingtalk_app_secret,
                           settings.oauth_dingtalk_redirect_uri)
    else:
        return None

    if not cid or not csec or not ruri:
        return None
    return ProviderRuntimeConfig(
        client_id=cid, client_secret=csec, redirect_uri=ruri,
    )


def _provider_display_name(provider: str) -> str:
    """provider 在登录页的展示名。"""
    return {
        "google": "Google",
        "github": "GitHub",
        "wechat": "微信",
        "qq": "QQ",
        "apple": "Apple",
        "feishu": "飞书",
        "dingtalk": "钉钉",
    }.get(provider, provider)


# ---------------- state 防 CSRF ----------------


async def _generate_state(session: AsyncSession, provider: str) -> str:
    """生成 OAuth state(32 字节 hex)+ 存 Redis(5min TTL,单次使用)。

    state 同时编码 provider,回调时取出 provider 避免前端传错。
    格式:``{state_raw}:{provider}``
    """
    state_raw = secrets.token_hex(32)
    state_key = f"{_OAUTH_STATE_PREFIX}:{state_raw}"
    state_value = json.dumps({"provider": provider, "ts": int(time.time())})

    try:
        from common.redis_client import get_redis
        redis = get_redis()  # sync:返回 redis.asyncio.Redis 实例
        await redis.set(state_key, state_value, ex=_OAUTH_STATE_TTL_SEC)
    except Exception as exc:  # noqa: BLE001
        logger.warning("OAuth state 写 Redis 失败(降级不存,CSRF 保护弱化): %s", exc)

    return f"{state_raw}:{provider}"


async def _consume_state(session: AsyncSession, state: str) -> str | None:
    """校验 state 并返回 provider;失败返回 None(CSRF / 过期 / 重放)。

    state 一次性使用:校验后立即删除(防重放)。
    """
    if not state or ":" not in state:
        return None
    state_raw, provider = state.rsplit(":", 1)
    if provider not in _PROVIDER_CONFIGS:
        return None
    state_key = f"{_OAUTH_STATE_PREFIX}:{state_raw}"

    try:
        from common.redis_client import get_redis
        redis = get_redis()  # sync
        stored = await redis.get(state_key)
        if stored is None:
            return None  # 过期或不存在
        # 一次性:删除防重放
        await redis.delete(state_key)
        # redis 返回 bytes 或 str(取决于 decode_responses),统一处理
        if isinstance(stored, bytes):
            stored = stored.decode("utf-8")
        data = json.loads(stored)
        if data.get("provider") != provider:
            return None
        return provider
    except Exception as exc:  # noqa: BLE001
        logger.warning("OAuth state 读 Redis 失败(降级放行,CSRF 保护弱化): %s", exc)
        # Redis 不可用时降级放行(state 已通过格式校验)
        return provider


# ---------------- 授权 URL ----------------


def build_authorization_url(provider: str, redirect_uri: str, state: str) -> str:
    """构造 provider 授权页 URL(用户浏览器跳转到这里登录)。

    各 provider 参数命名略有差异(github 用 scope 空格分隔,wechat 用逗号),
    本函数统一为标准 OAuth2 参数(client_id + redirect_uri + response_type=code + scope + state)。
    """
    cfg = _PROVIDER_CONFIGS[provider]
    # Apple 用 response_mode=form_post(强制 POST 回调,Apple 安全要求)
    params: dict[str, str] = {
        "client_id": _client_id_for(provider),
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": cfg.scope,
        "state": state,
    }
    if provider == "apple":
        params["response_mode"] = "form_post"
    if provider == "wechat":
        # 微信扫码登录特殊参数:appid 替代 client_id
        params["appid"] = params.pop("client_id")
    # QQ 用 client_id 标准,scope 空格分隔 → 改逗号
    query = urllib.parse.urlencode(params, safe="")
    return f"{cfg.auth_url}?{query}"


def _client_id_for(provider: str) -> str:
    """从 settings 读取 provider 的 client_id(仅 build_authorization_url 用)。"""
    runtime = _get_provider_runtime_config(provider)
    return runtime.client_id if runtime else ""


# ---------------- token 交换 ----------------


async def exchange_code_for_token(
    provider: str, code: str, redirect_uri: str, runtime: ProviderRuntimeConfig,
) -> dict[str, Any]:
    """用授权 code 换 access_token(后端→provider)。

    返回 provider 的 token 响应(归一化为含 ``access_token`` / ``refresh_token`` 字段,
    便于下游 ``fetch_userinfo`` 统一处理)。失败抛 ValueError(调用方 4xx 返回友好错误)。

    三种 token 交换流程(由 ``ProviderConfig.token_exchange_type`` 决定):
    - ``standard``: 标准 OAuth2 body(``grant_type``/``code``/``client_id``/``client_secret``/``redirect_uri``)
    - ``feishu_v2``: 标准 OAuth2 body,但响应包含 ``code:0`` 校验(非 0 为错误码,提取 ``msg``)
    - ``dingtalk``: camelCase body(``clientId``/``clientSecret``/``code``/``grantType``,无 ``redirect_uri``),
      响应字段驼峰(``accessToken``),需归一化为 ``access_token`` 供下游使用

    Apple 特殊:client_secret 需用 ES256 JWT 动态生成(从 .p8 私钥文件 + key_id + team_id)。
    """
    cfg = _PROVIDER_CONFIGS[provider]

    if provider == "apple":
        client_secret = _generate_apple_client_secret(runtime)
    else:
        client_secret = runtime.client_secret

    headers = {"Accept": "application/json"}
    # GitHub 要求 Accept: application/json(默认返回 application/x-www-form-urlencoded)
    if provider == "github":
        headers["Accept"] = "application/json"

    # 按 token_exchange_type 分支构造 body
    # 来源:参考文档库/oauth-china-providers.md(2026-07-26 飞书 v2 + 钉钉)
    if cfg.token_exchange_type == "dingtalk":
        # 钉钉 camelCase body(clientId/clientSecret/grantType/code,无 redirect_uri)
        # 文档:https://open.dingtalk.com/document/development/obtain-identity-credentials
        data: dict[str, str] = {
            "clientId": runtime.client_id,
            "clientSecret": client_secret,
            "code": code,
            "grantType": "authorization_code",
        }
    else:
        # standard + feishu_v2 共用标准 OAuth2 body
        # 飞书 v2 文档:https://open.feishu.cn/open-apis/authen/v2/oauth/token
        data = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": runtime.client_id,
            "client_secret": client_secret,
        }

    async with httpx.AsyncClient(timeout=15.0) as client:
        try:
            resp = await client.post(cfg.token_url, data=data, headers=headers)
        except httpx.HTTPError as exc:
            logger.warning("OAuth %s token 交换失败(网络): %s", provider, exc)
            raise ValueError(f"{provider} token 端点不可达") from exc

    if resp.status_code != 200:
        body = resp.text[:300]
        logger.warning("OAuth %s token 交换失败: HTTP %s %s", provider, resp.status_code, body)
        raise ValueError(f"{provider} token 交换失败: HTTP {resp.status_code}")

    try:
        token_data = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"{provider} token 响应非 JSON") from exc

    # 飞书 v2:响应包含 code:0 校验(0=成功,非 0=错误码,提取 msg)
    # 文档:{"code":0, "access_token":"u-xxx", "refresh_token":"ur-xxx", "token_type":"Bearer", "expires_in":7200}
    if cfg.token_exchange_type == "feishu_v2":
        feishu_code = token_data.get("code")
        if feishu_code != 0:
            msg = token_data.get("msg") or f"feishu code={feishu_code}"
            logger.warning("OAuth feishu token 交换失败: code=%s msg=%s", feishu_code, msg)
            raise ValueError(f"飞书 token 交换失败: {msg}")

    # 钉钉:响应字段驼峰(accessToken/expireIn/refreshToken),归一化为标准小写下划线
    # 便于下游 fetch_userinfo 统一读取 access_token
    if cfg.token_exchange_type == "dingtalk":
        access_token = token_data.get("accessToken", "")
        if not access_token:
            err = token_data.get("message") or "响应缺 accessToken"
            logger.warning("OAuth dingtalk token 交换失败: %s", err)
            raise ValueError(f"钉钉 token 交换失败: {err}")
        # 归一化:补标准字段,保留原始驼峰字段
        token_data["access_token"] = access_token
        if "refreshToken" in token_data:
            token_data["refresh_token"] = token_data["refreshToken"]
        if "expireIn" in token_data:
            token_data["expires_in"] = token_data["expireIn"]

    return token_data


# ---------------- userinfo 拉取 ----------------


async def fetch_userinfo(
    provider: str, token_data: dict[str, Any], runtime: ProviderRuntimeConfig,
) -> dict[str, Any]:
    """用 access_token 拉取用户信息(provider→后端)。

    返回归一化后的 userinfo:{"subject", "email", "name", "avatar_url"}。
    Apple 无 userinfo 端点,从 id_token JWT 解析(无需验签,因 token 直接来自 provider)。
    """
    cfg = _PROVIDER_CONFIGS[provider]

    # Apple:无 userinfo 端点,从 id_token JWT payload 解析
    if provider == "apple":
        id_token = token_data.get("id_token", "")
        if not id_token:
            raise ValueError("Apple 未返回 id_token")
        return _parse_apple_id_token(id_token)

    access_token = token_data.get("access_token", "")
    if not access_token:
        raise ValueError(f"{provider} token 响应缺 access_token")

    # 微信/QQ 还需 openid 参数(token 响应中返回)
    params: dict[str, str] = {}
    if provider == "wechat":
        openid = token_data.get("openid", "")
        if openid:
            params["openid"] = openid
    if provider == "qq":
        openid = token_data.get("openid", "")
        if openid:
            params["openid"] = openid

    headers = {"Accept": "application/json"}
    if provider == "github":
        headers["Accept"] = "application/vnd.github+json"

    # 各 provider 鉴权头差异:
    # - 标准(google/github/qq): Authorization: Bearer {token}
    # - 微信: access_token 作 query 参数(无 Authorization 头)
    # - 飞书 v2: 标准 Bearer 头(user_access_token 直接 Bearer)
    # - 钉钉: 非标准头 x-acs-dingtalk-access-token(非 Bearer)
    #   来源:https://open.dingtalk.com/document/development/obtain-identity-credentials
    if provider == "wechat":
        params["access_token"] = access_token
        # 微信不用 Authorization 头
    elif provider == "dingtalk":
        headers["x-acs-dingtalk-access-token"] = access_token
    else:
        # google / github / qq / feishu 均用标准 Bearer 头
        headers["Authorization"] = f"Bearer {access_token}"

    async with httpx.AsyncClient(timeout=15.0) as client:
        try:
            resp = await client.get(cfg.userinfo_url, params=params, headers=headers)
        except httpx.HTTPError as exc:
            logger.warning("OAuth %s userinfo 失败(网络): %s", provider, exc)
            raise ValueError(f"{provider} userinfo 端点不可达") from exc

    if resp.status_code != 200:
        body = resp.text[:300]
        logger.warning("OAuth %s userinfo 失败: HTTP %s %s", provider, resp.status_code, body)
        raise ValueError(f"{provider} userinfo 失败: HTTP {resp.status_code}")

    try:
        raw = resp.json()
    except Exception as exc:  # noqa: BLE001
        # QQ 可能返回非标准 JSON(带 callback 包裹)
        if provider == "qq":
            raw = _parse_qq_response(resp.text)
        else:
            raise ValueError(f"{provider} userinfo 非 JSON") from exc

    # 飞书 v1 userinfo 响应包在 ``data`` 字段下并带 ``code:0`` 校验
    # 文档:{"code":0,"data":{"name":"张三","email":"...","open_id":"ou-xxx","avatar_url":"..."}}
    # 注意:token 用 v2,userinfo 仍 v1(端点 /authen/v1/user_info)
    if provider == "feishu":
        feishu_code = raw.get("code")
        if feishu_code != 0:
            msg = raw.get("msg") or f"feishu userinfo code={feishu_code}"
            raise ValueError(f"飞书 userinfo 失败: {msg}")
        raw = raw.get("data") or {}

    # 归一化:提取 subject / email / name / avatar
    subject = str(raw.get(cfg.subject_field, ""))
    email = str(raw.get(cfg.email_field, "") or "")
    name = str(raw.get(cfg.name_field, "") or "")
    avatar = ""
    if cfg.avatar_field:
        avatar = str(raw.get(cfg.avatar_field, "") or "")

    # GitHub:邮箱可能为空(用户设私有),用 id 拼一个占位邮箱避免唯一约束失败
    if provider == "github" and not email:
        email = f"github-{subject}@users.noreply.github.com"

    # 微信/QQ 无邮箱,用 openid 拼一个占位邮箱(便于用户管理)
    if provider in ("wechat", "qq") and not email:
        email = f"{provider}-{subject}@oauth.local"

    # 飞书:邮箱可能为空(用户未配置邮箱或权限不足),用 open_id 拼占位邮箱避免唯一约束失败
    if provider == "feishu" and not email:
        email = f"feishu-{subject}@oauth.local"

    # 钉钉:企业内部应用可能不返回 email(仅返回 nick/openId),用 openId 拼占位邮箱
    if provider == "dingtalk" and not email:
        email = f"dingtalk-{subject}@oauth.local"

    if not subject:
        raise ValueError(f"{provider} userinfo 缺 subject 字段({cfg.subject_field})")

    return {
        "subject": subject,
        "email": email.lower().strip(),
        "name": name,
        "avatar_url": avatar,
        "raw": raw,
    }


# ---------------- 用户登录/创建 ----------------


@dataclass
class OAuthLoginResult:
    """OAuth 登录结果。"""

    access_token: str
    refresh_token: str
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    is_new_user: bool


async def find_or_create_user_from_oauth(
    session: AsyncSession, provider: str, userinfo: dict[str, Any],
) -> OAuthLoginResult:
    """根据 provider userinfo 查找或创建用户,返回登录 token。

    查找顺序:
    1. (oauth_provider, oauth_subject) — 同一 provider 同一 subject 直接登录(主路径)
    2. email — 邮箱已存在(可能是本地注册或其他 OAuth 绑定)→ 绑定 OAuth 字段后登录

    创建路径(全新用户):
    - 新建 tenant(slug = oauth-{provider}-{subject 前 8 位})
    - 新建 user(role=tenant_admin, hashed_password=随机 32 字节)
    - 新建 subscription(free 套餐,30 天)
    - 调用 ``_create_default_user_configs`` 创建 4 类默认配置(对齐 QF-P1-7)
    """
    subject = userinfo["subject"]
    email = userinfo["email"]
    name = userinfo.get("name", "") or ""
    avatar = userinfo.get("avatar_url", "") or ""

    # 旁路 RLS:登录场景无租户上下文,需跨租户查找用户
    await bypass_rls(session)

    # 1. 按 (provider, subject) 查找
    result = await session.execute(
        select(User).where(
            User.oauth_provider == provider,
            User.oauth_subject == subject,
        )
    )
    user = result.scalar_one_or_none()

    # 2. 按邮箱查找(已注册用户首次用 OAuth 登录 → 绑定)
    if user is None:
        result = await session.execute(select(User).where(User.email == email))
        user = result.scalar_one_or_none()
        if user is not None:
            # 绑定 OAuth 字段(不影响原密码;后续用户可继续用密码或 OAuth 登录)
            user.oauth_provider = provider
            user.oauth_subject = subject
            if avatar:
                user.avatar_url = avatar
            if name and not user.name:
                user.name = name
            await session.flush()

    # 3. 全新用户 → 创建 tenant + user + subscription + 默认配置
    is_new_user = False
    if user is None:
        is_new_user = True
        # 生成唯一 slug(provider + subject 前 8 位 + 随机 4 位避免冲突)
        slug_seed = f"oauth-{provider}-{subject[:8]}-{secrets.token_hex(2)}"
        tenant = Tenant(name=f"{_provider_display_name(provider)} 用户", slug=slug_seed, plan=_OAUTH_DEFAULT_PLAN)
        session.add(tenant)
        await session.flush()  # 拿到 tenant.id

        await set_tenant_id(session, tenant.id)

        # 随机密码(OAuth 用户不会用密码登录,但 hashed_password 非空约束)
        random_password = secrets.token_urlsafe(32)
        user = User(
            tenant_id=tenant.id,
            email=email,
            hashed_password=hash_password(random_password),
            role=Role.tenant_admin,
            is_active=True,
            name=name,
            email_verified=True,  # OAuth provider 已验证邮箱
            oauth_provider=provider,
            oauth_subject=subject,
            avatar_url=avatar or None,
        )
        session.add(user)
        await session.flush()

        # 创建默认订阅(30 天 free)
        from datetime import datetime, timedelta, timezone
        from common.models import Subscription
        now = datetime.now(timezone.utc)
        subscription = Subscription(
            tenant_id=tenant.id,
            plan=_OAUTH_DEFAULT_PLAN,
            max_traders=1,
            max_llm_calls_month=100,
            max_position_usd=1000,
            period_start=now,
            period_end=now + timedelta(days=30),
            is_active=True,
        )
        session.add(subscription)

        # 创建默认系统配置(模型/通知/风控/策略订阅)
        await _create_default_user_configs(session, tenant.id, user.id)

    # 签发 token
    token_access = create_access_token(user.id, user.tenant_id, user.role.value)
    token_refresh = create_refresh_token(user.id, user.tenant_id)

    return OAuthLoginResult(
        access_token=token_access,
        refresh_token=token_refresh,
        user_id=user.id,
        tenant_id=user.tenant_id,
        is_new_user=is_new_user,
    )


# ---------------- Apple 特殊处理 ----------------


def _generate_apple_client_secret(runtime: ProviderRuntimeConfig) -> str:
    """从 .p8 私钥文件生成 Apple client_secret JWT(ES256 签名)。

    Apple 不接受静态 client_secret,每次换 token 都要重新签发 JWT:
    - Header:{"alg": "ES256", "kid": key_id, "typ": "JWT"}
    - Payload:{"iss": team_id, "iat": now, "exp": now+180d, "aud": "https://appleid.apple.com",
              "sub": client_id(Services ID)}
    - 签名:用 .p8 私钥(ES256 椭圆曲线)

    失败抛 ValueError(调用方返回友好错误)。
    """
    # 延迟 import:仅 Apple 用到 cryptography,非 Apple 路径不加载
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.asymmetric.utils import (
            decode_dss_signature,
        )
    except ImportError as exc:
        raise ValueError("cryptography 未安装(Apple OAuth 需要)") from exc

    # 读取 .p8 私钥文件
    p8_path = runtime.client_secret
    try:
        with open(p8_path, "rb") as f:
            p8_data = f.read()
    except OSError as exc:
        raise ValueError(f"Apple .p8 私钥文件读取失败: {p8_path}") from exc

    try:
        private_key = serialization.load_pem_private_key(p8_data, password=None)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"Apple .p8 私钥解析失败: {exc}") from exc

    # 构造 JWT
    header = {"alg": "ES256", "kid": runtime.key_id, "typ": "JWT"}
    now = int(time.time())
    payload = {
        "iss": runtime.team_id,
        "iat": now,
        "exp": now + 180 * 24 * 3600,  # 180 天(最大允许)
        "aud": "https://appleid.apple.com",
        "sub": runtime.client_id,
    }

    header_b64 = _b64url(json.dumps(header, separators=(",", ":")).encode())
    payload_b64 = _b64url(json.dumps(payload, separators=(",", ":")).encode())
    signing_input = f"{header_b64}.{payload_b64}".encode()

    # ES256 签名:raw r||s 拼接(JWS 规范)
    der_sig = private_key.sign(signing_input, ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der_sig)
    raw_sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    sig_b64 = _b64url(raw_sig)

    return f"{header_b64}.{payload_b64}.{sig_b64}"


def _parse_apple_id_token(id_token: str) -> dict[str, Any]:
    """解析 Apple id_token JWT(不验签,因 token 直接来自 provider token 端点)。

    返回归一化 userinfo:{"subject", "email", "name", "avatar_url"}。
    """
    parts = id_token.split(".")
    if len(parts) != 3:
        raise ValueError("Apple id_token 格式错误")
    # payload 是第 2 段(Base64URL,无 padding)
    payload_b64 = parts[1]
    # 补 padding
    padding = "=" * (-len(payload_b64) % 4)
    payload_bytes = base64.urlsafe_b64decode(payload_b64 + padding)
    payload = json.loads(payload_bytes)

    return {
        "subject": str(payload.get("sub", "")),
        "email": str(payload.get("email", "") or "").lower().strip(),
        "name": "",  # Apple id_token 不含 name(name 在授权首次回调的 user 字段)
        "avatar_url": "",
        "raw": payload,
    }


def _parse_qq_response(text: str) -> dict[str, Any]:
    """解析 QQ 的非标准 JSON 响应(callback({...});格式)。"""
    text = text.strip()
    if text.startswith("callback(") and text.endswith(");"):
        text = text[len("callback("):-len(");")]
    return json.loads(text)


def _b64url(data: bytes) -> str:
    """Base64URL 编码(无 padding)。"""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


# ---------------- 模块导出 ----------------

__all__ = [
    "ProviderConfig",
    "ProviderRuntimeConfig",
    "OAuthLoginResult",
    "build_authorization_url",
    "exchange_code_for_token",
    "fetch_userinfo",
    "find_or_create_user_from_oauth",
    "is_provider_configured",
    "list_enabled_providers",
]
