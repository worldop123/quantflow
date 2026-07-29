"use client";

import { Coins } from "lucide-react";

import { tokenApi, type TokenUsageResponse } from "@/lib/api";
import { useStaticRefresh } from "@/lib/use-static-refresh";
import { Badge } from "@/components/ui/badge";
import { DashboardCardShell } from "./dashboard-card-shell";
import { formatPrice } from "@/lib/format";

/**
 * Token 今日消耗面板(QF-P1-1):展示今日 LLM Token 用量总览。
 *
 * 数据源:GET /api/v1/tokens/usage
 * 刷新:60s
 */
export function TokenUsageCard({ intervalSec = 60 }: { intervalSec?: number }) {
  const { data, loading, error, refresh, lastUpdated } = useStaticRefresh<TokenUsageResponse>(
    async () => await tokenApi.getUsage(),
    { intervalSec, immediate: true },
  );

  const usage = data;

  return (
    <DashboardCardShell
      title="Token 今日消耗"
      icon={Coins}
      source="GET /api/v1/tokens/usage"
      lastUpdated={lastUpdated}
      loading={loading && !usage}
      error={error}
      onRefresh={refresh}
      viewAllHref="/tokens"
      empty={!usage}
      emptyText="暂无 Token 用量数据"
    >
      <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
        <div className="rounded-md border border-border/60 bg-card/40 p-2.5">
          <div className="text-[11px] text-muted-foreground">总 Token</div>
          <div className="font-mono text-base font-semibold tabular-nums">
            {(usage?.total_tokens ?? 0).toLocaleString()}
          </div>
        </div>
        <div className="rounded-md border border-border/60 bg-card/40 p-2.5">
          <div className="text-[11px] text-muted-foreground">总调用</div>
          <div className="font-mono text-base font-semibold tabular-nums">
            {(usage?.total_calls ?? 0).toLocaleString()}
          </div>
        </div>
        <div className="rounded-md border border-border/60 bg-card/40 p-2.5">
          <div className="text-[11px] text-muted-foreground">总费用(USD)</div>
          <div className="font-mono text-base font-semibold tabular-nums">
            ${formatPrice(usage?.total_cost_usd ?? 0, 4)}
          </div>
        </div>
        <div className="rounded-md border border-border/60 bg-card/40 p-2.5">
          <div className="text-[11px] text-muted-foreground">成功率</div>
          <div className="font-mono text-base font-semibold tabular-nums">
            {((usage?.success_rate ?? 0) * 100).toFixed(1)}%
          </div>
        </div>
      </div>

      {/* 各模型明细 Top 3 */}
      {usage?.by_model && usage.by_model.length > 0 && (
        <div className="mt-3">
          <div className="mb-1 text-[11px] text-muted-foreground">
            模型明细(Top 3)
          </div>
          <div className="flex flex-wrap gap-1">
            {usage.by_model.slice(0, 3).map((m, i) => (
              <Badge
                key={`${m.model}-${i}`}
                variant="outline"
                className="text-[11px] font-normal"
              >
                {m.model}: {(m.calls ?? 0).toLocaleString()} 次
              </Badge>
            ))}
          </div>
        </div>
      )}

      {/* 限流告警 */}
      {(usage?.rate_limited ?? 0) > 0 && (
        <div className="mt-2 rounded-md bg-warning/10 p-2 text-[11px] text-warning">
          ⚠ 今日触发限流 {(usage?.rate_limited ?? 0).toLocaleString()} 次
        </div>
      )}
    </DashboardCardShell>
  );
}
