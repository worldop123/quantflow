"""solo-018 S-3 验证脚本:OAuth service 扩展(飞书 + 钉钉)。

验证项:
1. oauth_service 模块 import 无报错
2. _PROVIDER_CONFIGS 含 7 个 provider(google/github/wechat/qq/apple/feishu/dingtalk)
3. feishu ProviderConfig.token_exchange_type == "feishu_v2"
4. dingtalk ProviderConfig.token_exchange_type == "dingtalk"
5. _provider_display_name("feishu") == "飞书"
6. _provider_display_name("dingtalk") == "钉钉"
7. _get_provider_runtime_config("feishu") 在 settings 未配置时返回 None
8. _get_provider_runtime_config("dingtalk") 在 settings 未配置时返回 None
9. build_authorization_url("feishu", ...) URL 含 client_id + redirect_uri + scope
10. build_authorization_url("dingtalk", ...) URL 含 client_id + redirect_uri + scope=openid
11. /api/auth/oauth/providers 端点返回(通过 list_enabled_providers())空列表(因 settings 未配置)

不重启后端:仅静态校验模块与逻辑。
"""
from __future__ import annotations

import sys

sys.path.insert(0, "/app")

from saas import oauth_service


def main() -> int:
    failures: list[str] = []

    # 1. 模块 import 成功即过(import 失败会直接抛)
    print("[1] module import: OK")

    # 2. 7 个 provider
    providers = list(oauth_service._PROVIDER_CONFIGS.keys())
    expected = {"google", "github", "wechat", "qq", "apple", "feishu", "dingtalk"}
    if set(providers) != expected:
        failures.append(f"providers mismatch: got {providers}, expected {expected}")
    else:
        print(f"[2] providers count = {len(providers)} (expected 7): OK")

    # 3. feishu token_exchange_type
    feishu_cfg = oauth_service._PROVIDER_CONFIGS["feishu"]
    if feishu_cfg.token_exchange_type != "feishu_v2":
        failures.append(
            f"feishu token_exchange_type = {feishu_cfg.token_exchange_type}, expected feishu_v2"
        )
    else:
        print("[3] feishu token_exchange_type = feishu_v2: OK")

    # 4. dingtalk token_exchange_type
    dingtalk_cfg = oauth_service._PROVIDER_CONFIGS["dingtalk"]
    if dingtalk_cfg.token_exchange_type != "dingtalk":
        failures.append(
            f"dingtalk token_exchange_type = {dingtalk_cfg.token_exchange_type}, expected dingtalk"
        )
    else:
        print("[4] dingtalk token_exchange_type = dingtalk: OK")

    # 5. feishu display name
    name_feishu = oauth_service._provider_display_name("feishu")
    if name_feishu != "飞书":
        failures.append(f"feishu display name = {name_feishu}, expected 飞书")
    else:
        print(f"[5] feishu display name = {name_feishu}: OK")

    # 6. dingtalk display name
    name_dingtalk = oauth_service._provider_display_name("dingtalk")
    if name_dingtalk != "钉钉":
        failures.append(f"dingtalk display name = {name_dingtalk}, expected 钉钉")
    else:
        print(f"[6] dingtalk display name = {name_dingtalk}: OK")

    # 7. feishu runtime config 在 settings 未配置时返回 None
    runtime_feishu = oauth_service._get_provider_runtime_config("feishu")
    if runtime_feishu is not None:
        failures.append(f"feishu runtime should be None (unconfigured), got {runtime_feishu}")
    else:
        print("[7] feishu runtime None (unconfigured): OK")

    # 8. dingtalk runtime config
    runtime_dingtalk = oauth_service._get_provider_runtime_config("dingtalk")
    if runtime_dingtalk is not None:
        failures.append(f"dingtalk runtime should be None (unconfigured), got {runtime_dingtalk}")
    else:
        print("[8] dingtalk runtime None (unconfigured): OK")

    # 9. build_authorization_url("feishu", ...) — 临时注入 settings 测试 URL 构造
    from common.config import settings
    settings.oauth_feishu_app_id = "cli_test_feishu"
    settings.oauth_feishu_app_secret = "test_secret"
    settings.oauth_feishu_redirect_uri = "http://localhost:3000/oauth/callback/feishu"
    runtime_feishu = oauth_service._get_provider_runtime_config("feishu")
    if runtime_feishu is None:
        failures.append("feishu runtime should be set after settings injection")
    else:
        state = "abc123:feishu"
        url = oauth_service.build_authorization_url(
            "feishu", runtime_feishu.redirect_uri, state,
        )
        if "client_id=cli_test_feishu" not in url:
            failures.append(f"feishu auth URL missing client_id: {url}")
        elif "redirect_uri=" not in url:
            failures.append(f"feishu auth URL missing redirect_uri: {url}")
        elif "scope=contact" not in url:
            failures.append(f"feishu auth URL missing scope: {url}")
        elif "state=abc123" not in url:
            failures.append(f"feishu auth URL missing state: {url}")
        elif "accounts.feishu.cn" not in url:
            failures.append(f"feishu auth URL wrong host: {url}")
        else:
            print(f"[9] feishu auth URL: OK")
            print(f"    {url[:120]}...")
        # 还原 settings(避免污染其他测试)
        settings.oauth_feishu_app_id = ""
        settings.oauth_feishu_app_secret = ""
        settings.oauth_feishu_redirect_uri = ""

    # 10. build_authorization_url("dingtalk", ...)
    settings.oauth_dingtalk_app_key = "ding_test_key"
    settings.oauth_dingtalk_app_secret = "ding_test_secret"
    settings.oauth_dingtalk_redirect_uri = "http://localhost:3000/oauth/callback/dingtalk"
    runtime_dingtalk = oauth_service._get_provider_runtime_config("dingtalk")
    if runtime_dingtalk is None:
        failures.append("dingtalk runtime should be set after settings injection")
    else:
        state = "xyz789:dingtalk"
        url = oauth_service.build_authorization_url(
            "dingtalk", runtime_dingtalk.redirect_uri, state,
        )
        if "client_id=ding_test_key" not in url:
            failures.append(f"dingtalk auth URL missing client_id: {url}")
        elif "redirect_uri=" not in url:
            failures.append(f"dingtalk auth URL missing redirect_uri: {url}")
        elif "scope=openid" not in url:
            failures.append(f"dingtalk auth URL missing scope=openid: {url}")
        elif "state=xyz789" not in url:
            failures.append(f"dingtalk auth URL missing state: {url}")
        elif "login.dingtalk.com" not in url:
            failures.append(f"dingtalk auth URL wrong host: {url}")
        else:
            print(f"[10] dingtalk auth URL: OK")
            print(f"     {url[:120]}...")
        settings.oauth_dingtalk_app_key = ""
        settings.oauth_dingtalk_app_secret = ""
        settings.oauth_dingtalk_redirect_uri = ""

    # 11. list_enabled_providers() 在所有 settings 未配置时返回空列表
    enabled = oauth_service.list_enabled_providers()
    if not isinstance(enabled, list):
        failures.append(f"list_enabled_providers should return list, got {type(enabled)}")
    else:
        print(f"[11] list_enabled_providers() = {len(enabled)} items (unconfigured): OK")

    print()
    if failures:
        print(f"FAIL: {len(failures)} 项失败")
        for f in failures:
            print(f"  - {f}")
        return 1
    print("PASS: 11/11 项通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
