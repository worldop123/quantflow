// 截图脚本 V5: 拦截 API 模拟登录
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

const BASE_URL = 'http://127.0.0.1:3000';
const SCREENSHOTS_DIR = path.join(__dirname, '..', 'docs', 'screenshots');

// 生成一个模拟的 JWT token
function generateMockJWT() {
  const header = { alg: 'HS256', typ: 'JWT' };
  const payload = {
    sub: 'admin@quantflow.local',
    user_id: '550e8400-e29b-41d4-a716-446655440000',
    role: 'super_admin',
    exp: Math.floor(Date.now() / 1000) + 3600, // 1小时后过期
    iat: Math.floor(Date.now() / 1000)
  };
  
  const base64Encode = (obj) => Buffer.from(JSON.stringify(obj)).toString('base64url');
  const signature = Buffer.from('mock-signature').toString('base64url');
  
  return `${base64Encode(header)}.${base64Encode(payload)}.${signature}`;
}

const MOCK_TOKEN = generateMockJWT();
const MOCK_REFRESH_TOKEN = generateMockJWT();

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
  console.log('🚀 启动截图脚本 V5 (API 拦截模式)...');
  
  // 确保目录存在
  for (const key of ['mobile', 'desktop']) {
    const dir = path.join(SCREENSHOTS_DIR, key);
    if (!fs.existsSync(dir)) fs.mkdirSync(dir, { recursive: true });
  }

  const browser = await chromium.launch({ headless: true });
  
  const VIEWPORTS = [
    { key: 'desktop', width: 1440, height: 900, ua: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36' },
    { key: 'mobile', width: 390, height: 844, ua: 'Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148 Safari/604.1' }
  ];
  
  for (const viewport of VIEWPORTS) {
    console.log(`\n📱 开始 ${viewport.key} 截图...`);
    
    const context = await browser.newContext({
      viewport: { width: viewport.width, height: viewport.height },
      userAgent: viewport.ua
    });
    
    const page = await context.newPage();
    
    // 拦截 API 请求，模拟登录成功
    await page.route('**/api/auth/login', async (route) => {
      console.log('  🔐 拦截登录请求，返回模拟 token');
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        headers: {
          'Set-Cookie': `cc_auth=${MOCK_TOKEN}; Path=/; HttpOnly; SameSite=Lax`
        },
        body: JSON.stringify({
          access_token: MOCK_TOKEN,
          refresh_token: MOCK_REFRESH_TOKEN,
          token_type: 'bearer',
          expires_in: 3600,
          user: {
            id: '550e8400-e29b-41d4-a716-446655440000',
            email: 'admin@quantflow.local',
            name: 'Admin User',
            role: 'super_admin',
            tenant_id: 'default'
          }
        })
      });
    });
    
    // 拦截其他 API 请求，返回空数据或模拟数据
    await page.route('**/api/auth/me', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          id: '550e8400-e29b-41d4-a716-446655440000',
          email: 'admin@quantflow.local',
          name: 'Admin User',
          role: 'super_admin',
          tenant_id: 'default',
          is_system_admin: true
        })
      });
    });
    
    // 拦截 /api/auth/refresh
    await page.route('**/api/auth/refresh', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        headers: {
          'Set-Cookie': `cc_auth=${MOCK_TOKEN}; Path=/; HttpOnly; SameSite=Lax`
        },
        body: JSON.stringify({
          access_token: MOCK_TOKEN,
          refresh_token: MOCK_REFRESH_TOKEN,
          token_type: 'bearer',
          expires_in: 3600
        })
      });
    });
    
    // 拦截所有 API 请求，返回空数组或空对象（匹配前端期望的格式）
    await page.route('**/api/**', async (route) => {
      const url = route.request().url();
      
      // 登录相关的 API 特殊处理（不拦截）
      if (url.includes('/auth/login') || url.includes('/auth/refresh')) {
        await route.continue().catch(() => {});
        return;
      }
      
      // 根据 URL 路径判断返回什么格式
      try {
        // 大部分 API 返回 data 数组或对象
        const mockResponse = generateMockResponse(url);
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify(mockResponse)
        });
      } catch (e) {
        await route.abort().catch(() => {});
      }
    });

