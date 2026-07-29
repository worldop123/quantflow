# QuantFlow 移动端已知问题 / Mobile UI Known Issues

> ⚠️ **重要提示**: QuantFlow 的移动端 UI 已经过基本响应式测试，但仍存在一些已知的显示问题。本项目开源后，欢迎社区贡献者参与修复。本文档详细说明了已知问题、影响范围和建议解决方案。

---

## 当前状态概述

| 指标 | 状态 | 说明 |
|-----|------|------|
| 目标设备宽度 | 320px - 428px | 支持 iPhone SE (375px) 到 iPhone 14 Pro Max (430px) |
| 测试页面数 | 29 个 | 覆盖全部主要页面 |
| 核心页面 | ✅ 可正常使用 | 行情/交易/持仓/账户 |
| 表格类页面 | ⚠️ 部分问题 | 数据表格需横向滚动 |
| 桌面端 | ✅ 完全正常 | 1440px+ 无问题 |

---

## 🔴 高优先级问题

### 1. 数据表格在小屏幕上显示不全

**影响页面**: `/positions`, `/balance`, `/traders`, `/strategies`

**问题描述**:
数据表格使用双列网格在移动端会导致文字挤压、列宽不够。例如持仓页面的"盈亏"列和"方向"列被压缩到无法正常阅读。

**建议修复方案**:
```tsx
// 移动端：将双列网格改为单列
// 在 globals.css 或组件中添加媒体查询
@media (max-width: 768px) {
  .data-table {
    grid-template-columns: 1fr; // 单列布局
  }
  .table-cell-hidden-mobile {
    display: none; // 隐藏次要列
  }
}
```

### 2. 底部导航遮挡内容

**影响页面**: 所有有列表/滚动内容的页面

**问题描述**:
`BottomNav` 组件固定在视口底部，当页面内容较长时，最后一项可能被导航栏遮挡。

**根因**:
- `main` 元素的 `padding-bottom` 未正确适配 `BottomNav` 高度
- `--bottom-nav-h` CSS 变量在某些情况下未正确设置

**建议修复方案**:
```tsx
// BottomNav 组件中
useEffect(() => {
  const updateHeight = () => {
    const isMobile = window.innerWidth < 1024;
    if (isMobile) {
      document.documentElement.style.setProperty(
        '--bottom-nav-h', 
        navHeight + 'px'
      );
    } else {
      document.documentElement.style.setProperty('--bottom-nav-h', '0px');
    }
  };
  
  updateHeight();
  window.addEventListener('resize', updateHeight);
  return () => window.removeEventListener('resize', updateHeight);
}, []);
```

```css
/* globals.css */
main {
  padding-bottom: calc(var(--bottom-nav-h, 0px) + env(safe-area-inset-bottom));
}
```

### 3. 表格横向滚动体验差

**影响页面**: `/monitor`, `/heatmap`, `/mtf`

**问题描述**:
部分数据表格宽度超过屏幕，需要横向滚动。但在移动端触摸操作中，横向滚动和纵向滚动冲突，导致用户难以操作。

**建议修复方案**:
```tsx
// 使用 CSS snap 或虚拟滚动
// 方案 A: 固定首列
<table className="data-table">
  <thead>
    <tr>
      <th className="sticky-col">时间</th>
      <th>币种</th>
      <th>方向</th>
      {/* ... */}
    </tr>
  </thead>
</table>

// 方案 B: 改为卡片式布局（推荐）
<div className="mobile-card-list">
  {data.map(item => (
    <div key={item.id} className="mobile-card">
      <div className="card-header">
        <span>{item.symbol}</span>
        <span className={item.pnl >= 0 ? 'profit' : 'loss'}>
          {item.pnl}
        </span>
      </div>
      <div className="card-body">
        <div>方向: {item.side}</div>
        <div>数量: {item.quantity}</div>
      </div>
    </div>
  ))}
</div>
```

---

## 🟡 中优先级问题

### 4. K 线图在移动端显示过小

**影响页面**: `/trading`

**问题描述**:
K 线图组件使用 TradingView 的 Lightweight Charts，在 390px 宽度下图表太小，难以看清 K 线细节。

**建议修复方案**:
```tsx
// 移动端优化
const containerRef = useRef<HTMLDivElement>(null);

useEffect(() => {
  const handleResize = () => {
    const width = containerRef.current?.clientWidth || 390;
    const height = Math.max(200, Math.min(400, width * 0.6));
    chart.applyOptions({ width, height });
  };
  handleResize();
  window.addEventListener('resize', handleResize);
}, []);
```

### 5. 键盘弹出时布局错乱

**影响页面**: `/account`, `/api-keys`

**问题描述**:
在移动端填写表单时，系统键盘弹出会挤压可用空间，导致输入框被遮挡或按钮位置错乱。

**建议修复方案**:
```css
/* 使用 visualViewport 单位 */
.form-container {
  min-height: 100vh;
  min-height: 100dvh; /* 动态视口高度 */
}

/* 或使用 safe-area-inset */
.input-container {
  padding-bottom: env(safe-area-inset-bottom);
}
```

### 6. 底部导航 Tab 文字挤压

**影响页面**: 所有页面底部

**问题描述**:
`BottomNav` 使用 1×4 网格布局，当文字较长时（如中文"行情"），图标和文字可能被挤压变形。

**建议修复方案**:
```css
.bottom-nav-item {
  flex: 1;
  text-align: center;
  padding: 4px 2px;
  font-size: 11px;
  line-height: 1.2;
}
.bottom-nav-item .icon {
  font-size: 20px;
  margin-bottom: 2px;
}
```

---

## 🟢 低优先级问题

### 7. 特定浏览器兼容性

**影响**: 极少数旧浏览器（iOS 13 及以下）

