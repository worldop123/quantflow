"use client";

/**
 * 用户管理(设计系统 v2 "Mission Control" 重写,G5 重构)
 *
 * 功能保留(与旧版逐项对齐):
 * - getUsers 分页加载(page / page_size / search),搜索回车触发
 * - 顶部统计:总用户数 / 本页启用 / 当前页·总页
 * - 批量选择(Checkbox 全选/单选)+ BatchToolbar(enable / disable / delete)
 * - 编辑对话框:角色(4 选项)+ 启用状态
 * - 启用/禁用二次确认弹窗
 * - 分页:上一页/下一页 + 每页条数(10/20/50)
 */

import { useCallback, useEffect, useState } from "react";
import { useTranslations } from "next-intl";
import {
  Ban,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Pencil,
  RefreshCw,
  Save,
  Search,
  Users,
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
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogFooter,
  DialogClose,
} from "@/components/ui/dialog";
import { ConfirmDialog } from "@/components/ui/alert-dialog";
import { useSelection } from "@/lib/hooks/use-selection";
import {
  adminApi,
  type AdminUser,
  type AdminUserUpdate,
  type PageResponse,
} from "@/lib/api";
import { formatTime } from "@/lib/format";
import { cn } from "@/lib/utils";

const ROLE_VALUES = ["tenant_admin", "trader", "risk", "viewer"] as const;

