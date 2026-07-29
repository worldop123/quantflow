"use client";

/**
 * TickerTape — 无缝滚动行情条 (frontend-refactor R-1)
 *
 * 交易终端标志性元素:顶部横向无缝滚动的实时行情。
 * - 双份内容 + CSS translateX 动画实现无缝循环
 * - 涨跌自动着色,价格变化闪烁
 * - hover 暂停;reduced-motion 时退化为静态横向滚动条
 */

import * as React from "react";

import { cn } from "@/lib/utils";
import { formatPrice, formatPercent } from "@/lib/format";

export interface TickerItem {
  symbol: string;
  price: number | null;
  /** 24h 涨跌幅(%) */
  changePct?: number | null;
}

export interface TickerTapeProps {
  items: TickerItem[];
  /** 滚动一轮时长 s(默认 40,越大越慢) */
  duration?: number;
  className?: string;
}

export function TickerTape({ items, duration = 40, className }: TickerTapeProps) {
  if (items.length === 0) return null;

  const renderRow = (keyPrefix: string) => (
    <div className="flex shrink-0 items-center" aria-hidden={keyPrefix === "b"}>
      {items.map((it, i) => {
        const pct = it.changePct ?? null;
        const tone =
          pct === null
            ? "text-muted-foreground"
            : pct > 0
              ? "text-success"
              : pct < 0
                ? "text-danger"
                : "text-muted-foreground";
        return (
          <span
            key={`${keyPrefix}-${it.symbol}-${i}`}
            className="mx-4 inline-flex items-baseline gap-1.5 whitespace-nowrap font-mono text-xs tabular-nums"
          >
            <span className="font-medium text-foreground/90">{it.symbol}</span>
            <span className="text-foreground">{formatPrice(it.price)}</span>
            {pct !== null ? (
              <span className={tone}>{formatPercent(pct, 2, true)}</span>
            ) : null}
          </span>
        );
      })}
    </div>
  );

  return (
    <div
      className={cn(
        "group relative overflow-hidden border-y border-border/60 bg-card/50",
        className,
      )}
      style={{ width: "100%", maxWidth: "100%" }}
    >
      <div
        className="flex w-max py-1.5 motion-safe:animate-[ticker-scroll_var(--ticker-dur)_linear_infinite] group-hover:[animation-play-state:paused]"
        style={{ ["--ticker-dur" as string]: `${duration}s`, width: "auto", maxWidth: "none" }}
      >
        {renderRow("a")}
        {renderRow("b")}
      </div>
      {/* 两侧渐隐遮罩,提升精致感 */}
      <div className="pointer-events-none absolute inset-y-0 left-0 w-8 bg-gradient-to-r from-background to-transparent" />
      <div className="pointer-events-none absolute inset-y-0 right-0 w-8 bg-gradient-to-l from-background to-transparent" />
    </div>
  );
}
