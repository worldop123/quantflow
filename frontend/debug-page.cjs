const { chromium } = require("playwright");
(async () => {
    const url = process.argv[2] || "/";
    const wait = parseInt(process.argv[3] || "10000");
    const browser = await chromium.launch({ headless: true });
    const ctx = await browser.newContext({
        viewport: { width: 390, height: 844 },
        userAgent: "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.0 Mobile/15E148 Safari/604.1",
        storageState: "auth-state.json",
    });
    const page = await ctx.newPage();
    const logs = [];
    page.on("console", (m) => { if (m.type() === "error" || m.type() === "warning") logs.push(`[${m.type()}] ${m.text().slice(0, 200)}`); });
    page.on("pageerror", (e) => logs.push(`[pageerror] ${String(e).slice(0, 300)}`));
    const failed = [];
    page.on("requestfailed", (r) => failed.push(`${r.url().slice(0, 120)} :: ${r.failure()?.errorText}`));
    const resp4xx = [];
    page.on("response", (r) => { if (r.status() >= 400) resp4xx.push(`${r.status()} ${r.url().slice(0, 120)}`); });
    await page.goto("http://localhost:3000" + url, { waitUntil: "domcontentloaded", timeout: 60000 });
    await page.waitForTimeout(wait);
    const text = await page.evaluate(() => document.body.innerText.replace(/\s+/g, " ").slice(0, 400));
    console.log("== body text:", text);
    console.log("== console errors:", logs.length ? logs.join("\n") : "(none)");
    console.log("== failed reqs:", failed.length ? failed.join("\n") : "(none)");
    console.log("== 4xx/5xx:", resp4xx.length ? resp4xx.join("\n") : "(none)");
    await page.screenshot({ path: `debug-page${url.replace(/\//g, "_")}.png`, fullPage: true });
    await browser.close();
})();
