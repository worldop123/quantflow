"use client";

/**
 * 实时决策日志流(solo-013 / S-7)。
 *
 * 展示 DeepSeek 多智能体决策的实时流:
 * - 时间戳 + 交易员名 + 交易对 + 信号(BUY/SELL/HOLD)+ 模型 + 置信度 + 摘要
 * - WS 推送 ai.decision 事件即时插入到流顶部(由父组件从 monitor:{tid} 频道分发)
 * - 静态 30s 兜底拉取历史决策(WS 不通时仍有数据流)
 * - 最多保留 50 条(防止无限增长导致 DOM 卡顿)
 * - 点击单条可展开查看完整 reason(DeepSeek thinking_mode 输出)
 *
 * 数据源:
 * - 静态:GET /api/v1/ai/decisions?limit=30(租户隔离)
 * - 实时:WS 频道 monitor:{tid} 的 ai.decision 事件(由父组件经 props.event 注入)
 *
 * 刷新策略:
 * - 静态 30s 兜底 + WS 事件即时插入(无延迟)
 * - 流式追加,不重置已加载条目(避免闪烁)
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  BrainCircuit,
  RefreshCw,
  Loader2,
  AlertCircle,
  ChevronDown,
  ChevronRight,
  Sparkles,
} from "lucide-react";

import { aiApi, type DecisionRead } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { DashboardCardShell } from "@/components/dashboard/dashboard-card-shell";
import { useStaticRefresh } from "@/lib/use-static-refresh";
import { cn } from "@/lib/utils";
import { useTranslations } from "next-intl";

/** WS 推送的 ai.decision 事件(由父组件从 monitor:{tid} 频道分发)。 */
export interface DecisionStreamEvent {
  event_type: "ai.decision";
  timestamp: string;
  payload: {
    trader_id?: string;
    trader_name?: string;
    symbol?: string;
    signal?: string;
    side?: string;
    amount?: number;
    price?: number | null;
    confidence?: number;
    reason?: string;
    model?: string;
    exchange?: string;
    [key: string]: unknown;
  };
}

interface DecisionStreamProps {
  /** WS 推送的最新 ai.decision 事件,非空时插入流顶部。 */
  event?: DecisionStreamEvent | null;
}

/** 把 WS 事件转为决策条目(供统一渲染)。 */
function eventToDecision(ev: DecisionStreamEvent): DecisionRead {
  const p = ev.payload || {};
  return {
    id: `ws-${ev.timestamp}-${p.trader_id ?? ""}-${p.symbol ?? ""}`,
    timestamp: ev.timestamp,
    model: (p.model as string) ?? "unknown",
    symbol: (p.symbol as string) ?? null,
    rating: null,
    signal: (p.signal as string) ?? null,
    price_target: (p.price as number | null) ?? null,
    executive_summary: (p.reason as string) ?? "",
    decision_json: p as Record<string, unknown>,
  };
}

/** 信号 → Badge variant + 文案色。
 *  QF Badge 组件 variant 用语义色(success/danger/warning/...),非 Radix 默认的 destructive。 */
function signalMeta(signal: string | null | undefined): {
  variant: "default" | "secondary" | "outline" | "danger";
  label: string;
  className: string;
} {
  const s = (signal ?? "").toUpperCase();
  if (s === "BUY" || s === "LONG") {
    return { variant: "default", label: "BUY", className: "bg-success text-success-foreground" };
  }
  if (s === "SELL" || s === "SHORT") {
    return { variant: "danger", label: "SELL", className: "bg-danger text-danger-foreground" };
  }
  if (s === "HOLD") {
    return { variant: "secondary", label: "HOLD", className: "" };
  }
  return { variant: "outline", label: signal ?? "—", className: "" };
}

