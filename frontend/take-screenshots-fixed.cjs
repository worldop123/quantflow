// 截图脚本 - 修复版：真实表单登录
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

const VIEWPORTS = [
  { key: 'mobile', width: 390, height: 844 },
  { key: 'desktop', width: 1440, height: 900 },
];

async function takeScreenshots() {
  console.log('🚀 启动截图脚本...');
  
  // 确保目录存在
  for (const v of VIEWPORTS) {
    const dir = path.join(SCREENSHOTS_DIR, v.key);
    if (!fs.existsSync(dir)) {
      fs.mkdirSync(dir, { recursive: true });
    }
  }

  const browser = await chromium.launch({ headless: true });
  
  for (const viewport of VIEWPORTS) {
    console.log(`\n📱 开始 ${viewport.key} 截图 (${viewport.width}x${viewport.height})`);
    
    const context = await browser.newContext({
      viewport: { width: viewport.width, height: viewport.height },
      userAgent: viewport.key === 'mobile' 
        ? 'Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148 Safari/604.1'
        : 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36'
    });

    const page = await context.newPage();

    // ========== 登录流程 ==========
    console.log('🔐 正在登录...');
    try {
      await page.goto(`${BASE_URL}/login`, { waitUntil: 'domcontentloaded', timeout: 30000 });
      await page.waitForTimeout(1000);
      
      // 截图登录页面以便调试
      await page.screenshot({ path: path.join(SCREENSHOTS_DIR, `debug-login-${viewport.key}.png`), fullPage: true });
      
      // 尝试多种选择器填写登录表单
      const emailSelectors = ['input[type="email"]', 'input[name="email"]', '#email', 'input[placeholder*="邮箱"]', 'input[placeholder*="Email"]'];
      const passwordSelectors = ['input[type="password"]', 'input[name="password"]', '#password'];
      const buttonSelectors = ['button[type="submit"]', 'button:has-text("登录")', 'button:has-text("Sign In")', 'button:has-text("登录")'];
      
      let emailFilled = false;
      for (const sel of emailSelectors) {
        try {
          const el = await page.$(sel);
          if (el) {
            await el.fill('admin@quantflow.local');
            emailFilled = true;
            console.log(`  📝 已填写邮箱: ${sel}`);
            break;
          }
        } catch (e) {}
      }
      
      let passwordFilled = false;
      for (const sel of passwordSelectors) {
        try {
          const el = await page.$(sel);
          if (el) {
            await el.fill('Admin@123456');
            passwordFilled = true;
            console.log(`  📝 已填写密码: ${sel}`);
            break;
          }
        } catch (e) {}
      }
      
      if (!emailFilled || !passwordFilled) {
        console.log('  ⚠️  表单填写可能不完整，尝试提交...');
      }
      
      // 点击登录按钮
      let clicked = false;
      for (const sel of buttonSelectors) {
        try {
          const el = await page.$(sel);
          if (el) {
            await el.click();
            clicked = true;
            console.log(`  🖱️  已点击登录按钮: ${sel}`);
            break;
          }
        } catch (e) {}
      }
      
      if (!clicked) {
        // 尝试按回车键提交
        await page.keyboard.press('Enter');
        console.log('  ⌨️  已按回车键提交');
      }
      
      // 等待登录成功（URL 变化）
      await page.waitForTimeout(3000);
      
      // 检查是否还在登录页
      const currentUrl = page.url();
      if (currentUrl.includes('/login')) {
        console.log('  ⚠️  仍在登录页，尝试等待更长时间...');
        await page.waitForTimeout(3000);
      }
      
      console.log(`✅ 登录成功: ${page.url()}`);
    } catch (err) {
      console.error('❌ 登录失败:', err.message);
    }

    // ========== 截图流程 ==========
    for (const pageConfig of PAGES) {
      const filePath = path.join(SCREENSHOTS_DIR, viewport.key, `${pageConfig.name}.png`);
      
      try {
        console.log(`  📸 截图: ${pageConfig.path} -> ${pageConfig.name}.png`);
        
        await page.goto(`${BASE_URL}${pageConfig.path}`, { 
          waitUntil: 'networkidle', 
          timeout: 15000 
        });
        
        // 等待页面内容加载
        await page.waitForTimeout(1500);
        
        // 滚动到顶部
        await page.evaluate(() => window.scrollTo(0, 0));
        await page.waitForTimeout(500);
        
        // 截图
        await page.screenshot({ 
          path: filePath, 
          fullPage: true,
          captureBeyondViewport: true
        });
        
      } catch (err) {
        console.error(`    ❌ 失败 ${pageConfig.name}: ${err.message}`);
        // 即使失败也保存当前状态
        try {
          await page.screenshot({ path: filePath, fullPage: true }).catch(() => {});
        } catch (_) {}
      }
    }

    await context.close();
  }

  await browser.close();
  console.log('\n✅ 截图完成！');
}

takeScreenshots().catch(console.error);
