"use client";

/**
 * 管理看板(设计系统 v2 "Mission Control" 重写,G5 重构)
 *
 * 功能保留(与旧版逐项对齐):
 * - getDashboard 加载 + 手动刷新
 * - 自动刷新间隔选择(off / 10s / 30s / 60s / 5min),静默刷新不触发 loading 态
 * - 系统健康状态徽章(healthy / warning / critical)
 * - 8 个快速操作入口(跳转管理子页)
 * - 6 项 KPI:总租户 / 活跃交易员 / 总用户 / 今日 LLM 调用 / 总交易量 / 告警数
 * - 交易员健康分布条(active / stopped 推导)
 * - LLM 调用量趋势图(近 7 天 LineChart)
 * - 最近告警列表(类型 / 标题 / 相对时间)
 *
 * 结构:PageShell(健康状态 LiveBadge 页首)→ KpiStrip → 快速入口 →
 *       健康分布 → LLM 趋势 + 最近告警(DataTable)。
 */

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useTranslations } from "next-intl";
import {
  Activity,
  BellRing,
  Bot,
  Building,
  Cpu,
  FileText,
  Puzzle,
  RefreshCw,
  ScrollText,
  Settings,
  ShieldCheck,
  Sparkles,
  UserPlus,
} from "lucide-react";

import {
  DataTable,
  EmptyState,
  KpiStrip,
  LiveBadge,
  PageShell,
  Section,
  type ColumnDef,
} from "@/components/terminal";
import { LineChart } from "@/components/charts/mini-charts";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { adminApi, type AdminDashboard } from "@/lib/api";
import { formatCompact, formatRelativeTime } from "@/lib/format";
import { cn } from "@/lib/utils";

type HealthState = "healthy" | "warning" | "critical";

function liveStateOf(health: string): "live" | "connecting" | "offline" {
  if (health === "healthy") return "live";
  if (health === "warning") return "connecting";
  return "offline";
}

/** 快速操作入口:跳转到对应管理子页。 */
const QUICK_ACTIONS = [
  { href: "/admin/tenants", key: "tenants", icon: Building },
  { href: "/admin/users", key: "users", icon: UserPlus },
  { href: "/admin/traders", key: "traders", icon: Bot },
  { href: "/admin/strategies", key: "strategies", icon: Sparkles },
  { href: "/admin/plugins", key: "plugins", icon: Puzzle },
  { href: "/admin/plans", key: "plans", icon: FileText },
  { href: "/admin/audit", key: "audit", icon: ScrollText },
  { href: "/admin/config", key: "config", icon: Settings },
] as const;

interface AlertRow {
  id: string;
  type: string;
  title: string;
  created_at: string;
}

