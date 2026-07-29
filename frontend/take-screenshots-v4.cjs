// 截图脚本 V4: 桌面端表单登录成功后，复用 cookie 到移动端
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

const BASE_URL = 'http://127.0.0.1:3000';
const SCREENSHOTS_DIR = path.join(__dirname, '..', 'docs', 'screenshots');

const PAGES = [
  { path: '/', name: 'home' },
  { path: '/market', name: 'market' },
  { path: '/trading', name: 'trading' },
  { path: '/positions', name: 'positions' },
  { path: '/balance', name: 'balance' },
  { path: '/options', name: 'options' },
  { path: '/monitor', name: 'monitor' },
  { path: '/heatmap', name: 'heatmap' },
  { path: '/mtf', name: 'mtf' },
  { path: '/scanner', name: 'scanner' },
  { path: '/onchain', name: 'onchain' },
  { path: '/news', name: 'news' },
  { path: '/external-data', name: 'external-data' },
  { path: '/backtest', name: 'backtest' },
  { path: '/account', name: 'account' },
  { path: '/api-keys', name: 'api-keys' },
  { path: '/notifications', name: 'notifications' },
  { path: '/tokens', name: 'tokens' },
  { path: '/admin', name: 'admin' },
  { path: '/admin/tenants', name: 'admin_tenants' },
  { path: '/admin/users', name: 'admin_users' },
  { path: '/admin/traders', name: 'admin_traders' },
  { path: '/admin/strategies', name: 'admin_strategies' },
  { path: '/admin/service-state', name: 'admin_service-state' },
  { path: '/dev', name: 'dev' },
  { path: '/dev/upload', name: 'dev_upload' },
  { path: '/ai/decisions', name: 'ai_decisions' },
  { path: '/evolution', name: 'evolution' },
  { path: '/risk', name: 'risk' },
];

async function takeScreenshots() {
  console.log('🚀 启动截图脚本 V4...');
  
  // 确保目录存在
  for (const key of ['mobile', 'desktop']) {
    const dir = path.join(SCREENSHOTS_DIR, key);
    if (!fs.existsSync(dir)) fs.mkdirSync(dir, { recursive: true });
  }

  const browser = await chromium.launch({ headless: true });
  
  // ========== 第一步：桌面端登录，获取 cookie ==========
  console.log('\n🔐 桌面端登录获取 cookie...');
  const desktopContext = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    userAgent: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36'
  });
  
  const desktopPage = await desktopContext.newPage();
  
  // 访问登录页
  await desktopPage.goto(`${BASE_URL}/login`, { waitUntil: 'domcontentloaded', timeout: 30000 });
  await desktopPage.waitForTimeout(1500);
  
  // 填写表单
  await desktopPage.fill('input[type="email"]', 'admin@quantflow.local');
  await desktopPage.fill('input[type="password"]', 'Admin@123456');
  
  // 点击登录按钮 - 更可靠的方式
  const submitBtn = await desktopPage.$('button[type="submit"]');
  if (submitBtn) {
    await submitBtn.click();
    // 等待页面跳转
    await desktopPage.waitForURL('**/market**', { timeout: 15000 }).catch(() => {});
    await desktopPage.waitForURL('**/positions**', { timeout: 5000 }).catch(() => {});
  }
  
  // 再等待一段时间
  await desktopPage.waitForTimeout(3000);
  console.log(`  登录后URL: ${desktopPage.url()}`);
  
  // 检查是否登录成功 - 获取 localStorage 中的 token
  const authInfo = await desktopPage.evaluate(() => {
    return {
      token: localStorage.getItem('token') || localStorage.getItem('access_token') || localStorage.getItem('auth_token'),
      allKeys: Object.keys(localStorage),
      cookies: document.cookie
    };
  });
  console.log(`  Token: ${authInfo.token ? '已获取' : '未获取'}`);
  console.log(`  LocalStorage keys: ${authInfo.allKeys.join(', ')}`);
  console.log(`  Cookies: ${authInfo.cookies || '无'}`);
  
  // 保存认证信息
  const authData = {
    token: authInfo.token,
    localStorage: {},
    sessionStorage: {}
  };
  
  // 获取所有 localStorage 数据
  authData.localStorage = await desktopPage.evaluate(() => {
    const data = {};
    for (let i = 0; i < localStorage.length; i++) {
      const key = localStorage.key(i);
      data[key] = localStorage.getItem(key);
    }
    return data;
  });

  // ========== 第二步：桌面端截图 ==========
  console.log('\n📱 桌面端截图...');
  
  for (const pageConfig of PAGES) {
    const filePath = path.join(SCREENSHOTS_DIR, 'desktop', `${pageConfig.name}.png`);
    try {
      console.log(`  📸 ${pageConfig.path}`);
      
      await desktopPage.goto(`${BASE_URL}${pageConfig.path}`, { 
        waitUntil: 'domcontentloaded', 
        timeout: 15000 
      });
      await desktopPage.waitForTimeout(2000);
      await desktopPage.evaluate(() => window.scrollTo(0, 0)).catch(() => {});
      
      await desktopPage.screenshot({ path: filePath, fullPage: true });
    } catch (err) {
      console.error(`    ❌ ${pageConfig.name}: ${err.message}`);
      try { await desktopPage.screenshot({ path: filePath, fullPage: true }).catch(() => {}); } catch (_) {}
    }
  }

  await desktopContext.close();

  // ========== 第三步：移动端截图（复用桌面端认证） ==========
  console.log('\n📱 移动端截图（复用认证）...');
  
  const mobileContext = await browser.newContext({
    viewport: { width: 390, height: 844 },
    userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148 Safari/604.1'
  });
  
  const mobilePage = await mobileContext.newPage();
  
  // 先访问首页
  await mobilePage.goto(`${BASE_URL}/`, { waitUntil: 'domcontentloaded', timeout: 15000 });
  await mobilePage.waitForTimeout(1000);
  
  // 注入 localStorage 数据
  if (authData.localStorage && Object.keys(authData.localStorage).length > 0) {
    await mobilePage.evaluate((data) => {
      for (const [key, value] of Object.entries(data)) {
        localStorage.setItem(key, value);
      }
    }, authData.localStorage);
    console.log(`  📝 已注入 ${Object.keys(authData.localStorage).length} 个 localStorage 项`);
  }
  
  // 刷新页面使认证生效
  await mobilePage.goto(`${BASE_URL}/`, { waitUntil: 'domcontentloaded', timeout: 15000 });
  await mobilePage.waitForTimeout(2000);
  console.log(`  移动端访问首页: ${mobilePage.url()}`);

  for (const pageConfig of PAGES) {
    const filePath = path.join(SCREENSHOTS_DIR, 'mobile', `${pageConfig.name}.png`);
    try {
      console.log(`  📸 ${pageConfig.path}`);
      
      await mobilePage.goto(`${BASE_URL}${pageConfig.path}`, { 
        waitUntil: 'domcontentloaded', 
        timeout: 15000 
      });
      await mobilePage.waitForTimeout(2000);
      await mobilePage.evaluate(() => window.scrollTo(0, 0)).catch(() => {});
      
      await mobilePage.screenshot({ path: filePath, fullPage: true });
    } catch (err) {
      console.error(`    ❌ ${pageConfig.name}: ${err.message}`);
      try { await mobilePage.screenshot({ path: filePath, fullPage: true }).catch(() => {}); } catch (_) {}
    }
  }

  await mobileContext.close();
  await browser.close();
  
  console.log('\n✅ 截图完成！');
}

takeScreenshots().catch(console.error);
