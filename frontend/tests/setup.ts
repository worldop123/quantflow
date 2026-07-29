/**
 * Vitest 全局 setup(QF-P3-1 组件测试基础设施)。
 *
 * 职责:
 * 1. 注册 @testing-library/jest-dom 自定义匹配器,使 expect(el).toBeInTheDocument()
 *    / toHaveAttribute() / toHaveClass() 等可全局直接使用,无需每个测试文件 import。
 * 2. mock next/navigation 的 useRouter/usePathname/useSearchParams:jsdom 环境下
 *    Next.js 路由无真实 history,组件中偶现的 useRouter 调用会抛错;此处注入最小桩。
 * 3. mock next/font:next/font 在 vitest 环境下无法解析(next 编译期产物),
 *    app/layout.tsx 等通过 next/font/google 加载字体,组件测试若间接引入会失败。
 *    此处将其替换为返回空 className 的函数(组件测试不关心字体加载)。
 * 4. 清理 DOM:每个测试间清理 document.body,避免上一个测试的挂载残留污染下一个。
 *
 * 兼容性:此文件对纯函数测试(format/utils)透明,不引入任何运行时副作用。
 */
import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach, vi } from "vitest";

// ---------- next/navigation mock ----------
// 组件中 useRouter()/usePathname() 在 jsdom 下无对应 history 实现,注入最小桩。
// 测试如需断言路由跳转,可在测试文件内 vi.mocked(useRouter).mockReturnValue(...) 覆盖。
vi.mock("next/navigation", () => ({
  useRouter: () => ({
    push: vi.fn(),
    replace: vi.fn(),
    refresh: vi.fn(),
    back: vi.fn(),
    forward: vi.fn(),
    prefetch: vi.fn(),
  }),
  usePathname: () => "/",
  useSearchParams: () => new URLSearchParams(),
  redirect: vi.fn(),
  notFound: vi.fn(),
}));

// ---------- next/font mock ----------
// next/font 是 next 编译期产物,测试环境无法解析;替换为空 className 函数。
// app/layout.tsx 间接引入时不会因模块解析失败而崩溃。
vi.mock("next/font/google", () => ({
  Inter: () => ({
    className: "font-inter-mock",
    variable: "--font-inter-mock",
  }),
}));
vi.mock("next/font/local", () => ({
  default: () => ({
    className: "font-local-mock",
    variable: "--font-local-mock",
  }),
}));

// ---------- 每个测试间清理 DOM ----------
// React Testing Library 推荐 afterEach cleanup,避免多个测试共享同一 container。
afterEach(() => {
  cleanup();
});
