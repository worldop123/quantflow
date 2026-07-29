import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";
import path from "node:path";

/**
 * Vitest 配置(GI-4b 测试基础设施;QF-P3-1 扩展组件测试)。
 *
 * 设计要点:
 * - environment: jsdom — 支持组件测试(DOM API);纯函数测试同样兼容。
 * - globals: true — 直接用 describe/it/expect,无需每文件 import。
 * - alias @ → frontend 根 — 与 tsconfig paths 对齐,被测模块的 `@/lib/...` 可解析。
 * - include: tests/ 下所有 .test.ts/.test.tsx — 测试与源码同项目(vitest 默认预期)。
 * - plugins: @vitejs/plugin-react — 启用 JSX/TSX 编译 + React 19 自动 runtime,
 *   组件测试必备;对纯函数测试透明(不影响 format/utils 测试)。
 * - setupFiles: tests/setup.ts — 注册 @testing-library/jest-dom 自定义匹配器
 *   (toBeInTheDocument / toHaveAttribute 等) + mock next/navigation(组件中
 *   偶现 useRouter/usePathname,jsdom 环境需注入桩)。
 *
 * 注:前端测试放在 frontend/tests/(而非项目根 tests/frontend/),因为 vitest
 * 在 Windows 上从 frontend/ 运行时跨到上一级目录会触发 vite loadAndTransform
 * 的文件加载失败。后端测试仍在项目根 tests/backend/(pytest 无此问题)。
 */
export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: {
      "@": path.resolve(__dirname),
    },
  },
  test: {
    environment: "jsdom",
    globals: true,
    include: ["tests/**/*.test.ts", "tests/**/*.test.tsx"],
    setupFiles: ["./tests/setup.ts"],
    coverage: {
      // 覆盖率上报范围:只统计源码,排除测试本身 + 配置 + 类型声明
      include: ["app/**/*.{ts,tsx}", "components/**/*.{ts,tsx}", "lib/**/*.{ts,tsx}"],
      exclude: ["**/*.test.{ts,tsx}", "**/*.d.ts", "tests/**"],
      reporter: ["text", "lcov"],
    },
  },
});
