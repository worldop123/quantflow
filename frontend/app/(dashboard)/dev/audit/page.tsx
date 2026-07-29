"use client";

/**
 * 开发者「审计只读」页面(设计系统 v2 "Mission Control" 重写)。
 *
 * 调用 GET /api/v1/dev/audit(devApi.listAuditLogs):
 * - developer 仅本租户审计日志(RLS 约束);
 * - super_admin 跨租户全量审计;
 * - 与 /admin/audit 区别:鉴权放宽到 developer,字段简化(无 tenant_name 聚合)。
 *
 * 功能:搜索 action / 资源类型筛选 / 时间范围 / 分页(可调每页条数)/ 详情展开。
 *
 * 结构:PageShell → KpiStrip(4 项)→ Section(工具条并入标题栏 + DataTable)→ 分页条。
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  ScrollText,
  RefreshCw,
  Search,
  ChevronLeft,
  ChevronRight,
  ChevronDown,
  ChevronRight as ChevronRightIcon,
  ListTree,
} from "lucide-react";
import { useTranslations } from "next-intl";

import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { devApi, type DevAuditLogItem } from "@/lib/api";
import { formatTime } from "@/lib/format";
import { cn } from "@/lib/utils";
import {
  PageShell,
  Section,
  KpiStrip,
  DataTable,
  type ColumnDef,
} from "@/components/terminal";

/* ----------------------------- 工具 ----------------------------- */

function actionVariant(
  action: string,
): "info" | "warning" | "danger" | "success" | "muted" {
  if (
    action.includes("delete") ||
    action.includes("disable") ||
    action.includes("stop")
  ) {
    return "danger";
  }
  if (action.includes("update") || action.includes("edit")) {
    return "warning";
  }
  if (
    action.includes("enable") ||
    action.includes("start") ||
    action.includes("create")
  ) {
    return "success";
  }
  if (action.startsWith("admin.") || action.startsWith("plugin.")) {
    return "info";
  }
  return "muted";
}

const RESOURCE_TYPE_VALUES = [
  "all",
  "tenant",
  "user",
  "trader",
  "risk_config",
  "models_config",
  "exchanges_config",
  "system_config",
  "plugin_submission",
] as const;

const PAGE_SIZE_OPTIONS = [20, 50, 100];

/* ----------------------------- 页面 ----------------------------- */

