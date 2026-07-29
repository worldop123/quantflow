"use client";

import { Loader2 } from "lucide-react";

import { useAdminGuard } from "@/lib/admin-guard";
import { Forbidden } from "@/components/dashboard/forbidden";

/**
 * 后台管理区布局层:对所有 /admin/* 子页面统一做权限守卫。
 *
 * - loading:显示加载态
 * - forbidden:非系统管理员,渲染 <Forbidden /> 403 页
 * - allowed:正常渲染子页面(children)
 *
 * 真正的鉴权在后端 require_admin 依赖;此层仅做客户端兜底,
 * 避免非管理员用户看到页面骨架后被 API 403 弹回的体验问题。
 */
export default function AdminLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  const guard = useAdminGuard();

  if (guard === "loading") {
    return (
      <div className="flex min-h-[40vh] items-center justify-center">
        <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
      </div>
    );
  }

  if (guard === "forbidden") {
    return <Forbidden />;
  }

  return <>{children}</>;
}
