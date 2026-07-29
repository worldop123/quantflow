import { type ReactNode } from "react";

import { cn } from "@/lib/utils";

/**
 * Section — 分区容器(设计系统 v2)
 *
 * 页面的二级结构单元:标题行(标题+副标题+右侧操作)+ 内容。
 * 用于把页面切成有节奏的分区,替代"一排卡片直接堆"。
 *
 * variant:
 * - panel(默认):带边框的面板(bg-surface-2),内容有 padding
 * - bare:无面板,只渲染标题行 + 裸内容(内容自带面板时用)
 */
export interface SectionProps {
  title?: string;
  subtitle?: string;
  /** 标题前图标 */
  icon?: ReactNode;
  /** 右侧操作(筛选/按钮/链接) */
  actions?: ReactNode;
  variant?: "panel" | "bare";
  /** 面板内边距(默认 p-3.5 sm:p-4;表格类内容传 false 由表格自控) */
  padded?: boolean;
  className?: string;
  /** 内容区额外类名 */
  contentClassName?: string;
  children: ReactNode;
}

export function Section({
  title,
  subtitle,
  icon,
  actions,
  variant = "panel",
  padded = true,
  className,
  contentClassName,
  children,
}: SectionProps) {
  const header =
    title || actions ? (
      <div className="flex flex-wrap items-center justify-between gap-2 px-3.5 pt-3.5 sm:px-4 sm:pt-4">
        <div className="flex min-w-0 items-center gap-2">
          {icon ? <span className="shrink-0 text-primary">{icon}</span> : null}
          <div className="min-w-0">
            <h2 className="truncate text-sm font-semibold text-foreground">{title}</h2>
            {subtitle ? (
              <p className="mt-0.5 truncate text-xs text-muted-foreground">{subtitle}</p>
            ) : null}
          </div>
        </div>
        {actions ? <div className="flex shrink-0 items-center gap-2">{actions}</div> : null}
      </div>
    ) : null;

  if (variant === "bare") {
    return (
      <section className={cn("mb-4 sm:mb-6", className)}>
        {header}
        <div className={cn(header ? "mt-3" : undefined, contentClassName)}>{children}</div>
      </section>
    );
  }

  return (
    <section
      className={cn(
        "mb-4 overflow-hidden rounded-lg border border-border bg-surface-2 sm:mb-6",
        className,
      )}
    >
      {header}
      <div className={cn(padded ? "p-3.5 sm:p-4" : undefined, header && padded ? "pt-3" : undefined, contentClassName)}>
        {children}
      </div>
    </section>
  );
}
