const { chromium } = require("playwright");
(async () => {
    const urls = process.argv.slice(2);
    const browser = await chromium.launch({ headless: true });
    for (const url of urls) {
        const ctx = await browser.newContext({
            viewport: { width: 390, height: 844 },
            userAgent: "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.0 Mobile/15E148 Safari/604.1",
            storageState: "auth-state.json",
        });
        const page = await ctx.newPage();
        try {
            await page.goto("http://localhost:3000" + url, { waitUntil: "domcontentloaded", timeout: 60000 });
            await page.waitForTimeout(5000);
            const r = await page.evaluate(() => {
                const nav = document.querySelector('nav[aria-label="移动端底部导航"]');
                window.scrollTo(0, document.body.scrollHeight);
                return new Promise((res) => setTimeout(() => {
                    const main = document.querySelector("main");
                    const last = main && main.children.length ? main.children[main.children.length - 1] : null;
                    res({
                        hOverflow: document.body.scrollWidth > window.innerWidth,
                        navTop: nav ? Math.round(nav.getBoundingClientRect().top) : null,
                        lastBottom: last ? Math.round(last.getBoundingClientRect().bottom) : null,
                    });
                }, 600));
            });
            console.log(url, JSON.stringify(r), r.hOverflow ? "FAIL-overflow" : (r.lastBottom > r.navTop + 4 ? "FAIL-nav" : "PASS"));
        } catch (e) {
            console.log(url, "ERROR", e.message.split("\n")[0]);
        }
        await ctx.close();
    }
    await browser.close();
})();
