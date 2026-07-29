"use client";

/**
 * 租户管理(设计系统 v2 "Mission Control" 重写,G5 重构)
 *
 * 功能保留(与旧版逐项对齐):
 * - getTenants 分页加载(page / page_size / search / sort / order / filter)
 * - 统计:总租户(看板)/ 活跃租户 / enterprise 套餐数(全量列表统计,降级告警)
 * - 搜索(回车)+ 套餐筛选 + 排序字段 + 升降序
 * - 批量选择 + BatchToolbar(enable / disable / delete)
 * - 编辑弹窗:名称 / 套餐 / 最大交易员 / 月 LLM 上限 / 最大持仓敞口 / 订阅激活
 * - 禁用(二次确认)/ 启用 / 删除(二次确认)
 * - 分页:每页 10/20/50
 */

import { useCallback, useEffect, useState } from "react";
import { useTranslations } from "next-intl";
import {
  AlertCircle,
  Ban,
  Building2,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  MoreHorizontal,
  Pencil,
  RefreshCw,
  Save,
  Search,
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
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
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
import {
  AlertDialog,
  AlertDialogContent,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogFooter,
  AlertDialogCancel,
  ConfirmDialog,
} from "@/components/ui/alert-dialog";
import { useSelection } from "@/lib/hooks/use-selection";
import {
  adminApi,
  type AdminTenant,
  type AdminTenantUpdate,
  type PageResponse,
} from "@/lib/api";
import { formatTime } from "@/lib/format";
import { cn } from "@/lib/utils";

const PAGE_SIZE_OPTIONS = [10, 20, 50];
const PLAN_VALUES = ["free", "pro", "enterprise"] as const;

export default function AdminTenantsPage() {
  const t = useTranslations("adminTenantsPage");
  const tc = useTranslations("common");

  // 列表状态
  const [data, setData] = useState<PageResponse<AdminTenant> | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);

  // 顶部统计:总租户 / 活跃租户 / enterprise 套餐数
  const [stats, setStats] = useState<{
    total: number;
    active: number;
    enterprise: number;
  } | null>(null);
  const [statsWarning, setStatsWarning] = useState<string | null>(null);

  // 查询参数
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [search, setSearch] = useState("");
  const [searchInput, setSearchInput] = useState("");
  const [filter, setFilter] = useState<string>("");
  const [sort, setSort] = useState("created_at");
  const [order, setOrder] = useState<"asc" | "desc">("desc");

  // 批量选中状态
  const selection = useSelection<string>();

  // 编辑弹窗
  const [editOpen, setEditOpen] = useState(false);
  const [editTarget, setEditTarget] = useState<AdminTenant | null>(null);
  const [editForm, setEditForm] = useState<AdminTenantUpdate>({});
  const [saving, setSaving] = useState(false);

  // 确认弹窗(禁用/删除)
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [confirmTitle, setConfirmTitle] = useState("");
  const [confirmDesc, setConfirmDesc] = useState("");
  const [confirmAction, setConfirmAction] = useState<
    (() => Promise<void>) | null
  >(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await adminApi.getTenants({
        page,
        page_size: pageSize,
        search: search || undefined,
        sort,
        order,
        filter: filter || undefined,
      });
      setData(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [page, pageSize, search, sort, order, filter, t]);

  useEffect(() => {
    void load();
  }, [load]);

  /** 统计:总数取看板,活跃 / enterprise 取全量列表统计(降级时给告警)。 */
  const loadStats = useCallback(async () => {
    const [dashR, allR] = await Promise.allSettled([
      adminApi.getDashboard(),
      adminApi.getTenants({ page_size: 500 }),
    ]);
    const dash = dashR.status === "fulfilled" ? dashR.value : null;
    const all = allR.status === "fulfilled" ? allR.value : null;
    const items = all?.items ?? [];
    setStats({
      total: dash?.total_tenants ?? all?.total ?? items.length,
      active: items.filter((x) => x.status === "active").length,
      enterprise: items.filter((x) => x.plan === "enterprise").length,
    });
    const warnings: string[] = [];
    if (dashR.status === "rejected") warnings.push(t("statsWarnDashboard"));
    if (allR.status === "rejected") warnings.push(t("statsWarnList"));
    setStatsWarning(warnings.length ? t("statsWarn", { parts: warnings.join("、") }) : null);
  }, [t]);

  useEffect(() => {
    void loadStats();
  }, [loadStats]);

  function handleRefreshAll() {
    void load();
    void loadStats();
  }

  function handleSearch() {
    setSearch(searchInput);
    setPage(1);
    selection.clear();
  }

  function openEdit(x: AdminTenant) {
    setEditTarget(x);
    setEditForm({
      name: x.name,
      plan: x.plan as AdminTenantUpdate["plan"],
      max_traders: x.max_traders,
      max_llm_calls_month: x.max_llm_calls_month,
      max_position_usd: x.max_position_usd,
      subscription_active: x.subscription_active,
    });
    setEditOpen(true);
  }

  async function handleSaveEdit() {
    if (!editTarget) return;
    setSaving(true);
    setError(null);
    try {
      await adminApi.updateTenant(editTarget.id, editForm);
      setSuccess(t("updated"));
      setEditOpen(false);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("saveFailed"));
    } finally {
      setSaving(false);
    }
  }

  function confirmDisable(x: AdminTenant) {
    setConfirmTitle(t("disableTitle"));
    setConfirmDesc(t("disableDesc", { name: x.name }));
    setConfirmAction(async () => {
      await adminApi.disableTenant(x.id);
      setSuccess(t("disabled", { name: x.name }));
      setConfirmOpen(false);
      await load();
    });
    setConfirmOpen(true);
  }

  async function handleEnable(x: AdminTenant) {
    setError(null);
    try {
      await adminApi.enableTenant(x.id);
      setSuccess(t("enabled", { name: x.name }));
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("enableFailed"));
    }
  }

  function confirmDelete(x: AdminTenant) {
    setConfirmTitle(t("deleteTitle"));
    setConfirmDesc(t("deleteDesc", { name: x.name }));
    setConfirmAction(async () => {
      await adminApi.deleteTenant(x.id);
      setSuccess(t("deleted", { name: x.name }));
      setConfirmOpen(false);
      if (selection.isSelected(x.id)) selection.toggle(x.id);
      await load();
    });
    setConfirmOpen(true);
  }

  const total = data?.total ?? 0;
  const totalPages = Math.ceil(total / pageSize) || 1;
  const pageIds = data ? data.items.map((x) => x.id) : [];

  const columns: ColumnDef<AdminTenant>[] = [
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
      key: "name",
      header: t("table.name"),
      render: (x) => (
        <div className="flex min-w-0 items-center gap-2">
          <Building2 className="h-4 w-4 shrink-0 text-muted-foreground" />
          <div className="min-w-0">
            <div className="truncate text-sm font-medium text-foreground" title={x.name}>
              {x.name}
            </div>
            <div className="truncate font-mono text-[11px] text-muted-foreground" title={x.slug}>
              {x.slug}
            </div>
          </div>
        </div>
      ),
      className: "max-w-[220px]",
    },
    {
      key: "plan",
      header: t("table.plan"),
      render: (x) => (
        <Badge
          variant={x.plan === "enterprise" ? "info" : x.plan === "pro" ? "success" : "muted"}
          className="whitespace-nowrap"
        >
          {t.has(`plans.${x.plan}`) ? t(`plans.${x.plan}`) : x.plan}
        </Badge>
      ),
    },
    {
      key: "status",
      header: tc("status"),
      render: (x) => (
        <Badge
          variant={x.status === "active" ? "success" : "danger"}
          className="gap-1.5 whitespace-nowrap"
        >
          <span className={cn("status-dot", x.status === "active" ? "bg-success" : "bg-danger")} />
          {x.status === "active" ? t("statusActive") : t("statusDisabled")}
        </Badge>
      ),
    },
    {
      key: "users",
      header: t("table.users"),
      align: "right",
      hideOnMobile: true,
      render: (x) => x.user_count,
    },
    {
      key: "traders",
      header: t("table.traders"),
      align: "right",
      hideOnMobile: true,
      render: (x) => x.trader_count,
    },
    {
      key: "quota",
      header: t("table.quota"),
      align: "right",
      hideOnMobile: true,
      render: (x) => x.max_traders || "—",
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
            <DropdownMenuItem onClick={() => openEdit(x)}>
              <Pencil className="h-3.5 w-3.5" />
              {tc("edit")}
            </DropdownMenuItem>
            {x.status === "active" ? (
              <DropdownMenuItem onClick={() => confirmDisable(x)}>
                <Ban className="h-3.5 w-3.5" />
                {tc("disable")}
              </DropdownMenuItem>
            ) : (
              <DropdownMenuItem onClick={() => void handleEnable(x)}>
                <CheckCircle2 className="h-3.5 w-3.5" />
                {tc("enable")}
              </DropdownMenuItem>
            )}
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
      icon={<Building2 className="h-5 w-5" />}
      actions={
        <Button variant="outline" size="sm" onClick={handleRefreshAll} disabled={loading && !data}>
          <RefreshCw className={cn("h-4 w-4", loading && !data && "animate-spin")} />
          {tc("refresh")}
        </Button>
      }
    >
      {/* 统计降级告警 */}
      {statsWarning ? (
        <div className="mb-4 flex items-center gap-2 rounded-md border border-warning/30 bg-warning/10 px-3 py-2 text-xs text-warning">
          <AlertCircle className="h-3.5 w-3.5 shrink-0" />
          <span className="leading-relaxed">{statsWarning}</span>
        </div>
      ) : null}

      {/* KPI 指标带 */}
      <KpiStrip
        items={[
          { label: t("kpi.total"), value: stats ? stats.total : "—", hint: t("kpi.totalHint") },
          { label: t("kpi.active"), value: stats ? stats.active : "—", hint: "status=active", tone: "up" },
          { label: t("kpi.enterprise"), value: stats ? stats.enterprise : "—", hint: "plan=enterprise" },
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

      {/* 搜索 / 筛选 / 排序工具栏 */}
      <Section variant="bare" className="mb-4">
        <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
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
                <SelectValue placeholder={t("table.plan")} />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">{t("filterAllPlans")}</SelectItem>
                {PLAN_VALUES.map((p) => (
                  <SelectItem key={p} value={p}>
                    {t(`plans.${p}`)}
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
              <SelectTrigger className="w-24 sm:w-32">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="created_at">{t("sort.createdAt")}</SelectItem>
                <SelectItem value="name">{t("sort.name")}</SelectItem>
                <SelectItem value="slug">{t("sort.slug")}</SelectItem>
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
            entity="tenants"
            selectedIds={selection.selectedIds}
            actions={["enable", "disable", "delete"]}
            onCompleted={() => {
              selection.clear();
              void load();
            }}
            onClear={selection.clear}
            className="mt-3"
          />
        ) : null}
      </Section>

      {/* 租户表格 */}
      <Section title={t("table.title")} icon={<Building2 className="h-4 w-4" />} padded={false}>
        <DataTable
          columns={columns}
          rows={data?.items ?? []}
          rowKey={(x) => x.id}
          loading={loading && !data}
          emptyTitle={t("table.empty")}
          emptyDescription={t("table.emptyDesc")}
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

      {/* 编辑弹窗 */}
      <AlertDialog open={editOpen} onOpenChange={setEditOpen}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{t("edit.title")}</AlertDialogTitle>
          </AlertDialogHeader>
          {editTarget ? (
            <div className="space-y-3">
              <div className="space-y-1">
                <Label className="text-xs">{t("edit.name")}</Label>
                <Input
                  value={editForm.name ?? ""}
                  onChange={(e) => setEditForm((p) => ({ ...p, name: e.target.value }))}
                />
              </div>
              <div className="space-y-1">
                <Label className="text-xs">{t("edit.plan")}</Label>
                <Select
                  value={editForm.plan ?? "free"}
                  onValueChange={(v) =>
                    setEditForm((p) => ({ ...p, plan: v as AdminTenantUpdate["plan"] }))
                  }
                >
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {PLAN_VALUES.map((p) => (
                      <SelectItem key={p} value={p}>
                        {t(`plans.${p}`)}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
              <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
                <div className="space-y-1">
                  <Label className="text-xs">{t("edit.maxTraders")}</Label>
                  <Input
                    type="number"
                    value={String(editForm.max_traders ?? 0)}
                    onChange={(e) =>
                      setEditForm((p) => ({ ...p, max_traders: parseInt(e.target.value, 10) || 0 }))
                    }
                  />
                </div>
                <div className="space-y-1">
                  <Label className="text-xs">{t("edit.maxLlm")}</Label>
                  <Input
                    type="number"
                    value={String(editForm.max_llm_calls_month ?? 0)}
                    onChange={(e) =>
                      setEditForm((p) => ({
                        ...p,
                        max_llm_calls_month: parseInt(e.target.value, 10) || 0,
                      }))
                    }
                  />
                </div>
              </div>
              <div className="space-y-1">
                <Label className="text-xs">{t("edit.maxPosition")}</Label>
                <Input
                  type="number"
                  value={String(editForm.max_position_usd ?? 0)}
                  onChange={(e) =>
                    setEditForm((p) => ({
                      ...p,
                      max_position_usd: parseInt(e.target.value, 10) || 0,
                    }))
                  }
                />
              </div>
              <div className="flex items-center justify-between rounded-md border border-border p-3">
                <div>
                  <Label className="text-sm">{t("edit.subscription")}</Label>
                  <p className="text-[11px] text-muted-foreground">{t("edit.subscriptionHint")}</p>
                </div>
                <Switch
                  checked={editForm.subscription_active ?? true}
                  onCheckedChange={(checked) =>
                    setEditForm((p) => ({ ...p, subscription_active: checked }))
                  }
                />
              </div>
            </div>
          ) : null}
          <AlertDialogFooter>
            <AlertDialogCancel disabled={saving}>{tc("cancel")}</AlertDialogCancel>
            <Button onClick={() => void handleSaveEdit()} disabled={saving}>
              {saving ? (
                <RefreshCw className="h-4 w-4 animate-spin" />
              ) : (
                <Save className="h-4 w-4" />
              )}
              {tc("save")}
            </Button>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      {/* 危险操作确认弹窗 */}
      <ConfirmDialog
        open={confirmOpen}
        onOpenChange={setConfirmOpen}
        title={confirmTitle}
        description={confirmDesc}
        confirmText={tc("confirm")}
        onConfirm={async () => {
          if (!confirmAction) return;
          try {
            await confirmAction();
          } catch (err) {
            // eslint-disable-next-line no-console
            console.error("[confirmAction] 未捕获异常:", err);
          }
        }}
        loading={saving}
      />
    </PageShell>
  );
}
