"use client";

/**
 * Token 消耗看板(/tokens)— 设计系统 v2 "Mission Control" 重写版。
 *
 * 结构:PageShell → KpiStrip(总览)→ 趋势 Section → 对比/占比 Section →
 * 优化效果 Section → 模型明细 DataTable。
 * 数据来自 tokenApi.getUsage() / getTrend() / getModels()。
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Cpu,
  RefreshCw,
  AlertCircle,
  Coins,
  Zap,
  TrendingDown,
} from "lucide-react";

import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  PageShell,
  Section,
  KpiStrip,
  DataTable,
  EmptyState,
  Sparkline,
  type ColumnDef,
} from "@/components/terminal";
import {
  tokenApi,
  type TokenUsageResponse,
  type TokenTrendResponse,
  type ModelUsageItem,
} from "@/lib/api";
import { formatNumber, formatPrice, formatPercent } from "@/lib/format";
import { cn } from "@/lib/utils";
import {
  LineChart,
  BarChart,
  PieChart,
  type PieSlice,
} from "@/components/charts/mini-charts";
import { useTranslations } from "next-intl";

type Granularity = "day" | "week" | "month";

/** next-intl 翻译函数类型(供子组件复用,避免重复 useTranslations)。 */
type TFunc = ReturnType<typeof useTranslations>;

/** 判断模型是否为 DeepSeek(核心付费模型)。 */
function isDeepSeek(model: string): boolean {
  return model.toLowerCase().includes("deepseek");
}

/** 模型展示名简化(本地化由 i18n 提供)。 */
function modelLabel(model: string, t: TFunc): string {
  const m = model.toLowerCase();
  if (m.includes("deepseek-v4-pro") || m.includes("deepseek-reasoner")) return "DeepSeek V4-Pro";
  if (m.includes("deepseek-v4-flash") || m.includes("deepseek-chat")) return "DeepSeek V4-Flash";
  if (m.includes("deepseek")) return "DeepSeek";
  if (m.includes("qwen") || m.includes("tongyi")) return t("modelLabel.qwen");
  if (m.includes("zhipu") || m.includes("glm")) return t("modelLabel.zhipu");
  if (m.includes("agnes") || m.includes("mimo")) return t("modelLabel.mimo");
  if (m.includes("kimi") || m.includes("moonshot")) return t("modelLabel.kimi");
  if (m.includes("silicon")) return t("modelLabel.silicon");
  if (m.includes("gpt") || m.includes("openai")) return t("modelLabel.gpt");
  return model;
}

