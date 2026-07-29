"use client";

/**
 * 实时监控页(设计系统 v2 "Mission Control" 重写)。
 *
 * 功能保留(与旧版逐项对齐):
 * - 页首:WS 连接状态(LiveBadge)+ 刷新间隔选择 + 刷新按钮 + 创建交易员
 * - 状态条:lastUpdated / loading / error / partialFailures
 * - 概览统计 4 项(总交易员 / 活跃 / 累计盈亏 / 活跃持仓)— KpiStrip
 * - 主体:左 2/3 交易员卡片网格 + 右 1/3 决策流 + 告警
 * - 首次加载骨架 / 全量失败重试 / 空交易员引导
 *
 * WS 订阅 monitor:{tenant_id} 频道,按 event_type 分发到子组件。
 * 数据形态兼容(msg.data 对象 / 整体消息)原样保留。
 */

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useTranslations } from "next-intl";
import {
  Activity,
  Bot,
  Plus,
  RefreshCw,
  Loader2,
  AlertCircle,
} from "lucide-react";

import { FadeIn } from "@/components/ui/motion-card";
import { Button } from "@/components/ui/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  tradersApi,
  positionsApi,
  healthApi,
  type Trader,
  type AggregatedPositionItem,
} from "@/lib/api";
import { useStaticRefresh } from "@/lib/use-static-refresh";
import {
  getWSClient,
  WS_URL,
  type WSStatus,
} from "@/lib/ws";
import { getCurrentUser } from "@/lib/auth";
import { cn } from "@/lib/utils";
import { formatPnL } from "@/lib/format";

import { TraderMonitorCard, type TraderMonitorEvent } from "@/components/monitor/trader-monitor-card";
import { DecisionStream, type DecisionStreamEvent } from "@/components/monitor/decision-stream";
import { ErrorAlert, type ErrorAlertEvent } from "@/components/monitor/error-alert";
import {
  PageShell,
  Section,
  KpiStrip,
  EmptyState,
  LiveBadge,
} from "@/components/terminal";

/** 监控事件(WS 推送的 monitor:{tid} 频道消息体)。 */
interface MonitorEvent {
  event_type: string;
  timestamp: string;
  payload: Record<string, unknown>;
}

/** 自动刷新选项(秒)。 */
const REFRESH_OPTIONS = [
  { labelKey: "off", value: "0" },
  { labelKey: "10s", value: "10" },
  { labelKey: "30s", value: "30" },
  { labelKey: "60s", value: "60" },
];

/** 概览数据:由多个 API 聚合而成,任一失败用默认值兜底。 */
interface MonitorOverview {
  traders: Trader[];
  positions: AggregatedPositionItem[];
  totalPnl: number;
  openPositions: number;
  activeTraders: number;
  systemStatus: string;
  failures: string[];
}

async function fetchOverview(): Promise<MonitorOverview> {
  const [tradersR, posR, healthR] = await Promise.allSettled([
    tradersApi.list(),
    positionsApi.getAll(),
    healthApi.check(),
  ]);

  const failures: string[] = [];
  if (tradersR.status === "rejected") failures.push("traders");
  if (posR.status === "rejected") failures.push("positions");
  if (healthR.status === "rejected") failures.push("health");

  const traders = tradersR.status === "fulfilled" ? tradersR.value : [];
  const positions = posR.status === "fulfilled" ? posR.value.positions : [];
  const health = healthR.status === "fulfilled" ? healthR.value : null;

  const totalPnl = traders.reduce((s, t) => s + (t.pnl_usd ?? 0), 0);
  const openPositions = positions.filter((p) => p.amount && p.amount > 0).length;
  const activeTraders = traders.filter((t) => t.status === "running").length;
  const systemStatus = health?.status ?? "unknown";

  return {
    traders,
    positions,
    totalPnl,
    openPositions,
    activeTraders,
    systemStatus,
    failures,
  };
}

