"use client";

/**
 * 交易员管理(设计系统 v2 "Mission Control" 重写,G5 重构)
 *
 * 功能保留(与旧版逐项对齐):
 * - getTraders 分页(page / page_size / search / sort / order / status filter /
 *   tenant_id / strategy)
 * - 下拉选项:getTenants(page_size=500)+ getStrategies,Promise.allSettled
 *   失败降级并给出 optionsError(确认弹窗 confirmDisabled + helperText)
 * - 统计:交易员总数 / 本页运行中 / 本页异常 / 当前页·总页
 * - 搜索(回车)+ 状态 / 租户 / 策略筛选 + 排序字段 + 升降序
 * - 批量选择 + BatchToolbar(enable / disable / stop / delete)
 * - 行操作:启动 / 暂停 / 强制停止 / 删除(均二次确认)
 * - 分页:10 / 20 / 50 条每页
 */

import { useCallback, useEffect, useState } from "react";
import { useTranslations } from "next-intl";
import {
  AlertCircle,
  Bot,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  MoreHorizontal,
  Pause,
  Play,
  RefreshCw,
  Search,
  Square,
  Trash2,
} from "lucide-react";

import {
  DataTable,
  KpiStrip,
  PageShell,
  Section,
  type ColumnDef,
} from "@/components/terminal";
import { BatchToolbar } from "@/components/admin/batch-toolbar";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { useSelection } from "@/lib/hooks/use-selection";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { ConfirmDialog } from "@/components/ui/alert-dialog";
import {
  adminApi,
  type AdminTrader,
  type AdminTenant,
  type AdminStrategyItem,
  type PageResponse,
} from "@/lib/api";
import { formatCompact, formatTime } from "@/lib/format";
import { cn } from "@/lib/utils";

const PAGE_SIZE_OPTIONS = [10, 20, 50];
const STATUS_VALUES = ["running", "starting", "paused", "stopped", "error"] as const;

/** 状态 → Badge 变体。 */
function statusVariant(status: string): "success" | "warning" | "danger" | "muted" | "info" {
  switch (status) {
    case "running":
      return "success";
    case "starting":
      return "warning";
    case "paused":
      return "info";
    case "error":
      return "danger";
    default:
      return "muted";
  }
}

/** 从 API 错误中提取可读信息。 */
function _shortErr(err: unknown): string {
  if (!err) return "unknown";
  if (typeof err === "string") return err;
  if (err instanceof Error) return err.message;
  const e = err as { detail?: string; message?: string; status?: number };
  if (e.detail) return e.detail;
  if (e.message) return e.message;
  if (e.status) return `HTTP ${e.status}`;
  return "load failed";
}

