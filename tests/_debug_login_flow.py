"""调试真实登录流程,监听网络请求。"""
from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()

    # 监听网络请求
    requests_log = []
    page.on("request", lambda req: requests_log.append(f"{req.method} {req.url}") if "api" in req.url.lower() or "auth" in req.url.lower() else None)
    page.on("response", lambda resp: requests_log.append(f"  -> {resp.status} {resp.url}") if "api" in resp.url.lower() or "auth" in resp.url.lower() else None)

    print("=== 访问登录页 ===")
    page.goto("http://localhost:3000/login", wait_until="networkidle", timeout=30000)
    print(f"URL: {page.url}")

    print("=== 填表单 ===")
    page.locator('#email').fill("xloin888@163.com")
    page.locator('#password').fill("QuantFlow2026!")
    page.wait_for_timeout(300)

    print("=== 点击登录 ===")
    page.locator('button[type="submit"]').click()

    # 等待导航或网络空闲
    try:
        page.wait_for_url("**/dashboard**", timeout=10000)
        print(f"跳转到: {page.url}")
    except Exception:
        try:
            page.wait_for_url(lambda url: "/login" not in url, timeout=10000)
            print(f"跳转到(非login): {page.url}")
        except Exception:
            print(f"未跳转,仍停留在: {page.url}")

    page.wait_for_timeout(2000)
    print(f"最终 URL: {page.url}")

    print("=== API 请求日志 ===")
    for r in requests_log[-30:]:
        print(r)

    # 检查 cookie
    cookies = context.cookies()
    print(f"=== Cookies ({len(cookies)}) ===")
    for c in cookies:
        print(f"  {c['name']}={c['value'][:50]}... domain={c['domain']} path={c['path']}")

    page.screenshot(path=r"c:\Users\xloin\Music\cc\tests\_debug_login_flow.png", full_page=True)
    browser.close()