export default function AdminUsersPage() {
  const t = useTranslations("adminUsersPage");
  const tc = useTranslations("common");

  const [data, setData] = useState<PageResponse<AdminUser> | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);

  // 编辑对话框
  const [editing, setEditing] = useState<AdminUser | null>(null);
  const [editRole, setEditRole] = useState("viewer");
  const [editActive, setEditActive] = useState(true);
  const [saving, setSaving] = useState(false);

  // 启用/禁用确认弹窗
  const [toggleTarget, setToggleTarget] = useState<AdminUser | null>(null);
  const [toggling, setToggling] = useState(false);

  // 批量选中状态
  const selection = useSelection<string>();

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const resp = await adminApi.getUsers({
        page,
        page_size: pageSize,
        search: search || undefined,
      });
      setData(resp);
    } catch (e) {
      setError(e instanceof Error ? e.message : tc("loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [page, pageSize, search, tc]);

  useEffect(() => {
    void load();
  }, [load]);

  function openEdit(u: AdminUser) {
    setEditing(u);
    setEditRole(u.role);
    setEditActive(u.is_active);
  }

  async function saveEdit() {
    if (!editing) return;
    setSaving(true);
    try {
      const payload: AdminUserUpdate = {
        role: editRole as AdminUserUpdate["role"],
        is_active: editActive,
      };
      await adminApi.updateUser(editing.id, payload);
      setEditing(null);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : t("saveFailed"));
    } finally {
      setSaving(false);
    }
  }

  async function confirmToggleActive() {
    if (!toggleTarget) return;
    setToggling(true);
    try {
      await adminApi.updateUser(toggleTarget.id, {
        is_active: !toggleTarget.is_active,
      });
      setToggleTarget(null);
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : t("actionFailed"));
    } finally {
      setToggling(false);
    }
  }

  const totalPages = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1;
  const activeCount = data?.items.filter((u) => u.is_active).length ?? 0;
  const pageIds = data ? data.items.map((u) => u.id) : [];

  const columns: ColumnDef<AdminUser>[] = [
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
      render: (u) => (
        <Checkbox
          checked={selection.isSelected(u.id)}
          onCheckedChange={() => selection.toggle(u.id)}
          aria-label={`${tc("confirm")} ${u.email}`}
        />
      ),
      className: "w-10",
    },
    {
      key: "email",
      header: t("table.email"),
      render: (u) => (
        <span className="block max-w-[200px] truncate text-sm font-medium text-foreground" title={u.email}>
          {u.email}
        </span>
      ),
    },
    {
      key: "tenant",
      header: t("table.tenant"),
      hideOnMobile: true,
      render: (u) => (
        <span className="block max-w-[140px] truncate text-xs text-muted-foreground" title={u.tenant_name}>
          {u.tenant_name}
        </span>
      ),
    },
    {
      key: "role",
      header: t("table.role"),
      render: (u) => (
        <Badge variant="outline" className="whitespace-nowrap font-mono text-[11px]">
          {t.has(`roles.${u.role}`) ? t(`roles.${u.role}`) : u.role}
        </Badge>
      ),
    },
    {
      key: "language",
      header: t("table.language"),
      hideOnMobile: true,
      render: (u) => <span className="text-xs text-muted-foreground">{u.language}</span>,
    },
    {
      key: "status",
      header: tc("status"),
      render: (u) =>
        u.is_active ? (
          <Badge variant="success" className="whitespace-nowrap text-[11px]">{tc("enable")}</Badge>
        ) : (
          <Badge variant="muted" className="whitespace-nowrap text-[11px]">{tc("disable")}</Badge>
        ),
    },
    {
      key: "created",
      header: t("table.createdAt"),
      hideOnMobile: true,
      render: (u) => (
        <span className="whitespace-nowrap text-xs text-muted-foreground">
          {formatTime(u.created_at)}
        </span>
      ),
    },
    {
      key: "actions",
      header: tc("actions"),
      align: "right",
      render: (u) => (
        <div className="flex justify-end gap-1">
          <Button variant="ghost" size="icon" onClick={() => openEdit(u)} aria-label={tc("edit")}>
            <Pencil className="h-3.5 w-3.5" />
          </Button>
          <Button
            variant="ghost"
            size="icon"
            onClick={() => setToggleTarget(u)}
            aria-label={u.is_active ? tc("disable") : tc("enable")}
          >
            {u.is_active ? (
              <Ban className="h-3.5 w-3.5" />
            ) : (
              <CheckCircle2 className="h-3.5 w-3.5" />
            )}
          </Button>
        </div>
      ),
    },
  ];

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<Users className="h-5 w-5" />}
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
          { label: t("kpi.total"), value: data?.total ?? "—" },
          {
            label: t("kpi.pageActive"),
            value: activeCount,
            hint: t("kpi.pageItems", { count: data?.items.length ?? 0 }),
            tone: "up",
          },
          { label: t("kpi.page"), value: `${page} / ${totalPages}` },
        ]}
      />

      {/* 搜索 + 批量操作 */}
      <Section variant="bare" className="mb-4">
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative min-w-[200px] flex-1">
            <Search className="absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
            <Input
              className="h-9 w-full pl-8"
              placeholder={t("searchPlaceholder")}
              value={search}
              onChange={(e) => {
                setSearch(e.target.value);
                setPage(1);
              }}
              onKeyDown={(e) => e.key === "Enter" && void load()}
            />
          </div>
        </div>

        {error ? (
          <div className="mt-3 flex items-center gap-2 rounded-md border border-danger/40 bg-danger/10 px-3 py-2 text-xs text-danger">
            {error}
          </div>
        ) : null}

        {data ? (
          <BatchToolbar
            entity="users"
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

      {/* 用户表格 */}
      <Section title={t("table.title")} icon={<Users className="h-4 w-4" />} padded={false}>
        <DataTable
          columns={columns}
          rows={data?.items ?? []}
          rowKey={(u) => u.id}
          loading={loading && !data}
          emptyTitle={t("table.empty")}
        />
      </Section>

      {/* 分页 */}
      {data ? (
        <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-muted-foreground">
          <span>
            {t("pagination.total", { total: data.total, page: data.page, pages: totalPages })}
          </span>
          <div className="flex flex-wrap items-center gap-2">
            <Select
              value={String(pageSize)}
              onValueChange={(v) => {
                setPageSize(Number(v));
                setPage(1);
              }}
            >
              <SelectTrigger className="h-8 w-[92px]">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {[10, 20, 50].map((s) => (
                  <SelectItem key={s} value={String(s)}>
                    {t("pagination.perPage", { count: s })}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <Button
              variant="outline"
              size="sm"
              disabled={page <= 1}
              onClick={() => setPage((p) => Math.max(1, p - 1))}
            >
              <ChevronLeft className="h-4 w-4" />
              {t("pagination.prev")}
            </Button>
            <Button
              variant="outline"
              size="sm"
              disabled={page >= totalPages}
              onClick={() => setPage((p) => p + 1)}
            >
              {t("pagination.next")}
              <ChevronRight className="h-4 w-4" />
            </Button>
          </div>
        </div>
      ) : null}

      {/* 编辑对话框 */}
      <Dialog open={!!editing} onOpenChange={(v: boolean) => !v && setEditing(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{t("edit.title")}</DialogTitle>
          </DialogHeader>
          {editing ? (
            <div className="space-y-4 py-2">
              <div className="text-sm text-muted-foreground">{editing.email}</div>
              <div className="grid gap-1.5">
                <Label className="text-xs">{t("edit.role")}</Label>
                <Select value={editRole} onValueChange={setEditRole}>
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {ROLE_VALUES.map((r) => (
                      <SelectItem key={r} value={r}>
                        {t(`roles.${r}`)}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
              <div className="flex items-center justify-between rounded-md border border-border px-3 py-2">
                <Label className="text-xs">{t("edit.activeStatus")}</Label>
                <Select
                  value={editActive ? "true" : "false"}
                  onValueChange={(v) => setEditActive(v === "true")}
                >
                  <SelectTrigger className="h-8 w-24">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="true">{tc("enable")}</SelectItem>
                    <SelectItem value="false">{tc("disable")}</SelectItem>
                  </SelectContent>
                </Select>
              </div>
            </div>
          ) : null}
          <DialogFooter>
            <DialogClose asChild>
              <Button variant="outline">{tc("cancel")}</Button>
            </DialogClose>
            <Button onClick={() => void saveEdit()} disabled={saving}>
              {saving ? <RefreshCw className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />}
              {tc("save")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* 启用/禁用确认弹窗 */}
      <ConfirmDialog
        open={!!toggleTarget}
        onOpenChange={(v: boolean) => !v && setToggleTarget(null)}
        title={toggleTarget?.is_active ? t("toggle.disableTitle") : t("toggle.enableTitle")}
        description={
          toggleTarget
            ? toggleTarget.is_active
              ? t("toggle.disableDesc", { email: toggleTarget.email })
              : t("toggle.enableDesc", { email: toggleTarget.email })
            : ""
        }
        confirmText={toggleTarget?.is_active ? t("toggle.confirmDisable") : t("toggle.confirmEnable")}
        onConfirm={confirmToggleActive}
        loading={toggling}
      />
    </PageShell>
  );
}