export default function AdminTradersPage() {
  const t = useTranslations("adminTradersPage");
  const tc = useTranslations("common");

  const [data, setData] = useState<PageResponse<AdminTrader> | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);

  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [search, setSearch] = useState("");
  const [searchInput, setSearchInput] = useState("");
  const [filter, setFilter] = useState<string>("");
  const [tenantFilter, setTenantFilter] = useState<string>("");
  const [strategyFilter, setStrategyFilter] = useState<string>("");
  const [tenants, setTenants] = useState<AdminTenant[]>([]);
  const [strategies, setStrategies] = useState<AdminStrategyItem[]>([]);
  const [sort, setSort] = useState("created_at");
  const [order, setOrder] = useState<"asc" | "desc">("desc");

  const selection = useSelection<string>();

  const [confirmOpen, setConfirmOpen] = useState(false);
  const [confirmTitle, setConfirmTitle] = useState("");
  const [confirmDesc, setConfirmDesc] = useState("");
  const [confirmText, setConfirmText] = useState("");
  const [confirmAction, setConfirmAction] = useState<
    (() => Promise<void>) | null
  >(null);
  const [operating, setOperating] = useState(false);

  const [optionsError, setOptionsError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await adminApi.getTraders({
        page,
        page_size: pageSize,
        search: search || undefined,
        sort,
        order,
        filter: filter || undefined,
        tenant_id: tenantFilter || undefined,
        strategy: strategyFilter || undefined,
      });
      setData(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [page, pageSize, search, sort, order, filter, tenantFilter, strategyFilter, t]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    Promise.allSettled([
      adminApi.getTenants({ page_size: 500 }).then((r) => r.items),
      adminApi.getStrategies().then((r) => r.items),
    ]).then(([tR, sR]) => {
      setTenants(tR.status === "fulfilled" ? tR.value : []);
      setStrategies(sR.status === "fulfilled" ? sR.value : []);
      const failures: string[] = [];
      if (tR.status === "rejected")
        failures.push(`${t("optTenants")}(${_shortErr(tR.reason)})`);
      if (sR.status === "rejected")
        failures.push(`${t("optStrategies")}(${_shortErr(sR.reason)})`);
      if (failures.length) setOptionsError(t("optionsLoadFailed", { parts: failures.join("、") }));
    });
  }, [t]);

  function handleSearch() {
    setSearch(searchInput);
    setPage(1);
    selection.clear();
  }

  function openConfirm(
    title: string,
    desc: string,
    text: string,
    action: () => Promise<void>,
  ) {
    setConfirmTitle(title);
    setConfirmDesc(desc);
    setConfirmText(text);
    setConfirmAction(async () => {
      setOperating(true);
      try {
        await action();
        setConfirmOpen(false);
        await load();
      } catch (err) {
        setError(err instanceof Error ? err.message : t("actionFailed"));
      } finally {
        setOperating(false);
      }
    });
    setConfirmOpen(true);
  }

  function confirmStop(x: AdminTrader) {
    openConfirm(
      t("confirm.stopTitle"),
      t("confirm.stopDesc", { name: x.name, tenant: x.tenant_name || "—" }),
      t("confirm.stopText"),
      async () => {
        await adminApi.forceStopTrader(x.id);
        setSuccess(t("toast.stopped", { name: x.name }));
      },
    );
  }

  function confirmStart(x: AdminTrader) {
    openConfirm(
      t("confirm.startTitle"),
      t("confirm.startDesc", { name: x.name }),
      t("confirm.startText"),
      async () => {
        await adminApi.startTrader(x.id);
        setSuccess(t("toast.started", { name: x.name }));
      },
    );
  }

  function confirmPause(x: AdminTrader) {
    openConfirm(
      t("confirm.pauseTitle"),
      t("confirm.pauseDesc", { name: x.name }),
      t("confirm.pauseText"),
      async () => {
        await adminApi.pauseTrader(x.id);
        setSuccess(t("toast.paused", { name: x.name }));
      },
    );
  }

  function confirmDelete(x: AdminTrader) {
    openConfirm(
      t("confirm.deleteTitle"),
      t("confirm.deleteDesc", { name: x.name }),
      t("confirm.deleteText"),
      async () => {
        await adminApi.deleteTrader(x.id);
        setSuccess(t("toast.deleted", { name: x.name }));
      },
    );
  }

  const total = data?.total ?? 0;
  const totalPages = Math.ceil(total / pageSize) || 1;
  const runningCount = data?.items.filter((x) => x.status === "running").length ?? 0;
  const errorCount = data?.items.filter((x) => x.status === "error").length ?? 0;
  const pageIds = data ? data.items.map((x) => x.id) : [];

  const columns: ColumnDef<AdminTrader>[] = [
    {
      key: "select",
      header: (
        <Checkbox
          checked={
            data && data.items.length > 0 && selection.allSelected(pageIds)
              ? true
              : data && selection.someSelected(pageIds)
                ? "indeterminate"
                : false
          }
          onCheckedChange={() => selection.toggleAll(pageIds)}
          aria-label={t("selectAll")}
        />
      ),
      render: (x) => (
        <Checkbox
          checked={selection.isSelected(x.id)}
          onCheckedChange={() => selection.toggle(x.id)}
          aria-label={x.name}
        />
      ),
      className: "w-10",
    },
    {
      key: "trader",
      header: t("table.trader"),
      render: (x) => (
        <div className="flex min-w-0 items-center gap-2">
          <Bot className="h-4 w-4 shrink-0 text-muted-foreground" />
          <div className="min-w-0">
            <div className="truncate text-sm font-medium text-foreground" title={x.name}>
              {x.name}
            </div>
            <div className="truncate font-mono text-[11px] text-muted-foreground">
              {x.strategy_plugin}
              {x.llm_model ? ` · ${x.llm_model}` : ""}
            </div>
          </div>
        </div>
      ),
      className: "max-w-[220px]",
    },
    {
      key: "tenant",
      header: t("table.tenant"),
      hideOnMobile: true,
      render: (x) => (
        <span className="block max-w-[120px] truncate text-sm text-muted-foreground">
          {x.tenant_name || "—"}
        </span>
      ),
    },
    {
      key: "exchange",
      header: t("table.exchange"),
      render: (x) => (
        <Badge variant="muted" className="font-normal">
          {x.exchange}
        </Badge>
      ),
    },
    {
      key: "type",
      header: t("table.type"),
      hideOnMobile: true,
      render: (x) => (
        <span className="text-sm">
          {t.has(`tradeTypes.${x.trade_type}`) ? t(`tradeTypes.${x.trade_type}`) : x.trade_type}
        </span>
      ),
    },
    {
      key: "status",
      header: tc("status"),
      render: (x) => {
        const variant = statusVariant(x.status);
        return (
          <Badge variant={variant} className="gap-1.5 whitespace-nowrap">
            <span
              className={cn(
                "status-dot",
                variant === "success"
                  ? "bg-success"
                  : variant === "warning"
                    ? "bg-warning"
                    : variant === "danger"
                      ? "bg-danger"
                      : variant === "info"
                        ? "bg-primary"
                        : "bg-muted-foreground",
              )}
            />
            {t.has(`statuses.${x.status}`) ? t(`statuses.${x.status}`) : x.status || tc("unknown")}
          </Badge>
        );
      },
    },
    {
      key: "positions",
      header: t("table.positions"),
      align: "right",
      hideOnMobile: true,
      render: (x) => x.positions_count ?? "—",
    },
    {
      key: "pnl",
      header: t("table.pnl"),
      align: "right",
      hideOnMobile: true,
      render: (x) => (
        <span
          className={cn(
            x.realized_pnl > 0
              ? "text-success"
              : x.realized_pnl < 0
                ? "text-danger"
                : "text-muted-foreground",
          )}
        >
          {x.realized_pnl >= 0 ? "+" : ""}${formatCompact(x.realized_pnl)}
        </span>
      ),
    },
    {
      key: "capital",
      header: t("table.capital"),
      align: "right",
      hideOnMobile: true,
      render: (x) => `$${formatCompact(x.capital_usd)}`,
    },
    {
      key: "risk",
      header: t("table.risk"),
      hideOnMobile: true,
      render: (x) => (
        <span className="text-sm">
          {t.has(`riskLevels.${x.risk_level}`) ? t(`riskLevels.${x.risk_level}`) : x.risk_level}
        </span>
      ),
    },
    {
      key: "created",
      header: t("table.createdAt"),
      hideOnMobile: true,
      render: (x) => (
        <span className="whitespace-nowrap text-xs text-muted-foreground">
          {formatTime(x.created_at)}
        </span>
      ),
    },
    {
      key: "actions",
      header: tc("actions"),
      align: "right",
      render: (x) => (
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button variant="ghost" size="sm" className="h-8 w-8 p-0">
              <MoreHorizontal className="h-4 w-4" />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            <DropdownMenuItem
              onClick={() => confirmStart(x)}
              disabled={x.status === "running" || x.status === "starting"}
            >
              <Play className="h-3.5 w-3.5" />
              {t("actions.start")}
            </DropdownMenuItem>
            <DropdownMenuItem
              onClick={() => confirmPause(x)}
              disabled={x.status === "paused" || x.status === "stopped"}
            >
              <Pause className="h-3.5 w-3.5" />
              {t("actions.pause")}
            </DropdownMenuItem>
            <DropdownMenuItem
              className="text-danger"
              onClick={() => confirmStop(x)}
              disabled={x.status === "stopped"}
            >
              <Square className="h-3.5 w-3.5" />
              {t("actions.forceStop")}
            </DropdownMenuItem>
            <DropdownMenuItem className="text-danger" onClick={() => confirmDelete(x)}>
              <Trash2 className="h-3.5 w-3.5" />
              {tc("delete")}
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      ),
    },
  ];

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<Bot className="h-5 w-5" />}
      actions={
        <Button variant="outline" size="sm" onClick={() => void load()} disabled={loading && !data}>
          <RefreshCw className={cn("h-4 w-4", loading && !data && "animate-spin")} />
          {tc("refresh")}
        </Button>
      }
    >
      {/* KPI 指标带 */}
      <KpiStrip
        items={[
          { label: t("kpi.total"), value: total },
          { label: t("kpi.running"), value: runningCount, tone: "up" },
          { label: t("kpi.error"), value: errorCount, tone: errorCount > 0 ? "down" : "neutral" },
          { label: t("kpi.page"), value: `${page} / ${totalPages}` },
        ]}
      />

      {/* 错误 / 成功提示 */}
      {error ? (
        <div className="mb-4 flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger">
          <AlertCircle className="h-4 w-4 shrink-0" />
          {error}
        </div>
      ) : null}
      {success ? (
        <div className="mb-4 flex items-center gap-2 rounded-md border border-success/30 bg-success/10 px-3 py-2 text-sm text-success">
          <CheckCircle2 className="h-4 w-4 shrink-0" />
          {success}
        </div>
      ) : null}

      {/* 搜索 / 筛选工具栏 */}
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
              <SelectTrigger className="w-28 sm:w-32">
                <SelectValue placeholder={tc("status")} />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">{t("filterAllStatus")}</SelectItem>
                {STATUS_VALUES.map((s) => (
                  <SelectItem key={s} value={s}>
                    {t(`statuses.${s}`)}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <Select
              value={tenantFilter || "all"}
              onValueChange={(v) => {
                setTenantFilter(v === "all" ? "" : v);
                setPage(1);
              }}
            >
              <SelectTrigger className="w-32 sm:w-36">
                <SelectValue placeholder={t("table.tenant")} />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">{t("filterAllTenants")}</SelectItem>
                {tenants.map((x) => (
                  <SelectItem key={x.id} value={x.id}>
                    {x.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <Select
              value={strategyFilter || "all"}
              onValueChange={(v) => {
                setStrategyFilter(v === "all" ? "" : v);
                setPage(1);
              }}
            >
              <SelectTrigger className="w-32 sm:w-40">
                <SelectValue placeholder={t("strategy")} />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">{t("filterAllStrategies")}</SelectItem>
                {strategies.map((s) => (
                  <SelectItem key={s.strategy_plugin} value={s.strategy_plugin}>
                    {s.strategy_plugin}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <Select
              value={sort}
              onValueChange={(v) => {
                setSort(v);
                setPage(1);
              }}
            >
              <SelectTrigger className="w-28 sm:w-32">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="created_at">{t("sort.createdAt")}</SelectItem>
                <SelectItem value="name">{t("sort.name")}</SelectItem>
                <SelectItem value="capital_usd">{t("sort.capital")}</SelectItem>
              </SelectContent>
            </Select>
            <Button
              variant="outline"
              size="sm"
              onClick={() => setOrder((o) => (o === "asc" ? "desc" : "asc"))}
            >
              {order === "asc" ? t("sort.asc") : t("sort.desc")}
            </Button>
          </div>
        </div>

        {/* 批量操作工具栏 */}
        {data ? (
          <BatchToolbar
            entity="traders"
            selectedIds={selection.selectedIds}
            actions={["enable", "disable", "stop", "delete"]}
            onCompleted={() => {
              selection.clear();
              void load();
            }}
            onClear={selection.clear}
            className="mt-3"
          />
        ) : null}
      </Section>

      {/* 交易员表格 */}
      <Section title={t("table.title")} icon={<Bot className="h-4 w-4" />} padded={false}>
        <DataTable
          columns={columns}
          rows={data?.items ?? []}
          rowKey={(x) => x.id}
          loading={loading && !data}
          emptyTitle={t("table.empty")}
        />
      </Section>

      {/* 分页 */}
      {data ? (
        <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-muted-foreground">
          <div className="flex flex-wrap items-center gap-2">
            <span>{t("pagination.totalCount", { total })}</span>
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
          <div className="flex flex-wrap items-center gap-2">
            <Button
              variant="outline"
              size="sm"
              disabled={page <= 1}
              onClick={() => setPage((p) => Math.max(1, p - 1))}
            >
              <ChevronLeft className="h-4 w-4" />
              {t("pagination.prev")}
            </Button>
            <span className="font-mono text-xs">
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

      {/* 操作确认弹窗 */}
      <ConfirmDialog
        open={confirmOpen}
        onOpenChange={setConfirmOpen}
        title={confirmTitle}
        description={confirmDesc}
        confirmText={confirmText}
        onConfirm={async () => {
          if (!confirmAction) return;
          try {
            await confirmAction();
          } catch (err) {
            // eslint-disable-next-line no-console
            console.error("[confirmAction] 未捕获异常:", err);
          }
        }}
        loading={operating}
        confirmDisabled={optionsError !== null}
        helperText={optionsError ?? undefined}
      />
    </PageShell>
  );
}
