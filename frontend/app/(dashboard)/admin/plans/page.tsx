"use client";

/**
 * 套餐模板管理(设计系统 v2 "Mission Control" 重写,G5 重构)
 *
 * 功能保留(与旧版逐项对齐):
 * - listPlans 分页加载(page / page_size=50 / search / is_active 过滤)
 * - 统计:套餐总数 / 上架中 / 已下架
 * - 搜索 code/name(回车或点按钮)+ 上架状态过滤 + 新建 + 刷新
 * - 新建/编辑弹窗:code(创建后不可改)/ 名称 / 英文名 / 月费 / 三项配额 /
 *   描述 / features JSON / 排序 / is_active,前端校验同旧版
 * - 上架 / 下架 / 删除(均二次确认;仍有租户订阅时后端 409 拒绝)
 * - 错误 / 成功提示条(成功 3s 自动消失)
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslations } from "next-intl";
import {
  AlertCircle,
  Ban,
  CheckCircle2,
  Layers,
  MoreHorizontal,
  Pencil,
  Plus,
  Power,
  PowerOff,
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
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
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
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogFooter,
  DialogClose,
} from "@/components/ui/dialog";
import { ConfirmDialog } from "@/components/ui/alert-dialog";
import {
  adminApi,
  type PlanTemplate,
  type PlanTemplateCreateInput,
  type PlanTemplateUpdateInput,
  type PlanTemplateListResponse,
} from "@/lib/api";
import { cn } from "@/lib/utils";

/** 上架状态过滤选项。 */
type ActiveFilter = "all" | "active" | "inactive";

/** 表单值(新建 / 编辑共用)。 */
interface PlanForm {
  code: string;
  name: string;
  name_en: string;
  description: string;
  price_monthly: string;
  max_traders: string;
  max_llm_calls_month: string;
  max_position_usd: string;
  features: string;
  is_active: boolean;
  sort_order: string;
}

const EMPTY_FORM: PlanForm = {
  code: "",
  name: "",
  name_en: "",
  description: "",
  price_monthly: "0",
  max_traders: "1",
  max_llm_calls_month: "100",
  max_position_usd: "1000",
  features: "{}",
  is_active: true,
  sort_order: "0",
};

function planToForm(p: PlanTemplate): PlanForm {
  return {
    code: p.code,
    name: p.name,
    name_en: p.name_en || "",
    description: p.description || "",
    price_monthly: String(p.price_monthly ?? 0),
    max_traders: String(p.max_traders ?? 1),
    max_llm_calls_month: String(p.max_llm_calls_month ?? 100),
    max_position_usd: String(p.max_position_usd ?? 1000),
    features: JSON.stringify(p.features ?? {}, null, 2),
    is_active: p.is_active,
    sort_order: String(p.sort_order ?? 0),
  };
}

function formToCreatePayload(form: PlanForm): PlanTemplateCreateInput {
  return {
    code: form.code.trim(),
    name: form.name.trim(),
    name_en: form.name_en.trim() || undefined,
    description: form.description.trim() || undefined,
    price_monthly: Number(form.price_monthly),
    max_traders: Number(form.max_traders),
    max_llm_calls_month: Number(form.max_llm_calls_month),
    max_position_usd: Number(form.max_position_usd),
    features: JSON.parse(form.features || "{}"),
    is_active: form.is_active,
    sort_order: Number(form.sort_order),
  };
}

function formToUpdatePayload(form: PlanForm): PlanTemplateUpdateInput {
  return {
    name: form.name.trim(),
    name_en: form.name_en.trim() || undefined,
    description: form.description.trim() || undefined,
    price_monthly: Number(form.price_monthly),
    max_traders: Number(form.max_traders),
    max_llm_calls_month: Number(form.max_llm_calls_month),
    max_position_usd: Number(form.max_position_usd),
    features: JSON.parse(form.features || "{}"),
    is_active: form.is_active,
    sort_order: Number(form.sort_order),
  };
}

