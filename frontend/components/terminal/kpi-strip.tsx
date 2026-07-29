"use client";

import { type ReactNode } from "react";

import { cn } from "@/lib/utils";

/**
 * KpiStrip — 一体式指标带(设计系统 v2)
 *
 * 根因治理:旧设计每项 KPI 一张独立卡片 → 满屏卡片堆叠。
 * 新设计:一条连续指标带,项间竖分割线,信息密度高且整齐。
 * 移动端:2 列网格(短带)或横滑(长带),不堆叠卡片。
 */

export interface KpiItem {
  /** 指标标签(12px 次要文字) */
  label: string;
  /** 主值(大数字,font-mono) */
  value: ReactNode;
  /** 辅助文本(如 +2.3% / 较昨日) */
  hint?: ReactNode;
  /** 趋势着色 */
  tone?: "up" | "down" | "neutral";
  /** 右侧 sparkline 等附加视觉 */
  visual?: ReactNode;
}

export interface KpiStripProps {
  items: KpiItem[];
  className?: string;
}

const toneText: Record<NonNullable<KpiItem["tone"]>, string> = {
  up: "text-success",
  down: "text-danger",
  neutral: "text-foreground",
};

export function KpiStrip({ items, className }: KpiStripProps) {
  return (
    <div
      className={cn(
        "mb-4 grid grid-cols-1 gap-2 sm:mb-6 sm:grid-cols-2 sm:gap-3 lg:grid-cols-[repeat(auto-fit,minmax(160px,1fr))]",
        className,
      )}
      role="group"
      aria-label="关键指标"
    >
      {items.map((item, i) => (
        <div
          key={i}
          className={cn(
            "flex min-w-0 items-center justify-between gap-2 rounded-lg border border-border bg-surface-2 px-3 py-2.5 sm:px-4 sm:py-3",
          )}
        >
          <div className="min-w-0">
            <div className="truncate text-[11px] text-muted-foreground sm:text-xs">{item.label}</div>
            <div
              className={cn(
                "mt-0.5 truncate font-mono text-base font-semibold tabular-nums sm:text-lg lg:text-xl",
                toneText[item.tone ?? "neutral"],
              )}
            >
              {item.value}
            </div>
            {item.hint ? (
              <div className="mt-0.5 truncate text-[10px] text-muted-foreground sm:text-xs">{item.hint}</div>
            ) : null}
          </div>
          {item.visual ? <div className="shrink-0">{item.visual}</div> : null}
        </div>
      ))}
    </div>
  );
}
