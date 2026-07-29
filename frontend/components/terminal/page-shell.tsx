import { type ReactNode } from "react";

import { cn } from "@/lib/utils";

/**
 * PageShell — 页面首区(设计系统 v2 "Mission Control")
 *
 * 每页唯一入口,取代旧的 PageHeader + 散装标题。
 * 结构:左侧(标题+描述) 右侧(操作区+实时状态)。
 * 标题 text-xl sm:text-2xl,描述 text-sm text-muted-foreground(对比度≥AA)。
 */
export interface PageShellProps {
  /** 页面标题 */
  title: string;
  /** 一句话描述(可选) */
  description?: string;
  /** 标题前图标(可选) */
  icon?: ReactNode;
  /** 右侧操作区(按钮/筛选/刷新等) */
  actions?: ReactNode;
  /** 标题旁状态点(如 LIVE 指示),用 <LiveBadge/> */
  status?: ReactNode;
  className?: string;
  children: ReactNode;
}

export function PageShell({
  title,
  description,
  icon,
  actions,
  status,
  className,
  children,
}: PageShellProps) {
  // solo-20260728-001 S-2:外层容器(max-w/px)由 (dashboard)/layout.tsx 的 <main> 统一持有,
  // PageShell 不再重复设置,避免双容器双内边距。
  return (
    <div className={cn("w-full", className)}>
      <header className="mb-4 flex flex-wrap items-start justify-between gap-3 sm:mb-6">
        <div className="min-w-0">
          <div className="flex items-center gap-2.5">
            {icon ? <span className="text-primary">{icon}</span> : null}
            <h1 className="text-xl font-semibold tracking-tight text-foreground sm:text-2xl">
              {title}
            </h1>
            {status}
          </div>
          {description ? (
            <p className="mt-1 max-w-3xl text-sm leading-relaxed text-muted-foreground">
              {description}
            </p>
          ) : null}
        </div>
        {actions ? <div className="flex flex-wrap items-center gap-2">{actions}</div> : null}
      </header>
      {children}
    </div>
  );
}
