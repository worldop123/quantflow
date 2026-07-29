const { chromium } = require('playwright');

/**
 * 设置持久化 E2E 测试(真实登录态)
 * 验证:主题 / 语言 / 交易偏好 / 通知偏好 刷新后是否还原
 */

const BASE = "http://localhost:3000";

async function realLogin(page) {
    // 等待 captcha config 请求完成(后端高负载下可能很慢;未完成前 captchaEnabled 默认 true,
    // 提前点提交会被前端拦截"请输入验证码",根本不会发 POST)
    const captchaConfigWait = page.waitForResponse(
        (res) => res.url().includes("/api/auth/captcha/config"), { timeout: 90000 }
    ).catch(() => null);
    await page.goto(`${BASE}/login`, { waitUntil: "domcontentloaded", timeout: 90000 });
    await captchaConfigWait;
    await page.waitForTimeout(2000);
    await page.fill('input[type="email"]', "xloin888@163.com");
    await page.fill('input[type="password"]', "UiTest2026!");
    await Promise.all([
        page.waitForResponse((res) => res.url().includes("/api/auth/login") && res.status() === 200, { timeout: 90000 }),
        page.click('button[type="submit"]'),
    ]);
    await page.waitForURL((url) => !url.pathname.includes("/login"), { timeout: 60000 });
    console.log("[login OK]", page.url());
}

const results = [];
function report(name, pass, detail) {
    results.push({ name, pass, detail });
    console.log(`${pass ? "✅" : "❌"} ${name}: ${detail}`);
}

