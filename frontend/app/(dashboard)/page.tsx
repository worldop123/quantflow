"use client";

/**
 * 控制台概览 — 设计系统 v2 "Mission Control" 重写版
 *
 * 结构:PageShell → TickerTape → KpiStrip(一体指标带)→ 实时面板矩阵 → 交易员 DataTable
 * 数据逻辑(useStaticRefresh 聚合 + Promise.allSettled 容错)与旧版完全一致。
 */

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { useTranslations } from "next-intl";
import {
  LayoutDashboard,
  Plus,
  RefreshCw,
  ArrowRight,
  AlertCircle,
  ListChecks,
  Bot,
} from "lucide-react";

import { PluginSlot } from "@/components/plugin-slot";
import { TickerTape, type TickerItem } from "@/components/sci-fi";
import { FadeIn } from "@/components/ui/motion-card";
import {
  StatusBadge,
  type TraderStatus,
} from "@/components/dashboard/status-badge";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { formatPnL, formatPercent, formatNumber, pnlColorClass } from "@/lib/format";
import { cn } from "@/lib/utils";
import {
  api,
  tradersApi,
  positionsApi,
  healthApi,
  heatmapApi,
  type Trader,
  type ExecutionOrder,
  type MarketHeatmapItem,
} from "@/lib/api";
import { useStaticRefresh } from "@/lib/use-static-refresh";
import {
  PageShell,
  Section,
  KpiStrip,
  DataTable,
  LiveBadge,
  AnimatedNumber,
  type ColumnDef,
} from "@/components/terminal";

// QF-P1-1: 8 块专业面板组件(各自独立获取数据 + 容错隔离)
import { AiDecisionCard } from "@/components/dashboard/ai-decision-card";
import { ScannerCard } from "@/components/dashboard/scanner-card";
import { RiskStatusCard } from "@/components/dashboard/risk-status-card";
import { TokenUsageCard } from "@/components/dashboard/token-usage-card";
import { OnchainWhaleCard } from "@/components/dashboard/onchain-whale-card";
import { NewsCard } from "@/components/dashboard/news-card";
import { ExchangeStatusCard } from "@/components/dashboard/exchange-status-card";
import { DataTraceTimeline } from "@/components/dashboard/data-trace-timeline";

/* -------- 概览数据结构 -------- */

interface TraderRow {
  id: string;
  name: string;
  exchange: string;
  type: string;
  status: TraderStatus;
  pnl24h: number;
  pnlPct: number;
}

interface OverviewData {
  totalTraders: number;
  activeTraders: number;
  totalPositions: number;
  totalPnl: number;
  totalExposure: number;
  todayOrders: number;
  dataQualityScore: number | null;
  systemStatus: string;
  traders: TraderRow[];
  /** 局部加载失败的接口名列表(供状态条展示,避免静默吞错)。 */
  failures: string[];
}

/** 自动刷新可选项(秒),0 表示关闭。labelKey 对应 dashboard.refresh.{key}。 */
const REFRESH_OPTIONS = [
  { labelKey: "off", value: "0" },
  { labelKey: "10s", value: "10" },
  { labelKey: "30s", value: "30" },
  { labelKey: "60s", value: "60" },
  { labelKey: "5min", value: "300" },
];

/** 从数据质量日志响应中宽松提取评分(兼容数组 / 对象两种形态)。 */
function extractDQScore(raw: unknown): number | null {
  if (!raw) return null;
  if (Array.isArray(raw)) {
    const first = raw[0] as Record<string, unknown> | undefined;
    if (first) {
      if (typeof first.score === "number") return first.score;
      if (typeof first.quality_score === "number") return first.quality_score;
    }
    return null;
  }
  if (typeof raw === "object" && raw) {
    const obj = raw as Record<string, unknown>;
    if (typeof obj.score === "number") return obj.score;
    if (Array.isArray(obj.items)) return extractDQScore(obj.items);
    if (Array.isArray(obj.logs)) return extractDQScore(obj.logs);
  }
  return null;
}

