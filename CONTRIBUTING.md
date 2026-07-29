# 贡献指南 / Contributing Guide

> 欢迎贡献 QuantFlow！本文档说明了如何参与项目开发。

---

## 开发者欢迎

我们欢迎各种形式的贡献，包括但不限于：

- 🐛 Bug 修复
- ✨ 新功能开发
- 📱 移动端 UI 优化（**当前最需要**）
- 📖 文档改进
- 🌍 国际化翻译
- ⚡ 性能优化
- 🧪 测试用例

---

## 开发环境设置

### 1. Fork 仓库

```bash
# 在 GitHub 上点击 "Fork" 按钮创建副本
# 然后克隆你的 fork
git clone https://github.com/YOUR_USERNAME/quantflow.git
cd quantflow

# 添加上游仓库
git remote add upstream https://github.com/quantflow/quantflow.git
```

### 2. 安装依赖

```bash
# 后端
cd backend
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt

# 前端
cd ../frontend
pnpm install
```

### 3. 配置环境

```bash
# 复制环境变量模板
cp .env.example .env
cp frontend/.env.example frontend/.env.local

# 本地开发可以使用以下默认值（仅开发用）
# DATABASE_URL=postgresql+asyncpg://quantflow:quantflow@localhost:5432/quantflow
# REDIS_URL=redis://:quantflow@localhost:6379/0
```

### 4. 启动开发服务器

```bash
# 后端 (终端 1)
cd backend
.venv\Scripts\activate  # Linux: source .venv/bin/activate
uvicorn main:app --host 0.0.0.0 --port 8000 --reload

# 前端 (终端 2)
cd frontend
pnpm dev
```

---

## 开发规范

### 代码风格

#### Python (后端)
- 遵循 PEP 8 规范
- 使用 Black 代码格式化（行宽 120）
- 使用类型注解（mypy）
- 注释使用中文

```python
# 好的示例
from typing import Optional

async def get_user(
    user_id: int,
    include_deleted: bool = False,
) -> Optional[User]:
    """获取用户信息
    
    Args:
        user_id: 用户 ID
        include_deleted: 是否包含已删除用户
    
    Returns:
        用户对象或 None
    """
    ...
```

#### TypeScript/React (前端)
- 遵循 ESLint + Prettier 配置
- 函数组件 + Hooks
- 使用 shadcn/ui 组件库
- Tailwind CSS 原子化样式

```tsx
// 好的示例
'use client';

import { useState } from 'react';
import { Card, CardContent, CardHeader } from '@/components/ui/card';

interface Props {
  title: string;
  onAction?: () => void;
}

export function MyComponent({ title, onAction }: Props) {
  const [loading, setLoading] = useState(false);
  
  return (
    <Card>
      <CardHeader>{title}</CardHeader>
      <CardContent>...</CardContent>
    </Card>
  );
}
```

### 目录结构

```
quantflow/
├── backend/                 # FastAPI 后端
│   ├── api/                # API 路由
│   ├── core/               # 核心配置
│   ├── services/           # 业务逻辑服务
│   ├── models/             # 数据模型
│   ├── schemas/            # Pydantic Schema
│   ├── utils/              # 工具函数
│   └── tests/              # 测试
├── frontend/               # Next.js 前端
│   ├── src/
│   │   ├── app/            # App Router 页面
│   │   ├── components/     # React 组件
│   │   │   ├── ui/        # 基础 UI 组件（shadcn）
│   │   │   └── features/  # 功能组件
│   │   ├── lib/            # 工具函数
│   │   └── types/          # TypeScript 类型
│   └── public/             # 静态资源
└── docs/                   # 文档
```

### 分支命名

```
feat/新功能名称        # 新功能
fix/问题描述          # Bug 修复
refactor/模块名       # 重构
docs/文档更新         # 文档修改
mobile/移动UI修复     # 移动端相关
```

### Commit 消息

遵循 [Conventional Commits](https://www.conventionalcommits.org/) 规范：

```
feat: 新增实时数据推送功能
fix: 修复持仓聚合接口超时问题
docs: 更新部署文档
refactor: 重构服务状态机
style: 优化移动端表格布局
perf: 优化 Redis 查询性能
test: 添加回测引擎单元测试
chore: 更新依赖版本
```

---

## Pull Request 流程

### 1. 创建分支

```bash
git checkout -b fix/mobile-table-overflow
```

### 2. 开发和测试

```bash
# 编写代码...
# 确保通过测试
cd backend && python -m pytest tests/
cd ../frontend && pnpm test

# 确保无 lint 错误
cd backend && ruff check
cd ../frontend && pnpm lint
```

### 3. 提交代码

```bash
git add .
git commit -m "fix: 修复移动端表格横向溢出问题

- 将双列表格改为卡片式布局
- 隐藏次要列
- 添加横向滚动支持
- 测试通过"

# 推送到你的 fork
git push origin fix/mobile-table-overflow
```

### 4. 创建 Pull Request

在 GitHub 上打开 PR，包含：
- 清晰的问题描述
- 解决方案说明
- 截图（如果涉及 UI 变更）
- 测试结果

---

## 测试指南

### 后端测试

```bash
cd backend

# 运行所有测试
python -m pytest tests/

# 运行特定模块
python -m pytest tests/test_positions.py

# 带覆盖率报告
python -m pytest tests/ --cov=. --cov-report=html
```

### 前端测试

```bash
cd frontend

# 单元测试
pnpm test

# E2E 测试
pnpm test:e2e

# 移动端 UI 测试
pnpm test:mobile
```

### 手动验证清单

- [ ] 在桌面端（1440px）正常
- [ ] 在移动端（390px）正常
- [ ] 无控制台错误
- [ ] 无网络请求失败
- [ ] 功能正常工作
- [ ] 响应式布局正确

---

## 常见开发场景

### 添加新 API 端点

```python
# backend/api/routes/example.py
from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter(prefix="/example", tags=["example"])

@router.get("/items")
async def get_items(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """获取示例列表"""
    ...
```

### 添加新前端页面

```tsx
// frontend/src/app/new-page/page.tsx
import { PageShell } from '@/components/features/layout/page-shell';

export default function NewPage() {
  return (
    <PageShell title="新页面">
      {/* 页面内容 */}
    </PageShell>
  );
}
```

### 添加国际化翻译

```jsonc
// frontend/src/i18n/locales/zh.json
{
  "newPage": {
    "title": "新页面",
    "description": "页面描述"
  }
}
```

```jsonc
// frontend/src/i18n/locales/en.json
{
  "newPage": {
    "title": "New Page",
    "description": "Page description"
  }
}
```

---

## 行为准则

### 社区行为准则

请在参与项目时保持：

1. **尊重和包容**: 对所有贡献者保持友善和尊重
2. **建设性反馈**: 提出建设性的批评，避免人身攻击
3. **欢迎新人**: 耐心解答新贡献者的问题
4. **专业态度**: 保持讨论的专业性和相关性

### 禁止行为

- 骚扰、歧视性言论
- 人身攻击
- 侮辱性语言
- 不必要的暴力/血腥内容
- 其他不当行为

---

## 许可协议

通过贡献本项目，你同意你的代码将以 **MIT License** 授权发布。

---

## 联系我们

- 📧 Email: support@quantflow.local
- 🐛 Issues: [GitHub Issues](https://github.com/quantflow/quantflow/issues)
- 💬 Discussions: [GitHub Discussions](https://github.com/quantflow/quantflow/discussions)

---

**感谢你的贡献！** 🎉
