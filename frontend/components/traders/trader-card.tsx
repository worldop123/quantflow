"use client";

import * as React from "react";
import Link from "next/link";
import { Bot } from "lucide-react";

import { Card, CardContent } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { StatusBadge } from "@/components/dashboard/status-badge";
import { formatPnL, formatPercent, pnlColorClass } from "@/lib/format";
import { cn } from "@/lib/utils";
import type { Trader } from "@/lib/api";

const TRADE_TYPE_LABEL: Record<Trader["trade_type"], string> = {
  spot: "现货",
  futures: "合约",
  options: "期权",
};

/** 迷你折线图(纯 SVG,无依赖)。 */
function Sparkline({
  data,
  positive,
}: {
  data: number[];
  positive: boolean;
}) {
  const gradientId = React.useId();
  const w = 96;
  const h = 28;
  if (!data || data.length < 2) {
    return <div className="h-7 w-24 rounded-sm bg-muted/40" />;
  }
  const min = Math.min(...data);
  const max = Math.max(...data);
  const range = max - min || 1;
  const step = w / (data.length - 1);
  const points = data
    .map((v, i) => `${(i * step).toFixed(2)},${(h - ((v - min) / range) * h).toFixed(2)}`)
    .join(" ");
  const color = positive ? "hsl(var(--success))" : "hsl(var(--danger))";
  return (
    <svg width={w} height={h} className="overflow-visible">
      <defs>
        <linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopColor={color} stopOpacity="0.28" />
          <stop offset="100%" stopColor={color} stopOpacity="0" />
        </linearGradient>
      </defs>
      <polyline
        points={`0,${h} ${points} ${w},${h}`}
        fill={`url(#${gradientId})`}
        stroke="none"
      />
      <polyline
        points={points}
        fill="none"
        stroke={color}
        strokeWidth={1.5}
        strokeLinejoin="round"
        strokeLinecap="round"
      />
    </svg>
  );
}

export interface TraderCardProps {
  trader: Trader;
  /** 盈亏历史序列(用于迷你图),可选。 */
  pnlHistory?: number[];
  className?: string;
}

/** 交易员概览卡片(紧凑型,用于概览页/网格展示)。 */
export function TraderCard({ trader, pnlHistory, className }: TraderCardProps) {
  const pnl = trader.pnl_usd ?? 0;
  const pnlPct = trader.pnl_pct ?? 0;
  const positive = pnl >= 0;
  const history =
    pnlHistory && pnlHistory.length >= 2
      ? pnlHistory
      : positive
        ? [0, 0.3, 0.2, 0.6, 0.5, 0.9, 1]
        : [1, 0.7, 0.8, 0.5, 0.6, 0.3, 0.2];

  return (
    <Link href="/traders" className="block group">
      <Card
        className={cn(
          "transition-colors hover:border-primary/50 hover:bg-accent/30",
          className,
        )}
      >
        <CardContent className="p-3.5">
          <div className="flex items-start justify-between gap-2">
            <div className="flex min-w-0 items-center gap-2">
              <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md bg-primary/10 text-primary">
                <Bot className="h-3.5 w-3.5" />
              </span>
              <div className="min-w-0">
                <div className="truncate text-sm font-medium text-foreground">
                  {trader.name}
                </div>
                <div className="flex items-center gap-1 text-[11px] text-muted-foreground">
                  <span>{trader.exchange}</span>
                  <span className="text-border">·</span>
                  <span>{TRADE_TYPE_LABEL[trader.trade_type]}</span>
                </div>
              </div>
            </div>
            <StatusBadge status={trader.status} />
          </div>

          <div className="mt-3 flex items-end justify-between gap-2">
            <div className="space-y-0.5">
              <div className="text-[11px] uppercase tracking-wide text-muted-foreground">
                累计盈亏
              </div>
              <div
                className={cn(
                  "font-mono text-base font-semibold tabular-nums",
                  pnlColorClass(pnl),
                )}
              >
                {formatPnL(pnl)}
                <span className="ml-1 text-[11px]">USD</span>
              </div>
              <div
                className={cn(
                  "text-[11px] font-mono tabular-nums",
                  pnlColorClass(pnl),
                )}
              >
                {formatPercent(pnlPct, 2, true)}
              </div>
            </div>
            <Sparkline data={history} positive={positive} />
          </div>

          <div className="mt-3 flex items-center justify-between border-t border-border/60 pt-2.5 text-[11px] text-muted-foreground">
            <span className="font-mono tabular-nums">
              ${trader.capital_usd.toLocaleString("en-US")} 资金
            </span>
            <Badge variant="outline" className="font-mono font-normal">
              {trader.symbols[0] ?? "—"}
              {trader.symbols.length > 1 && ` +${trader.symbols.length - 1}`}
            </Badge>
          </div>
        </CardContent>
      </Card>
    </Link>
  );
}
