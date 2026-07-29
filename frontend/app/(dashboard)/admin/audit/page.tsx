"use client";

/**
 * 审计日志(设计系统 v2 "Mission Control" 重写,G5 重构)
 *
 * 功能保留(与旧版逐项对齐):
 * - getAuditLogs 分页加载(page / page_size / search / filter / start / end)
 * - 动作前缀快捷过滤 chips(点击 chip 按 action 前缀过滤,复用 search 字段)+ 清除过滤
 * - 搜索(回车)+ 资源类型筛选 + 日期范围(start / end)
 * - KpiStrip:总记录数 / 本页条数 / 已展开详情 / 当前页-总页
 * - 行详情展开(AuditDetailViewer)+ 一键全部展开/收起
 * - CSV 导出(当前筛选条件下本页数据,BOM + 字段转义)
 * - 分页:每页 20/50/100
 */

import { useCallback, useEffect, useState } from "react";
import { useTranslations } from "next-intl";
import {
  ChevronLeft,
  ChevronRight,
  ChevronsDownUp,
  ChevronsUpDown,
  Download,
  RefreshCw,
  ScrollText,
  Search,
} from "lucide-react";

import {
  DataTable,
  KpiStrip,
  PageShell,
  Section,
  type ColumnDef,
} from "@/components/terminal";
import { AuditDetailViewer } from "@/components/admin/audit-detail-viewer";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  adminApi,
  type AdminAuditLog,
  type PageResponse,
} from "@/lib/api";
import { formatTime, formatNumber } from "@/lib/format";
import { cn } from "@/lib/utils";

/** 审计操作 action 前缀分类(用于 Badge 颜色)。 */
function actionVariant(action: string): "info" | "warning" | "danger" | "success" | "muted" {
  if (action.includes("delete") || action.includes("disable") || action.includes("stop")) {
    return "danger";
  }
  if (action.includes("update") || action.includes("edit")) {
    return "warning";
  }
  if (action.includes("enable") || action.includes("start")) {
    return "success";
  }
  if (action.startsWith("admin.")) {
    return "info";
  }
  return "muted";
}

const PAGE_SIZE_OPTIONS = [20, 50, 100];

/** 资源类型筛选选项(value 与后端 filter 参数对齐)。 */
const RESOURCE_TYPE_VALUES = [
  "all",
  "tenant",
  "user",
  "trader",
  "plugin_submission",
  "risk_config",
  "risk_rule",
  "models_config",
  "exchanges_config",
  "system_config",
  "notification_template",
  "plan_template",
  "api_key",
] as const;

/** 动作前缀快捷过滤 chips(点击 chip 即按 action 前缀过滤)。 */
const ACTION_PREFIX_CHIPS = [
  "tenant.",
  "user.",
  "trader.",
  "config.",
  "batch.",
  "plugin.",
  "risk.",
] as const;

