"use client";

import { Radar } from "lucide-react";

import { scannerApi, type OpportunityItem } from "@/lib/api";
import { useStaticRefresh } from "@/lib/use-static-refresh";
import { Badge } from "@/components/ui/badge";
import { DashboardCardShell } from "./dashboard-card-shell";
import { formatPercent } from "@/lib/format";

/**
 * 机会扫描面板(QF-P1-1):展示 Top 5 机会信号。
 *
 * 数据源:GET /api/v1/scanner/opportunities?page_size=5
 * 刷新:30s
 */
export function ScannerCard({ intervalSec = 30 }: { intervalSec?: number }) {
  const { data, loading, error, refresh, lastUpdated } = useStaticRefresh<
    OpportunityItem[]
  >(
    async () =>
      (await scannerApi.opportunities({ page: 1, page_size: 5 }))?.items ?? [],
    { intervalSec, immediate: true },
  );

  const opportunities = data ?? [];

  return (
    <DashboardCardShell
      title="机会扫描(Top 5)"
      icon={Radar}
      source="GET /api/v1/scanner/opportunities"
      lastUpdated={lastUpdated}
      loading={loading && opportunities.length === 0}
      error={error}
      onRefresh={refresh}
      viewAllHref="/scanner"
      empty={opportunities.length === 0}
      emptyText="暂无机会信号"
    >
      <ul className="space-y-2">
        {opportunities.map((o) => (
          <li
            key={o.id}
            className="rounded-md border border-border/60 bg-card/40 p-2.5 text-xs transition-all duration-150 hover:border-border hover:bg-accent/40"
          >
            <div className="mb-1 flex items-center justify-between gap-2">
              <span className="font-mono font-medium text-foreground">
                {o.symbol}
              </span>
              <div className="flex items-center gap-1">
                <Badge
                  variant={o.side === "BUY" ? "default" : "secondary"}
                  className="text-[11px]"
                >
                  {o.side}
                </Badge>
                <Badge variant="outline" className="text-[11px] font-normal">
                  {o.signal_type}
                </Badge>
              </div>
            </div>
            <div className="flex items-center justify-between text-muted-foreground">
              <span>
                评分:
                <span className="ml-1 font-mono font-medium text-foreground">
                  {o.score.toFixed(2)}
                </span>
              </span>
              <span>
                置信度:
                <span className="ml-1 font-mono font-medium text-foreground">
                  {formatPercent(o.confidence * 100, 1)}
                </span>
              </span>
            </div>
            {o.exchange && (
              <div className="mt-1 text-[11px] text-muted-foreground/70">
                {o.exchange} ·{" "}
                {new Date(o.created_at).toLocaleString("zh-CN", {
                  hour12: false,
                  month: "2-digit",
                  day: "2-digit",
                  hour: "2-digit",
                  minute: "2-digit",
                })}
              </div>
            )}
          </li>
        ))}
      </ul>
    </DashboardCardShell>
  );
}
