"""调试 /traders/new 页面渲染。"""
from playwright.sync_api import sync_playwright

console_msgs = []
page_errors = []

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    page.on("console", lambda msg: console_msgs.append(f"[{msg.type}] {msg.text}"))
    page.on("pageerror", lambda err: page_errors.append(str(err)))

    # 登录
    page.goto("http://localhost:3000/login", wait_until="networkidle", timeout=30000)
    page.locator('#email').fill("xloin888@163.com")
    page.locator('#password').fill("QuantFlow2026!")

    # 监听登录请求响应
    login_responses = []
    def on_response(resp):
        if "auth/login" in resp.url:
            try:
                login_responses.append(f"{resp.status} {resp.url} body={resp.text()[:200]}")
            except Exception:
                login_responses.append(f"{resp.status} {resp.url}")
    page.on("response", on_response)

    page.locator('button[type="submit"]').click()
    # 等待导航完成(登录后跳到 /)
    try:
        page.wait_for_load_state("networkidle", timeout=20000)
    except Exception:
        pass
    page.wait_for_timeout(3000)
    print(f"登录后: {page.url}")
    print(f"=== 登录响应 ({len(login_responses)}) ===")
    for r in login_responses:
        print(r)
    # 检查 cookie
    cookies = context.cookies()
    print(f"=== Cookies ({len(cookies)}) ===")
    for c in cookies:
        print(f"  {c['name']}={c['value'][:40]}... domain={c['domain']}")

    # 访问 /traders/new
    print("=== 访问 /traders/new ===")
    resp = page.goto("http://localhost:3000/traders/new", wait_until="networkidle", timeout=30000)
    print(f"status: {resp.status if resp else 'None'}")
    print(f"URL: {page.url}")
    page.wait_for_timeout(3000)
    print(f"等待后 URL: {page.url}")

    body_text = page.locator('body').text_content() or ""
    print(f"=== body 文本(前 800)===")
    print(body_text[:800])

    print(f"=== console 消息 ({len(console_msgs)}) ===")
    for m in console_msgs[-15:]:
        print(m[:200])

    print(f"=== page errors ({len(page_errors)}) ===")
    for e in page_errors[-5:]:
        print(e[:300])

    # 查找表单相关元素
    print("=== 表单元素 ===")
    forms = page.locator('form').count()
    cards = page.locator('[class*="card"]').count()
    inputs = page.locator('input').count()
    buttons = page.locator('button').count()
    print(f"form: {forms}, card-like: {cards}, input: {inputs}, button: {buttons}")

    page.screenshot(path=r"c:\Users\xloin\Music\cc\tests\_debug_trader_new2.png", full_page=True)
    browser.close()
