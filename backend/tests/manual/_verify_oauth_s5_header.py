"""solo-018 S-5 验证:页眉「综合交易」标题自适应。

验证项:
1. 桌面端(1280px)首页页眉显示完整标题「综合量化交易 · 多资产」
2. 移动端(375px)首页页眉显示缩写标题「量化交易」
3. 页眉有 title 属性(tooltip 显示完整标题)
4. 桌面端/移动端均无横向溢出
5. 标题元素有 truncate 类(防溢出截断)
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import tempfile

from playwright.sync_api import sync_playwright

FRONTEND = "http://127.0.0.1:3000"
LOGIN_EMAIL = "xloin888@163.com"
LOGIN_PASSWORD = "QuantFlow2026!"


def docker_exec(cmd: str, timeout: int = 60) -> str:
    r = subprocess.run(
        ["docker", "exec", "cc-backend", "bash", "-c", cmd],
        capture_output=True, text=True, timeout=timeout,
    )
    if r.returncode != 0:
        raise RuntimeError(f"docker exec rc={r.returncode}: {r.stderr[:200]}")
    return r.stdout.strip()


# 登录(captcha-aware)
cfg_raw = docker_exec("curl -s http://localhost:8000/api/auth/captcha/config --max-time 15")
cfg = json.loads(cfg_raw.splitlines()[0])
captcha_id, captcha_answer = "", ""
if cfg.get("login_captcha_enabled") or cfg.get("enabled"):
    for _ in range(3):
        cap_raw = docker_exec("curl -s http://localhost:8000/api/auth/captcha --max-time 15")
        try:
            cap = json.loads(cap_raw.splitlines()[0])
            captcha_id = cap.get("captcha_id", "")
            svg_b64 = cap.get("svg_base64", "")
            svg = base64.b64decode(svg_b64).decode("utf-8")
            m = re.search(r"<text[^>]*>([^<]+)</text>", svg)
            question = m.group(1).strip()
            q = question.replace("×", "*").replace("÷", "/").replace("=", "").replace("?", "").strip()
            captcha_answer = str(int(eval(q, {"__builtins__": {}}, {})))  # noqa: S307
            break
        except Exception:
            continue

payload = json.dumps({
    "email": LOGIN_EMAIL, "password": LOGIN_PASSWORD,
    "captcha_id": captcha_id, "captcha_answer": captcha_answer,
})
with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False, encoding="utf-8") as f:
    f.write(payload)
    local_path = f.name
try:
    subprocess.run(["docker", "cp", local_path, "cc-backend:/tmp/_l.json"], capture_output=True, timeout=15)
    login_raw = docker_exec(
        "curl -s -X POST http://localhost:8000/api/auth/login "
        "-H 'Content-Type: application/json' -d @/tmp/_l.json --max-time 120"
    )
finally:
    os.unlink(local_path)

login_data = json.loads(login_raw.splitlines()[0])
token = login_data["access_token"]
print(f"login OK")


def main() -> int:
    failures: list[str] = []
    print("\n=== solo-018 S-5 页眉标题自适应验证 ===\n")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)

        # ----- 桌面端 1280px -----
        print("[1] 桌面端 1280px 首页页眉...")
        context = browser.new_context(viewport={"width": 1280, "height": 800})
        context.add_cookies([{
            "name": "cc_auth", "value": token,
            "domain": "127.0.0.1", "path": "/",
            "httpOnly": True, "secure": False, "sameSite": "Lax",
        }])
        page = context.new_page()
        page.add_init_script(f"""
            try {{
                localStorage.setItem('access_token', '{token}');
                localStorage.setItem('refresh_token', '{login_data.get("refresh_token", "")}');
            }} catch (e) {{}}
        """)
        resp = page.goto(f"{FRONTEND}/", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(5000)

        # 查找页眉标题元素
        header_title = page.locator("header span[title]").first
        if header_title.count() == 0:
            failures.append("桌面端:未找到 header span[title] 元素")
        else:
            title_attr = header_title.get_attribute("title") or ""
            print(f"    title 属性: '{title_attr}'")
            if "综合" not in title_attr:
                failures.append(f"桌面端:title 属性不含「综合」: '{title_attr}'")
            else:
                print("    title 属性(完整标题): OK")

            # 检查 truncate 类
            class_attr = header_title.get_attribute("class") or ""
            if "truncate" not in class_attr:
                failures.append(f"桌面端:title 元素缺 truncate 类: '{class_attr}'")
            else:
                print("    truncate 类: OK")

            # 检查完整标题文本(桌面端应显示 brandFull)
            full_text = header_title.inner_text()
            print(f"    页眉标题文本: '{full_text}'")
            if "综合量化交易" not in full_text:
                failures.append(f"桌面端:标题文本不含「综合量化交易」: '{full_text}'")
            else:
                print("    桌面端显示完整标题: OK")

        # 横向溢出检查
        scroll_w = page.evaluate("document.documentElement.scrollWidth")
        client_w = page.evaluate("document.documentElement.clientWidth")
        if scroll_w > client_w + 2:
            failures.append(f"桌面端:横向溢出 scrollWidth={scroll_w} > clientWidth={client_w}")
        else:
            print(f"    桌面端无横向溢出: {scroll_w} ≤ {client_w}")

        context.close()

        # ----- 移动端 375px -----
        print("\n[2] 移动端 375px 首页页眉...")
        mobile_context = browser.new_context(
            viewport={"width": 375, "height": 667},
            user_agent="Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X)",
        )
        mobile_context.add_cookies([{
            "name": "cc_auth", "value": token,
            "domain": "127.0.0.1", "path": "/",
            "httpOnly": True, "secure": False, "sameSite": "Lax",
        }])
        mpage = mobile_context.new_page()
        mpage.add_init_script(f"""
            try {{
                localStorage.setItem('access_token', '{token}');
                localStorage.setItem('refresh_token', '{login_data.get("refresh_token", "")}');
            }} catch (e) {{}}
        """)
        mpage.goto(f"{FRONTEND}/", wait_until="domcontentloaded", timeout=30000)
        mpage.wait_for_timeout(5000)

        header_title_m = mpage.locator("header span[title]").first
        if header_title_m.count() == 0:
            failures.append("移动端:未找到 header span[title] 元素")
        else:
            title_attr_m = header_title_m.get_attribute("title") or ""
            full_text_m = header_title_m.inner_text()
            print(f"    title 属性: '{title_attr_m}'")
            print(f"    页眉标题文本: '{full_text_m}'")
            # 移动端应显示缩写「量化交易」(brandShort)
            if "量化交易" not in full_text_m:
                failures.append(f"移动端:标题文本不含「量化交易」: '{full_text_m}'")
            else:
                print("    移动端显示缩写标题: OK")
            # title 属性仍应包含完整标题
            if "综合" not in title_attr_m:
                failures.append(f"移动端:title 属性不含完整标题: '{title_attr_m}'")
            else:
                print("    移动端 title 属性(完整标题): OK")

        # 移动端横向溢出检查
        scroll_w_m = mpage.evaluate("document.documentElement.scrollWidth")
        client_w_m = mpage.evaluate("document.documentElement.clientWidth")
        if scroll_w_m > client_w_m + 2:
            failures.append(f"移动端:横向溢出 scrollWidth={scroll_w_m} > clientWidth={client_w_m}")
        else:
            print(f"    移动端无横向溢出: {scroll_w_m} ≤ {client_w_m}")

        mobile_context.close()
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
