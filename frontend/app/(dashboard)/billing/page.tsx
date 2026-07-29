﻿﻿﻿"use client";

/**
 * 计费页(/billing)— 设计系统 v2 "Mission Control" 重写版。
 *
 * 结构:PageShell → 当前套餐 Section → KpiStrip(用量/配额)→ 趋势 Section。
 * 数据来源:billingApi.usage()。后端当前不返回 usage_by_day,趋势区展示空态。
 */

import { useEffect, useMemo, useState } from "react";
import {
  CreditCard,
  Activity,
  Bot,
  Wallet,
  AlertCircle,
  TrendingUp,
} from "lucide-react";
import { useTranslations } from "next-intl";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  PageShell,
  Section,
  KpiStrip,
  EmptyState,
  Sparkline,
} from "@/components/terminal";
import { billingApi, type UsageStats } from "@/lib/api";
import { formatCompact, formatNumber } from "@/lib/format";

export default function BillingPage() {
  const t = useTranslations("billingPage");
  const [usage, setUsage] = useState<UsageStats | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      setLoading(true);
      setError(null);
      try {
        const data = await billingApi.usage();
        if (!cancelled) setUsage(data);
      } catch (err) {
        if (!cancelled)
          setError(err instanceof Error ? err.message : t("loadFailed"));
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [t]);

  // 近期每日 LLM 调用趋势(后端当前不返回 usage_by_day,保留空状态展示)
  const byDay = Array.isArray(usage?.usage_by_day) ? usage!.usage_by_day : [];

  // Sparkline 数据(每日 api_calls)
  const sparkData = useMemo(
    () => byDay.map((d) => d.api_calls ?? 0),
    [byDay],
  );

  // 各用量百分比
  const llmPct =
    usage && usage.max_llm_calls_month && usage.max_llm_calls_month > 0
      ? ((usage.llm_calls ?? 0) / usage.max_llm_calls_month) * 100
      : null;
  const traderPct =
    usage && usage.max_traders && usage.max_traders > 0
      ? ((usage.active_traders ?? 0) / usage.max_traders) * 100
      : null;
  const positionPct =
    usage && usage.max_position_usd && usage.max_position_usd > 0
      ? ((usage.position_usd ?? 0) / usage.max_position_usd) * 100
      : null;

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<CreditCard className="h-5 w-5" />}
      actions={
        <Button size="sm" variant="outline" disabled>
          <CreditCard className="h-4 w-4" />
          {t("manageSubscription")}
        </Button>
      }
    >
      {/* 当前套餐 */}
      <Section
        title={t("plan.title")}
        icon={<CreditCard className="h-4 w-4" />}
        actions={<Badge variant="default">{t("plan.current")}</Badge>}
      >
        <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
          <div className="space-y-1">
            <div className="flex items-center gap-2">
              <span className="text-base font-semibold text-foreground">
                {t("plan.name")}
              </span>
              <Badge variant="default">{t("plan.current")}</Badge>
            </div>
            <p className="text-sm text-muted-foreground">
              {t("plan.cycle", { period: usage?.period ?? t("plan.thisMonth") })}
              {" · "}
              {t("plan.tagline")}
            </p>
          </div>
          <div className="flex items-baseline gap-1">
            <span className="font-mono text-2xl font-semibold tabular-nums text-foreground">
              $99
            </span>
            <span className="text-sm text-muted-foreground">
              {t("plan.perMonth")}
            </span>
          </div>
        </div>
      </Section>

      {error && (
        <div className="mb-4 flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger">
          <AlertCircle className="h-4 w-4 shrink-0" />
          {error}
        </div>
      )}

      {/* 用量指标带 */}
      <KpiStrip
        items={[
          {
            label: t("kpi.llmCalls"),
            value: formatNumber(usage?.llm_calls ?? 0, 0),
            hint: t("kpi.quotaHint", {
              max: formatCompact(usage?.max_llm_calls_month ?? 0),
            }),
            tone: llmPct && llmPct > 70 ? "down" : "neutral",
            visual:
              sparkData.length > 1 ? (
                <Sparkline data={sparkData} width={64} height={20} />
              ) : undefined,
          },
          {
            label: t("kpi.traders"),
            value: formatNumber(usage?.active_traders ?? 0, 0),
            hint: t("kpi.quotaHint", {
              max: formatNumber(usage?.max_traders ?? 0, 0),
            }),
            tone: traderPct && traderPct > 70 ? "down" : "neutral",
          },
          {
            label: t("kpi.position"),
            value: `$${formatNumber(usage?.position_usd ?? 0, 0)}`,
            hint: t("kpi.limitHint", {
              max: formatCompact(usage?.max_position_usd ?? 0),
            }),
            tone: positionPct && positionPct > 70 ? "down" : "neutral",
          },
          {
            label: t("kpi.quotaPct"),
            value: `${(llmPct ?? 0).toFixed(1)}%`,
            hint:
              llmPct && llmPct > 80
                ? t("kpi.nearLimit")
                : t("kpi.normal"),
            tone: llmPct && llmPct > 80 ? "down" : "up",
          },
        ]}
      />

      {/* 近期用量趋势 */}
      <Section
        title={t("trend.title")}
        subtitle={t("trend.desc")}
        icon={<TrendingUp className="h-4 w-4" />}
      >
        {loading ? (
          <div className="space-y-2">
            {Array.from({ length: 3 }).map((_, i) => (
              <div key={i} className="skeleton-shimmer h-9 rounded" />
            ))}
          </div>
        ) : byDay.length === 0 ? (
          <EmptyState
            icon={<Activity className="h-5 w-5" />}
            title={t("trend.empty")}
          />
        ) : (
          <UsageChart data={byDay} />
        )}
      </Section>
    </PageShell>
  );
}

function UsageChart({ data }: { data: Array<{ date: string; api_calls: number }> }) {
  const max = Math.max(...data.map((d) => d.api_calls), 1);
  return (
    <div className="flex h-40 items-end gap-1">
      {data.map((d) => {
        const h = Math.max((d.api_calls / max) * 100, 2);
        return (
          <div
            key={d.date}
            className="group relative flex flex-1 flex-col items-center justify-end"
            title={`${d.date}: ${formatNumber(d.api_calls, 0)}`}
          >
            <div
              className="w-full rounded-t-sm bg-primary/60 transition-colors group-hover:bg-primary"
              style={{ height: `${h}%` }}
            />
          </div>
        );
      })}
    </div>
  );
}