export default function MonitorPage() {
  const t = useTranslations("monitor");
  const tc = useTranslations("common");
  const td = useTranslations("dashboard");

  const [intervalSec, setIntervalSec] = useState<number>(15);
  const { data, loading, error, refresh, lastUpdated } =
    useStaticRefresh<MonitorOverview>(fetchOverview, {
      intervalSec,
      immediate: true,
    });

  // 当前用户(用于构造 monitor:{tid} 频道名)
  const [tenantId, setTenantId] = useState<string | null>(null);
  useEffect(() => {
    getCurrentUser()
      .then((u) => {
        if (u?.tenant_id) setTenantId(u.tenant_id);
      })
      .catch(() => {
        // 静默:未拿到 tenant_id 时不订阅 monitor 频道
      });
  }, []);

  const [wsStatus, setWsStatus] = useState<WSStatus>("idle");
  const [traderEvents, setTraderEvents] = useState<
    Record<string, TraderMonitorEvent | null>
  >({});
  const [decisionEvent, setDecisionEvent] =
    useState<DecisionStreamEvent | null>(null);
  const [alertEvent, setAlertEvent] = useState<ErrorAlertEvent | null>(null);

  // 连接 WS + 订阅 monitor:{tid} 频道
  useEffect(() => {
    if (!tenantId) return;
    const client = getWSClient();
    const unsubStatus = client.onStatus((status) => setWsStatus(status));
    if (client.getStatus() !== "open") {
      void client.connect(WS_URL);
    }
    const channel = `monitor:${tenantId}`;
    const unsubMsg = client.subscribe<MonitorEvent>(channel, (msg) => {
      const evt = (msg.data as MonitorEvent) ?? (msg as unknown as MonitorEvent);
      if (!evt || typeof evt !== "object" || !evt.event_type) return;

      if (evt.event_type === "ai.decision") {
        setDecisionEvent({
          event_type: "ai.decision",
          timestamp: evt.timestamp,
          payload: (evt.payload ?? {}) as DecisionStreamEvent["payload"],
        });
      }

      if (evt.event_type.startsWith("trader.")) {
        const traderId = (evt.payload?.trader_id as string | undefined) ?? "";
        if (traderId) {
          setTraderEvents((prev) => ({
            ...prev,
            [traderId]: {
              event_type: evt.event_type as TraderMonitorEvent["event_type"],
              timestamp: evt.timestamp,
              payload: evt.payload ?? {},
            },
          }));
        }
      }

      if (
        !evt.event_type.startsWith("trader.start") &&
        !evt.event_type.startsWith("trader.stop") &&
        !evt.event_type.startsWith("trader.pause") &&
        !evt.event_type.startsWith("trader.resume") &&
        evt.event_type !== "ai.decision"
      ) {
        setAlertEvent({
          event_type: evt.event_type,
          timestamp: evt.timestamp,
          payload: evt.payload ?? {},
        });
      }
    });

    return () => {
      unsubStatus();
      unsubMsg();
    };
  }, [tenantId]);

  // WS 状态 → LiveBadge 语义
  const liveState = useMemo<"live" | "offline" | "connecting">(() => {
    if (wsStatus === "open") return "live";
    if (wsStatus === "closed" || wsStatus === "error") return "offline";
    return "connecting";
  }, [wsStatus]);

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<Activity className="h-5 w-5" />}
      status={<LiveBadge state={liveState} />}
      actions={
        <>
          <Select
            value={String(intervalSec)}
            onValueChange={(v) => setIntervalSec(Number(v))}
          >
            <SelectTrigger className="h-8 w-[88px] text-xs sm:w-[120px]">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {REFRESH_OPTIONS.map((opt) => (
                <SelectItem key={opt.value} value={opt.value}>
                  {td(`refresh.${opt.labelKey}`)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Button
            variant="outline"
            size="sm"
            onClick={refresh}
            disabled={loading}
            className="h-8 px-2 sm:px-3"
          >
            <RefreshCw
              className={cn("h-3.5 w-3.5 sm:h-4 sm:w-4", loading && "animate-spin")}
            />
            <span className="ml-1 hidden sm:inline">{tc("refresh")}</span>
          </Button>
          <Button size="sm" asChild className="h-8 px-2 sm:px-3">
            <Link href="/traders">
              <Plus className="h-3.5 w-3.5 sm:h-4 sm:w-4" />
              <span className="ml-1 hidden sm:inline">{t("createTrader")}</span>
            </Link>
          </Button>
        </>
      }
    >
      {/* 状态条:lastUpdated / loading / error / partialFailures */}
      <div className="mb-4 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground sm:mb-6">
        <span>
          {td("lastUpdated")}:
          {lastUpdated
            ? ` ${lastUpdated.toLocaleString("zh-CN", { hour12: false })}`
            : " —"}
        </span>
        {loading && (
          <span className="inline-flex items-center gap-1 text-warning">
            <Loader2 className="h-3 w-3 animate-spin" />
            {data ? td("refreshing") : td("loading")}
          </span>
        )}
        {error && (
          <span className="inline-flex items-center gap-1 text-danger">
            <AlertCircle className="h-3 w-3" />
            {td("partialFail", { message: error.message })}
          </span>
        )}
        {data?.failures && data.failures.length > 0 && (
          <span className="inline-flex items-center gap-1 text-warning">
            <AlertCircle className="h-3 w-3" />
            {td("partialFailList", { endpoints: data.failures.join(", ") })}
          </span>
        )}
      </div>

      {/* 首次加载骨架 */}
      {loading && !data ? (
        <Section title={td("loadingConsole")} icon={<Loader2 className="h-4 w-4 animate-spin" />}>
          <div className="space-y-2.5 py-1" aria-busy="true">
            {[0, 1, 2, 3].map((i) => (
              <div
                key={i}
                className="skeleton-shimmer h-10 rounded-md"
                style={{ animationDelay: `${i * 120}ms` }}
              />
            ))}
          </div>
        </Section>
      ) : error && !data ? (
        <Section>
          <EmptyState
            icon={<AlertCircle className="h-5 w-5" />}
            title={td("loadFailed")}
            action={
              <Button variant="outline" size="sm" onClick={refresh}>
                <RefreshCw className="h-4 w-4" />
                {tc("retry")}
              </Button>
            }
          />
        </Section>
      ) : data ? (
        <>
          {/* 概览统计 — 一体式 KPI 指标带 */}
          <KpiStrip
            items={[
              {
                label: t("stat.totalTraders"),
                value: data.traders.length,
                hint: tc("items", { count: data.traders.length }),
              },
              {
                label: t("stat.active"),
                value: data.activeTraders,
                tone: data.activeTraders > 0 ? "up" : "neutral",
                hint: tc("items", { count: data.activeTraders }),
              },
              {
                label: t("stat.totalPnl"),
                value: formatPnL(data.totalPnl),
                tone: data.totalPnl >= 0 ? "up" : "down",
                hint: td("stat.unrealizedPnl"),
              },
              {
                label: t("stat.openPositions"),
                value: data.openPositions,
                hint: tc("items", { count: data.openPositions }),
              },
            ]}
          />

          {/* 主体:左 2/3 交易员卡片网格 + 右 1/3 决策流 + 告警 */}
          <div className="grid grid-cols-1 gap-4 xl:grid-cols-3">
            {/* 左:交易员卡片网格 */}
            <Section
              title={t("stat.totalTraders")}
              icon={<Bot className="h-4 w-4" />}
              className="xl:col-span-2"
            >
              {data.traders.length === 0 ? (
                <EmptyState
                  icon={<Bot className="h-5 w-5" />}
                  title={t("empty")}
                  action={
                    <Button size="sm" asChild>
                      <Link href="/traders">
                        <Plus className="h-4 w-4" />
                        {t("createTrader")}
                      </Link>
                    </Button>
                  }
                />
              ) : (
                <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                  {data.traders.map((trader, idx) => (
                    <FadeIn key={trader.id} delay={idx * 0.04}>
                      <TraderMonitorCard
                        trader={trader}
                        event={traderEvents[trader.id] ?? null}
                        onRefresh={refresh}
                      />
                    </FadeIn>
                  ))}
                </div>
              )}
            </Section>

            {/* 右:决策流 + 告警 */}
            <div className="space-y-4">
              <DecisionStream event={decisionEvent} />
              <ErrorAlert event={alertEvent} />
            </div>
          </div>
        </>
      ) : null}
    </PageShell>
  );
}
