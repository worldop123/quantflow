"use client";

import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ScrollArea } from "@/components/ui/scroll-area";
import { cn } from "@/lib/utils";
import { formatPrice, formatTime } from "@/lib/format";

export interface Trade {
  id?: string | number;
  time: number; // 秒级时间戳
  price: number;
  amount: number;
  side: "buy" | "sell";
}

interface TradesFeedProps {
  trades: Trade[];
  symbol?: string;
}

export function TradesFeed({ trades, symbol }: TradesFeedProps) {
  return (
    <Card className="flex h-full flex-col">
      <CardHeader className="p-3 pb-2">
        <CardTitle className="text-xs">
          最新成交{symbol ? ` · ${symbol}` : ""}
        </CardTitle>
      </CardHeader>
      <CardContent className="flex flex-1 flex-col p-0">
        <div className="flex items-center justify-between px-3 py-1 text-[11px] font-medium uppercase tracking-wide text-muted-foreground/70">
          <span>时间</span>
          <span>价格 / 数量</span>
        </div>
        <ScrollArea className="flex-1">
          <div className="flex flex-col">
            {trades.length === 0 ? (
              <div className="px-3 py-6 text-center text-xs text-muted-foreground">
                暂无成交
              </div>
            ) : (
              trades.map((t, i) => {
                const isBuy = t.side === "buy";
                return (
                  <div
                    key={t.id ?? `${t.time}-${i}`}
                    className="flex items-center justify-between px-3 py-[3px] hover:bg-accent/30"
                  >
                    <span className="font-mono text-[11px] tabular-nums text-muted-foreground">
                      {formatTime(t.time * 1000)}
                    </span>
                    <div className="flex items-center gap-3">
                      <span
                        className={cn(
                          "font-mono text-xs tabular-nums",
                          isBuy ? "text-success" : "text-danger",
                        )}
                      >
                        {formatPrice(t.price)}
                      </span>
                      <span className="w-16 text-right font-mono text-xs tabular-nums text-muted-foreground">
                        {t.amount.toLocaleString("en-US", {
                          minimumFractionDigits: 0,
                          maximumFractionDigits: 4,
                        })}
                      </span>
                    </div>
                  </div>
                );
              })
            )}
          </div>
        </ScrollArea>
      </CardContent>
    </Card>
  );
}
