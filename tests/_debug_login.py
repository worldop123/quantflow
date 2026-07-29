"""调试登录页结构,找出正确的选择器。"""
from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page()
    page.goto("http://localhost:3000/login", wait_until="networkidle", timeout=30000)

    # 打印所有 input
    inputs = page.locator("input").all()
    print(f"=== Inputs ({len(inputs)}) ===")
    for inp in inputs:
        print(f"  type={inp.get_attribute('type')} name={inp.get_attribute('name')} id={inp.get_attribute('id')} placeholder={inp.get_attribute('placeholder')}")

    # 打印所有 button
    buttons = page.locator("button").all()
    print(f"=== Buttons ({len(buttons)}) ===")
    for btn in buttons:
        print(f"  type={btn.get_attribute('type')} text={btn.text_content()!r}")

    # 打印 form
    forms = page.locator("form").all()
    print(f"=== Forms ({len(forms)}) ===")
    for f in forms:
        print(f"  action={f.get_attribute('action')} method={f.get_attribute('method')}")

    page.screenshot(path=r"c:\Users\xloin\Music\cc\tests\_login_debug.png", full_page=True)
    browser.close()