export default function AdminDashboardPage() {
  const t = useTranslations("adminDashboardPage");
  const tc = useTranslations("common");

  const [data, setData] = useState<AdminDashboard | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  /** 自动刷新间隔:off=关闭 / 数字=毫秒。 */
  const [refreshInterval, setRefreshInterval] = useState<string>("off");
  const loadRef = useRef<() => void>(() => {});

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const d = await adminApi.getDashboard();
      setData(d);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [t]);
  loadRef.current = load;

  useEffect(() => {
    void load();
  }, [load]);

  // 自动刷新:按选定间隔轮询(只在非 off 时启用),静默刷新不干扰 loading 态
  useEffect(() => {
    if (refreshInterval === "off") return;
    const ms = Number(refreshInterval);
    if (!Number.isFinite(ms) || ms < 5000) return;
    const timer = setInterval(() => {
      void loadRef.current();
    }, ms);
    return () => clearInterval(timer);
  }, [refreshInterval]);

  const health: HealthState = (data?.system_health as HealthState) ?? "healthy";
  const traderStopped = data ? Math.max(0, data.total_traders - data.active_traders) : 0;

  const alertColumns: ColumnDef<AlertRow>[] = [
    {
      key: "type",
      header: t("alerts.type"),
      render: (a) => (
        <Badge variant="warning" className="whitespace-nowrap font-normal">
          {t.has(`alertTypes.${a.type}`) ? t(`alertTypes.${a.type}`) : a.type}
        </Badge>
      ),
    },
    {
      key: "title",
      header: t("alerts.title"),
      render: (a) => (
        <span className="block max-w-[220px] truncate text-sm text-foreground" title={a.title}>
          {a.title || "—"}
        </span>
      ),
    },
    {
      key: "time",
      header: t("alerts.time"),
      align: "right",
      render: (a) => (
        <span className="whitespace-nowrap text-xs text-muted-foreground">
          {formatRelativeTime(a.created_at)}
        </span>
      ),
    },
  ];

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<ShieldCheck className="h-5 w-5" />}
      status={
        <LiveBadge
          state={error ? "offline" : liveStateOf(health)}
          label={error ? "OFFLINE" : t(`health.${health}`)}
        />
      }
      actions={
        <>
          <Select value={refreshInterval} onValueChange={setRefreshInterval}>
            <SelectTrigger className="h-8 w-28">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="off">{t("refresh.manual")}</SelectItem>
              <SelectItem value="10000">{t("refresh.s10")}</SelectItem>
              <SelectItem value="30000">{t("refresh.s30")}</SelectItem>
              <SelectItem value="60000">{t("refresh.s60")}</SelectItem>
              <SelectItem value="300000">{t("refresh.m5")}</SelectItem>
            </SelectContent>
          </Select>
          <Button variant="outline" size="sm" onClick={() => void load()} disabled={loading && !data}>
            <RefreshCw className={cn("h-4 w-4", loading && !data && "animate-spin")} />
            {tc("refresh")}
          </Button>
        </>
      }
    >
      {/* 错误提示(保留旧数据,轮询失败不闪烁) */}
      {error ? (
        <div className="mb-4 flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger sm:mb-6">
          <ShieldCheck className="h-4 w-4 shrink-0" />
          {error}
        </div>
      ) : null}

      {/* KPI 指标带 */}
      <KpiStrip
        items={[
          {
            label: t("kpi.tenants"),
            value: data ? data.total_tenants : "—",
          },
          {
            label: t("kpi.activeTraders"),
            value: data ? data.active_traders : "—",
            hint: data ? t("kpi.tradersTotal", { count: data.total_traders }) : undefined,
            tone: "up",
          },
          {
            label: t("kpi.users"),
            value: data ? data.total_users : "—",
          },
          {
            label: t("kpi.llmCalls"),
            value: data ? data.today_llm_calls : "—",
            hint: t("kpi.llmHint"),
          },
          {
            label: t("kpi.volume"),
            value: data ? `$${formatCompact(data.total_trade_volume_usd)}` : "—",
          },
          {
            label: t("kpi.alerts"),
            value: data ? data.alerts_count : "—",
            tone: data && data.alerts_count > 0 ? "down" : "neutral",
          },
        ]}
      />

      {/* 快速操作入口 */}
      <Section title={t("quick.title")} variant="bare" className="mb-4 sm:mb-6">
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
          {QUICK_ACTIONS.map((a) => {
            const Icon = a.icon;
            return (
              <Link
                key={a.href}
                href={a.href}
                className="flex items-center gap-2 rounded-lg border border-border bg-surface-2 px-3 py-2.5 transition-colors hover:border-primary/40 hover:bg-accent/40"
              >
                <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md bg-primary/10 text-primary">
                  <Icon className="h-3.5 w-3.5" />
                </span>
                <span className="truncate text-xs font-medium text-foreground sm:text-sm">
                  {t(`quick.${a.key}`)}
                </span>
              </Link>
            );
          })}
        </div>
      </Section>

      {/* 交易员健康分布 */}
      {data && data.total_traders > 0 ? (
        <Section
          title={t("traderHealth.title")}
          icon={<Cpu className="h-4 w-4" />}
          actions={
            <span className="text-xs text-muted-foreground">
              {t("traderHealth.summary", {
                active: data.active_traders,
                stopped: traderStopped,
                total: data.total_traders,
              })}
            </span>
          }
        >
          <div className="flex h-2.5 overflow-hidden rounded-full bg-muted">
            <div
              className="bg-success"
              style={{ width: `${(data.active_traders / data.total_traders) * 100}%` }}
              title={`${t("traderHealth.active")}: ${data.active_traders}`}
            />
            <div
              className="bg-muted-foreground/50"
              style={{ width: `${(traderStopped / data.total_traders) * 100}%` }}
              title={`${t("traderHealth.stopped")}: ${traderStopped}`}
            />
          </div>
          <div className="mt-2 flex flex-wrap items-center gap-4 text-xs text-muted-foreground">
            <span className="flex items-center gap-1.5">
              <span className="inline-block h-2 w-2 shrink-0 rounded-full bg-success" />
              {t("traderHealth.active")}{" "}
              <span className="font-mono tabular-nums">{data.active_traders}</span>(
              {((data.active_traders / data.total_traders) * 100).toFixed(0)}%)
            </span>
            <span className="flex items-center gap-1.5">
              <span className="inline-block h-2 w-2 shrink-0 rounded-full bg-muted-foreground/50" />
              {t("traderHealth.stopped")}{" "}
              <span className="font-mono tabular-nums">{traderStopped}</span>(
              {((traderStopped / data.total_traders) * 100).toFixed(0)}%)
            </span>
          </div>
        </Section>
      ) : null}

      {/* LLM 趋势 + 最近告警 */}
      <div className="grid gap-4 lg:grid-cols-[1.5fr_1fr]">
        <Section
          title={t("llmTrend.title")}
          subtitle={t("llmTrend.subtitle")}
          icon={<Activity className="h-4 w-4" />}
          className="mb-0"
        >
          {loading && !data ? (
            <div className="skeleton-shimmer h-[240px] rounded-md" aria-busy="true" />
          ) : data && data.llm_trend.length > 0 ? (
            <LineChart
              labels={data.llm_trend.map((x) => x.date)}
              series={[
                {
                  name: t("llmTrend.series"),
                  data: data.llm_trend.map((x) => x.calls),
                  fill: true,
                },
              ]}
              height={240}
              showLegend={false}
            />
          ) : (
            <EmptyState title={t("llmTrend.empty")} compact />
          )}
        </Section>

        <Section
          title={t("alerts.title")}
          icon={<BellRing className="h-4 w-4" />}
          padded={false}
          className="mb-0"
        >
          <DataTable
            columns={alertColumns}
            rows={(data?.recent_alerts ?? []) as AlertRow[]}
            rowKey={(a) => a.id}
            loading={loading && !data}
            emptyTitle={t("alerts.empty")}
            emptyDescription={t("alerts.emptyDesc")}
          />
        </Section>
      </div>
    </PageShell>
  );
}
