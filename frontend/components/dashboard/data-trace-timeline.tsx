"use client";

import { History } from "lucide-react";

import { api, healthApi, newsApi, onchainApi } from "@/lib/api";
import { useStaticRefresh } from "@/lib/use-static-refresh";
import { Badge } from "@/components/ui/badge";
import { DashboardCardShell } from "./dashboard-card-shell";

/**
 * 数据可追溯时间轴(QF-P1-1):聚合各数据源的运行状态 + 最后更新时间。
 *
 * 数据源(均为轻量 status 端点):
 * - GET /health(系统健康)
 * - GET /api/v1/news/status(NewsPoller 运行状态)
 * - GET /api/v1/onchain/status(OnChainPoller 运行状态)
 *
 * 设计:调用各 status 端点,宽松提取 last_updated / last_run / running 等字段,
 * 展示成时间轴形式,满足"所有数据可追溯有迹可循"。
 * 任一 status 端点失败仅标记为"不可达",不影响其他源展示。
 */

interface TraceEntry {
  name: string;
  endpoint: string;
  healthy: boolean;
  running?: boolean;
  lastRun?: string | null;
  detail?: string;
}

/** 宽松从 status dict 提取 last_run / running / last_updated 等字段。 */
function extractStatusFields(
  raw: unknown,
): { running?: boolean; lastRun?: string | null; detail?: string } {
  if (!raw || typeof raw !== "object") return {};
  const obj = raw as Record<string, unknown>;
  const running =
    typeof obj.running === "boolean"
      ? obj.running
      : typeof obj.is_running === "boolean"
        ? obj.is_running
        : undefined;
  // 明确提取 lastRun(避免 && 短路导致类型不匹配)
  let lastRun: string | null = null;
  for (const key of ["last_run", "last_updated", "last_success", "last_run_at"]) {
    const val = obj[key];
    if (typeof val === "string" && val) {
      lastRun = val;
      break;
    }
  }
  const intervalSec =
    typeof obj.interval_sec === "number" ? obj.interval_sec : undefined;
  const errorCount =
    typeof obj.error_count === "number" ? obj.error_count : undefined;
  const detail = [intervalSec && `间隔 ${intervalSec}s`, errorCount && `错误 ${errorCount}`]
    .filter(Boolean)
    .join(" · ");
  return { running, lastRun, detail: detail || undefined };
}

export function DataTraceTimeline({
  intervalSec = 30,
}: {
  intervalSec?: number;
}) {
  const { data, loading, error, refresh, lastUpdated } = useStaticRefresh<
    TraceEntry[]
  >(
    async () => {
      const [healthR, newsR, onchainR] = await Promise.allSettled([
        healthApi.check(),
        newsApi.getStatus(),
        onchainApi.getStatus(),
      ]);

      const entries: TraceEntry[] = [];

      // 系统健康
      entries.push({
        name: "系统健康",
        endpoint: "GET /health",
        healthy: healthR.status === "fulfilled",
        detail:
          healthR.status === "fulfilled"
            ? `状态: ${healthR.value.status ?? "ok"}`
            : healthR.reason instanceof Error
              ? healthR.reason.message
              : "不可达",
      });

      // NewsPoller
      const newsFields =
        newsR.status === "fulfilled" ? extractStatusFields(newsR.value) : {};
      entries.push({
        name: "新闻采集器",
        endpoint: "GET /api/v1/news/status",
        healthy: newsR.status === "fulfilled",
        running: newsFields.running,
        lastRun: newsFields.lastRun,
        detail:
          newsR.status === "fulfilled"
            ? newsFields.detail
            : newsR.reason instanceof Error
              ? newsR.reason.message
              : "不可达",
      });

      // OnChainPoller
      const onchainFields =
        onchainR.status === "fulfilled"
          ? extractStatusFields(onchainR.value)
          : {};
      entries.push({
        name: "链上采集器",
        endpoint: "GET /api/v1/onchain/status",
        healthy: onchainR.status === "fulfilled",
        running: onchainFields.running,
        lastRun: onchainFields.lastRun,
        detail:
          onchainR.status === "fulfilled"
            ? onchainFields.detail
            : onchainR.reason instanceof Error
              ? onchainR.reason.message
              : "不可达",
      });

      return entries;
    },
    { intervalSec, immediate: true },
  );

  const traces = data ?? [];

  return (
    <DashboardCardShell
      title="数据可追溯时间轴"
      icon={History}
      source="GET /health + /news/status + /onchain/status"
      lastUpdated={lastUpdated}
      loading={loading && traces.length === 0}
      error={error}
      onRefresh={refresh}
      empty={traces.length === 0}
      emptyText="暂无数据源状态"
    >
      <ul className="space-y-2">
        {traces.map((t, i) => (
          <li
            key={t.name}
            className="relative pl-5 text-xs"
          >
            {/* 时间轴圆点 */}
            <span
              className={`absolute left-0 top-1.5 h-2.5 w-2.5 rounded-full border-2 border-background ${
                t.healthy ? "bg-success" : "bg-danger"
              } ${t.healthy ? "" : "animate-pulse"}`}
            />
            {/* 时间轴竖线(最后一个不画) */}
            {i < traces.length - 1 && (
              <span className="absolute left-[4px] top-4 h-full w-px bg-border" />
            )}
            <div className="flex items-center justify-between gap-2">
              <span className="font-medium text-foreground">{t.name}</span>
              <Badge
                variant={t.healthy ? "default" : "danger"}
                className="text-[11px] font-normal"
              >
                {t.healthy ? "正常" : "异常"}
              </Badge>
            </div>
            <div className="mt-0.5 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[11px] text-muted-foreground/70">
              <span className="font-mono">{t.endpoint}</span>
              {t.running !== undefined && (
                <span>
                  运行:
                  <span
                    className={
                      t.running ? "text-success" : "text-muted-foreground"
                    }
                  >
                    {t.running ? "是" : "否"}
                  </span>
                </span>
              )}
              {t.lastRun && (
                <span>
                  最后:
                  {new Date(t.lastRun).toLocaleString("zh-CN", {
                    hour12: false,
                    month: "2-digit",
                    day: "2-digit",
                    hour: "2-digit",
                    minute: "2-digit",
                    second: "2-digit",
                  })}
                </span>
              )}
            </div>
            {t.detail && (
              <div className="mt-0.5 text-[11px] text-muted-foreground/60">
                {t.detail}
              </div>
            )}
          </li>
        ))}
      </ul>
    </DashboardCardShell>
  );
}