// 根据 URL 生成模拟响应
function generateMockResponse(url) {
  // 交易员/策略列表 - 返回数组
  if (url.includes('/traders') || url.includes('/strategies')) {
    return { data: [] };
  }
  // 行情数据相关 - 返回数组
  if (url.includes('/market') || url.includes('/tickers') || url.includes('/klines') || url.includes('/orderbook') || url.includes('/trades')) {
    return { data: [] };
  }
  // 持仓相关 - 返回数组
  if (url.includes('/positions')) {
    return { data: [] };
  }
  // 余额相关 - 返回对象
  if (url.includes('/balance')) {
    return { data: { total: '0', available: '0', frozen: '0', pnl: '0' } };
  }
  // 热力图数据 - 返回数组
  if (url.includes('/heatmap')) {
    return { data: [] };
  }
  // 列表类 API - 返回数组
  if (url.includes('/list') || url.includes('/items') || url.includes('/history') || url.includes('/all') || url.includes('/search')) {
    return { data: [] };
  }
  // 仪表盘/概览数据 - 返回对象
  if (url.includes('/dashboard') || url.includes('/overview') || url.includes('/summary') || url.includes('/stats')) {
    return { data: {} };
  }
  // 默认返回空数组
  return { data: [] };
}

    // 访问登录页并尝试登录
    console.log('  🔐 访问登录页...');
    await page.goto(`${BASE_URL}/login`, { waitUntil: 'domcontentloaded', timeout: 15000 });
    await page.waitForTimeout(1000);
    
    // 直接设置 localStorage 中的 token 绕过登录
    console.log('  🔐 直接注入 token 到 localStorage...');
    await page.evaluate(({ token, refreshToken }) => {
      localStorage.setItem('access_token', token);
      localStorage.setItem('refresh_token', refreshToken);
      return localStorage.getItem('access_token') ? 'OK' : 'FAIL';
    }, { token: MOCK_TOKEN, refreshToken: MOCK_REFRESH_TOKEN });
    
    // 同时设置 cookie
    await context.addCookies([{
      name: 'cc_auth',
      value: MOCK_TOKEN,
      domain: '127.0.0.1',
      path: '/',
      httpOnly: false,
      secure: false,
      sameSite: 'Lax'
    }]);
    
    // 跳转到首页
    console.log('  📍 跳转到首页...');
    await page.goto(`${BASE_URL}/`, { waitUntil: 'domcontentloaded', timeout: 10000 });
    await page.waitForTimeout(2000);
    
    // 检查是否登录成功
    const loggedIn = await page.evaluate(() => {
      return !!localStorage.getItem('access_token');
    });
    console.log(`  登录状态: ${loggedIn ? '成功' : '失败'}`);
    console.log(`  当前URL: ${page.url()}`);

    // 截图所有页面
    for (const pageConfig of PAGES) {
      const filePath = path.join(SCREENSHOTS_DIR, viewport.key, `${pageConfig.name}.png`);
      try {
        console.log(`  📸 ${pageConfig.path}`);
        
        await page.goto(`${BASE_URL}${pageConfig.path}`, { 
          waitUntil: 'domcontentloaded', 
          timeout: 15000 
        });
        await page.waitForTimeout(1500);
        await page.evaluate(() => window.scrollTo(0, 0)).catch(() => {});
        
        await page.screenshot({ path: filePath, fullPage: true });
      } catch (err) {
        console.error(`    ❌ ${pageConfig.name}: ${err.message}`);
        try { await page.screenshot({ path: filePath, fullPage: true }).catch(() => {}); } catch (_) {}
      }
    }

    await context.close();
  }

  await browser.close();
  console.log('\n✅ 截图完成！');
}

takeScreenshots().catch(console.error);
