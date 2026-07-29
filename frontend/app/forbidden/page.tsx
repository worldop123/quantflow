import { Forbidden } from "@/components/dashboard/forbidden";

/**
 * /forbidden 路由页(P0 修复:2026-07-25)。
 *
 * middleware.ts:53 在 JWT role !== "super_admin" 时 redirect 到 /forbidden,
 * 但该路由此前缺失,导致 Next.js 404。本页复用 Forbidden 组件(i18n + 居中布局),
 * 不挂 (dashboard) 布局(避免被 layout 守卫二次拦截)。
 *
 * 与 admin/layout.tsx 内联 <Forbidden/> 的区别:
 * - admin/layout.tsx:JWT role=super_admin 但 /api/auth/me 返回 is_system_admin=false
 *   时内联渲染(客户端兜底)
 * - 本页:middleware 服务端判定 role !== super_admin 时重定向到此
 */
export default function ForbiddenPage() {
  return (
    <main className="flex min-h-screen items-center justify-center bg-background">
      <Forbidden />
    </main>
  );
}
