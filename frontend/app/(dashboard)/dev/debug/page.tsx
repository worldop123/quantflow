"use client";

/**
 * 开发者「策略调试」页面(设计系统 v2 "Mission Control" 重写)。
 *
 * 展示 AI 决策日志(DecisionLog),供开发者调试策略效果。
 * 数据源:GET /api/v1/dev/decisions(developer 仅本租户,super_admin 跨租户)。
 *
 * 功能:
 * - 按 trader_id 过滤决策;
 * - 分页浏览决策历史;
 * - 点击行展开查看 prompt_summary 与 decision_json 全文。
 *
 * 结构:PageShell → KpiStrip(3 项)→ Section(过滤条并入标题栏 + DataTable)→ 分页条。
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Terminal,
  RefreshCw,
  AlertCircle,
  ChevronLeft,
  ChevronRight,
  ChevronDown,
  ChevronRight as ChevronRightIcon,
  Gauge,
} from "lucide-react";
import { useTranslations } from "next-intl";

import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { devApi, type DevDecisionLogItem } from "@/lib/api";
import { formatTime } from "@/lib/format";
import { cn } from "@/lib/utils";
import {
  PageShell,
  Section,
  KpiStrip,
  DataTable,
  type ColumnDef,
} from "@/components/terminal";

const PAGE_SIZE = 20;

export default function DevDebugPage() {
  const t = useTranslations("devDebugPage");
  const tc = useTranslations("common");
  const [items, setItems] = useState<DevDecisionLogItem[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [traderIdInput, setTraderIdInput] = useState("");
  const [traderId, setTraderId] = useState<string | undefined>(undefined);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [expanded, setExpanded] = useState<Set<string>>(new Set());

  function toggleExpand(id: string) {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await devApi.listDecisions({
        page,
        page_size: PAGE_SIZE,
        trader_id: traderId,
      });
      setItems(res.items);
      setTotal(res.total);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [page, traderId, t]);

  useEffect(() => {
    load();
  }, [load]);

  function applyFilter() {
    const v = traderIdInput.trim();
    setTraderId(v || undefined);
    setPage(1);
  }

  function clearFilter() {
    setTraderIdInput("");
    setTraderId(undefined);
    setPage(1);
  }

  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));

  /** 决策日志表格列定义(声明式,DataTable 渲染;点击行展开详情)。 */
  const columns = useMemo<ColumnDef<DevDecisionLogItem>[]>(
    () => [
      {
        key: "expander",
        header: "",
        render: (d) => (
          <span className="text-muted-foreground">
            {expanded.has(d.id) ? (
              <ChevronDown className="h-4 w-4" />
            ) : (
              <ChevronRightIcon className="h-4 w-4" />
            )}
          </span>
        ),
      },
      {
        key: "time",
        header: t("table.time"),
        render: (d) => (
          <span className="whitespace-nowrap font-mono text-xs text-muted-foreground">
            {formatTime(d.timestamp)}
          </span>
        ),
      },
      {
        key: "trader",
        header: t("table.trader"),
        hideOnMobile: true,
        render: (d) => (
          <span
            className="font-mono text-xs text-muted-foreground"
            title={d.trader_id}
          >
            {d.trader_id.slice(0, 8)}…
          </span>
        ),
      },
      {
        key: "model",
        header: t("table.model"),
        render: (d) => (
          <Badge variant="muted" className="font-normal">
            {d.model || "—"}
          </Badge>
        ),
      },
      {
        key: "latency",
        header: t("table.latency"),
        align: "right",
        hideOnMobile: true,
        render: (d) => {
          const slow = d.latency_ms != null && d.latency_ms > 5000;
          return (
            <span
              className={cn(
                "inline-flex items-center gap-1 font-mono text-xs text-muted-foreground",
                slow && "text-warning",
              )}
            >
              <Gauge className="h-3 w-3" />
              {d.latency_ms != null ? `${d.latency_ms} ms` : "—"}
            </span>
          );
        },
      },
      {
        key: "summary",
        header: t("table.summary"),
        render: (d) =>
          expanded.has(d.id) ? (
            <div className="space-y-2 py-1">
              <div>
                <div className="mb-1 text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">
                  {t("promptSummary")}
                </div>
                <pre className="whitespace-pre-wrap break-all rounded-md border border-border bg-muted/30 p-2 font-mono text-xs leading-relaxed text-foreground">
                  {d.prompt_summary || "—"}
                </pre>
              </div>
              <div>
                <div className="mb-1 text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">
                  {t("decisionJson")}
                </div>
                <pre className="whitespace-pre-wrap break-all rounded-md border border-border bg-muted/30 p-2 font-mono text-xs leading-relaxed text-foreground">
                  {JSON.stringify(d.decision_json, null, 2)}
                </pre>
              </div>
            </div>
          ) : (
            <div className="max-w-[400px] truncate font-mono text-xs text-muted-foreground">
              {d.prompt_summary || "—"}
            </div>
          ),
      },
    ],
    [t, expanded],
  );

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<Terminal className="h-5 w-5" />}
      actions={
        <Button variant="outline" size="sm" onClick={load} disabled={loading}>
          <RefreshCw className={cn("h-4 w-4", loading && "animate-spin")} />
          {tc("refresh")}
        </Button>
      }
    >
      {error && (
        <div className="mb-4 flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger sm:mb-6">
          <AlertCircle className="h-4 w-4 shrink-0" />
          {error}
        </div>
      )}

      {/* 一体式 KPI 指标带 */}
      <KpiStrip
        items={[
          { label: t("kpi.total"), value: total, hint: t("kpi.totalHint") },
          {
            label: t("kpi.page"),
            value: `${page} / ${totalPages}`,
            hint: t("kpi.pageHint"),
          },
          {
            label: t("kpi.filter"),
            value: traderId ? `${traderId.slice(0, 12)}…` : t("kpi.allTraders"),
            hint: traderId ? t("kpi.filterApplied") : t("kpi.filterNone"),
          },
        ]}
      />

      {/* 决策日志表(过滤条并入分区标题栏) */}
      <Section
        title={t("tableTitle")}
        icon={<Terminal className="h-4 w-4" />}
        padded={false}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <Input
              placeholder={t("filterPlaceholder")}
              value={traderIdInput}
              onChange={(e) => setTraderIdInput(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && applyFilter()}
              className="h-8 w-44 font-mono text-xs sm:w-56"
            />
            <Button size="sm" className="h-8" onClick={applyFilter}>
              {t("apply")}
            </Button>
            {traderId && (
              <Button
                size="sm"
                variant="ghost"
                className="h-8"
                onClick={clearFilter}
              >
                {t("clear")}
              </Button>
            )}
            <span className="text-xs text-muted-foreground">
              {t("totalDecisions", { total })}
            </span>
          </div>
        }
      >
        <DataTable
          columns={columns}
          rows={items}
          rowKey={(d) => d.id}
          loading={loading}
          onRowClick={(d) => toggleExpand(d.id)}
          emptyTitle={t("emptyTitle")}
          emptyDescription={t("emptyDesc")}
        />
      </Section>

      {/* 分页 */}
      {total > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-muted-foreground">
          <span>{t("totalCount", { total })}</span>
          <div className="flex items-center gap-2">
            <Button
              variant="outline"
              size="sm"
              disabled={page <= 1 || loading}
              onClick={() => setPage((p) => Math.max(1, p - 1))}
            >
              <ChevronLeft className="h-4 w-4" />
              {t("prevPage")}
            </Button>
            <span className="font-mono tabular-nums">
              {page} / {totalPages}
            </span>
            <Button
              variant="outline"
              size="sm"
              disabled={page >= totalPages || loading}
              onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
            >
              {t("nextPage")}
              <ChevronRight className="h-4 w-4" />
            </Button>
          </div>
        </div>
      )}
    </PageShell>
  );
}
