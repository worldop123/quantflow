"""调试 /traders/new 访问问题。"""
import subprocess
from playwright.sync_api import sync_playwright

result = subprocess.run(
    ["docker", "exec", "cc-backend", "python", "/tmp/get_cookie.py"],
    capture_output=True, text=True, timeout=15,
)
auth_token = result.stdout.strip().split("=", 1)[1]
print(f"cookie len: {len(auth_token)}")

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    context.add_cookies([{
        "name": "cc_auth",
        "value": auth_token,
        "domain": "localhost",
        "path": "/",
        "httpOnly": True,
        "secure": False,
        "sameSite": "Lax",
    }])
    page = context.new_page()

    print("=== 访问 /traders/new ===")
    resp = page.goto("http://localhost:3000/traders/new", wait_until="domcontentloaded", timeout=30000)
    print(f"status: {resp.status if resp else 'None'}")
    print(f"URL: {page.url}")
    page.wait_for_timeout(3000)
    print(f"等待后 URL: {page.url}")
    print(f"title: {page.title()}")
    body_text = page.locator('body').text_content() or ""
    print(f"body 前 500: {body_text[:500]}")
    page.screenshot(path=r"c:\Users\xloin\Music\cc\tests\_debug_trader_new.png", full_page=True)
    browser.close()
