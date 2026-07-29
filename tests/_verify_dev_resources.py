"""快速验证 /dev/resources 文档列表渲染(solo-20260728-002 S-6a)。"""
import json
import subprocess
import sys
from playwright.sync_api import sync_playwright

body = json.dumps({"email": "e2e_dev@test.com", "password": "Test2026!"})
r = subprocess.run(
    ["docker", "exec", "cc-backend", "curl", "-s", "-X", "POST",
     "http://localhost:8000/api/auth/login",
     "-H", "Content-Type: application/json", "-d", body, "--max-time", "15"],
    capture_output=True, text=True, timeout=60)
data = json.loads(r.stdout)

with sync_playwright() as p:
    browser = p.chromium.launch()
    ctx = browser.new_context()
    ctx.add_init_script(
        f"""() => {{
            localStorage.setItem('access_token', {json.dumps(data['access_token'])});
            localStorage.setItem('refresh_token', {json.dumps(data['refresh_token'])});
        }}"""
    )
    page = ctx.new_page()
    errors = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto("http://127.0.0.1:3000/dev/resources", wait_until="networkidle", timeout=45000)
    page.wait_for_timeout(2500)

    # 文档按钮
    doc_buttons = page.locator("button:has-text('插件')").all_inner_texts()
    print("DOC BUTTONS:", doc_buttons)
    # 模板名
    tpl = page.locator("text=ema_crossover_strategy").count()
    print("TEMPLATE ema_crossover count:", tpl)
    # 阅读区是否已有内容(默认选中第一篇)
    reading = page.locator("text=正在阅读").count()
    print("READING BADGE:", reading)
    body_len = len(page.inner_text("body"))
    print("BODY TEXT LEN:", body_len)
    # 检查 docs section 内所有 button
    section_html = page.locator("section").first.inner_html()[:800]
    print("FIRST SECTION HTML:", section_html[:400])
    print("CONSOLE ERRORS:", errors[:5])
    page.screenshot(path=r"c:\Users\xloin\Music\cc\.trae\knowledge-base\solo-tasks\20260728-002-3role-full-e2e-feature\screenshots\dev-resources-verify.png", full_page=True)
    browser.close()
print("DONE")
