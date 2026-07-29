const { chromium } = require("playwright");
(async () => {
    const url = process.argv[2] || "/heatmap";
    const browser = await chromium.launch({ headless: true });
    const ctx = await browser.newContext({
        viewport: { width: 375, height: 667 },
        userAgent: "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.0 Mobile/15E148 Safari/604.1",
        storageState: "auth-state.json",
    });
    const page = await ctx.newPage();
    await page.goto("http://localhost:3000" + url, { waitUntil: "domcontentloaded", timeout: 30000 });
    await page.waitForTimeout(4000);
    const info1 = await page.evaluate(() => ({
        scrollH: document.body.scrollHeight,
        innerH: window.innerHeight,
        scrollY: window.scrollY,
    }));
    await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
    await page.waitForTimeout(800);
    const info2 = await page.evaluate(() => {
        const nav = document.querySelector('nav[aria-label="移动端底部导航"]') || document.querySelector('nav.fixed.bottom-0');
        const main = document.querySelector("main");
        const last = main && main.children.length ? main.children[main.children.length - 1] : null;
        // 找出所有内部可滚动容器
        const scrollers = [];
        document.querySelectorAll("*").forEach((el) => {
            const s = getComputedStyle(el);
            if ((s.overflowY === "auto" || s.overflowY === "scroll") && el.scrollHeight > el.clientHeight + 10) {
                const cls = typeof el.className === "string" ? el.className : "";
                scrollers.push({ tag: el.tagName, cls: cls.slice(0, 90), sh: el.scrollHeight, ch: el.clientHeight });
            }
        });
        return {
            scrollY: window.scrollY,
            scrollH: document.body.scrollHeight,
            navTop: nav ? Math.round(nav.getBoundingClientRect().top) : null,
            lastBottom: last ? Math.round(last.getBoundingClientRect().bottom) : null,
            lastCls: last ? (typeof last.className === "string" ? last.className.slice(0, 90) : "") : null,
            mainH: main ? Math.round(main.getBoundingClientRect().height) : null,
            mainScrollH: main ? main.scrollHeight : null,
            scrollers: scrollers.slice(0, 8),
        };
    });
    console.log("before scroll:", JSON.stringify(info1));
    console.log("after scroll:", JSON.stringify(info2, null, 1));
    await page.screenshot({ path: `debug-${url.replace(/\//g, "_")}.png`, fullPage: false });
    await browser.close();
})();