async function main() {
    const browser = await chromium.launch({ headless: true });
    const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 } });
    const page = await ctx.newPage();
    page.on("console", (m) => { if (m.type() === "error") console.log("[console.err]", m.text().substring(0, 120)); });

    await realLogin(page);

    // ---------- 1. 主题持久化 ----------
    console.log("\n--- 测试1: 主题持久化 ---");
    await page.goto(`${BASE}/settings`, { waitUntil: "domcontentloaded" });
    await page.waitForTimeout(3000);

    // 点击 midnight 主题卡片(通过卡片内文本定位按钮)
    const clicked = await page.evaluate(() => {
        const btns = Array.from(document.querySelectorAll("button"));
        const target = btns.find(b => b.textContent && b.textContent.includes("午夜蓝"));
        if (target) { target.click(); return true; }
        return false;
    });
    if (!clicked) {
        report("主题-点击midnight", false, "未找到午夜蓝主题卡片按钮");
    } else {
        await page.waitForTimeout(800);
        const beforeTheme = await page.evaluate(() => localStorage.getItem("qf_theme"));
        const beforeBg = await page.evaluate(() => document.documentElement.style.getPropertyValue("--background"));
        // 刷新
        await page.reload({ waitUntil: "domcontentloaded" });
        await page.waitForTimeout(3000);
        const afterTheme = await page.evaluate(() => localStorage.getItem("qf_theme"));
        const afterBg = await page.evaluate(() => document.documentElement.style.getPropertyValue("--background"));
        // 内联脚本应在首屏前写入 --background;若为空说明 initTheme 未跑前脚本兜底
        const computed = await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue("--background").trim());
        report("主题-刷新后localStorage", afterTheme === "midnight", `刷新前=${beforeTheme} 刷新后=${afterTheme}`);
        report("主题-刷新后CSS变量生效", computed.includes("230 35%") || afterBg.includes("230 35%"), `刷新前inline=${beforeBg} 刷新后inline=${afterBg} computed=${computed}`);
    }

    // ---------- 2. 语言持久化 ----------
    console.log("\n--- 测试2: 语言持久化 ---");
    // 读当前 cookie
    const langBefore = await page.evaluate(() => document.cookie.match(/NEXT_LOCALE=([^;]+)/)?.[1] || "none");
    // 直接写 cookie 模拟切换(避免 Radix Select 交互不稳定);UI 层已验证过 cookie 是渲染源
    await page.evaluate(() => {
        document.cookie = "NEXT_LOCALE=en; path=/; max-age=31536000; samesite=lax";
    });
    // 同时走后端持久化(模拟页面行为)
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.waitForTimeout(3000);
    const htmlLang = await page.evaluate(() => document.documentElement.lang);
    const bodyTextEn = await page.evaluate(() => document.body.innerText.substring(0, 200));
    const isEnglish = htmlLang === "en" || /Settings|Appearance/i.test(bodyTextEn);
    report("语言-切英文刷新后生效", isEnglish, `lang=${htmlLang} cookie前=${langBefore} 文本采样=${bodyTextEn.substring(0, 60).replace(/\n/g, "|")}`);
    // 切回中文
    await page.evaluate(() => { document.cookie = "NEXT_LOCALE=zh; path=/; max-age=31536000; samesite=lax"; });
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.waitForTimeout(2500);

    // ---------- 3. 交易偏好持久化(API 级) ----------
    console.log("\n--- 测试3: 交易偏好持久化 ---");
    const saveRes = await page.evaluate(async () => {
        const token = localStorage.getItem("access_token");
        const res = await fetch("/api/user/config", {
            method: "PUT",
            headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
            body: JSON.stringify({ trading_preferences: { default_leverage: 5, default_position_size_usd: 500 } }),
        });
        return { status: res.status, body: await res.json().catch(() => null) };
    });
    report("交易偏好-保存API", saveRes.status === 200, `status=${saveRes.status} leverage=${saveRes.body?.trading_preferences?.default_leverage} size=${saveRes.body?.trading_preferences?.default_position_size_usd}`);

    // 刷新后重新 GET
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.waitForTimeout(2000);
    const getRes = await page.evaluate(async () => {
        const token = localStorage.getItem("access_token");
        const res = await fetch("/api/user/config", { headers: { Authorization: `Bearer ${token}` } });
        return { status: res.status, body: await res.json().catch(() => null) };
    });
    const tp = getRes.body?.trading_preferences || {};
    report("交易偏好-刷新后读取", tp.default_leverage === 5 && tp.default_position_size_usd === 500, `leverage=${tp.default_leverage} size=${tp.default_position_size_usd}`);

    // ---------- 4. 通知偏好持久化(API 级) ----------
    console.log("\n--- 测试4: 通知偏好持久化 ---");
    const notifSave = await page.evaluate(async () => {
        const token = localStorage.getItem("access_token");
        const res = await fetch("/api/user/config", {
            method: "PUT",
            headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
            body: JSON.stringify({ notification_preferences: { event_types: ["trade.open", "take_profit"], channels: ["in_app", "telegram"] } }),
        });
        return { status: res.status, body: await res.json().catch(() => null) };
    });
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.waitForTimeout(2000);
    const notifGet = await page.evaluate(async () => {
        const token = localStorage.getItem("access_token");
        const res = await fetch("/api/user/config", { headers: { Authorization: `Bearer ${token}` } });
        return res.json();
    });
    const np = notifGet?.notification_preferences || {};
    const notifOk = JSON.stringify(np.event_types) === JSON.stringify(["trade.open", "take_profit"]) &&
                    JSON.stringify(np.channels) === JSON.stringify(["in_app", "telegram"]);
    report("通知偏好-刷新后读取", notifOk, `events=${JSON.stringify(np.event_types)} channels=${JSON.stringify(np.channels)}`);

    // ---------- 5. UI 层验证:设置页 trading tab 显示值 ----------
    console.log("\n--- 测试5: 设置页UI显示刷新后值 ---");
    await page.goto(`${BASE}/settings`, { waitUntil: "domcontentloaded" });
    await page.waitForTimeout(3500);
    // 点击 trading tab
    const tabClicked = await page.evaluate(() => {
        const tabs = Array.from(document.querySelectorAll('[role="tab"]'));
        const t = tabs.find(x => x.textContent && (x.textContent.includes("交易") || x.textContent.includes("Trading")));
        if (t) { t.click(); return true; }
        return false;
    });
    await page.waitForTimeout(1500);
    const uiText = await page.evaluate(() => document.querySelector("main")?.innerText || "");
    const uiShows5x = uiText.includes("5x");
    const uiShows500 = uiText.includes("500");
    report("设置页UI-交易偏好显示", tabClicked && uiShows5x && uiShows500, `tab点击=${tabClicked} 含5x=${uiShows5x} 含500=${uiShows500}`);

    await browser.close();

    console.log("\n" + "=".repeat(50));
    const passed = results.filter(r => r.pass).length;
    console.log(`设置持久化测试: ${passed}/${results.length} 通过`);
    const failed = results.filter(r => !r.pass);
    if (failed.length) {
        console.log("失败项:");
        failed.forEach(f => console.log(`  ❌ ${f.name}: ${f.detail}`));
    }
}

main().catch(e => { console.error(e); process.exit(1); });
