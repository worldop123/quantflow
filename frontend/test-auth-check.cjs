const { chromium } = require('playwright');

// 真实登录流程:在登录页填表单 → 后端 Set-Cookie 下发 httpOnly cc_auth → middleware 识别
async function realLogin(page) {
    await page.goto("http://localhost:3000/login", { waitUntil: "networkidle", timeout: 30000 });
    await page.waitForTimeout(1500);
    
    // 填邮箱和密码
    await page.fill('input[type="email"], input[name="email"], input[placeholder*="邮箱"]', "xloin888@163.com");
    await page.fill('input[type="password"]', "UiTest2026!");
    
    // 点登录按钮
    await page.click('button[type="submit"], button:has-text("登录")');
    
    // 等待跳转到控制台
    await page.waitForURL((url) => !url.pathname.includes("/login"), { timeout: 20000 });
    console.log("[login OK] redirected to:", page.url());
}

async function main() {
    const browser = await chromium.launch({ headless: true });
    const context = await browser.newContext({
        viewport: { width: 390, height: 844 },
        userAgent: "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.0 Mobile/15E148 Safari/604.1"
    });
    
    const page = await context.newPage();
    
    page.on("response", async (res) => {
        if (res.url().includes("/api/")) {
            console.log("[api]", res.status(), res.url().substring(0, 80));
        }
    });
    
    await realLogin(page);
    
    // 访问首页验证
    await page.goto("http://localhost:3000/", { waitUntil: "networkidle", timeout: 30000 });
    await page.waitForTimeout(3000);
    
    const url = page.url();
    const bodyText = await page.evaluate(() => document.body.innerText.substring(0, 300));
    
    console.log("URL:", url);
    console.log("Body preview:", bodyText.replace(/\n+/g, " | "));
    
    await page.screenshot({ path: "auth-test-index.png", fullPage: false });
    await page.screenshot({ path: "auth-test-index-full.png", fullPage: true });
    
    // 保存登录态供后续复用
    await context.storageState({ path: "auth-state.json" });
    console.log("登录态已保存到 auth-state.json");
    
    await browser.close();
}

main().catch(e => { console.error(e); process.exit(1); });
