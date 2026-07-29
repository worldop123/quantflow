/**
 * 前端交互按钮测试 (Frontend Interaction Test)
 *
 * 测试每页的关键交互:Tab 切换 / 刷新按钮 / 表单打开 / 保存操作
 * 捕获交互后的控制台错误和网络错误
 */
import { chromium } from "playwright";
import { writeFileSync } from "fs";

const FRONTEND = "http://localhost:3000";
const EMAIL = "xloin888@163.com";
const PASSWORD = "c9ER2jpTAUqWy1PP";

const results = [];

async function main() {
  const browser = await chromium.launch({
    headless: true,
    executablePath: "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
  });
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "zh-CN" });
  const page = await context.newPage();

  let consoleErrors = [];
  let networkErrors = [];
  page.on("console", (msg) => { if (msg.type() === "error") consoleErrors.push(msg.text()); });
  page.on("response", (resp) => { if (resp.status() >= 400) networkErrors.push(`${resp.status()} ${resp.url()}`); });

  // 登录
  console.log("=== 登录 ===");
  await page.goto(`${FRONTEND}/login`, { waitUntil: "domcontentloaded", timeout: 30000 });
  await page.waitForTimeout(2000);
  await page.fill('input[id="email"]', EMAIL);
  await page.fill('input[id="password"]', PASSWORD);
  await Promise.all([
    page.waitForURL("**/", { timeout: 15000 }).catch(() => null),
    page.click('button[type="submit"]'),
  ]);
  await page.waitForTimeout(3000);
  console.log("登录后:", page.url());

  // 测试交互
  const interactions = [
    // [页面路径, 描述, 交互函数]
    ["/", "仪表盘-刷新", async () => {
      const btn = page.locator('button:has-text("刷新"), button:has-text("Refresh")').first();
      if (await btn.isVisible({ timeout: 2000 }).catch(() => false)) { await btn.click(); await page.waitForTimeout(2000); return true; }
      return false;
    }],
    ["/traders", "交易员-刷新", async () => {
      const btn = page.locator('button:has-text("刷新"), button:has-text("Refresh")').first();
      if (await btn.isVisible({ timeout: 2000 }).catch(() => false)) { await btn.click(); await page.waitForTimeout(2000); return true; }
      return false;
    }],
    ["/traders", "交易员-新建按钮", async () => {
      const btn = page.locator('button:has-text("新建"), button:has-text("创建"), button:has-text("新增"), button:has-text("Add")').first();
      if (await btn.isVisible({ timeout: 2000 }).catch(() => false)) { await btn.click(); await page.waitForTimeout(1500); await page.keyboard.press("Escape").catch(() => {}); return true; }
      return false;
    }],
    ["/positions", "持仓-刷新", async () => {
      const btn = page.locator('button:has-text("刷新"), button:has-text("Refresh")').first();
      if (await btn.isVisible({ timeout: 2000 }).catch(() => false)) { await btn.click(); await page.waitForTimeout(2000); return true; }
      return false;
    }],
    ["/strategies", "策略-切换Tab", async () => {
      const tabs = page.locator('[role="tab"]');
      const count = await tabs.count();
      if (count > 1) { await tabs.nth(1).click(); await page.waitForTimeout(1500); return true; }
      return false;
    }],
    ["/backtest", "回测-切换Tab", async () => {
      const tabs = page.locator('[role="tab"]');
      const count = await tabs.count();
      if (count > 1) { await tabs.nth(1).click(); await page.waitForTimeout(1500); return true; }
      return false;
    }],
    ["/options", "期权-切换Tab", async () => {
      const tabs = page.locator('[role="tab"]');
      const count = await tabs.count();
      if (count > 1) { await tabs.nth(1).click(); await page.waitForTimeout(1500); return true; }
      return false;
    }],
    ["/risk", "风控-切换Tab", async () => {
      const tabs = page.locator('[role="tab"]');
      const count = await tabs.count();
      if (count > 1) { await tabs.nth(1).click(); await page.waitForTimeout(1500); return true; }
      return false;
    }],
    ["/risk", "风控-刷新", async () => {
      const btn = page.locator('button:has-text("刷新"), button:has-text("Refresh")').first();
      if (await btn.isVisible({ timeout: 2000 }).catch(() => false)) { await btn.click(); await page.waitForTimeout(2000); return true; }
      return false;
    }],
    ["/notifications", "通知-刷新", async () => {
      const btn = page.locator('button:has-text("刷新"), button:has-text("Refresh")').first();
      if (await btn.isVisible({ timeout: 2000 }).catch(() => false)) { await btn.click(); await page.waitForTimeout(2000); return true; }
      return false;
    }],
    ["/api-keys", "APIKey-新建按钮", async () => {
      const btn = page.locator('button:has-text("新建"), button:has-text("添加"), button:has-text("新增"), button:has-text("Add")').first();
      if (await btn.isVisible({ timeout: 2000 }).catch(() => false)) { await btn.click(); await page.waitForTimeout(1500); await page.keyboard.press("Escape").catch(() => {}); return true; }
      return false;
    }],
    ["/plugins", "插件-切换Tab", async () => {
      const tabs = page.locator('[role="tab"]');
      const count = await tabs.count();
      if (count > 1) { await tabs.nth(1).click(); await page.waitForTimeout(1500); return true; }
      return false;
    }],
    ["/settings", "设置-切换Tab", async () => {
      const tabs = page.locator('[role="tab"]');
      const count = await tabs.count();
      if (count > 1) { await tabs.nth(1).click(); await page.waitForTimeout(1500); return true; }
      return false;
    }],
    ["/free-models", "免费模型-刷新", async () => {
      const btn = page.locator('button:has-text("刷新"), button:has-text("Refresh")').first();
      if (await btn.isVisible({ timeout: 2000 }).catch(() => false)) { await btn.click(); await page.waitForTimeout(2000); return true; }
      return false;
    }],
    ["/admin/config", "管理配置-切换Tab", async () => {
      const tabs = page.locator('[role="tab"]');
      const count = await tabs.count();
      if (count > 1) { await tabs.nth(1).click(); await page.waitForTimeout(1500); return true; }
      return false;
    }],
    ["/admin/users", "管理用户-刷新", async () => {
      const btn = page.locator('button:has-text("刷新"), button:has-text("Refresh")').first();
      if (await btn.isVisible({ timeout: 2000 }).catch(() => false)) { await btn.click(); await page.waitForTimeout(2000); return true; }
      return false;
    }],
  ];

  for (const [path, desc, interactFn] of interactions) {
    console.log(`\n--- ${desc} (${path}) ---`);
    consoleErrors = [];
    networkErrors = [];

    try {
      await page.goto(`${FRONTEND}${path}`, { waitUntil: "domcontentloaded", timeout: 25000 });
      await page.waitForTimeout(2500);
      const executed = await interactFn();
      await page.waitForTimeout(1500);

      results.push({
        path, desc, executed,
        consoleErrors: [...consoleErrors],
        networkErrors: [...networkErrors],
      });
      console.log(`执行: ${executed ? "✅" : "⚠️ 未找到元素"}`);
      console.log(`控制台错误: ${consoleErrors.length}, 网络错误: ${networkErrors.length}`);
      if (consoleErrors.length) console.log(`  [console] ${consoleErrors[0].slice(0, 120)}`);
      if (networkErrors.length) console.log(`  [network] ${networkErrors[0]}`);
    } catch (err) {
      results.push({ path, desc, executed: false, error: err.message, consoleErrors: [...consoleErrors], networkErrors: [...networkErrors] });
      console.log(`失败: ${err.message}`);
    }
  }

  await browser.close();
  writeReport();
}