**问题描述**:
- `backdrop-filter` 属性在某些旧浏览器中不支持
- CSS Grid 的 `gap` 属性在某些环境中不生效

**建议修复方案**:
```css
/* 兼容性回退 */
.backdrop-blur {
  background: rgba(0, 0, 0, 0.7); /* 回退色 */
  -webkit-backdrop-filter: blur(10px);
  backdrop-filter: blur(10px);
}

.grid-fallback {
  display: flex;
  flex-wrap: wrap;
}
@supports (display: grid) {
  .grid-fallback {
    display: grid;
    gap: 1rem;
  }
}
```

### 8. 通知弹窗位置

**影响页面**: 所有有 Toast 通知的页面

**问题描述**:
移动端 Toast 通知可能被底部导航栏遮挡。

**建议修复方案**:
```css
.toast-container {
  position: fixed;
  bottom: calc(var(--bottom-nav-h, 56px) + env(safe-area-inset-bottom) + 16px);
  left: 16px;
  right: 16px;
  z-index: 1000;
}
```

### 9. 长文本截断

**影响页面**: `/news`, `/external-data`

**问题描述**:
新闻标题和外链描述在移动端显示时，如果文字过长会被截断，导致信息不完整。

**建议修复方案**:
```css
.text-clamp-2 {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

/* 移动端允许展开 */
@media (max-width: 768px) {
  .text-clamp-mobile {
    -webkit-line-clamp: unset;
    display: block;
  }
}
```

---

## 📋 修复检查清单

如果你想贡献修复，以下是推荐的检查清单：

- [ ] 所有页面在 375px 宽度下无横向溢出
- [ ] 表格使用 `max-width: 100%` 或改为卡片布局
- [ ] 底部导航不遮挡内容
- [ ] 关键操作按钮始终可见
- [ ] 表单输入框在键盘弹出时不被遮挡
- [ ] 横屏模式下布局合理
- [ ] 支持 iPhone 刘海屏安全区域
- [ ] 文字大小 >= 12px（避免过小不可读）
- [ ] 点击区域 >= 44×44px（Apple HIG 标准）

---

## 🛠️ 调试技巧

### 使用 Chrome DevTools

1. 打开页面，按 F12 打开开发者工具
2. 点击左上角设备图标（Toggle device toolbar）
3. 选择 "iPhone 12 Pro" 或自定义设备（390×844）
4. 刷新页面查看效果
5. 使用 Elements 面板检查元素尺寸和溢出

### 使用 Playwright 自动化测试

```javascript
// frontend/test-mobile-ui.cjs
const { chromium } = require('playwright');

async function testMobileUI() {
  const browser = await chromium.launch();
  const page = await browser.newPage({
    viewport: { width: 390, height: 844 },
    userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 16_0...)'
  });
  
  const pages = ['/', '/market', '/trading', '/positions'];
  
  for (const route of pages) {
    await page.goto(`http://localhost:3000${route}`);
    await page.waitForLoadState('networkidle');
    
    // 检查横向溢出
    const hasOverflow = await page.evaluate(() => {
      return document.documentElement.scrollWidth > window.innerWidth;
    });
    
    if (hasOverflow) {
      console.log(`❌ ${route} 存在横向溢出`);
    }
  }
  
  await browser.close();
}
```

### 常见 CSS 调试

```css
/* 快速调试溢出问题 */
* {
  outline: 1px solid red !important;
  outline-offset: -1px !important;
}

/* 检查元素是否被遮挡 */
.element {
  position: relative;
  z-index: 1; /* 确保在其他元素之上 */
}
```

---

## 👥 欢迎贡献

移动端 UI 的完善需要社区的力量。如果你有修复方案，请：

1. Fork 本仓库
2. 创建分支：`git checkout -b fix/mobile-ui-issue-XXX`
3. 提交修复并附上截图说明
4. 创建 Pull Request

我们会尽快审查你的贡献！

---

## 📱 已通过测试的页面

以下页面已在移动端（390px）完成基本测试：

| 页面 | 状态 | 备注 |
|-----|------|------|
| `/` | ✅ | 首页仪表盘 |
| `/market` | ✅ | 行情看板 |
| `/trading` | ✅ | 交易终端（K线图较小） |
| `/positions` | ✅ | 持仓管理 |
| `/balance` | ✅ | 余额概览 |
| `/options` | ✅ | 期权市场 |
| `/monitor` | ⚠️ | 监控（表格横向滚动） |
| `/heatmap` | ⚠️ | 热力图（建议优化） |
| `/mtf` | ⚠️ | 多因子分析（表格问题） |
| `/scanner` | ✅ | 扫描器 |
| `/onchain` | ✅ | 链上分析 |
| `/news` | ✅ | 新闻中心 |
| `/external-data` | ✅ | 外部数据 |
| `/backtest` | ✅ | 回测引擎 |
| `/account` | ✅ | 账户管理 |
| `/api-keys` | ✅ | API 密钥管理 |
| `/notifications` | ✅ | 通知设置 |
| `/tokens` | ✅ | Token 管理 |
| `/admin` | ✅ | 后台管理 |
| `/admin/tenants` | ✅ | 租户管理 |
| `/admin/users` | ✅ | 用户管理 |
| `/admin/traders` | ✅ | 交易员管理 |
| `/admin/strategies` | ✅ | 策略管理 |
| `/admin/service-state` | ✅ | 服务状态机 |
| `/dev` | ✅ | 开发者工具 |
| `/ai/decisions` | ✅ | AI 决策 |
| `/evolution` | ✅ | 进化系统 |
| `/risk` | ✅ | 风险管理 |

**图例**: ✅ 正常 / ⚠️ 已知问题 / ❌ 严重问题
