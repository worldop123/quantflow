/**
 * 全量前端页面测试脚本 (Full Frontend Page Test Script)
 *
 * 使用 Playwright 逐页访问所有页面,捕获:
 * - 控制台错误 (console error)
 * - 网络请求失败 (4xx/5xx)
 * - 页面未捕获异常 (pageerror)
 *
 * 用法: node test-all-pages.mjs
 */
import { chromium } from "playwright";
import { writeFileSync } from "fs";

const FRONTEND = "http://localhost:3000";
const BACKEND = "http://localhost:8000";
const EMAIL = "xloin888@163.com";
const PASSWORD = "c9ER2jpTAUqWy1PP";

const DASHBOARD_PAGES = [
  "/", "/traders", "/positions", "/strategies", "/backtest",
  "/ai", "/market", "/mtf", "/heatmap", "/options",
  "/risk", "/notifications", "/api-keys", "/plugins", "/tokens",
  "/billing", "/profile", "/settings", "/free-models",
];

const ADMIN_PAGES = [
  "/admin", "/admin/users", "/admin/strategies", "/admin/plugins",
  "/admin/tenants", "/admin/traders", "/admin/audit", "/admin/config",
];

const ALL_PAGES = [...DASHBOARD_PAGES, ...ADMIN_PAGES];

const results = [];

async function main() {
  // 使用系统 Chrome(避免 Playwright 浏览器版本不匹配)
  const browser = await chromium.launch({
    headless: true,
    executablePath: "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
  });
  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    locale: "zh-CN",
  });
  const page = await context.newPage();

  // 全局收集器
  let consoleErrors = [];
  let networkErrors = [];
  let pageErrors = [];

  page.on("console", (msg) => {
    if (msg.type() === "error") {
      consoleErrors.push(msg.text());
    }
  });
  page.on("pageerror", (err) => {
    pageErrors.push(err.message);
  });
  page.on("response", (resp) => {
    const status = resp.status();
    if (status >= 400) {
      networkErrors.push(`${resp.status()} ${resp.url()}`);
    }
  });

  // 1. 登录
  console.log("=== 步骤 1: 登录 ===");
  await page.goto(`${FRONTEND}/login`, { waitUntil: "domcontentloaded", timeout: 30000 });
  await page.waitForTimeout(2000);
  console.log("登录页加载完成, URL:", page.url());

  // 填写表单
  await page.fill('input[id="email"]', EMAIL);
  await page.fill('input[id="password"]', PASSWORD);
  console.log("表单已填写");

  // 提交并等待导航
  await Promise.all([
    page.waitForURL("**/", { timeout: 15000 }).catch(() => null),
    page.click('button[type="submit"]'),
  ]);
  await page.waitForTimeout(3000);
  console.log("登录后 URL:", page.url());

  const loginSuccess = !page.url().includes("/login");
  console.log("登录成功:", loginSuccess);

  // 检查 token
  const token = await page.evaluate(() => localStorage.getItem("access_token"));
  console.log("Token 存在:", !!token, "长度:", token?.length ?? 0);

  if (!loginSuccess) {
    console.log("登录失败,中止测试");
    results.push({
      page: "/login",
      url: page.url(),
      consoleErrors: [...consoleErrors],
      networkErrors: [...networkErrors],
      pageErrors: [...pageErrors],
      loginSuccess: false,
    });
    await browser.close();
    writeReport();
    return;
  }

  // 清空错误收集
  consoleErrors = [];
  networkErrors = [];
  pageErrors = [];

  // 2. 逐页访问
  console.log("\n=== 步骤 2: 逐页访问 ===");
  for (const path of ALL_PAGES) {
    const url = `${FRONTEND}${path}`;
    console.log(`\n--- 访问 ${path} ---`);

    // 清空收集器
    consoleErrors = [];
    networkErrors = [];
    pageErrors = [];

    try {
      await page.goto(url, { waitUntil: "domcontentloaded", timeout: 20000 });
      await page.waitForTimeout(3000); // 等待页面完全加载和 API 调用

      const finalUrl = page.url();
      const isRedirectedToLogin = finalUrl.includes("/login");
      const title = await page.title().catch(() => "N/A");
      const bodyText = await page.evaluate(() => document.body?.innerText?.slice(0, 200) ?? "").catch(() => "");

      const result = {
        page: path,
        url: finalUrl,
        title,
        redirectedToLogin: isRedirectedToLogin,
        consoleErrors: [...consoleErrors],
        networkErrors: [...networkErrors],
        pageErrors: [...pageErrors],
        bodyPreview: bodyText.slice(0, 150),
      };
      results.push(result);

      console.log(`URL: ${finalUrl}`);
      console.log(`Title: ${title}`);
      console.log(`控制台错误: ${consoleErrors.length}`);
      console.log(`网络错误: ${networkErrors.length}`);
      console.log(`页面异常: ${pageErrors.length}`);
      if (consoleErrors.length > 0) console.log(`  [console] ${consoleErrors[0].slice(0, 120)}`);
      if (networkErrors.length > 0) console.log(`  [network] ${networkErrors[0]}`);
      if (pageErrors.length > 0) console.log(`  [pageerr] ${pageErrors[0].slice(0, 120)}`);
    } catch (err) {
      console.log(`访问失败: ${err.message}`);
      results.push({
        page: path,
        url,
        error: err.message,
        consoleErrors: [...consoleErrors],
        networkErrors: [...networkErrors],
        pageErrors: [...pageErrors],
      });
    }
  }

  await browser.close();
  writeReport();
}

