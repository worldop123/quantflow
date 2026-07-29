// 截图脚本 - V3: 使用 API 登录 + cookie 注入
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');
const http = require('http');

const BASE_URL = 'http://127.0.0.1:3000';
const API_URL = 'http://127.0.0.1:8000';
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

// 通过 API 登录获取 cookie
async function loginViaAPI() {
  return new Promise((resolve, reject) => {
    const data = JSON.stringify({
      email: 'admin@quantflow.local',
      password: 'Admin@123456'
    });
    
    const options = {
      hostname: '127.0.0.1',
      port: 8000,
      path: '/api/v1/auth/login',
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'Content-Length': data.length
      }
    };
    
    const req = http.request(options, (res) => {
      const cookies = res.headers['set-cookie'] || [];
      const chunks = [];
      
      res.on('data', (chunk) => chunks.push(chunk));
      res.on('end', () => {
        const body = Buffer.concat(chunks).toString();
        console.log(`  API 登录响应: ${res.statusCode}`);
        console.log(`  Cookies: ${cookies.length} 个`);
        
        // 解析 cookie
        const parsedCookies = cookies.map(c => {
          const [nameValue, ...rest] = c.split(';');
          const [name, value] = nameValue.split('=');
          return { name: name.trim(), value: value.trim(), path: '/' };
        });
        
        resolve({ parsedCookies, rawCookies: cookies, body });
      });
    });
    
    req.on('error', reject);
    req.write(data);
    req.end();
  });
}

async function takeScreenshots() {
  console.log('🚀 启动截图脚本 V3 (API 登录模式)...');
  
  // 确保目录存在
  for (const v of VIEWPORTS) {
    const dir = path.join(SCREENSHOTS_DIR, v.key);
    if (!fs.existsSync(dir)) {
      fs.mkdirSync(dir, { recursive: true });
    }
  }

  // 先通过 API 登录获取 cookie
  console.log('\n🔐 通过 API 登录获取认证 cookie...');
  let loginResult;
  try {
    loginResult = await loginViaAPI();
    console.log(`  ✅ API 登录成功`);
  } catch (err) {
    console.error('  ❌ API 登录失败:', err.message);
    // 备用方案：使用 fetch
    try {
      const response = await fetch(`${API_URL}/api/v1/auth/login`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email: 'admin@quantflow.local', password: 'Admin@123456' })
      });
      loginResult = { 
        parsedCookies: [], 
        rawCookies: response.headers.getSetCookie ? response.headers.getSetCookie() : [],
        body: await response.text() 
      };
      console.log(`  ✅ fetch 登录成功: ${response.status}`);
    } catch (err2) {
      console.error('  ❌ fetch 登录也失败:', err2.message);
      // 最后的备用方案：设置一个假 token
      loginResult = {
        parsedCookies: [{ name: 'token', value: 'fallback', path: '/' }],
        rawCookies: [],
        body: '{}'
      };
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

    // 注入 cookie 到浏览器
    if (loginResult.parsedCookies.length > 0) {
      await context.addCookies(loginResult.parsedCookies.map(c => ({
        ...c,
        domain: '127.0.0.1'
      })));
      console.log(`  🍪 已注入 ${loginResult.parsedCookies.length} 个 cookie`);
    }
    
    // 同时注入到 localhost
    if (loginResult.parsedCookies.length > 0) {
      await context.addCookies(loginResult.parsedCookies.map(c => ({
        ...c,
        domain: 'localhost'
      })));
    }

    const page = await context.newPage();
    
    // 先访问首页验证登录状态
    console.log('  🔍 验证登录状态...');
    try {
      await page.goto(`${BASE_URL}/`, { waitUntil: 'domcontentloaded', timeout: 15000 });
      await page.waitForTimeout(2000);
      
      const currentUrl = page.url();
      const isLoginPage = currentUrl.includes('/login');
      console.log(`  当前URL: ${currentUrl} (登录页: ${isLoginPage})`);
      
      // 如果被重定向到登录页，尝试用 localStorage 存储 token
      if (isLoginPage && loginResult.body) {
        try {
          const body = JSON.parse(loginResult.body);
          if (body.access_token || body.token) {
            const token = body.access_token || body.token;
            await page.evaluate((t) => {
              localStorage.setItem('token', t);
              localStorage.setItem('access_token', t);
              localStorage.setItem('auth_token', t);
            }, token);
            console.log('  📝 已注入 token 到 localStorage');
            
            // 重新访问首页
            await page.goto(`${BASE_URL}/`, { waitUntil: 'domcontentloaded', timeout: 10000 });
            await page.waitForTimeout(2000);
            console.log(`  重新访问后URL: ${page.url()}`);
          }
        } catch (e) {
          console.log('  localStorage 注入失败:', e.message);
        }
      }
    } catch (err) {
      console.log('  验证失败:', err.message);
    }

    // ========== 截图流程 ==========
    for (const pageConfig of PAGES) {
      const filePath = path.join(SCREENSHOTS_DIR, viewport.key, `${pageConfig.name}.png`);
      
      try {
        console.log(`  📸 截图: ${pageConfig.path} -> ${pageConfig.name}.png`);
        
        await page.goto(`${BASE_URL}${pageConfig.path}`, { 
          waitUntil: 'domcontentloaded', 
          timeout: 15000 
        });
        
        // 等待页面内容加载
        await page.waitForTimeout(2000);
        
        // 滚动到顶部
        await page.evaluate(() => window.scrollTo(0, 0)).catch(() => {});
        await page.waitForTimeout(300);
        
        // 截图
        await page.screenshot({ 
          path: filePath, 
          fullPage: true,
          captureBeyondViewport: true
        });
        
      } catch (err) {
        console.error(`    ❌ 失败 ${pageConfig.name}: ${err.message}`);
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
