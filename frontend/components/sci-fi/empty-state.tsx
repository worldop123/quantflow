"use client";

/**
 * EmptyState — 统一空状态 (frontend-refactor R-1)
 *
 * 全站空状态规范:图标(呼吸) + 标题 + 描述 + 可选操作。
 * 替代各页散乱的 "暂无数据" 裸文本,保证一致的人性化体验。
 */

import * as React from "react";
import type { LucideIcon } from "lucide-react";
import { Inbox } from "lucide-react";

import { cn } from "@/lib/utils";

export interface EmptyStateProps {
  icon?: LucideIcon;
  title: string;
  description?: string;
  /** 可选操作(按钮/链接) */
  action?: React.ReactNode;
  /** 紧凑模式(表格内嵌,减少留白) */
  compact?: boolean;
  className?: string;
}

export function EmptyState({
  icon: Icon = Inbox,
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
        compact ? "gap-2 py-6" : "gap-3 py-12",
        className,
      )}
    >
      <span
        className={cn(
          "flex items-center justify-center rounded-full border border-border/60 bg-muted/30 text-muted-foreground",
          compact ? "h-10 w-10" : "h-14 w-14",
          "motion-safe:animate-[breathe_3s_ease-in-out_infinite]",
        )}
      >
        <Icon className={compact ? "h-4 w-4" : "h-6 w-6"} />
      </span>
      <div className="space-y-1">
        <p className={cn("font-medium text-foreground", compact ? "text-sm" : "text-base")}>
          {title}
        </p>
        {description ? (
          <p className="mx-auto max-w-sm text-xs text-muted-foreground sm:text-sm">
            {description}
          </p>
        ) : null}
      </div>
      {action ? <div className="mt-1">{action}</div> : null}
    </div>
  );
}
