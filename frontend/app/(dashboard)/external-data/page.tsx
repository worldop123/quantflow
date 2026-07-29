"use client";

/**
 * 外部数据源页(设计系统 v2 "Mission Control" 重写)。
 *
 * 功能保留(与旧版逐项对齐):
 * - 顶部 KPI(数据源总数 / 运行中 / 冷却中 / 错误数)— KpiStrip
 * - 采集器状态(6 个 adapter 的 running / cooldown / last_run / last_count / last_error)— DataTable
 * - 过滤器(source / data_type / symbol / asset_class)+ 重置
 * - 数据快照表格(点击行查看 payload 详情 + 生成 LLM 摘要按钮)
 * - 详情弹窗(payload + LLM 摘要 + fetch_error)
 * - 分页 + 手动刷新
 *
 * 数据来自 externalDataApi:list / listSources / generateLlmSummary。
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslations } from "next-intl";
import {
  Globe,
  RefreshCw,
  Loader2,
  Snowflake,
  Sparkles,
  Database,
  Filter,
  XCircle,
} from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Badge } from "@/components/ui/badge";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
} from "@/components/ui/dialog";
import { ScrollArea } from "@/components/ui/scroll-area";

import {
  externalDataApi,
  type ExternalSnapshotItem,
  type ExternalDataAdapterStatus,
} from "@/lib/api";
import { formatNumber, formatPrice, formatDateTime } from "@/lib/format";
import { cn } from "@/lib/utils";
import {
  PageShell,
  Section,
  KpiStrip,
  DataTable,
  LiveBadge,
  type ColumnDef,
} from "@/components/terminal";

const PAGE_SIZE = 20;

/** source → 颜色 + 中文名映射。 */
const SOURCE_META: Record<
  string,
  { color: string; nameZh: string; nameEn: string; category: string }
> = {
  coingecko: { color: "text-emerald-500", nameZh: "CoinGecko", nameEn: "CoinGecko", category: "crypto" },
  coinmarketcap: { color: "text-blue-500", nameZh: "CoinMarketCap", nameEn: "CoinMarketCap", category: "crypto" },
  coinglass: { color: "text-amber-500", nameZh: "Coinglass", nameEn: "Coinglass", category: "crypto-futures" },
  fred: { color: "text-purple-500", nameZh: "FRED 美联储", nameEn: "FRED", category: "macro" },
  alpha_vantage: { color: "text-orange-500", nameZh: "Alpha Vantage", nameEn: "Alpha Vantage", category: "stock/forex" },
  finnhub: { color: "text-rose-500", nameZh: "Finnhub", nameEn: "Finnhub", category: "stock/crypto/news" },
};

/** data_type → 中文标签。 */
const DATA_TYPE_LABEL: Record<string, string> = {
  ticker: "实时行情",
  global: "全球指数",
  trending: "热门币种",
  funding_rate: "资金费率",
  macro_indicator: "宏观指标",
  ohlcv_daily: "日 K 线",
  news_sentiment: "新闻情绪",
};

/** fetch_status → Badge 颜色 + 文本。 */
function statusBadge(status: string) {
  switch (status) {
    case "success":
      return { variant: "default" as const, label: "成功" };
    case "rate_limited":
      return { variant: "secondary" as const, label: "限流" };
    case "error":
      return { variant: "danger" as const, label: "错误" };
    case "skipped":
      return { variant: "outline" as const, label: "跳过" };
    default:
      return { variant: "outline" as const, label: status };
  }
}