export function DecisionStream({ event }: DecisionStreamProps) {
  const t = useTranslations("monitor");

  // 静态拉取历史决策(30s 兜底)
  const { data, loading, error, refresh, lastUpdated } = useStaticRefresh<
    DecisionRead[]
  >(async () => (await aiApi.listDecisions({ limit: 30 })) ?? [], {
    intervalSec: 30,
    immediate: true,
  });

  // WS 实时事件合并到流顶部(去重 + 限制 50 条)
  const [wsQueue, setWsQueue] = useState<DecisionRead[]>([]);
  useEffect(() => {
    if (!event) return;
    const decision = eventToDecision(event);
    setWsQueue((prev) => {
      // 同 id 去重(避免 WS 重连重放导致重复)
      if (prev.some((d) => d.id === decision.id)) return prev;
      return [decision, ...prev].slice(0, 50);
    });
  }, [event]);

  // 静态数据与 WS 数据合并去重(WS 数据优先,静态数据按时间倒序兜底)
  const merged = useMemo(() => {
    const staticList = data ?? [];
    const wsIds = new Set(wsQueue.map((d) => d.id));
    // 静态数据中已有同 id 的剔除(WS 数据更新)
    const filtered = staticList.filter((d) => !wsIds.has(d.id));
    return [...wsQueue, ...filtered].slice(0, 50);
  }, [wsQueue, data]);

  // 展开的决策 id(查看完整 reason)
  const [expanded, setExpanded] = useState<string | null>(null);

  const isLoading = loading && merged.length === 0;
  const isEmpty = !loading && merged.length === 0;

  return (
    <DashboardCardShell
      title={t("decisionStream.title")}
      icon={BrainCircuit}
      source="GET /api/v1/ai/decisions + WS monitor:{tid}"
      lastUpdated={lastUpdated}
      loading={isLoading}
      error={error}
      onRefresh={refresh}
      empty={isEmpty}
      emptyText={t("decisionStream.empty")}
      motionIndex={1}
    >
      {/* WS 实时事件指示器 */}
      <div className="mb-2 flex items-center justify-between gap-2 text-[11px]">
        <span className="inline-flex items-center gap-1 text-muted-foreground">
          <Sparkles className="h-3 w-3 text-warning" />
          {t("decisionStream.liveHint", { count: wsQueue.length })}
        </span>
        {wsQueue.length > 0 && (
          <Button
            variant="ghost"
            size="sm"
            className="h-6 px-2 text-[11px]"
            onClick={() => setWsQueue([])}
          >
            {t("decisionStream.clearLive")}
          </Button>
        )}
      </div>

      <div className="max-h-[480px] overflow-y-auto scrollbar-thin space-y-1.5 pr-1">
        {merged.map((d) => {
          const meta = signalMeta(d.signal);
          const reason =
            d.executive_summary ||
            (d.decision_json?.reason as string | undefined) ||
            "";
          const isExpanded = expanded === d.id;
          const confidence =
            (d.decision_json?.confidence as number | undefined) ?? null;
          const traderName =
            (d.decision_json?.trader_name as string | undefined) ?? "";

          return (
            <div
              key={d.id}
              className="rounded-md border border-border/60 bg-card/40 p-2 text-xs transition-all duration-150 hover:border-border hover:bg-accent/40"
            >
              <button
                type="button"
                className="flex w-full items-start gap-2 text-left"
                onClick={() => setExpanded(isExpanded ? null : d.id)}
                aria-expanded={isExpanded}
              >
                {isExpanded ? (
                  <ChevronDown className="mt-0.5 h-3 w-3 shrink-0 text-muted-foreground" />
                ) : (
                  <ChevronRight className="mt-0.5 h-3 w-3 shrink-0 text-muted-foreground" />
                )}
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-1.5">
                    <span className="font-mono font-medium text-foreground truncate">
                      {d.symbol ?? "—"}
                    </span>
                    <Badge
                      variant={meta.variant}
                      className={cn(
                        "h-4 px-1 text-[11px] font-semibold shrink-0",
                        meta.className,
                      )}
                    >
                      {meta.label}
                    </Badge>
                    {traderName && (
                      <span className="text-[11px] text-muted-foreground truncate">
                        {traderName}
                      </span>
                    )}
                    <span className="ml-auto shrink-0 font-mono text-[11px] text-muted-foreground/70">
                      {new Date(d.timestamp).toLocaleTimeString("zh-CN", {
                        hour12: false,
                      })}
                    </span>
                  </div>
                  <p
                    className={cn(
                      "mt-0.5 text-muted-foreground",
                      !isExpanded && "line-clamp-1",
                    )}
                  >
                    {reason || t("decisionStream.noReason")}
                  </p>
                  {isExpanded && (
                    <div className="mt-2 space-y-1 border-t border-border/40 pt-1.5 text-[11px] text-muted-foreground">
                      <div className="flex flex-wrap gap-x-3 gap-y-0.5">
                        <span>
                          <span className="text-muted-foreground/60">model:</span>{" "}
                          <span className="font-mono">{d.model}</span>
                        </span>
                        {confidence !== null && (
                          <span>
                            <span className="text-muted-foreground/60">
                              confidence:
                            </span>{" "}
                            <span className="font-mono">
                              {(confidence * 100).toFixed(1)}%
                            </span>
                          </span>
                        )}
                        {d.price_target !== null &&
                          d.price_target !== undefined && (
                            <span>
                              <span className="text-muted-foreground/60">
                                price:
                              </span>{" "}
                              <span className="font-mono">
                                {Number(d.price_target).toFixed(2)}
                              </span>
                            </span>
                          )}
                      </div>
                      {reason && reason.length > 60 && (
                        <div className="mt-1 rounded bg-muted/30 p-1.5 text-muted-foreground">
                          {reason}
                        </div>
                      )}
                    </div>
                  )}
                </div>
              </button>
            </div>
          );
        })}
      </div>
    </DashboardCardShell>
  );
}
