"use client";

import type { LucideIcon } from "lucide-react";
import { ArrowRight, AlertCircle, RefreshCw } from "lucide-react";
import Link from "next/link";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { MotionCard } from "@/components/ui/motion-card";
import { EmptyState } from "@/components/sci-fi";

/**
 * Dashboard 面板统一外壳(QF-P1-1)。
 *
 * 职责:为 8+ 控制台面板提供统一的卡片包装 + 标题/图标 + "查看全部"链接 +
 * 数据来源标记 + 最后更新时间 + loading/error/empty 三态处理。
 *
 * 设计原则:
 * - 单一职责:只管包装与状态展示,不关心具体数据内容(由 children 渲染)
 * - 容错隔离:单个面板的 loading/error 不影响其他面板(各面板独立 useStaticRefresh)
 * - 可追溯:每个面板显示"数据来源 API"+"最后更新时间",满足"数据可追溯有迹可循"
 * - 无mock:loading 显示骨架,error 显示重试按钮,empty 显示空提示,绝不显示假数据
 */
export interface DashboardCardShellProps {
  /** 面板标题。 */
  title: string;
  /** 标题图标(lucide)。 */
  icon: LucideIcon;
  /** 数据来源标记(如 "GET /api/v1/ai/decisions")。 */
  source: string;
  /** 最后更新时间(null 表示尚未加载)。 */
  lastUpdated: Date | null;
  /** 是否加载中(显示骨架)。 */
  loading: boolean;
  /** 加载错误(null 表示无错误)。 */
  error: Error | null;
  /** 手动刷新回调。 */
  onRefresh: () => void;
  /** "查看全部"链接(可选,不传则不显示)。 */
  viewAllHref?: string;
  /** 是否为空数据(显示空提示)。 */
  empty?: boolean;
  /** 空数据提示文案。 */
  emptyText?: string;
  /** 卡片高度(默认 auto;可传固定高度让网格对齐)。 */
  className?: string;
  /** QF-P2-2:stagger 序列索引(0-based),用于错开进入动画;不传则无进入动画。 */
  motionIndex?: number;
  /** QF-P2-2:是否启用悬停动画(默认 true)。 */
  hoverable?: boolean;
  /** 实际内容(数据列表/图表等)。 */
  children?: React.ReactNode;
}

export function DashboardCardShell({
  title,
  icon: Icon,
  source,
  lastUpdated,
  loading,
  error,
  onRefresh,
  viewAllHref,
  empty = false,
  emptyText = "暂无数据",
  className,
  motionIndex,
  hoverable = true,
  children,
}: DashboardCardShellProps) {
  // QF-P2-2:motionIndex 传入时使用 MotionCard(带进入动画 + 悬停阴影增强)
  const CardComp =
    motionIndex !== undefined
      ? ({ ...props }: React.HTMLAttributes<HTMLDivElement>) => (
          <MotionCard
            index={motionIndex}
            hoverable={hoverable}
            {...(props as object)}
          />
        )
      : Card;

  return (
    <CardComp
      className={
        "flex flex-col overflow-hidden border-border/70 bg-card/80 " +
        (className ?? "")
      }
    >
      <CardHeader className="flex flex-row items-center justify-between gap-2 border-b border-border/50 p-3.5 pb-2.5">
        <CardTitle className="flex min-w-0 items-center gap-2 text-sm font-semibold tracking-tight">
          <Icon className="h-4 w-4 shrink-0 text-primary" />
          <span className="truncate">{title}</span>
        </CardTitle>
        <div className="flex shrink-0 items-center gap-1">
          <Button
            variant="ghost"
            size="sm"
            className="h-7 w-7 p-0"
            onClick={onRefresh}
            disabled={loading}
            title="刷新"
          >
            <RefreshCw
              className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`}
            />
          </Button>
          {viewAllHref && (
            <Button variant="ghost" size="sm" className="h-7 px-2" asChild>
              <Link href={viewAllHref}>
                查看全部
                <ArrowRight className="h-3 w-3" />
              </Link>
            </Button>
          )}
        </div>
      </CardHeader>

      {/* 数据来源 + 最后更新时间(可追溯标记) */}
      {/* solo-020 BB-7(2026-07-27):text-[11px]→text-[11px] 提升 8 卡 footer 可读性 */}
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 px-3.5 pb-1.5 pt-2 text-[11px] text-muted-foreground">
        <Badge variant="outline" className="font-mono text-[11px] font-normal">
          {source}
        </Badge>
        <span className="inline-flex items-center gap-1.5">
          <span className={`h-1.5 w-1.5 rounded-full ${lastUpdated ? "bg-success status-dot-pulse" : "bg-muted-foreground/50"}`} />
          {lastUpdated
            ? ` ${lastUpdated.toLocaleTimeString("zh-CN", { hour12: false })}`
            : " —"}
        </span>
      </div>

      <CardContent className="flex-1 p-3.5 pt-1.5">
        {/* loading 态:首次加载显示骨架 */}
        {loading && !children ? (
          <div className="space-y-2.5 py-1" aria-busy="true">
            {[0, 1, 2].map((i) => (
              <div
                key={i}
                className="skeleton-shimmer h-8 rounded-md"
                style={{ animationDelay: `${i * 120}ms` }}
              />
            ))}
          </div>
        ) : error ? (
          /* error 态:显示错误 + 重试按钮(绝不静默吞错) */
          <div className="flex flex-col items-center gap-2 py-6 text-center">
            <AlertCircle className="h-5 w-5 text-danger" />
            <span className="text-xs text-muted-foreground">
              加载失败:{error.message}
            </span>
            <Button variant="outline" size="sm" className="h-7" onClick={onRefresh}>
              <RefreshCw className="h-3 w-3" />
              重试
            </Button>
          </div>
        ) : empty ? (
          /* empty 态:统一 EmptyState(呼吸图标,人性化) */
          <EmptyState compact title={emptyText} />
        ) : (
          /* 正常态:渲染实际内容 */
          children
        )}
      </CardContent>
    </CardComp>
  );
}
