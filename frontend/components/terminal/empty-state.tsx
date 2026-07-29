import { Inbox } from "lucide-react";
import { type ReactNode } from "react";

import { cn } from "@/lib/utils";

/**
 * EmptyState — 统一空态(设计系统 v2)
 *
 * 根因治理:旧空态是"干巴巴一行字",满屏死气沉沉。
 * 新空态:图标(呼吸)+ 标题 + 说明 + 引导操作,告知用户"为什么没有/下一步做什么"。
 */
export interface EmptyStateProps {
  icon?: ReactNode;
  title: string;
  description?: string;
  /** 引导操作(按钮/链接) */
  action?: ReactNode;
  /** 紧凑模式(表格内嵌用,padding 减半) */
  compact?: boolean;
  className?: string;
}

export function EmptyState({
  icon,
  title,
  description,
  action,
  compact = false,
  className,
}: EmptyStateProps) {
  return (
    <div
      className={cn(
        "flex flex-col items-center justify-center text-center",
        compact ? "px-4 py-8" : "px-6 py-14",
        className,
      )}
      role="status"
    >
      <div className="mb-3 flex h-11 w-11 items-center justify-center rounded-full border border-border bg-surface-3 text-muted-foreground animate-[breathe_3s_ease-in-out_infinite]">
        {icon ?? <Inbox className="h-5 w-5" />}
      </div>
      <p className="text-sm font-medium text-foreground">{title}</p>
      {description ? (
        <p className="mt-1 max-w-md text-xs leading-relaxed text-muted-foreground">{description}</p>
      ) : null}
      {action ? <div className="mt-4">{action}</div> : null}
    </div>
  );
}
