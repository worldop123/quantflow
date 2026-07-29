"use client";

import { BrainCircuit } from "lucide-react";

import { aiApi, type DecisionRead } from "@/lib/api";
import { useStaticRefresh } from "@/lib/use-static-refresh";
import { Badge } from "@/components/ui/badge";
import { DashboardCardShell } from "./dashboard-card-shell";

/**
 * AI 决策面板(QF-P1-1):展示最近 5 条 AI 多智能体决策。
 *
 * 数据源:GET /api/v1/ai/decisions?limit=5
 * 刷新:30s(规划要求 WS 推送,但当前用静态刷新兜底;WS 推送待 QF-P2-1)
 */
export function AiDecisionCard({ intervalSec = 30 }: { intervalSec?: number }) {
  const { data, loading, error, refresh, lastUpdated } = useStaticRefresh<
    DecisionRead[]
  >(async () => (await aiApi.listDecisions({ limit: 5 })) ?? [], {
    intervalSec,
    immediate: true,
  });

  const decisions = data ?? [];

  return (
    <DashboardCardShell
      title="AI 决策(最近 5 条)"
      icon={BrainCircuit}
      source="GET /api/v1/ai/decisions"
      lastUpdated={lastUpdated}
      loading={loading && decisions.length === 0}
      error={error}
      onRefresh={refresh}
      viewAllHref="/ai"
      empty={decisions.length === 0}
      emptyText="暂无 AI 决策记录"
    >
      <ul className="space-y-2">
        {decisions.map((d) => (
          <li
            key={d.id}
            className="rounded-md border border-border/60 bg-card/40 p-2.5 text-xs transition-all duration-150 hover:border-border hover:bg-accent/40"
          >
            <div className="mb-1 flex items-center justify-between gap-2">
              <span className="font-mono font-medium text-foreground">
                {d.symbol ?? "—"}
              </span>
              <div className="flex items-center gap-1">
                {d.rating && (
                  <Badge variant="outline" className="text-[11px] font-normal">
                    {d.rating}
                  </Badge>
                )}
                {d.signal && (
                  <Badge
                    variant={d.signal === "BUY" ? "default" : "secondary"}
                    className="text-[11px]"
                  >
                    {d.signal}
                  </Badge>
                )}
              </div>
            </div>
            <p className="line-clamp-2 text-muted-foreground">
              {d.executive_summary ?? "无摘要"}
            </p>
            <div className="mt-1 flex items-center justify-between text-[11px] text-muted-foreground/70">
              <span className="font-mono">{d.model}</span>
              <span>
                {new Date(d.timestamp).toLocaleString("zh-CN", {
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