export default function AdminPlansPage() {
  const t = useTranslations("adminPlansPage");
  const tc = useTranslations("common");

  const [data, setData] = useState<PlanTemplateListResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);

  const [page, setPage] = useState(1);
  const [pageSize] = useState(50);
  const [search, setSearch] = useState("");
  const [searchInput, setSearchInput] = useState("");
  const [activeFilter, setActiveFilter] = useState<ActiveFilter>("all");

  const [formOpen, setFormOpen] = useState(false);
  const [formMode, setFormMode] = useState<"create" | "edit">("create");
  const [editTarget, setEditTarget] = useState<PlanTemplate | null>(null);
  const [form, setForm] = useState<PlanForm>(EMPTY_FORM);
  const [formError, setFormError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const [confirmOpen, setConfirmOpen] = useState(false);
  const [confirmTitle, setConfirmTitle] = useState("");
  const [confirmDesc, setConfirmDesc] = useState("");
  const [confirmAction, setConfirmAction] = useState<
    (() => Promise<void>) | null
  >(null);

  /** 表单前端校验(错误文案走 i18n)。 */
  const validateForm = useCallback(
    (f: PlanForm, isCreate: boolean): string | null => {
      if (isCreate && !f.code.trim()) return t("validation.codeRequired");
      if (!f.name.trim()) return t("validation.nameRequired");
      const price = Number(f.price_monthly);
      if (Number.isNaN(price) || price < 0) return t("validation.priceInvalid");
      const maxTraders = Number(f.max_traders);
      if (!Number.isInteger(maxTraders) || maxTraders < 1)
        return t("validation.tradersInvalid");
      const maxLlm = Number(f.max_llm_calls_month);
      if (!Number.isInteger(maxLlm) || maxLlm < 0)
        return t("validation.llmInvalid");
      const maxPos = Number(f.max_position_usd);
      if (!Number.isInteger(maxPos) || maxPos < 0)
        return t("validation.positionInvalid");
      try {
        const parsed = JSON.parse(f.features || "{}");
        if (typeof parsed !== "object" || Array.isArray(parsed) || parsed === null) {
          return t("validation.featuresObject");
        }
      } catch {
        return t("validation.featuresJson");
      }
      return null;
    },
    [t],
  );

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await adminApi.listPlans({
        page,
        page_size: pageSize,
        search: search || undefined,
        is_active:
          activeFilter === "active"
            ? true
            : activeFilter === "inactive"
              ? false
              : undefined,
      });
      setData(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [page, pageSize, search, activeFilter, t]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    if (!success) return;
    const timer = setTimeout(() => setSuccess(null), 3000);
    return () => clearTimeout(timer);
  }, [success]);

  const stats = useMemo(() => {
    const items = data?.items ?? [];
    const total = data?.total ?? items.length;
    const activeCount = items.filter((p) => p.is_active).length;
    const inactiveCount = items.length - activeCount;
    return { total, activeCount, inactiveCount };
  }, [data]);

  const openCreate = () => {
    setFormMode("create");
    setEditTarget(null);
    setForm(EMPTY_FORM);
    setFormError(null);
    setFormOpen(true);
  };

  const openEdit = (p: PlanTemplate) => {
    setFormMode("edit");
    setEditTarget(p);
    setForm(planToForm(p));
    setFormError(null);
    setFormOpen(true);
  };

  const submitForm = async () => {
    const err = validateForm(form, formMode === "create");
    if (err) {
      setFormError(err);
      return;
    }
    setSaving(true);
    setFormError(null);
    try {
      if (formMode === "create") {
        await adminApi.createPlan(formToCreatePayload(form));
        setSuccess(t("toast.created", { code: form.code }));
      } else if (editTarget) {
        await adminApi.updatePlan(editTarget.id, formToUpdatePayload(form));
        setSuccess(t("toast.updated", { code: form.code }));
      }
      setFormOpen(false);
      await load();
    } catch (e) {
      setFormError(e instanceof Error ? e.message : t("saveFailed"));
    } finally {
      setSaving(false);
    }
  };

  const confirmDisable = (p: PlanTemplate) => {
    setConfirmTitle(t("confirm.disableTitle", { name: p.name }));
    setConfirmDesc(t("confirm.disableDesc", { code: p.code }));
    setConfirmAction(async () => {
      try {
        await adminApi.disablePlan(p.id);
        setSuccess(t("toast.disabled", { name: p.name }));
        await load();
      } catch (e) {
        setError(e instanceof Error ? e.message : t("disableFailed"));
      }
    });
    setConfirmOpen(true);
  };

  const confirmEnable = (p: PlanTemplate) => {
    setConfirmTitle(t("confirm.enableTitle", { name: p.name }));
    setConfirmDesc(t("confirm.enableDesc", { code: p.code }));
    setConfirmAction(async () => {
      try {
        await adminApi.enablePlan(p.id);
        setSuccess(t("toast.enabled", { name: p.name }));
        await load();
      } catch (e) {
        setError(e instanceof Error ? e.message : t("enableFailed"));
      }
    });
    setConfirmOpen(true);
  };

  const confirmDelete = (p: PlanTemplate) => {
    setConfirmTitle(t("confirm.deleteTitle", { name: p.name }));
    setConfirmDesc(t("confirm.deleteDesc", { code: p.code }));
    setConfirmAction(async () => {
      try {
        await adminApi.deletePlan(p.id);
        setSuccess(t("toast.deleted", { name: p.name }));
        await load();
      } catch (e) {
        setError(e instanceof Error ? e.message : t("deleteFailed"));
      }
    });
    setConfirmOpen(true);
  };

  const onSearchSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    setSearch(searchInput);
    setPage(1);
  };

  const columns: ColumnDef<PlanTemplate>[] = [
    {
      key: "code",
      header: t("table.code"),
      render: (p) => (
        <code className="rounded bg-muted px-1.5 py-0.5 text-xs">{p.code}</code>
      ),
    },
    {
      key: "name",
      header: t("table.name"),
      render: (p) => (
        <div className="min-w-0">
          <div className="truncate text-sm font-medium text-foreground" title={p.name}>
            {p.name}
          </div>
          {p.name_en ? (
            <div className="truncate text-xs text-muted-foreground">{p.name_en}</div>
          ) : null}
          {p.description ? (
            <div className="mt-0.5 line-clamp-2 text-xs text-muted-foreground">
              {p.description}
            </div>
          ) : null}
        </div>
      ),
      className: "max-w-[260px]",
    },
    {
      key: "price",
      header: t("table.price"),
      align: "right",
      render: (p) => `$${p.price_monthly}`,
    },
    {
      key: "quota",
      header: t("table.quota"),
      hideOnMobile: true,
      render: (p) => (
        <div className="text-xs text-muted-foreground">
          <div>
            {t("table.quotaTraders")}: <span className="font-mono">{p.max_traders}</span>
          </div>
          <div>
            {t("table.quotaLlm")}: <span className="font-mono">{p.max_llm_calls_month}</span>
          </div>
          <div>
            {t("table.quotaPosition")}: <span className="font-mono">${p.max_position_usd}</span>
          </div>
        </div>
      ),
    },
    {
      key: "features",
      header: t("table.features"),
      hideOnMobile: true,
      render: (p) => {
        const enabled = Object.entries(p.features ?? {}).filter(([, v]) => v === true);
        return (
          <div className="flex max-w-[180px] flex-wrap gap-1">
            {enabled.slice(0, 3).map(([k]) => (
              <Badge key={k} variant="secondary" className="text-xs">
                {k}
              </Badge>
            ))}
            {enabled.length > 3 ? (
              <Badge variant="outline" className="text-xs">
                {t("table.moreFeatures", { count: enabled.length - 3 })}
              </Badge>
            ) : null}
            {enabled.length === 0 ? (
              <span className="text-xs text-muted-foreground">—</span>
            ) : null}
          </div>
        );
      },
    },
    {
      key: "sort",
      header: t("table.sort"),
      align: "right",
      hideOnMobile: true,
      render: (p) => p.sort_order,
    },
    {
      key: "status",
      header: tc("status"),
      render: (p) =>
        p.is_active ? (
          <Badge variant="success" className="whitespace-nowrap">{t("statusActive")}</Badge>
        ) : (
          <Badge variant="muted" className="whitespace-nowrap">{t("statusInactive")}</Badge>
        ),
    },
    {
      key: "actions",
      header: tc("actions"),
      align: "right",
      render: (p) => (
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button variant="ghost" size="sm" className="h-8 w-8 p-0">
              <MoreHorizontal className="h-4 w-4" />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            <DropdownMenuItem onClick={() => openEdit(p)}>
              <Pencil className="h-3.5 w-3.5" />
              {tc("edit")}
            </DropdownMenuItem>
            {p.is_active ? (
              <DropdownMenuItem onClick={() => confirmDisable(p)}>
                <PowerOff className="h-3.5 w-3.5" />
                {t("actions.disable")}
              </DropdownMenuItem>
            ) : (
              <DropdownMenuItem onClick={() => confirmEnable(p)}>
                <Power className="h-3.5 w-3.5" />
                {t("actions.enable")}
              </DropdownMenuItem>
            )}
            <DropdownMenuItem className="text-danger" onClick={() => confirmDelete(p)}>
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
      icon={<Layers className="h-5 w-5" />}
      actions={
        <>
          <Button variant="outline" size="sm" onClick={() => void load()} disabled={loading && !data}>
            <RefreshCw className={cn("h-4 w-4", loading && !data && "animate-spin")} />
            {tc("refresh")}
          </Button>
          <Button size="sm" onClick={openCreate}>
            <Plus className="h-4 w-4" />
            {t("create")}
          </Button>
        </>
      }
    >
      {/* KPI 指标带 */}
      <KpiStrip
        items={[
          { label: t("kpi.total"), value: stats.total },
          { label: t("kpi.active"), value: stats.activeCount, tone: "up" },
          { label: t("kpi.inactive"), value: stats.inactiveCount },
        ]}
      />

      {/* 错误 / 成功提示 */}
      {error ? (
        <div className="mb-4 flex items-start gap-2 rounded-md border border-danger/30 bg-danger/10 p-3 text-sm text-danger">
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
          <span>{error}</span>
          <Button
            variant="ghost"
            size="sm"
            className="ml-auto h-6 px-2"
            onClick={() => setError(null)}
          >
            {tc("close")}
          </Button>
        </div>
      ) : null}
      {success ? (
        <div className="mb-4 flex items-start gap-2 rounded-md border border-success/30 bg-success/10 p-3 text-sm text-success">
          <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" />
          <span>{success}</span>
        </div>
      ) : null}

      {/* 工具栏:搜索 + 状态过滤 */}
      <Section variant="bare" className="mb-4">
        <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
          <form onSubmit={onSearchSubmit} className="flex min-w-0 flex-1 items-center gap-2">
            <div className="relative flex-1">
              <Search className="absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
              <Input
                value={searchInput}
                onChange={(e) => setSearchInput(e.target.value)}
                placeholder={t("searchPlaceholder")}
                className="pl-8"
              />
            </div>
            <Button type="submit" variant="secondary" size="sm">
              {tc("search")}
            </Button>
          </form>
          <Select
            value={activeFilter}
            onValueChange={(v) => {
              setActiveFilter(v as ActiveFilter);
              setPage(1);
            }}
          >
            <SelectTrigger className="w-32">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">{t("filterAll")}</SelectItem>
              <SelectItem value="active">{t("statusActive")}</SelectItem>
              <SelectItem value="inactive">{t("statusInactive")}</SelectItem>
            </SelectContent>
          </Select>
        </div>
      </Section>

      {/* 套餐表格 */}
      <Section title={t("table.title")} icon={<Layers className="h-4 w-4" />} padded={false}>
        <DataTable
          columns={columns}
          rows={data?.items ?? []}
          rowKey={(p) => p.id}
          loading={loading && !data}
          emptyTitle={t("table.empty")}
          emptyDescription={t("table.emptyDesc")}
          emptyAction={
            <Button size="sm" onClick={openCreate}>
              <Plus className="h-4 w-4" />
              {t("createFirst")}
            </Button>
          }
        />
      </Section>

      {/* 新建 / 编辑弹窗 */}
      <Dialog open={formOpen} onOpenChange={setFormOpen}>
        <DialogContent className="max-h-[90vh] max-w-2xl overflow-y-auto">
          <DialogHeader>
            <DialogTitle>
              {formMode === "create" ? t("form.createTitle") : t("form.editTitle")}
            </DialogTitle>
          </DialogHeader>

          {formError ? (
            <div className="mb-2 flex items-start gap-2 rounded-md border border-danger/30 bg-danger/10 p-3 text-sm text-danger">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
              <span>{formError}</span>
            </div>
          ) : null}

          <div className="space-y-4 py-2">
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
              <div className="space-y-1.5">
                <Label>
                  {t("form.code")} <span className="text-danger">*</span>
                </Label>
                <Input
                  value={form.code}
                  onChange={(e) => setForm({ ...form, code: e.target.value })}
                  placeholder={t("form.codePh")}
                  disabled={formMode === "edit"}
                />
                <p className="text-xs text-muted-foreground">{t("form.codeHint")}</p>
              </div>
              <div className="space-y-1.5">
                <Label>
                  {t("form.name")} <span className="text-danger">*</span>
                </Label>
                <Input
                  value={form.name}
                  onChange={(e) => setForm({ ...form, name: e.target.value })}
                  placeholder={t("form.namePh")}
                />
              </div>
            </div>

            <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
              <div className="space-y-1.5">
                <Label>{t("form.nameEn")}</Label>
                <Input
                  value={form.name_en}
                  onChange={(e) => setForm({ ...form, name_en: e.target.value })}
                  placeholder={t("form.nameEnPh")}
                />
              </div>
              <div className="space-y-1.5">
                <Label>{t("form.price")}</Label>
                <Input
                  type="number"
                  min="0"
                  step="0.01"
                  value={form.price_monthly}
                  onChange={(e) => setForm({ ...form, price_monthly: e.target.value })}
                />
              </div>
            </div>

            <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
              <div className="space-y-1.5">
                <Label>{t("form.maxTraders")}</Label>
                <Input
                  type="number"
                  min="1"
                  step="1"
                  value={form.max_traders}
                  onChange={(e) => setForm({ ...form, max_traders: e.target.value })}
                />
              </div>
              <div className="space-y-1.5">
                <Label>{t("form.maxLlm")}</Label>
                <Input
                  type="number"
                  min="0"
                  step="1"
                  value={form.max_llm_calls_month}
                  onChange={(e) => setForm({ ...form, max_llm_calls_month: e.target.value })}
                />
              </div>
              <div className="space-y-1.5">
                <Label>{t("form.maxPosition")}</Label>
                <Input
                  type="number"
                  min="0"
                  step="1"
                  value={form.max_position_usd}
                  onChange={(e) => setForm({ ...form, max_position_usd: e.target.value })}
                />
              </div>
            </div>

            <div className="space-y-1.5">
              <Label>{t("form.description")}</Label>
              <Textarea
                value={form.description}
                onChange={(e) => setForm({ ...form, description: e.target.value })}
                placeholder={t("form.descriptionPh")}
                rows={2}
              />
            </div>

            <div className="space-y-1.5">
              <Label>{t("form.features")}</Label>
              <Textarea
                value={form.features}
                onChange={(e) => setForm({ ...form, features: e.target.value })}
                placeholder='{"strategy_market": true, "options": false, "futures": true}'
                rows={4}
                className="font-mono text-xs"
              />
              <p className="text-xs text-muted-foreground">{t("form.featuresHint")}</p>
            </div>

            <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
              <div className="space-y-1.5">
                <Label>{t("form.sortOrder")}</Label>
                <Input
                  type="number"
                  min="0"
                  step="1"
                  value={form.sort_order}
                  onChange={(e) => setForm({ ...form, sort_order: e.target.value })}
                />
                <p className="text-xs text-muted-foreground">{t("form.sortHint")}</p>
              </div>
              <div className="flex items-center gap-3 pt-6">
                <Switch
                  checked={form.is_active}
                  onCheckedChange={(v) => setForm({ ...form, is_active: v })}
                />
                <Label>{t("form.isActive")}</Label>
              </div>
            </div>
          </div>

          <DialogFooter>
            <DialogClose asChild>
              <Button variant="outline" disabled={saving}>
                {tc("cancel")}
              </Button>
            </DialogClose>
            <Button onClick={() => void submitForm()} disabled={saving}>
              {saving ? (
                <RefreshCw className="h-4 w-4 animate-spin" />
              ) : (
                <Save className="h-4 w-4" />
              )}
              {formMode === "create" ? t("form.create") : tc("save")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* 确认弹窗(上下架 / 删除) */}
      <ConfirmDialog
        open={confirmOpen}
        onOpenChange={setConfirmOpen}
        title={confirmTitle}
        description={confirmDesc}
        confirmText={tc("confirm")}
        cancelText={tc("cancel")}
        onConfirm={async () => {
          if (confirmAction) {
            await confirmAction();
          }
          setConfirmOpen(false);
          setConfirmAction(null);
        }}
      />
    </PageShell>
  );
}
