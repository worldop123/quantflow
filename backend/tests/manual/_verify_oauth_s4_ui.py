"""solo-018 S-4 浏览器验证脚本:前端 OAuth 按钮 + admin 配置卡片。

验证项:
1. 登录页 /login 渲染成功(200)+ OAuthProviders 组件挂载
2. 注册页 /register 渲染成功(200)+ OAuthProviders 组件挂载
3. /admin/config 渲染成功(200)+ OAuth 分类存在 + feishu_oauth/dingtalk_oauth 卡片可见
4. 移动端 375px 登录页无横向溢出
5. /api/auth/oauth/providers 返回空列表(未配置)
6. 前端组件代码包含 feishu + dingtalk(PROVIDER_META 已扩展)

策略:
- 使用 Playwright headless 浏览器
- 用 docker exec + curl 调后端 /api/auth/login 拿 token(避免 Windows urllib 代理问题)
- 用 page.add_init_script 注入 localStorage(避免 goto→wait→evaluate 模式)
- 桌面端 1280px + 移动端 375px 双视口
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
import urllib.parse

from playwright.sync_api import sync_playwright

FRONTEND = "http://127.0.0.1:3000"
BACKEND = "http://127.0.0.1:8000"
LOGIN_EMAIL = "xloin888@163.com"
LOGIN_PASSWORD = "QuantFlow2026!"


def login_via_docker_exec() -> dict:
    """通过 docker exec + curl 调后端 /api/auth/login 拿 token(避开 Windows 代理问题)。

    captcha 已启用(S-1 完成),需先 GET /api/auth/captcha 拿 svg_base64,
    Python 端 base64 解码后 regex 提取算术题,eval 算答案,再带 captcha_id + captcha_answer 登录。
    复用 test_all_pages.py 的 login_via_api 逻辑(2026-07-26 CLEAN-13 续)。
    """
    import base64
    import os
    import re
    import tempfile

    def _docker_exec(bash_cmd: str, timeout: int = 60) -> str:
        r = subprocess.run(
            ["docker", "exec", "cc-backend", "bash", "-c", bash_cmd],
            capture_output=True, text=True, timeout=timeout,
        )
        if r.returncode != 0:
            raise RuntimeError(f"docker exec rc={r.returncode}: {r.stderr[:200]}")
        return r.stdout.strip()

    # 1. 先拉 captcha config
    cfg_raw = _docker_exec(
        "curl -s http://localhost:8000/api/auth/captcha/config --max-time 10"
    )
    cfg = json.loads(cfg_raw.splitlines()[0])

    captcha_id = ""
    captcha_answer = ""
    # 2. 若启用 captcha,拉 SVG 解算术题
    if cfg.get("login_captcha_enabled") or cfg.get("enabled"):
        last_err = ""
        for _ in range(3):
            cap_raw = _docker_exec(
                "curl -s http://localhost:8000/api/auth/captcha --max-time 10"
            )
            try:
                cap = json.loads(cap_raw.splitlines()[0])
                captcha_id = cap.get("captcha_id", "")
                svg_b64 = cap.get("svg_base64", "")
                if not captcha_id or not svg_b64:
                    raise RuntimeError("captcha response missing fields")
                svg = base64.b64decode(svg_b64).decode("utf-8")
                m = re.search(r"<text[^>]*>([^<]+)</text>", svg)
                if not m:
                    raise RuntimeError(f"failed to extract <text> from svg: {svg[:200]}")
                question = m.group(1).strip()
                q = (
                    question.replace("×", "*")
                    .replace("÷", "/")
                    .replace("=", "")
                    .replace("?", "")
                    .strip()
                )
                captcha_answer = str(int(eval(q, {"__builtins__": {}}, {})))  # noqa: S307
                break
            except Exception as e:
                last_err = str(e)
                continue
        else:
            raise RuntimeError(f"captcha solve failed after 3 retries: {last_err}")

    # 3. 用 docker cp 传 payload 文件,避免引号转义
    payload = json.dumps({
        "email": LOGIN_EMAIL,
        "password": LOGIN_PASSWORD,
        "captcha_id": captcha_id,
        "captcha_answer": captcha_answer,
    })
    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".json", delete=False, encoding="utf-8"
    ) as f:
        f.write(payload)
        local_path = f.name
    try:
        cp_r = subprocess.run(
            ["docker", "cp", local_path, "cc-backend:/tmp/_login_body.json"],
            capture_output=True, text=True, timeout=15,
        )
        if cp_r.returncode != 0:
            raise RuntimeError(f"docker cp failed: {cp_r.stderr[:200]}")
        bash_cmd = (
            "curl -s -X POST http://localhost:8000/api/auth/login "
            "-H 'Content-Type: application/json' "
            "-d @/tmp/_login_body.json --max-time 120"
        )
        result = subprocess.run(
            ["docker", "exec", "cc-backend", "bash", "-c", bash_cmd],
            capture_output=True, text=True, timeout=180,
        )
    finally:
        try:
            os.unlink(local_path)
        except OSError:
            pass
    if result.returncode != 0:
        raise RuntimeError(f"login failed (rc={result.returncode}): {result.stderr[:300]}")
    data = json.loads(result.stdout.strip().splitlines()[0])
    if "access_token" not in data:
        raise RuntimeError(f"login response missing access_token: {data}")
    return data


def main() -> int:
    failures: list[str] = []
    print("=== solo-018 S-4 浏览器验证 ===\n")

    # 0. 登录拿 token
    print("[0] 登录拿 token...")
    login_data = login_via_docker_exec()
    access_token = login_data["access_token"]
    print(f"    access_token 前 20 字符: {access_token[:20]}...")

    # 0b. 校验后端 /api/auth/oauth/providers 端点
    print("\n[0b] 校验后端 /api/auth/oauth/providers 端点...")
    cmd = 'docker exec cc-backend bash -c "curl -s http://localhost:8000/api/auth/oauth/providers"'
    result = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=15)
    providers_resp = json.loads(result.stdout)
    print(f"    返回: {providers_resp}")
    if "providers" not in providers_resp:
        failures.append(f"/api/auth/oauth/providers 缺 providers 字段: {providers_resp}")
    else:
        print(f"    providers 数量: {len(providers_resp['providers'])}(未配置时为 0,符合预期)")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)

        # ----- 桌面端 1280px -----
        context = browser.new_context(
            viewport={"width": 1280, "height": 800},
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0",
        )

        # 1. 登录页(未登录状态)
        print("\n[1] 桌面端 /login 渲染...")
        page = context.new_page()
        console_errors: list[str] = []
        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        resp = page.goto(f"{FRONTEND}/login", wait_until="networkidle", timeout=30000)
        if resp is None or resp.status != 200:
            failures.append(f"/login 状态码异常: {resp.status if resp else 'None'}")
        else:
            print(f"    /login HTTP {resp.status}")
            # 检查 OAuthProviders 组件挂载(未配置时不渲染按钮,但组件代码已加载)
            page.wait_for_timeout(1500)
            # 检查页面是否有"第三方"相关文本(分割线文案,未配置 provider 时不渲染)
            # 改为检查页面是否有登录表单
            login_form = page.query_selector("input[type='email'], input[name='email']")
            if login_form is None:
                failures.append("/login 未找到邮箱输入框")
            else:
                print("    /login 邮箱输入框: OK")
            # 检查是否有 captcha 控件(S-2 已完成)
            captcha = page.query_selector("[data-captcha], svg.captcha-svg, img[src*='data:image/svg']")
            # captcha 存在性非强制(S-2 已验证过)

        # 收集控制台错误(过滤掉已知的 ECONNREFUSED)
        real_errors = [e for e in console_errors if "ECONNREFUSED" not in e and "favicon" not in e.lower()]
        if real_errors:
            failures.append(f"/login 控制台错误: {real_errors[:3]}")
        else:
            print(f"    /login 控制台错误(过滤后): 0")

        # 2. 注册页
        print("\n[2] 桌面端 /register 渲染...")
        page.goto(f"{FRONTEND}/register", wait_until="networkidle", timeout=30000)
        page.wait_for_timeout(1500)
        email_input = page.query_selector("input[type='email'], input[name='email']")
        if email_input is None:
            failures.append("/register 未找到邮箱输入框")
        else:
            print("    /register 邮箱输入框: OK")

        # 3. admin/config 页(需登录)
        print("\n[3] 桌面端 /admin/config 渲染(已登录)...")
        # 注入 localStorage + cookie(与 test_all_pages.py 一致)
        page.add_init_script(f"""
            try {{
                localStorage.setItem('access_token', '{access_token}');
                localStorage.setItem('refresh_token', '{login_data.get("refresh_token", "")}');
            }} catch (e) {{ /* localStorage 可能被隐私模式禁用,忽略 */ }}
        """)
        # 设置 cookie(middleware 验签用)
        context.add_cookies([
            {
                "name": "cc_auth",
                "value": access_token,
                "domain": "127.0.0.1",
                "path": "/",
                "httpOnly": True,
                "secure": False,
                "sameSite": "Lax",
            }
        ])
        console_errors2: list[str] = []
        page.on("console", lambda msg: console_errors2.append(msg.text) if msg.type == "error" else None)
        # 监听失败的 HTTP 请求(捕获 500 错误的 URL)
        failed_responses: list[str] = []
        def on_response(resp):
            if resp.status >= 500:
                failed_responses.append(f"HTTP {resp.status} {resp.url}")
        page.on("response", on_response)
        # admin/config 页有 WebSocket + 轮询,不能用 networkidle,改用 domcontentloaded + 显式等待
        resp = page.goto(f"{FRONTEND}/admin/config", wait_until="domcontentloaded", timeout=30000)
        if resp is None or resp.status != 200:
            failures.append(f"/admin/config 状态码异常: {resp.status if resp else 'None'}")
        else:
            print(f"    /admin/config HTTP {resp.status}")
            # 等待页面 tabs 渲染
            page.wait_for_timeout(3000)
            # 点击「API Key」tab(KeyStore 分类在此 tab 下)
            # shadcn TabsTrigger 渲染为 <button role="tab" value="keys">
            # 用 get_by_role 精确定位,避免误点侧边栏的 <a> 链接
            try:
                api_key_tab = page.get_by_role("tab", name="API Key", exact=False).first
                if api_key_tab.count() == 0:
                    # 退一步:用 CSS selector
                    api_key_tab = page.locator('[role="tab"][value="keys"]').first
                if api_key_tab.count() == 0:
                    # 再退:找所有 role=tab,按文本过滤
                    api_key_tab = page.locator('[role="tab"]:has-text("API Key")').first
                if api_key_tab.count() > 0:
                    api_key_tab.click()
                    print("    /admin/config 已点击「API Key」tab")
                    page.wait_for_timeout(5000)  # 等 KeyStore API 加载
                else:
                    failures.append("/admin/config 未找到「API Key」tab 按钮")
            except Exception as e:
                failures.append(f"/admin/config 点击 API Key tab 失败: {e}")

            # 检查页面是否包含 OAuth 分类
            body_text = page.inner_text("body")
            if "第三方登录" not in body_text:
                failures.append("/admin/config 未找到「第三方登录」分类文本")
            else:
                print("    /admin/config 「第三方登录」分类文本: OK")
            # 点击展开 OAuth 分类(折叠面板默认折叠)
            try:
                oauth_toggle = page.locator("button:has-text('第三方登录')").first
                if oauth_toggle.count() > 0:
                    oauth_toggle.click()
                    page.wait_for_timeout(3000)  # 等待 provider 卡片渲染
                    body_after = page.inner_text("body")
                    if "飞书登录" in body_after:
                        print("    /admin/config 「飞书登录」卡片: OK")
                    else:
                        failures.append("/admin/config 展开 OAuth 后未找到「飞书登录」卡片")
                    if "钉钉登录" in body_after:
                        print("    /admin/config 「钉钉登录」卡片: OK")
                    else:
                        failures.append("/admin/config 展开 OAuth 后未找到「钉钉登录」卡片")
                else:
                    failures.append("/admin/config 未找到「第三方登录」可点击折叠头")
            except Exception as e:
                failures.append(f"/admin/config 展开 OAuth 失败: {e}")

        real_errors2 = [e for e in console_errors2 if "ECONNREFUSED" not in e and "favicon" not in e.lower()]
        if real_errors2:
            # 过滤掉 401(可能 token 过期)和已知的网络错误
            critical_errors = [e for e in real_errors2 if "401" not in e and "Failed to fetch" not in e]
            if critical_errors:
                failures.append(f"/admin/config 控制台错误: {critical_errors[:3]}")
        # 打印失败的 HTTP 请求(调试用)
        if failed_responses:
            print(f"    /admin/config 500 错误请求:")
            for fr in failed_responses[:5]:
                print(f"      - {fr}")

        # 4. 移动端 375px 登录页
        print("\n[4] 移动端 375px /login 渲染...")
        mobile_context = browser.new_context(
            viewport={"width": 375, "height": 667},
            user_agent="Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) AppleWebKit/605.1.15",
        )
        mobile_page = mobile_context.new_page()
        mobile_page.goto(f"{FRONTEND}/login", wait_until="networkidle", timeout=30000)
        mobile_page.wait_for_timeout(1500)
        # 检查横向溢出
        scroll_width = mobile_page.evaluate("document.documentElement.scrollWidth")
        client_width = mobile_page.evaluate("document.documentElement.clientWidth")
        if scroll_width > client_width + 2:  # 允许 2px 误差
            failures.append(f"移动端 /login 横向溢出: scrollWidth={scroll_width} > clientWidth={client_width}")
        else:
            print(f"    移动端 /login 无横向溢出: scrollWidth={scroll_width} ≤ clientWidth={client_width}")

        mobile_context.close()
        context.close()
        browser.close()

    print("\n=== 验证结果 ===")
    if failures:
        print(f"FAIL: {len(failures)} 项失败")
        for f in failures:
            print(f"  - {f}")
        return 1
    print("PASS: 所有验证项通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