export default function ExternalDataPage() {
  const t = useTranslations("externalDataPage");

  // 快照列表
  const [snapshots, setSnapshots] = useState<ExternalSnapshotItem[]>([]);
  const [snapLoading, setSnapLoading] = useState(true);
  const [snapError, setSnapError] = useState<string | null>(null);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);

  // 数据源状态
  const [adapters, setAdapters] = useState<ExternalDataAdapterStatus[]>([]);
  const [statusLoading, setStatusLoading] = useState(true);

  // 过滤条件
  const [sourceFilter, setSourceFilter] = useState("");
  const [dataTypeFilter, setDataTypeFilter] = useState("");
  const [symbolFilter, setSymbolFilter] = useState("");
  const [assetClassFilter, setAssetClassFilter] = useState("");
  const [refreshing, setRefreshing] = useState(false);

  // 选中查看 payload 的快照
  const [selectedSnapshot, setSelectedSnapshot] = useState<ExternalSnapshotItem | null>(null);
  // 生成摘要的 in-flight snapshot_id 集合
  const [generatingIds, setGeneratingIds] = useState<Set<string>>(new Set());

  const loadSnapshots = useCallback(async () => {
    setSnapLoading(true);
    setSnapError(null);
    try {
      const data = await externalDataApi.list({
        source: sourceFilter || undefined,
        data_type: dataTypeFilter || undefined,
        symbol: symbolFilter || undefined,
        asset_class: assetClassFilter || undefined,
        page,
        page_size: PAGE_SIZE,
      });
      setSnapshots(data?.items ?? []);
      setTotal(data?.total ?? 0);
    } catch (err) {
      setSnapError(err instanceof Error ? err.message : "加载外部数据快照失败");
    } finally {
      setSnapLoading(false);
    }
  }, [sourceFilter, dataTypeFilter, symbolFilter, assetClassFilter, page]);

  const loadStatus = useCallback(async () => {
    setStatusLoading(true);
    try {
      const data = await externalDataApi.listSources();
      setAdapters(data ?? []);
    } catch {
      // 状态加载失败不阻塞主列表
    } finally {
      setStatusLoading(false);
    }
  }, []);

  useEffect(() => {
    Promise.allSettled([loadSnapshots(), loadStatus()]);
  }, [loadSnapshots, loadStatus]);

  async function handleRefresh() {
    setRefreshing(true);
    await Promise.allSettled([loadSnapshots(), loadStatus()]);
    setRefreshing(false);
  }

  function handleResetFilters() {
    setSourceFilter("");
    setDataTypeFilter("");
    setSymbolFilter("");
    setAssetClassFilter("");
    setPage(1);
  }

  async function handleGenerateSummary(snap: ExternalSnapshotItem) {
    if (snap.llm_summary) {
      setSelectedSnapshot(snap);
      return;
    }
    setGeneratingIds((prev) => new Set(prev).add(snap.id));
    try {
      const updated = await externalDataApi.generateLlmSummary(snap.id);
      // 替换列表中的项
      setSnapshots((prev) =>
        prev.map((s) => (s.id === updated.id ? updated : s)),
      );
      if (selectedSnapshot?.id === updated.id) {
        setSelectedSnapshot(updated);
      }
    } catch {
      // 失败时静默(用户可点击重试)
    } finally {
      setGeneratingIds((prev) => {
        const next = new Set(prev);
        next.delete(snap.id);
        return next;
      });
    }
  }

  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));

  // 顶部 KPI 派生统计
  const runningCount = adapters.filter((a) => a.running).length;
  const cooldownCount = adapters.filter((a) => a.in_cooldown).length;
  const errorCount = adapters.filter((a) => Boolean(a.last_error)).length;

  /** 采集器状态列定义。 */
  const adapterColumns = useMemo<ColumnDef<ExternalDataAdapterStatus>[]>(
    () => [
      {
        key: "source",
        header: t("source"),
        render: (a) => {
          const meta = SOURCE_META[a.name];
          return (
            <span
              className={cn(
                "flex items-center gap-1.5 font-medium",
                meta?.color ?? "text-foreground",
              )}
            >
              <Globe className="h-3.5 w-3.5" />
              {meta?.nameZh ?? a.name}
            </span>
          );
        },
      },
      {
        key: "status",
        header: t("fetchStatus"),
        render: (a) =>
          a.in_cooldown ? (
            <Badge variant="secondary" className="gap-1">
              <Snowflake className="h-3 w-3" />
              {t("inCooldown")}
            </Badge>
          ) : a.running ? (
            <Badge variant="success" className="gap-1">
              {t("yes")}
            </Badge>
          ) : (
            <Badge variant="outline" className="gap-1">
              <XCircle className="h-3 w-3" />
              {t("no")}
            </Badge>
          ),
      },
      {
        key: "category",
        header: t("assetClass"),
        hideOnMobile: true,
        render: (a) => {
          const meta = SOURCE_META[a.name];
          return (
            <span className="text-xs text-muted-foreground">
              {meta?.category ?? "—"} · {a.poll_interval_sec}s
            </span>
          );
        },
      },
      {
        key: "lastRun",
        header: t("lastRun"),
        hideOnMobile: true,
        render: (a) => (
          <span className="text-xs text-muted-foreground">
            {a.last_run_at ? formatDateTime(a.last_run_at) : "—"}
          </span>
        ),
      },
      {
        key: "lastCount",
        header: t("lastCount"),
        align: "right",
        render: (a) => formatNumber(a.last_count, 0),
      },
      {
        key: "cooldown",
        header: t("cooldownRemaining"),
        align: "right",
        hideOnMobile: true,
        render: (a) =>
          a.in_cooldown && a.cooldown_remaining_sec > 0
            ? `${formatNumber(a.cooldown_remaining_sec, 0)}${t("seconds")}`
            : "—",
      },
      {
        key: "lastError",
        header: t("lastError"),
        render: (a) => (
          <span
            className={cn(
              "block max-w-[280px] truncate font-mono text-[11px]",
              a.last_error ? "text-danger" : "text-muted-foreground",
            )}
            title={a.last_error ?? undefined}
          >
            {a.last_error ? a.last_error.slice(0, 120) : t("noError")}
          </span>
        ),
      },
    ],
    [t],
  );

  /** 数据快照列定义。 */
  const snapshotColumns = useMemo<ColumnDef<ExternalSnapshotItem>[]>(
    () => [
      {
        key: "source",
        header: t("source"),
        render: (s) => {
          const meta = SOURCE_META[s.source];
          return (
            <span
              className={cn(
                "font-mono text-xs",
                meta?.color ?? "text-muted-foreground",
              )}
            >
              {s.source}
            </span>
          );
        },
      },
      {
        key: "dataType",
        header: t("dataType"),
        render: (s) => (
          <span className="text-xs">
            {DATA_TYPE_LABEL[s.data_type] ?? s.data_type}
          </span>
        ),
      },
      {
        key: "symbol",
        header: t("symbol"),
        render: (s) => <span className="font-medium">{s.symbol ?? "—"}</span>,
      },
      {
        key: "value",
        header: t("value"),
        align: "right",
        render: (s) =>
          s.value != null
            ? s.value >= 1
              ? formatPrice(s.value, s.value >= 100 ? 2 : 4)
              : formatNumber(s.value, 6)
            : "—",
      },
      {
        key: "assetClass",
        header: t("assetClass"),
        align: "right",
        hideOnMobile: true,
        render: (s) => (
          <span className="text-xs text-muted-foreground">{s.asset_class}</span>
        ),
      },
      {
        key: "fetchStatus",
        header: t("fetchStatus"),
        hideOnMobile: true,
        render: (s) => {
          const meta = statusBadge(s.fetch_status);
          return <Badge variant={meta.variant}>{meta.label}</Badge>;
        },
      },
      {
        key: "snapshotAt",
        header: t("snapshotAt"),
        hideOnMobile: true,
        render: (s) => (
          <span className="text-xs text-muted-foreground">
            {formatDateTime(s.snapshot_at)}
          </span>
        ),
      },
      {
        key: "actions",
        header: t("generateSummary"),
        align: "right",
        render: (s) => (
          <Button
            variant="ghost"
            size="sm"
            className="h-7 gap-1 px-2 text-xs"
            onClick={(e) => {
              e.stopPropagation();
              handleGenerateSummary(s);
            }}
            disabled={generatingIds.has(s.id)}
          >
            {generatingIds.has(s.id) ? (
              <>
                <Loader2 className="h-3 w-3 animate-spin" />
                {t("generating")}
              </>
            ) : (
              <>
                <Sparkles className="h-3 w-3" />
                {t("generateSummary")}
              </>
            )}
          </Button>
        ),
      },
    ],
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [t, generatingIds, selectedSnapshot],
  );

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<Globe className="h-5 w-5" />}
      status={
        <LiveBadge
          state={runningCount > 0 ? "live" : "offline"}
          label={runningCount > 0 ? t("running") : t("no")}
        />
      }
      actions={
        <Button
          variant="outline"
          size="sm"
          onClick={handleRefresh}
          disabled={refreshing}
        >
          <RefreshCw className={cn("h-4 w-4", refreshing && "animate-spin")} />
          {t("refresh")}
        </Button>
      }
    >
      {/* 顶部 KPI — 一体式指标带 */}
      <KpiStrip
        items={[
          {
            label: t("pollerStatus"),
            value: formatNumber(adapters.length, 0),
            hint: "数据源总数",
          },
          {
            label: t("running"),
            value: formatNumber(runningCount, 0),
            tone: runningCount > 0 ? "up" : "neutral",
            hint: t("yes"),
          },
          {
            label: t("inCooldown"),
            value: formatNumber(cooldownCount, 0),
            tone: cooldownCount > 0 ? "down" : "neutral",
            hint: cooldownCount > 0 ? "存在冷却" : "正常",
          },
          {
            label: t("lastError"),
            value: formatNumber(errorCount, 0),
            tone: errorCount > 0 ? "down" : "up",
            hint: errorCount > 0 ? "存在错误" : t("noError"),
          },
        ]}
      />

      {/* 采集器状态 */}
      <Section
        title={t("pollerStatus")}
        subtitle={t("pollerStatusDesc")}
        icon={<Database className="h-4 w-4" />}
        padded={false}
      >
        <DataTable
          columns={adapterColumns}
          rows={adapters}
          rowKey={(a) => a.name}
          loading={statusLoading}
          emptyTitle={t("snapshotsEmpty")}
        />
      </Section>

      {/* 过滤器 */}
      <Section
        title={t("filters")}
        subtitle={t("filtersDesc")}
        icon={<Filter className="h-4 w-4" />}
      >
        <div className="space-y-3">
          <div className="grid grid-cols-1 gap-3 lg:grid-cols-2 xl:grid-cols-4">
            <div className="space-y-1">
              <label className="text-xs text-muted-foreground">{t("source")}</label>
              <Input
                className="h-8"
                placeholder="coingecko / coinmarketcap / ..."
                value={sourceFilter}
                onChange={(e) => {
                  setSourceFilter(e.target.value);
                  setPage(1);
                }}
              />
            </div>
            <div className="space-y-1">
              <label className="text-xs text-muted-foreground">{t("dataType")}</label>
              <Input
                className="h-8"
                placeholder="ticker / global / funding_rate / ..."
                value={dataTypeFilter}
                onChange={(e) => {
                  setDataTypeFilter(e.target.value);
                  setPage(1);
                }}
              />
            </div>
            <div className="space-y-1">
              <label className="text-xs text-muted-foreground">{t("symbol")}</label>
              <Input
                className="h-8"
                placeholder="BTC / SPY / FEDFUNDS"
                value={symbolFilter}
                onChange={(e) => {
                  setSymbolFilter(e.target.value);
                  setPage(1);
                }}
              />
            </div>
            <div className="space-y-1">
              <label className="text-xs text-muted-foreground">{t("assetClass")}</label>
              <Input
                className="h-8"
                placeholder="crypto / stock / forex / macro"
                value={assetClassFilter}
                onChange={(e) => {
                  setAssetClassFilter(e.target.value);
                  setPage(1);
                }}
              />
            </div>
          </div>
          <div className="flex items-center justify-between pt-1">
            <span className="text-xs text-muted-foreground">
              {formatNumber(total, 0)} 条
            </span>
            <Button variant="ghost" size="sm" className="h-7" onClick={handleResetFilters}>
              {t("resetFilters")}
            </Button>
          </div>
        </div>
      </Section>

      {/* 数据快照 */}
      <Section
        title={t("snapshots")}
        subtitle={t("snapshotsDesc")}
        icon={<Database className="h-4 w-4" />}
        padded={false}
        actions={
          total > PAGE_SIZE ? (
            <div className="flex items-center gap-2">
              <span className="text-xs text-muted-foreground">
                {page} / {totalPages}
              </span>
              <Button
                variant="outline"
                size="sm"
                className="h-7"
                disabled={page <= 1}
                onClick={() => setPage((p) => Math.max(1, p - 1))}
              >
                上一页
              </Button>
              <Button
                variant="outline"
                size="sm"
                className="h-7"
                disabled={page >= totalPages}
                onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
              >
                下一页
              </Button>
            </div>
          ) : undefined
        }
      >
        {snapError ? (
          <div className="flex items-center justify-between gap-2 p-4 text-sm text-danger">
            <span>{snapError}</span>
            <Button variant="outline" size="sm" onClick={loadSnapshots}>
              {t("retry")}
            </Button>
          </div>
        ) : (
          <DataTable
            columns={snapshotColumns}
            rows={snapshots}
            rowKey={(s) => s.id}
            loading={snapLoading && snapshots.length === 0}
            emptyTitle={t("snapshotsEmpty")}
            onRowClick={(s) => setSelectedSnapshot(s)}
            stickyActions
            className="max-h-[640px] overflow-y-auto"
          />
        )}
      </Section>

      {/* 详情弹窗(展示 payload + LLM 摘要) */}
      <Dialog
        open={!!selectedSnapshot}
        onOpenChange={(open) => !open && setSelectedSnapshot(null)}
      >
        <DialogContent className="max-w-2xl">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <Database className="h-4 w-4 text-primary" />
              {selectedSnapshot
                ? `${selectedSnapshot.source} · ${
                    DATA_TYPE_LABEL[selectedSnapshot.data_type] ??
                    selectedSnapshot.data_type
                  }${selectedSnapshot.symbol ? ` · ${selectedSnapshot.symbol}` : ""}`
                : ""}
            </DialogTitle>
            <DialogDescription>
              {selectedSnapshot
                ? `${selectedSnapshot.asset_class} · ${formatDateTime(selectedSnapshot.snapshot_at)}`
                : ""}
            </DialogDescription>
          </DialogHeader>
          {selectedSnapshot && (
            <ScrollArea className="max-h-[70vh]">
              <div className="space-y-4 px-1">
                <div>
                  <div className="mb-1 text-xs font-medium text-muted-foreground">
                    {t("value")}
                  </div>
                  <div className="font-mono text-lg">
                    {selectedSnapshot.value != null
                      ? formatNumber(selectedSnapshot.value, 4)
                      : "—"}
                  </div>
                </div>
                <div>
                  <div className="mb-1 flex items-center justify-between">
                    <span className="text-xs font-medium text-muted-foreground">
                      {t("llmSummary")}
                    </span>
                    <Button
                      variant="outline"
                      size="sm"
                      className="h-7 gap-1 text-xs"
                      onClick={() => handleGenerateSummary(selectedSnapshot)}
                      disabled={generatingIds.has(selectedSnapshot.id)}
                    >
                      {generatingIds.has(selectedSnapshot.id) ? (
                        <>
                          <Loader2 className="h-3 w-3 animate-spin" />
                          {t("generating")}
                        </>
                      ) : (
                        <>
                          <Sparkles className="h-3 w-3" />
                          {t("generateSummary")}
                        </>
                      )}
                    </Button>
                  </div>
                  <div className="rounded-md border border-border bg-muted/30 p-3 text-sm">
                    {selectedSnapshot.llm_summary || (
                      <span className="text-muted-foreground">
                        {t("snapshotsEmpty")}
                      </span>
                    )}
                  </div>
                </div>
                <div>
                  <div className="mb-1 text-xs font-medium text-muted-foreground">
                    {t("payload")}
                  </div>
                  <pre className="rounded-md border border-border bg-muted/30 p-3 text-xs leading-tight">
                    {JSON.stringify(selectedSnapshot.payload, null, 2)}
                  </pre>
                </div>
                {selectedSnapshot.fetch_error && (
                  <div className="rounded-md border border-danger/30 bg-danger/5 p-3 text-xs text-danger">
                    {selectedSnapshot.fetch_error}
                  </div>
                )}
              </div>
            </ScrollArea>
          )}
        </DialogContent>
      </Dialog>
    </PageShell>
  );
}