/** 聚合控制台概览数据。任一接口失败用默认值兜底,保证整体不崩;
 * 失败的接口名收集到 failures,供状态条展示(避免静默吞错导致全 0 无提示)。 */
async function fetchOverview(): Promise<OverviewData> {
  const sinceMs = Date.now() - 24 * 60 * 60 * 1000;
  const [tradersR, posR, healthR, dqR, ordersR] = await Promise.allSettled([
    tradersApi.list(),
    positionsApi.getAll(),
    healthApi.check(),
    api.get<unknown>("/api/v1/data-quality/logs"),
    api.get<ExecutionOrder[]>("/api/v1/orders"),
  ]);

  const failures: string[] = [];
  if (tradersR.status === "rejected") failures.push("traders");
  if (posR.status === "rejected") failures.push("positions");
  if (healthR.status === "rejected") failures.push("health");
  if (dqR.status === "rejected") failures.push("data-quality");
  if (ordersR.status === "rejected") failures.push("orders");

  const traders = tradersR.status === "fulfilled" ? tradersR.value : [];
  const positions = posR.status === "fulfilled" ? posR.value.positions : [];
  const health = healthR.status === "fulfilled" ? healthR.value : null;
  const dq = dqR.status === "fulfilled" ? dqR.value : null;
  const orders = ordersR.status === "fulfilled" ? ordersR.value : [];

  const totalTraders = traders.length;
  const activeTraders = traders.filter((t) => t.status === "running").length;
  const totalPositions = positions.length;
  const totalPnl = positions.reduce((s, p) => s + (p.unrealized_pnl ?? 0), 0);
  const totalExposure = positions.reduce(
    (s, p) => s + (p.amount ?? 0) * (p.current_price ?? p.entry_price ?? 0),
    0,
  );
  const todayOrders = orders.filter(
    (o) => new Date(o.created_at).getTime() >= sinceMs,
  ).length;
  const dataQualityScore = extractDQScore(dq);
  const systemStatus = health?.status ?? "unknown";

  const traderRows: TraderRow[] = traders.slice(0, 5).map((t: Trader) => ({
    id: t.id,
    name: t.name,
    exchange: t.exchange,
    type: t.trade_type,
    status: (t.status ?? "stopped") as TraderStatus,
    pnl24h: t.pnl_usd ?? 0,
    pnlPct: t.pnl_pct ?? 0,
  }));

  return {
    totalTraders,
    activeTraders,
    totalPositions,
    totalPnl,
    totalExposure,
    todayOrders,
    dataQualityScore,
    systemStatus,
    traders: traderRows,
    failures,
  };
}