function writeReport() {
  const report = {
    timestamp: new Date().toISOString(),
    frontend: FRONTEND,
    backend: BACKEND,
    totalPages: ALL_PAGES.length,
    results,
  };
  writeFileSync("test-results.json", JSON.stringify(report, null, 2), "utf-8");

  // 人类可读报告
  let md = "# 前端全量页面测试报告\n\n";
  md += `> 时间: ${report.timestamp}\n`;
  md += `> 前端: ${FRONTEND}\n> 后端: ${BACKEND}\n\n`;

  const loginResult = results.find((r) => r.page === "/login");
  if (loginResult && loginResult.loginSuccess === false) {
    md += "## 登录失败\n\n";
    md += `URL: ${loginResult.url}\n\n`;
    md += `控制台错误:\n${loginResult.consoleErrors.map((e) => `- ${e}`).join("\n")}\n\n`;
    md += `网络错误:\n${loginResult.networkErrors.map((e) => `- ${e}`).join("\n")}\n\n`;
  } else {
    md += "## 登录成功 ✅\n\n";
  }

  md += "## 各页面结果\n\n";
  md += "| 页面 | 状态 | 控制台错误数 | 网络错误数 | 页面异常数 | 备注 |\n";
  md += "|------|------|-------------|-----------|-----------|------|\n";
  for (const r of results) {
    const status = r.error ? "❌ 访问失败" : r.redirectedToLogin ? "⚠️ 跳转登录" : "✅";
    const note = r.error ? r.error.slice(0, 40) : r.redirectedToLogin ? "认证失效" : "";
    md += `| ${r.page} | ${status} | ${r.consoleErrors?.length ?? 0} | ${r.networkErrors?.length ?? 0} | ${r.pageErrors?.length ?? 0} | ${note} |\n`;
  }

  md += "\n## 详细错误\n\n";
  for (const r of results) {
    if ((r.consoleErrors?.length ?? 0) === 0 && (r.networkErrors?.length ?? 0) === 0 && (r.pageErrors?.length ?? 0) === 0) continue;
    md += `### ${r.page}\n\n`;
    if (r.consoleErrors?.length) {
      md += "**控制台错误:**\n";
      r.consoleErrors.forEach((e) => { md += `- ${e.slice(0, 300)}\n`; });
      md += "\n";
    }
    if (r.networkErrors?.length) {
      md += "**网络错误:**\n";
      r.networkErrors.forEach((e) => { md += `- ${e}\n`; });
      md += "\n";
    }
    if (r.pageErrors?.length) {
      md += "**页面异常:**\n";
      r.pageErrors.forEach((e) => { md += `- ${e.slice(0, 300)}\n`; });
      md += "\n";
    }
  }

  writeFileSync("test-results.md", md, "utf-8");
  console.log("\n=== 报告已生成 ===");
  console.log("test-results.json + test-results.md");
  console.log(`总页面: ${results.length}`);
  const errorPages = results.filter(r => (r.consoleErrors?.length ?? 0) > 0 || (r.networkErrors?.length ?? 0) > 0 || (r.pageErrors?.length ?? 0) > 0);
  console.log(`有错误的页面: ${errorPages.length}`);
}

main().catch((err) => {
  console.error("Fatal:", err);
  process.exit(1);
});
