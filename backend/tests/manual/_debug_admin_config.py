"""solo-018 S-4 调试:检查 /admin/config 页面为什么没显示「第三方登录」分类。"""
import base64
import json
import os
import re
import subprocess
import sys
import tempfile
from playwright.sync_api import sync_playwright

LOGIN_EMAIL = "xloin888@163.com"
LOGIN_PASSWORD = "QuantFlow2026!"


def docker_exec(cmd: str, timeout: int = 60) -> str:
    r = subprocess.run(
        ["docker", "exec", "cc-backend", "bash", "-c", cmd],
        capture_output=True, text=True, timeout=timeout,
    )
    if r.returncode != 0:
        raise RuntimeError(f"docker exec rc={r.returncode}: {r.stderr[:300]}")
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

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    context = browser.new_context(viewport={"width": 1440, "height": 900})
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

    # 监听网络请求
    requests_log = []
    def on_request(req):
        if "/api/" in req.url and "localhost:8000" in req.url:
            requests_log.append(f"REQ {req.method} {req.url}")
    def on_response(resp):
        if "/api/" in resp.url and "localhost:8000" in resp.url:
            requests_log.append(f"RESP {resp.status} {resp.url}")
    page.on("request", on_request)
    page.on("response", on_response)

    # 监听控制台
    console_msgs = []
    page.on("console", lambda msg: console_msgs.append(f"[{msg.type}] {msg.text[:200]}"))

    print("\n=== 导航到 /admin/config ===")
    resp = page.goto("http://127.0.0.1:3000/admin/config", wait_until="domcontentloaded", timeout=30000)
    print(f"HTTP {resp.status}")

    # 等待页面加载
    page.wait_for_timeout(8000)

    print("\n=== 网络请求日志(后端 API)===")
    for r in requests_log[:30]:
        print(f"  {r}")

    print("\n=== 控制台消息(前 20 条)===")
    for m in console_msgs[:20]:
        print(f"  {m}")

    print("\n=== 页面文本(前 1500 字符)===")
    body_text = page.inner_text("body")
    print(body_text[:1500])

    print("\n=== 检查关键文本 ===")
    for keyword in ["第三方登录", "飞书", "钉钉", "OAuth", "oauth", "Key", "KeyStore", "exchange", "交易所", "API Key"]:
        if keyword in body_text:
            print(f"  [FOUND] '{keyword}'")
        else:
            print(f"  [MISSING] '{keyword}'")

    # 查找所有可点击的 tab 元素
    print("\n=== 查找 tab 元素 ===")
    tabs = page.locator("[role='tab'], button[type='button']").all()
    print(f"  找到 {len(tabs)} 个 tab/button 元素")
    for i, tab in enumerate(tabs[:30]):
        try:
            text = tab.inner_text()[:50]
            print(f"  [{i}] {text}")
        except Exception:
            pass

    # 查找包含 "API Key" 文本的所有元素
    print("\n=== 查找包含 'API Key' 文本的元素 ===")
    api_key_elements = page.locator("text=API Key").all()
    print(f"  找到 {len(api_key_elements)} 个元素")
    for i, el in enumerate(api_key_elements[:5]):
        try:
            tag = el.evaluate("e => e.tagName")
            parent_tag = el.evaluate("e => e.parentElement ? e.parentElement.tagName : 'none'")
            text = el.inner_text()[:80]
            print(f"  [{i}] <{tag}> parent=<{parent_tag}> text='{text}'")
        except Exception as e:
            print(f"  [{i}] error: {e}")

    # 尝试点击 API Key
    print("\n=== 尝试点击 API Key ===")
    try:
        # 用文本定位
        api_key_el = page.locator("text=API Key").first
        if api_key_el.count() > 0:
            # 点击父级(可能是 button)
            parent = api_key_el.locator("xpath=..")
            parent.click()
            print("  点击成功")
            page.wait_for_timeout(5000)
            # 重新检查
            body_after = page.inner_text("body")
            for kw in ["第三方登录", "飞书登录", "钉钉登录", "exchange", "交易所", "cn_model"]:
                if kw in body_after:
                    print(f"  [FOUND after click] '{kw}'")
                else:
                    print(f"  [STILL MISSING] '{kw}'")
    except Exception as e:
        print(f"  点击失败: {e}")

    # 截图
    page.screenshot(path="c:/Users/xloin/Music/cc/backend/tests/manual/_debug_admin_config.png", full_page=True)
    print("\n截图已保存: backend/tests/manual/_debug_admin_config.png")

    browser.close()