export default function OverviewPage() {
  const router = useRouter();
  const [intervalSec, setIntervalSec] = useState<number>(30);
  const { data, loading, error, refresh, lastUpdated } = useStaticRefresh<OverviewData>(
    fetchOverview,
    { intervalSec, immediate: true },
  );
  // 实时行情滚动条:市场涨跌热力图数据(symbol/price/change_pct),60s 刷新
  const { data: heatmap } = useStaticRefresh<MarketHeatmapItem[]>(
    async () => (await heatmapApi.getMarketHeatmap()) ?? [],
    { intervalSec: 60, immediate: true },
  );
  const t = useTranslations("dashboard");
  const tc = useTranslations("common");

  const systemOk =
    data?.systemStatus === "ok" ||
    data?.systemStatus === "healthy" ||
    data?.systemStatus === "正常";

  const tickerItems: TickerItem[] = (heatmap ?? [])
    .filter((it) => it.price > 0)
    .slice(0, 24)
    .map((it) => ({
      symbol: it.symbol,
      price: it.price,
      changePct: it.change_pct,
    }));

  /** 交易员表格列(声明式,DataTable 渲染)。 */
  const traderColumns: ColumnDef<TraderRow>[] = [
    {
      key: "name",
      header: t("table.trader"),
      render: (tr) => (
        <span className="block max-w-[160px] truncate font-medium text-foreground">
          {tr.name}
        </span>
      ),
    },
    {
      key: "exchange",
      header: t("table.exchange"),
      render: (tr) => (
        <span className="text-xs text-muted-foreground">{tr.exchange}</span>
      ),
    },
    {
      key: "type",
      header: t("table.type"),
      hideOnMobile: true,
      render: (tr) => (
        <Badge variant="outline" className="font-normal">
          {tr.type}
        </Badge>
      ),
    },
    {
      key: "status",
      header: t("table.status"),
      render: (tr) => <StatusBadge status={tr.status} />,
    },
    {
      key: "pnl",
      header: t("table.pnl"),
      align: "right",
      render: (tr) => (
        <div>
          <div className={cn("font-mono font-medium tabular-nums", pnlColorClass(tr.pnl24h))}>
            {formatPnL(tr.pnl24h)}
          </div>
          <div className={cn("text-xs font-mono tabular-nums", pnlColorClass(tr.pnl24h))}>
            {formatPercent(tr.pnlPct, 2, true)}
          </div>
        </div>
      ),
    },
  ];

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<LayoutDashboard className="h-5 w-5" />}
      status={
        <LiveBadge
          state={data ? (systemOk ? "live" : "offline") : "connecting"}
          label={
            data
              ? data.systemStatus === "unknown"
                ? tc("unknown")
                : data.systemStatus
              : undefined
          }
        />
      }
      actions={
        <>
          {lastUpdated ? (
            <span
              className="hidden text-xs text-muted-foreground sm:inline"
              suppressHydrationWarning
            >
              {t("lastUpdated")}{" "}
              {lastUpdated.toLocaleTimeString("zh-CN", { hour12: false })}
            </span>
          ) : null}
          <Select
            value={String(intervalSec)}
            onValueChange={(v) => setIntervalSec(Number(v))}
          >
            <SelectTrigger className="h-8 w-[110px]">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {REFRESH_OPTIONS.map((opt) => (
                <SelectItem key={opt.value} value={opt.value}>
                  {t(`refresh.${opt.labelKey}`)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Button variant="outline" size="sm" onClick={refresh} disabled={loading}>
            <RefreshCw className={cn("h-4 w-4", loading && "animate-spin")} />
            {tc("refresh")}
          </Button>
          <Button size="sm" asChild>
            <Link href="/traders">
              <Plus className="h-4 w-4" />
              {t("newTrader")}
            </Link>
          </Button>
        </>
      }
    >
      {/* 实时行情滚动条(交易终端标志性元素) */}
      {tickerItems.length > 0 ? (
        <div className="mb-4 sm:mb-6">
          <TickerTape items={tickerItems} />
        </div>
      ) : null}

      {/* 局部失败提示(克制横带,不吞错) */}
      {(error || (data?.failures && data.failures.length > 0)) && (
        <div className="mb-4 flex flex-wrap items-center gap-x-4 gap-y-1 rounded-md border border-warning/40 bg-warning/5 px-3 py-2 text-xs text-warning sm:mb-6">
          {error && (
            <span className="inline-flex items-center gap-1.5">
              <AlertCircle className="h-3.5 w-3.5" />
              {t("partialFail", { message: error.message })}
            </span>
          )}
          {data?.failures && data.failures.length > 0 && (
            <span className="inline-flex items-center gap-1.5">
              <AlertCircle className="h-3.5 w-3.5" />
              {t("partialFailList", { endpoints: data.failures.join(", ") })}
            </span>
          )}
        </div>
      )}

      {/* 首次加载骨架 / 全失败错误态 */}
      {loading && !data ? (
        <div className="skeleton-shimmer mb-4 h-[74px] rounded-lg sm:mb-6" />
      ) : error && !data ? (
        <div className="flex min-h-[280px] items-center justify-center rounded-lg border border-border bg-surface-2">
          <div className="flex flex-col items-center gap-3">
            <AlertCircle className="h-6 w-6 text-danger" />
            <span className="text-sm text-muted-foreground">{t("loadFailed")}</span>
            <Button variant="outline" size="sm" onClick={refresh}>
              <RefreshCw className="h-4 w-4" />
              {tc("retry")}
            </Button>
          </div>
        </div>
      ) : data ? (
        <>
          {/* 一体式 KPI 指标带(替代散装 MetricCard 网格) */}
          <KpiStrip
            items={[
              {
                label: t("stat.totalPnl"),
                value: (
                  <AnimatedNumber
                    value={data.totalPnl}
                    format={(v) => formatPnL(v)}
                  />
                ),
                hint: t("stat.unrealizedPnl"),
                tone: data.totalPnl >= 0 ? "up" : "down",
              },
              {
                label: t("stat.totalExposure"),
                value: (
                  <AnimatedNumber
                    value={data.totalExposure}
                    format={(v) => `$${formatNumber(v, 2)}`}
                  />
                ),
                hint: t("stat.notionalValue"),
              },
              {
                label: t("stat.active"),
                value: `${data.activeTraders}/${data.totalTraders}`,
                hint: t("stat.stopped", { count: data.totalTraders - data.activeTraders }),
              },
              {
                label: t("positionsCount"),
                value: data.totalPositions,
              },
              {
                label: t("todayOrders"),
                value: data.todayOrders,
              },
              {
                label: t("dataQuality"),
                value:
                  data.dataQualityScore != null
                    ? t("dqScore", { score: data.dataQualityScore.toFixed(1) })
                    : "—",
              },
            ]}
          />

          {/* SD-4:仪表盘扩展点(第三方 UI 组件挂载位;无组件时不渲染) */}
          <PluginSlot mountPoint="dashboard_widget" />

          {/* QF-P1-1: 8 块专业详细面板(各自独立刷新 + 容错隔离) */}
          <Section
            title={t("panelsTitle")}
            subtitle={t("panelsDesc")}
            icon={<ListChecks className="h-4 w-4" />}
            variant="bare"
          >
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-2 xl:grid-cols-3">
              <FadeIn delay={0}>
                <AiDecisionCard />
              </FadeIn>
              <FadeIn delay={0.06}>
                <ScannerCard />
              </FadeIn>
              <FadeIn delay={0.12}>
                <RiskStatusCard />
              </FadeIn>
              <FadeIn delay={0.18}>
                <TokenUsageCard />
              </FadeIn>
              <FadeIn delay={0.24}>
                <OnchainWhaleCard />
              </FadeIn>
              <FadeIn delay={0.3}>
                <NewsCard />
              </FadeIn>
              <FadeIn delay={0.36}>
                <ExchangeStatusCard />
              </FadeIn>
              <FadeIn delay={0.42}>
                <DataTraceTimeline />
              </FadeIn>
            </div>
          </Section>

          {/* AI 交易员列表(Section + DataTable) */}
          <Section
            title={t("traderListTitle")}
            icon={<Bot className="h-4 w-4" />}
            padded={false}
            actions={
              <Button variant="ghost" size="sm" asChild>
                <Link href="/traders">
                  {tc("viewAll")}
                  <ArrowRight className="h-3.5 w-3.5" />
                </Link>
              </Button>
            }
          >
            <DataTable
              columns={traderColumns}
              rows={data.traders}
              rowKey={(tr) => tr.id}
              emptyTitle={t("empty")}
              emptyAction={
                <Button size="sm" asChild>
                  <Link href="/traders">
                    <Plus className="h-4 w-4" />
                    {t("newTrader")}
                  </Link>
                </Button>
              }
              onRowClick={(tr) => router.push(`/traders/${tr.id}`)}
            />
          </Section>
        </>
      ) : null}
    </PageShell>
  );
}
