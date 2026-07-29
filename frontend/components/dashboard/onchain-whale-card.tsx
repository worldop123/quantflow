"use client";

import { Waves } from "lucide-react";

import { onchainApi, type WhaleTransferItem } from "@/lib/api";
import { useStaticRefresh } from "@/lib/use-static-refresh";
import { Badge } from "@/components/ui/badge";
import { DashboardCardShell } from "./dashboard-card-shell";
import { formatPrice, pnlColorClass } from "@/lib/format";

/**
 * 链上鲸鱼转账面板(QF-P1-1):展示最近 5 条鲸鱼转账记录。
 *
 * 数据源:GET /api/v1/onchain/whales?limit=5
 * 刷新:60s
 * 数据来源:OnChainPoller 周期拉取 web3 链上指标 + 鲸鱼转账
 */
export function OnchainWhaleCard({ intervalSec = 60 }: { intervalSec?: number }) {
  const { data, loading, error, refresh, lastUpdated } = useStaticRefresh<
    WhaleTransferItem[]
  >(
    async () => (await onchainApi.listWhales({ limit: 5 }))?.items ?? [],
    { intervalSec, immediate: true },
  );

  const whales = data ?? [];

  return (
    <DashboardCardShell
      title="链上鲸鱼转账(最近 5 条)"
      icon={Waves}
      source="GET /api/v1/onchain/whales"
      lastUpdated={lastUpdated}
      loading={loading && whales.length === 0}
      error={error}
      onRefresh={refresh}
      viewAllHref="/onchain"
      empty={whales.length === 0}
      emptyText="暂无鲸鱼转账记录"
    >
      <ul className="space-y-2">
        {whales.map((w) => (
          <li
            key={w.id}
            className="rounded-md border border-border/60 bg-card/40 p-2.5 text-xs transition-all duration-150 hover:border-border hover:bg-accent/40"
          >
            <div className="mb-1 flex items-center justify-between gap-2">
              <div className="flex items-center gap-1">
                <Badge variant="outline" className="text-[11px] font-normal">
                  {w.chain}
                </Badge>
                <span className="font-mono font-medium text-foreground">
                  {w.symbol}
                </span>
              </div>
              <span
                className={`font-mono font-medium tabular-nums ${pnlColorClass(
                  w.value_usd,
                )}`}
              >
                ${formatPrice(Math.abs(w.value_usd), 0)}
              </span>
            </div>
            <div className="flex items-center justify-between text-[11px] text-muted-foreground/70">
              <span className="font-mono">
                {w.from_addr
                  ? `${w.from_addr.slice(0, 6)}…${w.from_addr.slice(-4)}`
                  : "—"}
                →
                {w.to_addr
                  ? `${w.to_addr.slice(0, 6)}…${w.to_addr.slice(-4)}`
                  : "—"}
              </span>
              <span>
                {new Date(w.timestamp).toLocaleString("zh-CN", {
                  hour12: false,
                  month: "2-digit",
                  day: "2-digit",
                  hour: "2-digit",
                  minute: "2-digit",
                })}
              </span>
            </div>
          </li>
        ))}
      </ul>
    </DashboardCardShell>
  );
}
