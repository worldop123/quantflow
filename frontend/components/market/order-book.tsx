"use client";

import { useMemo } from "react";

import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { cn } from "@/lib/utils";
import { formatPrice, formatCompact } from "@/lib/format";

export interface PriceLevel {
  price: number;
  amount: number;
}

interface OrderBookProps {
  bids: PriceLevel[];
  asks: PriceLevel[];
  lastPrice?: number | null;
  symbol?: string;
  maxLevels?: number;
}

/**
 * OrderBook 盘口组件(QF-2026-07-26 溢出修复)
 * ------------------------------------------------------------
 * 修复要点:
 * 1. 外层 Card 加 `overflow-hidden` 防止内容溢出卡片边界
 * 2. asks/bids 列表加 `overflow-y-auto` + `min-h-0`,容器高度不足时竖向滚动而非溢出
 * 3. 价格用 `formatPrice` 智能精度(SHIB/PEPE 不再显示 0.00)
 * 4. 数量用 `formatCompact` 紧凑表示(1.2K / 3.4M),防止大额数字撑爆列宽
 * 5. 每行 span 加 `min-w-0 truncate`,极端长数字也截断而非换行/溢出
 */
export function OrderBook({
  bids,
  asks,
  lastPrice,
  symbol,
  maxLevels = 11,
}: OrderBookProps) {
  // asks:价格升序取前 N,展示时反转(最低卖盘靠近中间价)
  const askLevels = useMemo(
    () =>
      [...asks]
        .sort((a, b) => a.price - b.price)
        .slice(0, maxLevels)
        .reverse(),
    [asks, maxLevels],
  );
  const bidLevels = useMemo(
    () => [...bids].sort((a, b) => b.price - a.price).slice(0, maxLevels),
    [bids, maxLevels],
  );

  const maxSize = useMemo(() => {
    const all = [...askLevels, ...bidLevels];
    return Math.max(...all.map((l) => l.amount), 1);
  }, [askLevels, bidLevels]);

  const bestAsk = askLevels[0]?.price;
  const bestBid = bidLevels[0]?.price;
  const spread = bestAsk && bestBid ? bestAsk - bestBid : null;
  const midUp = lastPrice ? lastPrice > 0 : false;

  return (
    <Card className="flex h-full flex-col overflow-hidden">
      <CardHeader className="shrink-0 p-3 pb-2">
        <CardTitle className="truncate text-xs">
          盘口{symbol ? ` · ${symbol}` : ""}
        </CardTitle>
      </CardHeader>
      <CardContent className="flex min-h-0 flex-1 flex-col p-0">
        {/* 表头 */}
        <div className="flex shrink-0 items-center justify-between px-3 py-1 text-[11px] font-medium uppercase tracking-wide text-muted-foreground/70">
          <span>价格</span>
          <span>数量</span>
        </div>

        {/* 卖盘(可滚动,容器矮时不再溢出) */}
        <div className="flex min-h-0 flex-1 flex-col-reverse overflow-y-auto">
          {askLevels.map((l, i) => (
            <BookRow
              key={`ask-${i}-${l.price}`}
              level={l}
              side="ask"
              maxSize={maxSize}
            />
          ))}
        </div>

        {/* 中间价 */}
        <div className="flex shrink-0 items-center justify-between gap-2 border-y border-border px-3 py-1.5">
          <span
            className={cn(
              "min-w-0 truncate font-mono text-sm font-semibold tabular-nums",
              midUp ? "text-success" : "text-danger",
            )}
            title={lastPrice != null ? String(lastPrice) : undefined}
          >
            {lastPrice != null ? formatPrice(lastPrice) : "—"}
          </span>
          <span className="shrink-0 text-[11px] text-muted-foreground">
            {spread ? `价差 ${formatPrice(spread)}` : ""}
          </span>
        </div>

        {/* 买盘 */}
        <div className="flex min-h-0 flex-1 flex-col overflow-y-auto">
          {bidLevels.map((l, i) => (
            <BookRow
              key={`bid-${i}-${l.price}`}
              level={l}
              side="bid"
              maxSize={maxSize}
            />
          ))}
        </div>
      </CardContent>
    </Card>
  );
}

function BookRow({
  level,
  side,
  maxSize,
}: {
  level: PriceLevel;
  side: "ask" | "bid";
  maxSize: number;
}) {
  const pct = Math.min((level.amount / maxSize) * 100, 100);
  const isAsk = side === "ask";
  return (
    <div className="relative flex items-center justify-between gap-2 px-3 py-[3px]">
      {/* 深度背景条 */}
      <div
        className={cn(
          "absolute inset-y-0 right-0",
          isAsk ? "bg-danger/10" : "bg-success/10",
        )}
        style={{ width: `${pct}%` }}
      />
      {/* 价格(智能精度,SHIB/PEPE 也能正确显示) */}
      <span
        className={cn(
          "relative min-w-0 truncate font-mono text-xs tabular-nums",
          isAsk ? "text-danger" : "text-success",
        )}
        title={String(level.price)}
      >
        {formatPrice(level.price)}
      </span>
      {/* 数量(紧凑格式,大额数字不撑列宽) */}
      <span
        className="relative min-w-0 truncate text-right font-mono text-xs tabular-nums text-muted-foreground"
        title={level.amount.toLocaleString("en-US", { maximumFractionDigits: 8 })}
      >
        {formatCompact(level.amount)}
      </span>
    </div>
  );
}