export default function DevAuditPage() {
  const t = useTranslations("devAuditPage");
  const tc = useTranslations("common");
  const [items, setItems] = useState<DevAuditLogItem[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(50);
  const [searchInput, setSearchInput] = useState("");
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState<string>("");
  const [startDate, setStartDate] = useState("");
  const [endDate, setEndDate] = useState("");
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
      const res = await devApi.listAuditLogs({
        page,
        page_size: pageSize,
        search: search || undefined,
        filter: filter || undefined,
        start: startDate ? new Date(startDate).toISOString() : undefined,
        end: endDate ? new Date(endDate).toISOString() : undefined,
      });
      setItems(res.items);
      setTotal(res.total);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [page, pageSize, search, filter, startDate, endDate, t]);

  useEffect(() => {
    load();
  }, [load]);

  function handleSearch() {
    setSearch(searchInput);
    setPage(1);
  }

  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  const filteredLabel = t(`resourceTypes.${filter || "all"}`);

  /** 审计表格列定义(声明式,DataTable 渲染;有 detail 的行可点击展开)。 */
  const columns = useMemo<ColumnDef<DevAuditLogItem>[]>(
    () => [
      {
        key: "expander",
        header: "",
        render: (l) => {
          const hasDetail = Object.keys(l.detail ?? {}).length > 0;
          if (!hasDetail) return null;
          return (
            <span className="text-muted-foreground">
              {expanded.has(l.id) ? (
                <ChevronDown className="h-4 w-4" />
              ) : (
                <ChevronRightIcon className="h-4 w-4" />
              )}
            </span>
          );
        },
      },
      {
        key: "time",
        header: t("table.time"),
        render: (l) => (
          <span className="whitespace-nowrap font-mono text-xs text-muted-foreground">
            {formatTime(l.created_at)}
          </span>
        ),
      },
      {
        key: "action",
        header: t("table.action"),
        render: (l) => (
          <Badge variant={actionVariant(l.action)} className="font-normal">
            {l.action}
          </Badge>
        ),
      },
      {
        key: "user",
        header: t("table.user"),
        hideOnMobile: true,
        render: (l) => (
          <span className="text-xs text-muted-foreground">
            {l.user_email || "—"}
          </span>
        ),
      },
      {
        key: "resourceType",
        header: t("table.resourceType"),
        hideOnMobile: true,
        render: (l) => (
          <span className="font-mono text-xs text-muted-foreground">
            {l.resource_type ?? "—"}
          </span>
        ),
      },
      {
        key: "resourceId",
        header: t("table.resourceId"),
        hideOnMobile: true,
        render: (l) => (
          <span className="font-mono text-xs text-muted-foreground">
            {l.resource_id ? (
              <span title={l.resource_id}>{l.resource_id.slice(0, 8)}…</span>
            ) : (
              "—"
            )}
          </span>
        ),
      },
      {
        key: "detail",
        header: t("table.detail"),
        render: (l) => {
          const hasDetail = Object.keys(l.detail ?? {}).length > 0;
          if (!hasDetail) {
            return <span className="text-xs text-muted-foreground">—</span>;
          }
          return expanded.has(l.id) ? (
            <pre className="max-w-[420px] whitespace-pre-wrap break-all rounded-md border border-border bg-muted/30 p-2 font-mono text-xs leading-relaxed text-foreground">
              {JSON.stringify(l.detail, null, 2)}
            </pre>
          ) : (
            <pre className="max-w-[420px] truncate font-mono text-xs text-muted-foreground">
              {JSON.stringify(l.detail)}
            </pre>
          );
        },
      },
      {
        key: "ip",
        header: t("table.ip"),
        hideOnMobile: true,
        render: (l) => (
          <span className="font-mono text-xs text-muted-foreground">
            {l.ip ?? "—"}
          </span>
        ),
      },
    ],
    [t, expanded],
  );

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<ScrollText className="h-5 w-5" />}
      actions={
        <Button variant="outline" size="sm" onClick={load} disabled={loading}>
          <RefreshCw className={cn("h-4 w-4", loading && "animate-spin")} />
          {tc("refresh")}
        </Button>
      }
    >
      {error && (
        <div className="mb-4 flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger sm:mb-6">
          {error}
        </div>
      )}

      {/* 一体式 KPI 指标带 */}
      <KpiStrip
        items={[
          {
            label: t("kpi.total"),
            value: total,
            hint: t("kpi.totalHint", { total }),
          },
          {
            label: t("kpi.page"),
            value: `${page} / ${totalPages}`,
            hint: t("kpi.pageHint"),
          },
          {
            label: t("kpi.filter"),
            value: filteredLabel,
            hint: filter ? t("kpi.filterApplied") : t("kpi.filterNone"),
          },
          {
            label: t("kpi.pageSize"),
            value: pageSize,
            hint: t("kpi.pageSizeHint"),
          },
        ]}
      />

      {/* 审计表(搜索 / 筛选 / 时间范围并入分区标题栏) */}
      <Section
        title={t("tableTitle")}
        icon={<ListTree className="h-4 w-4" />}
        padded={false}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <div className="relative">
              <Search className="absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
              <Input
                className="h-8 w-48 pl-8 text-xs sm:w-60"
                placeholder={t("searchPlaceholder")}
                value={searchInput}
                onChange={(e) => setSearchInput(e.target.value)}
                onKeyDown={(e) => e.key === "Enter" && handleSearch()}
              />
            </div>
            <Select
              value={filter || "all"}
              onValueChange={(v) => {
                setFilter(v === "all" ? "" : v);
                setPage(1);
              }}
            >
              <SelectTrigger className="h-8 w-28 text-xs sm:w-36">
                <SelectValue placeholder={t("resourceType")} />
              </SelectTrigger>
              <SelectContent>
                {RESOURCE_TYPE_VALUES.map((v) => (
                  <SelectItem key={v} value={v}>
                    {t(`resourceTypes.${v}`)}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <Input
              type="date"
              className="h-8 w-32 text-xs sm:w-36"
              value={startDate}
              onChange={(e) => {
                setStartDate(e.target.value);
                setPage(1);
              }}
            />
            <span className="text-xs text-muted-foreground">{t("dateTo")}</span>
            <Input
              type="date"
              className="h-8 w-32 text-xs sm:w-36"
              value={endDate}
              onChange={(e) => {
                setEndDate(e.target.value);
                setPage(1);
              }}
            />
          </div>
        }
      >
        <DataTable
          columns={columns}
          rows={items}
          rowKey={(l) => l.id}
          loading={loading}
          onRowClick={(l) => {
            if (Object.keys(l.detail ?? {}).length > 0) toggleExpand(l.id);
          }}
          emptyTitle={t("emptyTitle")}
          emptyDescription={t("emptyDesc")}
        />
      </Section>

      {/* 分页(含每页条数) */}
      {total > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-muted-foreground">
          <div className="flex flex-wrap items-center gap-2">
            <span>{t("totalCount", { total })}</span>
            <Select
              value={String(pageSize)}
              onValueChange={(v) => {
                setPageSize(Number(v));
                setPage(1);
              }}
            >
              <SelectTrigger className="h-8 w-24">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {PAGE_SIZE_OPTIONS.map((s) => (
                  <SelectItem key={s} value={String(s)}>
                    {t("pageSizeOption", { size: s })}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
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
