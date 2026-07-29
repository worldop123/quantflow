"use client";

import { Loader2 } from "lucide-react";

import { useDevGuard } from "@/lib/dev-guard";
import { Forbidden } from "@/components/dashboard/forbidden";

/**
 * 开发者区布局层(ASO-3.3):对所有 /dev/* 子页面统一做权限守卫。
 *
 * 允许 super_admin 与 developer 角色;其他角色渲染 <Forbidden />。
 * 真正的鉴权在后端 require_admin_or_developer 依赖;此层仅做客户端兜底。
 */
export default function DevLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  const guard = useDevGuard();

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