function writeReport() {
  let md = "# 前端交互测试报告\n\n> 时间: " + new Date().toISOString() + "\n\n";
  md += "| 页面 | 交互 | 执行 | 控制台错误 | 网络错误 |\n";
  md += "|------|------|------|-----------|----------|\n";
  for (const r of results) {
    md += `| ${r.path} | ${r.desc} | ${r.executed ? "✅" : "⚠️"} | ${r.consoleErrors?.length ?? 0} | ${r.networkErrors?.length ?? 0} |\n`;
  }
  md += "\n## 详细错误\n\n";
  for (const r of results) {
    if ((r.consoleErrors?.length ?? 0) === 0 && (r.networkErrors?.length ?? 0) === 0) continue;
    md += `### ${r.desc} (${r.path})\n`;
    if (r.consoleErrors?.length) { md += "**控制台错误:**\n"; r.consoleErrors.forEach(e => md += `- ${e.slice(0, 300)}\n`); }
    if (r.networkErrors?.length) { md += "**网络错误:**\n"; r.networkErrors.forEach(e => md += `- ${e}\n`); }
    md += "\n";
  }
  writeFileSync("interaction-results.md", md, "utf-8");
  console.log("\n=== 报告: interaction-results.md ===");
  const errors = results.filter(r => (r.consoleErrors?.length ?? 0) > 0 || (r.networkErrors?.length ?? 0) > 0);
  console.log(`总交互: ${results.length}, 有错误: ${errors.length}`);
}

main().catch(e => { console.error("Fatal:", e); process.exit(1); });