export default function TokensPage() {
  const t = useTranslations("tokensPage");
  const [granularity, setGranularity] = useState<Granularity>("day");
  const [usage, setUsage] = useState<TokenUsageResponse | null>(null);
  const [trend, setTrend] = useState<TokenTrendResponse | null>(null);
  const [models, setModels] = useState<ModelUsageItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [uR, tR, mR] = await Promise.allSettled([
        tokenApi.getUsage({ granularity }),
        tokenApi.getTrend({ granularity }),
        tokenApi.getModels(),
      ]);
      const u = uR.status === "fulfilled" ? uR.value : null;
      const td = tR.status === "fulfilled" ? tR.value : null;
      const m = mR.status === "fulfilled" ? mR.value : [];
      const failures: string[] = [];
      if (uR.status === "rejected") failures.push(t("failures.usage"));
      if (tR.status === "rejected") failures.push(t("failures.trend"));
      if (mR.status === "rejected") failures.push(t("failures.models"));
      setUsage(u);
      setTrend(td);
      setModels(Array.isArray(m) ? m : []);
      if (failures.length) {
        setError(t("partialLoadFailed", { failures: failures.join("、") }));
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : t("loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [granularity, t]);

  useEffect(() => {
    load();
  }, [load]);

  async function handleRefresh() {
    setRefreshing(true);
    await load();
    setRefreshing(false);
  }

  // 趋势曲线:总 token 消耗
  const trendLabels = useMemo(
    () => (trend?.points ?? []).map((p) => (p.date ?? "").slice(5, 10)),
    [trend],
  );
  const trendSeries = useMemo(
    () => (trend?.points ?? []).map((p) => p.total_tokens ?? 0),
    [trend],
  );

  // 优化前后对比
  const baselineSeries = useMemo(
    () => (trend?.baseline ?? []).map((p) => p.total_tokens ?? 0),
    [trend],
  );
  const optimizedSeries = useMemo(
    () => (trend?.optimized ?? []).map((p) => p.total_tokens ?? 0),
    [trend],
  );
  const compareLabels = useMemo(
    () =>
      (trend?.optimized ?? trend?.baseline ?? []).map((p) =>
        (p.date ?? "").slice(5, 10),
      ),
    [trend],
  );
  const hasCompare = baselineSeries.length > 0 || optimizedSeries.length > 0;

  // 各模型 token 占比(饼图)
  const modelSlices: PieSlice[] = useMemo(() => {
    const source = models.length > 0 ? models : usage?.by_model ?? [];
    return source.map((m) => ({
      label: modelLabel(m.model, t),
      value: m.total_tokens ?? 0,
    }));
  }, [models, usage, t]);

  // DeepSeek vs 免费模型对比(柱状图)
  const deepseekVsFree = useMemo(() => {
    const source = models.length > 0 ? models : usage?.by_model ?? [];
    let dsTokens = 0;
    let dsCalls = 0;
    let freeTokens = 0;
    let freeCalls = 0;
    for (const m of source) {
      if (isDeepSeek(m.model)) {
        dsTokens += m.total_tokens ?? 0;
        dsCalls += m.calls ?? 0;
      } else {
        freeTokens += m.total_tokens ?? 0;
        freeCalls += m.calls ?? 0;
      }
    }
    return { dsTokens, dsCalls, freeTokens, freeCalls };
  }, [models, usage]);

  // 模型明细表格数据
  const modelRows = useMemo(
    () => (models.length > 0 ? models : usage?.by_model ?? []),
    [models, usage],
  );

  // 优化效果:节省百分比
  const savingsPct = useMemo(() => {
    const baseSum = baselineSeries.reduce((a, b) => a + b, 0);
    const optSum = optimizedSeries.reduce((a, b) => a + b, 0);
    if (baseSum <= 0) return 0;
    return ((baseSum - optSum) / baseSum) * 100;
  }, [baselineSeries, optimizedSeries]);

  // Sparkline 数据:趋势 series
  const trendSpark = useMemo(() => trendSeries.slice(-12), [trendSeries]);

  const successRate = usage?.success_rate ?? 0;

  const detailColumns: ColumnDef<ModelUsageItem>[] = [
    {
      key: "model",
      header: t("detail.col.model"),
      render: (m) => (
        <span className="font-mono text-xs">{modelLabel(m.model, t)}</span>
      ),
    },
    {
      key: "category",
      header: t("detail.col.category"),
      hideOnMobile: true,
      render: (m) => (
        <Badge
          variant={isDeepSeek(m.model) ? "default" : "muted"}
          className="text-xs"
        >
          {isDeepSeek(m.model) ? t("detail.corePaid") : t("detail.auxFree")}
        </Badge>
      ),
    },
    {
      key: "calls",
      header: t("detail.col.calls"),
      align: "right",
      render: (m) => formatNumber(m.calls ?? 0, 0),
    },
    {
      key: "totalTokens",
      header: t("detail.col.totalTokens"),
      align: "right",
      hideOnMobile: true,
      render: (m) => formatNumber(m.total_tokens ?? 0, 0),
    },
    {
      key: "successRate",
      header: t("detail.col.successRate"),
      align: "right",
      render: (m) => (
        <span
          className={cn(
            (m.success_rate ?? 0) >= 0.95
              ? "text-success"
              : (m.success_rate ?? 0) >= 0.8
                ? "text-warning"
                : "text-danger",
          )}
        >
          {formatPercent((m.success_rate ?? 0) * 100, 1)}
        </span>
      ),
    },
    {
      key: "rateLimited",
      header: t("detail.col.rateLimited"),
      align: "right",
      hideOnMobile: true,
      render: (m) => (
        <span className={cn((m.rate_limited ?? 0) > 0 && "text-warning")}>
          {formatNumber(m.rate_limited ?? 0, 0)}
        </span>
      ),
    },
    {
      key: "avgLatency",
      header: t("detail.col.avgLatency"),
      align: "right",
      hideOnMobile: true,
      render: (m) => `${formatNumber(m.avg_latency_ms ?? 0, 0)} ms`,
    },
    {
      key: "cost",
      header: t("detail.col.cost"),
      align: "right",
      hideOnMobile: true,
      render: (m) => `$${formatPrice(m.cost_usd ?? 0, 4)}`,
    },
  ];

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<Coins className="h-5 w-5" />}
      actions={
        <div className="flex flex-wrap items-center gap-2">
          <Select
            value={granularity}
            onValueChange={(v) => setGranularity(v as Granularity)}
          >
            <SelectTrigger className="h-8 w-[100px]">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="day">{t("granularity.day")}</SelectItem>
              <SelectItem value="week">{t("granularity.week")}</SelectItem>
              <SelectItem value="month">{t("granularity.month")}</SelectItem>
            </SelectContent>
          </Select>
          <Button
            variant="outline"
            size="sm"
            onClick={handleRefresh}
            disabled={refreshing || loading}
          >
            <RefreshCw className={cn("h-4 w-4", refreshing && "animate-spin")} />
            {t("refresh")}
          </Button>
        </div>
      }
    >
      {error && (
        <div className="mb-4 flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger">
          <AlertCircle className="h-4 w-4 shrink-0" />
          {error}
        </div>
      )}

      {/* 总览指标带 */}
      <KpiStrip
        items={[
          {
            label: t("summary.totalTokens"),
            value: formatNumber(usage?.total_tokens ?? 0, 0),
            visual:
              trendSpark.length > 1 ? (
                <Sparkline data={trendSpark} width={64} height={20} />
              ) : undefined,
          },
          {
            label: t("summary.cost"),
            value: `$${formatPrice(usage?.total_cost_usd ?? 0, 2)}`,
          },
          {
            label: t("summary.calls"),
            value: formatNumber(usage?.total_calls ?? 0, 0),
          },
          {
            label: t("summary.successRate"),
            value: formatPercent(successRate * 100, 1),
            hint:
              successRate >= 0.95
                ? t("summary.healthy")
                : t("summary.attention"),
            tone: successRate >= 0.95 ? "up" : "down",
          },
        ]}
      />

      {/* 趋势图 */}
      <Section
        title={t("trend.title")}
        subtitle={
          granularity === "day"
            ? t("trend.descByDay")
            : granularity === "week"
              ? t("trend.descByWeek")
              : t("trend.descByMonth")
        }
        icon={<TrendingDown className="h-4 w-4" />}
      >
        {loading ? (
          <div className="skeleton-shimmer h-60 rounded" />
        ) : trendLabels.length === 0 ? (
          <EmptyState title={t("trend.empty")} />
        ) : (
          <LineChart
            labels={trendLabels}
            series={[
              {
                name: t("trend.seriesName"),
                data: trendSeries,
                color: "hsl(var(--primary))",
                fill: true,
              },
            ]}
            height={240}
            formatY={(v) => formatNumber(v, 0)}
          />
        )}
      </Section>

      {/* DeepSeek vs 免费模型 + 各模型占比 */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <Section
          title={t("compare.title")}
          subtitle={t("compare.desc")}
          icon={<Zap className="h-4 w-4" />}
        >
          <BarChart
            data={[
              { label: t("compare.dsTokens"), value: deepseekVsFree.dsTokens, color: "hsl(var(--primary))" },
              { label: t("compare.freeTokens"), value: deepseekVsFree.freeTokens, color: "#22c55e" },
              { label: t("compare.dsCalls"), value: deepseekVsFree.dsCalls, color: "#3b82f6" },
              { label: t("compare.freeCalls"), value: deepseekVsFree.freeCalls, color: "#f59e0b" },
            ]}
            height={200}
            formatValue={(v) => formatNumber(v, 0)}
          />
          <div className="grid grid-cols-1 gap-2 text-xs sm:grid-cols-2">
            <div className="rounded-md border border-border bg-muted/20 p-2">
              <div className="text-muted-foreground">{t("compare.dsTokenShare")}</div>
              <div className="font-mono font-semibold text-foreground">
                {formatPercent(
                  deepseekVsFree.dsTokens + deepseekVsFree.freeTokens > 0
                    ? (deepseekVsFree.dsTokens /
                        (deepseekVsFree.dsTokens + deepseekVsFree.freeTokens)) *
                        100
                    : 0,
                  1,
                )}
              </div>
            </div>
            <div className="rounded-md border border-border bg-muted/20 p-2">
              <div className="text-muted-foreground">{t("compare.dsCallShare")}</div>
              <div className="font-mono font-semibold text-foreground">
                {formatPercent(
                  deepseekVsFree.dsCalls + deepseekVsFree.freeCalls > 0
                    ? (deepseekVsFree.dsCalls /
                        (deepseekVsFree.dsCalls + deepseekVsFree.freeCalls)) *
                        100
                    : 0,
                  1,
                )}
              </div>
            </div>
          </div>
        </Section>

        <Section
          title={t("modelPie.title")}
          subtitle={t("modelPie.desc")}
          icon={<Cpu className="h-4 w-4" />}
        >
          {modelSlices.length === 0 ? (
            <EmptyState title={t("modelPie.empty")} />
          ) : (
            <PieChart data={modelSlices} size={200} />
          )}
        </Section>
      </div>

      {/* 优化效果对比 */}
      <Section
        title={t("optimization.title")}
        subtitle={t("optimization.desc")}
        icon={<TrendingDown className="h-4 w-4" />}
        actions={
          hasCompare ? (
            <Badge variant={savingsPct >= 0 ? "success" : "warning"}>
              {savingsPct >= 0 ? t("optimization.saved") : t("optimization.increased")}{" "}
              {formatPercent(Math.abs(savingsPct), 1)}
            </Badge>
          ) : null
        }
      >
        {!hasCompare ? (
          <EmptyState title={t("optimization.empty")} />
        ) : (
          <LineChart
            labels={compareLabels}
            series={[
              {
                name: t("optimization.baselineSeries"),
                data: baselineSeries,
                color: "#ef4444",
              },
              {
                name: t("optimization.optimizedSeries"),
                data: optimizedSeries,
                color: "#22c55e",
                fill: true,
              },
            ]}
            height={240}
            formatY={(v) => formatNumber(v, 0)}
          />
        )}
      </Section>

      {/* 模型用量明细 */}
      <Section
        title={t("detail.title")}
        subtitle={t("detail.desc")}
        icon={<Cpu className="h-4 w-4" />}
        padded={false}
      >
        <DataTable
          columns={detailColumns}
          rows={modelRows}
          rowKey={(m, i) => `${m.model}-${i}`}
          loading={loading}
          emptyTitle={t("detail.empty")}
        />
      </Section>
    </PageShell>
  );
}