/** CSV 字段转义:含逗号/引号/换行的字段用双引号包裹,内部双引号转义。 */
function csvEscape(value: unknown): string {
  if (value == null) return "";
  const s = typeof value === "string" ? value : JSON.stringify(value);
  if (/[",\n\r]/.test(s)) {
    return `"${s.replace(/"/g, '""')}"`;
  }
  return s;
}

export default function AdminAuditPage() {
  const t = useTranslations("adminAuditPage");
  const tc = useTranslations("common");

  const [data, setData] = useState<PageResponse<AdminAuditLog> | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(50);
  const [search, setSearch] = useState("");
  const [searchInput, setSearchInput] = useState("");
  const [filter, setFilter] = useState<string>("");
  const [startDate, setStartDate] = useState("");
  const [endDate, setEndDate] = useState("");
  // 详情展开的日志 ID 集合(点击切换)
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
      const res = await adminApi.getAuditLogs({
        page,
        page_size: pageSize,
        search: search || undefined,
        filter: filter || undefined,
        start: startDate || undefined,
        end: endDate || undefined,
      });
      setData(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [page, pageSize, search, filter, startDate, endDate, t]);

  useEffect(() => {
    void load();
  }, [load]);

  function handleSearch() {
    setSearch(searchInput);
    setPage(1);
  }

  /** 动作前缀快捷过滤:点击 chip 设置 search 为前缀。 */
  function applyActionPrefix(prefix: string) {
    setSearchInput(prefix);
    setSearch(prefix);
    setPage(1);
  }

  /** 一键展开/收起所有详情(仅对当前页有 detail 的行生效)。 */
  function expandAll() {
    if (!data) return;
    const ids = data.items
      .filter((l) => Object.keys(l.detail ?? {}).length > 0)
      .map((l) => l.id);
    setExpanded(new Set(ids));
  }
  function collapseAll() {
    setExpanded(new Set());
  }

  /**
   * CSV 导出:仅导出当前筛选条件下的本页数据。
   * 全量导出通过调大 page_size=100 + 多次导出聚合(避免前端拉全量内存压力大)。
   */
  function exportCsv() {
    if (!data || data.items.length === 0) return;
    const headers = [
      t("csv.time"),
      t("csv.action"),
      t("csv.tenant"),
      t("csv.userEmail"),
      t("csv.resourceType"),
      t("csv.resourceId"),
      t("csv.detailJson"),
      t("csv.ip"),
    ];
    const rows = data.items.map((l) =>
      [
        formatTime(l.created_at),
        l.action,
        l.tenant_name ?? "",
        l.user_email ?? "",
        l.resource_type ?? "",
        l.resource_id ?? "",
        JSON.stringify(l.detail ?? {}),
        l.ip ?? "",
      ]
        .map(csvEscape)
        .join(","),
    );
    const csv = "﻿" + headers.map(csvEscape).join(",") + "\n" + rows.join("\n");
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    const ts = new Date().toISOString().slice(0, 19).replace(/[:T]/g, "-");
    link.download = `audit-logs-${ts}-page${page}.csv`;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
  }

  const total = data?.total ?? 0;
  const totalPages = Math.ceil(total / pageSize) || 1;
  const hasExpandable = data
    ? data.items.some((l) => Object.keys(l.detail ?? {}).length > 0)
    : false;
  const allExpanded =
    data && data.items.length > 0
      ? data.items
          .filter((l) => Object.keys(l.detail ?? {}).length > 0)
          .every((l) => expanded.has(l.id))
      : false;

  const columns: ColumnDef<AdminAuditLog>[] = [
    {
      key: "time",
      header: t("table.time"),
      render: (l) => (
        <div className="whitespace-nowrap">
          <div className="font-mono text-xs text-muted-foreground">
            {formatTime(l.created_at)}
          </div>
          <div className="font-mono text-[11px] text-muted-foreground/70">
            {(l.created_at ?? "").slice(0, 10)}
          </div>
        </div>
      ),
      className: "w-36",
    },
    {
      key: "action",
      header: t("table.action"),
      render: (l) => (
        <Badge variant={actionVariant(l.action)} className="whitespace-nowrap font-normal">
          {l.action}
        </Badge>
      ),
    },
    {
      key: "tenant",
      header: t("table.tenant"),
      hideOnMobile: true,
      render: (l) => (
        <span className="text-sm text-muted-foreground">{l.tenant_name || "—"}</span>
      ),
    },
    {
      key: "user",
      header: t("table.user"),
      hideOnMobile: true,
      render: (l) => (
        <span className="text-sm text-muted-foreground">{l.user_email || "—"}</span>
      ),
    },
    {
      key: "resourceType",
      header: t("table.resourceType"),
      hideOnMobile: true,
      render: (l) => (
        <span className="font-mono text-xs text-muted-foreground">{l.resource_type ?? "—"}</span>
      ),
    },
    {
      key: "resourceId",
      header: t("table.resourceId"),
      hideOnMobile: true,
      render: (l) => (
        <span className="font-mono text-xs text-muted-foreground">{l.resource_id ?? "—"}</span>
      ),
    },
    {
      key: "detail",
      header: t("table.detail"),
      render: (l) => {
        const hasDetail = Object.keys(l.detail ?? {}).length > 0;
        const isOpen = expanded.has(l.id);
        return hasDetail ? (
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              toggleExpand(l.id);
            }}
            className="block w-full text-left"
            aria-expanded={isOpen}
            title={isOpen ? t("table.collapseHint") : t("table.expandHint")}
          >
            <AuditDetailViewer detail={l.detail} expanded={isOpen} />
          </button>
        ) : (
          <span className="text-xs text-muted-foreground">—</span>
        );
      },
      className: "max-w-[460px]",
    },
    {
      key: "ip",
      header: "IP",
      hideOnMobile: true,
      render: (l) => (
        <span className="font-mono text-xs text-muted-foreground">{l.ip ?? "—"}</span>
      ),
    },
  ];

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<ScrollText className="h-5 w-5" />}
      actions={
        <>
          {hasExpandable ? (
            <Button
              variant="ghost"
              size="sm"
              onClick={allExpanded ? collapseAll : expandAll}
              title={allExpanded ? t("actions.collapseAll") : t("actions.expandAll")}
            >
              {allExpanded ? (
                <ChevronsDownUp className="h-4 w-4" />
              ) : (
                <ChevronsUpDown className="h-4 w-4" />
              )}
              {allExpanded ? t("actions.collapseAll") : t("actions.expandAll")}
            </Button>
          ) : null}
          <Button
            variant="outline"
            size="sm"
            onClick={exportCsv}
            disabled={!data || data.items.length === 0}
            title={t("actions.exportHint")}
          >
            <Download className="h-4 w-4" />
            {t("actions.export")}
          </Button>
          <Button variant="outline" size="sm" onClick={() => void load()} disabled={loading && !data}>
            <RefreshCw className={cn("h-4 w-4", loading && !data && "animate-spin")} />
            {tc("refresh")}
          </Button>
        </>
      }
    >
      {/* 动作前缀快捷过滤 chips */}
      <Section variant="bare" className="mb-4">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="text-xs text-muted-foreground">{t("chips.label")}</span>
          {ACTION_PREFIX_CHIPS.map((prefix) => {
            const active = search === prefix;
            return (
              <button
                key={prefix}
                type="button"
                onClick={() => applyActionPrefix(prefix)}
                className={cn(
                  "rounded-full border px-2.5 py-0.5 text-xs transition-colors",
                  active
                    ? "border-primary bg-primary text-primary-foreground"
                    : "border-border bg-surface-2 text-muted-foreground hover:bg-accent hover:text-foreground",
                )}
              >
                {t(`chips.${prefix.replace(".", "")}`)}
              </button>
            );
          })}
          {search ? (
            <button
              type="button"
              onClick={() => {
                setSearch("");
                setSearchInput("");
                setPage(1);
              }}
              className="rounded-full border border-border px-2 py-0.5 text-xs text-muted-foreground hover:bg-accent hover:text-foreground"
            >
              ✕ {t("chips.clear")}
            </button>
          ) : null}
        </div>
      </Section>

      {/* 搜索 / 筛选 / 时间范围工具栏 */}
      <Section variant="bare" className="mb-4">
        <div className="flex flex-col gap-2 lg:flex-row lg:items-center">
          <div className="relative min-w-0 flex-1">
            <Search className="absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
            <Input
              className="pl-8"
              placeholder={t("searchPlaceholder")}
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && handleSearch()}
            />
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Select
              value={filter || "all"}
              onValueChange={(v) => {
                setFilter(v === "all" ? "" : v);
                setPage(1);
              }}
            >
              <SelectTrigger className="h-9 w-36">
                <SelectValue placeholder={t("table.resourceType")} />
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
              className="h-9 w-36"
              value={startDate}
              onChange={(e) => {
                setStartDate(e.target.value);
                setPage(1);
              }}
            />
            <span className="text-xs text-muted-foreground">{t("dateRange.to")}</span>
            <Input
              type="date"
              className="h-9 w-36"
              value={endDate}
              onChange={(e) => {
                setEndDate(e.target.value);
                setPage(1);
              }}
            />
          </div>
        </div>
      </Section>

      {/* KPI 指标带 */}
      <KpiStrip
        items={[
          { label: t("kpi.total"), value: formatNumber(total, 0) },
          { label: t("kpi.pageItems"), value: data?.items.length ?? 0 },
          { label: t("kpi.expanded"), value: expanded.size },
          { label: t("kpi.page"), value: `${page} / ${totalPages}` },
        ]}
      />

      {/* 错误提示 */}
      {error ? (
        <div className="mb-4 flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger">
          {error}
        </div>
      ) : null}

      {/* 审计日志表格 */}
      <Section title={t("table.title")} icon={<ScrollText className="h-4 w-4" />} padded={false}>
        <DataTable
          columns={columns}
          rows={data?.items ?? []}
          rowKey={(l) => l.id}
          loading={loading && !data}
          emptyTitle={t("table.empty")}
          emptyDescription={t("table.emptyDesc")}
        />
      </Section>

      {/* 分页 */}
      {data ? (
        <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-muted-foreground">
          <div className="flex items-center gap-2">
            <span>{t("pagination.total", { count: total })}</span>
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
                    {t("pagination.perPage", { count: s })}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="flex items-center gap-2">
            <Button
              variant="outline"
              size="sm"
              disabled={page <= 1}
              onClick={() => setPage((p) => Math.max(1, p - 1))}
            >
              <ChevronLeft className="h-4 w-4" />
              {t("pagination.prev")}
            </Button>
            <span className="font-mono">
              {page} / {totalPages}
            </span>
            <Button
              variant="outline"
              size="sm"
              disabled={page >= totalPages}
              onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
            >
              {t("pagination.next")}
              <ChevronRight className="h-4 w-4" />
            </Button>
          </div>
        </div>
      ) : null}
    </PageShell>
  );
}
