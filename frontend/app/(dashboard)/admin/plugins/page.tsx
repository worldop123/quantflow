"use client";

/**
 * 插件管理(设计系统 v2 "Mission Control" 重写,G5 重构)
 *
 * 功能保留(与旧版逐项对齐):
 * - Tab 1 已安装:getPlugins 加载 / 启用禁用 Switch / 重载(install 幂等)/ 卸载(二次确认)/
 *   配置 Dialog(PluginConfigForm)
 * - Tab 2 审核:listSubmissions(page 1, size 100)/ 认领审核 / 通过(备注 + 依赖阻断禁用)/
 *   拒绝(原因必填 + 备注)/ 撤回(二次确认);按状态筛选(全部/待审核/审核中/已处理);
 *   行点击展开详情 Dialog(元信息 + 描述 + 提交说明 + 拒绝原因 + 审核备注 + 依赖检查 + 操作)
 * - Tab 3 上传:.py/.zip 校验(10MB)/ 提交说明 / 上传 / 结果面板(SHA/提交 ID/依赖检查)/ 清空
 * - Tab 4 市场:listSubmissions(published)+ listInstalled,按 name 聚合版本 /
 *   安装(指定版本)/ 切换版本 / 更新到最新 / 卸载 / 详情 Dialog(描述 + 元信息 + 版本历史 + 依赖检查)
 * - 顶部刷新按钮(重挂载 installed / review 两个 Tab)
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import {
  AlertCircle,
  CheckCircle2,
  Clock,
  Download,
  Eye,
  FileCode2,
  GitBranch,
  Loader2,
  Package,
  Power,
  Puzzle,
  RefreshCw,
  RotateCw,
  Settings2,
  ShieldCheck,
  Store,
  Trash2,
  Upload,
  User,
  XCircle,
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
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { ConfirmDialog } from "@/components/ui/alert-dialog";
import { toast } from "@/components/ui/toast";
import { cn } from "@/lib/utils";
import { PluginConfigForm } from "@/components/admin/plugin-config-form";
import { DependencyCheckAlert } from "@/components/admin/dependency-check-alert";
import {
  adminApi,
  pluginsApi,
  type AdminPluginItem,
  type PluginSubmissionItem,
  type PluginSubmissionStatus,
  type PluginUploadResult,
} from "@/lib/api";

/* ----------------------------- 工具函数 ----------------------------- */

/** 插件状态 → Badge 变体。 */
function stateVariant(state: string, error: string | null) {
  if (error) return "danger" as const;
  const s = (state ?? "").toLowerCase();
  if (s.includes("run") || s.includes("active") || s.includes("ok"))
    return "success" as const;
  if (s.includes("error") || s.includes("fail")) return "danger" as const;
  return "muted" as const;
}

/** 提交状态 → Badge 变体。 */
function submissionStatusVariant(
  status: PluginSubmissionStatus,
): "warning" | "info" | "success" | "danger" | "muted" {
  switch (status) {
    case "pending":
      return "warning";
    case "reviewing":
      return "info";
    case "approved":
    case "published":
      return "success";
    case "rejected":
      return "danger";
    case "revoked":
      return "muted";
    default:
      return "muted";
  }
}

/** 格式化文件大小。 */
function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(2)} MB`;
}

/** 格式化时间(ISO → 本地可读)。 */
function formatTime(iso: string | null): string {
  if (!iso) return "—";
  try {
    const d = new Date(iso);
    if (isNaN(d.getTime())) return iso;
    return d.toLocaleString("zh-CN", { hour12: false });
  } catch {
    return iso;
  }
}

/** 市场聚合组:同一插件多个已发布版本。 */
interface MarketGroup {
  name: string;
  type: string;
  description: string;
  author_display: string;
  versions: PluginSubmissionItem[];
}

/* ============================ Tab 1:已安装 ============================ */

function InstalledTab() {
  const t = useTranslations("adminPluginsPage");
  const tc = useTranslations("common");

  const [items, setItems] = useState<AdminPluginItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [acting, setActing] = useState<string | null>(null);
  const [uninstallTarget, setUninstallTarget] = useState<AdminPluginItem | null>(null);
  const [configTarget, setConfigTarget] = useState<AdminPluginItem | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const resp = await adminApi.getPlugins();
      setItems(resp.items ?? []);
    } catch (e) {
      setError(e instanceof Error ? e.message : t("loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    void load();
  }, [load]);

  const toggleEnabled = async (p: AdminPluginItem) => {
    setActing(p.name);
    try {
      await pluginsApi.setEnabled(p.name, !p.enabled);
      toast.success(p.enabled ? t("toast.disabled", { name: p.name }) : t("toast.enabled", { name: p.name }));
      await load();
    } catch (e) {
      toast.error(t("toast.failed", { msg: e instanceof Error ? e.message : String(e) }));
    } finally {
      setActing(null);
    }
  };

  const reload = async (p: AdminPluginItem) => {
    setActing(p.name);
    try {
      // 复用 install 端点的幂等语义触发 reload(后端 hot_reload 加载最新实例)
      await pluginsApi.install(p.name, { config: {} });
      toast.success(t("toast.reloaded", { name: p.name }));
      await load();
    } catch (e) {
      toast.error(t("toast.reloadFailed", { msg: e instanceof Error ? e.message : String(e) }));
    } finally {
      setActing(null);
    }
  };

  const doUninstall = async () => {
    if (!uninstallTarget) return;
    setActing(uninstallTarget.name);
    try {
      await pluginsApi.uninstall(uninstallTarget.name);
      toast.success(t("toast.uninstalled", { name: uninstallTarget.name }));
      setUninstallTarget(null);
      await load();
    } catch (e) {
      toast.error(t("toast.uninstallFailed", { msg: e instanceof Error ? e.message : String(e) }));
    } finally {
      setActing(null);
    }
  };

  const enabledCount = items.filter((i) => i.enabled).length;
  const errorCount = items.filter((i) => i.error).length;

  const columns: ColumnDef<AdminPluginItem>[] = [
    {
      key: "name",
      header: t("installed.table.name"),
      render: (p) => (
        <div className="flex min-w-0 items-center gap-2">
          <Puzzle className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
          <div className="min-w-0">
            <div className="truncate font-mono text-sm text-foreground" title={p.name}>
              {p.name}
            </div>
            {p.description ? (
              <div className="max-w-[280px] truncate text-[11px] text-muted-foreground" title={p.description}>
                {p.description}
              </div>
            ) : null}
          </div>
        </div>
      ),
      className: "max-w-[280px]",
    },
    {
      key: "type",
      header: t("installed.table.type"),
      render: (p) => (
        <Badge variant="outline" className="text-[11px]">
          {p.type}
        </Badge>
      ),
    },
    {
      key: "version",
      header: t("installed.table.version"),
      hideOnMobile: true,
      render: (p) => (
        <span className="font-mono text-xs text-muted-foreground">{p.version || "—"}</span>
      ),
    },
    {
      key: "state",
      header: tc("status"),
      render: (p) => (
        <div className="flex flex-col gap-1">
          <Badge variant={stateVariant(p.state, p.error)} className="w-fit whitespace-nowrap text-[11px]">
            {p.error ? "error" : p.state || (p.enabled ? "enabled" : "disabled")}
          </Badge>
          {p.error ? (
            <span className="max-w-[200px] truncate text-[11px] text-danger" title={p.error}>
              {p.error}
            </span>
          ) : null}
        </div>
      ),
    },
    {
      key: "enabled",
      header: t("installed.table.enabled"),
      render: (p) => (
        <Switch
          checked={p.enabled}
          disabled={acting === p.name}
          onCheckedChange={() => void toggleEnabled(p)}
        />
      ),
    },
    {
      key: "actions",
      header: tc("actions"),
      align: "right",
      render: (p) => (
        <div className="flex flex-wrap justify-end gap-1">
          <Button
            variant="ghost"
            size="sm"
            className="h-7 gap-1 px-2 text-[11px]"
            disabled={acting === p.name}
            onClick={() => setConfigTarget(p)}
          >
            <Settings2 className="h-3 w-3" />
            {t("installed.actions.config")}
          </Button>
          <Button
            variant="ghost"
            size="sm"
            className="h-7 gap-1 px-2 text-[11px]"
            disabled={acting === p.name}
            onClick={() => void reload(p)}
          >
            {acting === p.name ? (
              <Loader2 className="h-3 w-3 animate-spin" />
            ) : (
              <RotateCw className="h-3 w-3" />
            )}
            {t("installed.actions.reload")}
          </Button>
          <Button
            variant="ghost"
            size="sm"
            className="h-7 gap-1 px-2 text-[11px] text-danger hover:text-danger"
            disabled={acting === p.name}
            onClick={() => setUninstallTarget(p)}
          >
            <Trash2 className="h-3 w-3" />
            {t("installed.actions.uninstall")}
          </Button>
        </div>
      ),
    },
  ];

  return (
    <div className="space-y-4">
      <KpiStrip
        items={[
          { label: t("installed.kpi.total"), value: items.length },
          { label: t("installed.kpi.enabled"), value: enabledCount, tone: "up" },
          { label: t("installed.kpi.disabled"), value: items.length - enabledCount },
          { label: t("installed.kpi.error"), value: errorCount, tone: errorCount > 0 ? "down" : "neutral" },
        ]}
      />

      {error ? (
        <div className="mb-4 flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger">
          <AlertCircle className="h-4 w-4 shrink-0" />
          {error}
        </div>
      ) : null}

      <Section title={t("installed.table.title")} icon={<Puzzle className="h-4 w-4" />} padded={false}>
        <DataTable
          columns={columns}
          rows={items}
          rowKey={(p) => `${p.type}-${p.name}`}
          loading={loading && items.length === 0}
          emptyTitle={t("installed.table.empty")}
          emptyDescription={t("installed.table.emptyDesc")}
        />
      </Section>

      <ConfirmDialog
        open={uninstallTarget !== null}
        onOpenChange={(o) => !o && setUninstallTarget(null)}
        title={t("installed.uninstall.title")}
        description={
          uninstallTarget
            ? t("installed.uninstall.desc", { name: uninstallTarget.name })
            : ""
        }
        confirmText={t("installed.uninstall.confirm")}
        onConfirm={doUninstall}
        loading={acting !== null}
      />

      {/* 插件配置 Dialog(仅已安装插件;保存后后端自动重载应用新配置) */}
      <Dialog open={configTarget !== null} onOpenChange={(o) => !o && setConfigTarget(null)}>
        <DialogContent className="max-h-[90vh] max-w-2xl overflow-y-auto">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2 pr-8">
              <Settings2 className="h-4 w-4 text-primary" />
              {t("installed.config.title", { name: configTarget?.name ?? "" })}
            </DialogTitle>
            <DialogDescription>
              {configTarget?.description
                ? configTarget.description
                : t("installed.config.desc")}
              {configTarget?.enabled ? "" : ` · ${t("installed.config.disabledHint")}`}
            </DialogDescription>
          </DialogHeader>
          <div className="py-2">
            {configTarget ? <PluginConfigForm pluginName={configTarget.name} /> : null}
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setConfigTarget(null)}>
              {tc("close")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

/* ============================ Tab 2:审核 ============================ */

type ReviewGroupFilter = "all" | "pending" | "reviewing" | "history";

function ReviewTab() {
  const t = useTranslations("adminPluginsPage");
  const tc = useTranslations("common");

  const [items, setItems] = useState<PluginSubmissionItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [acting, setActing] = useState<string | null>(null);
  const [groupFilter, setGroupFilter] = useState<ReviewGroupFilter>("all");

  // 详情 Dialog
  const [detailTarget, setDetailTarget] = useState<PluginSubmissionItem | null>(null);

  // 拒绝对话框
  const [rejectTarget, setRejectTarget] = useState<PluginSubmissionItem | null>(null);
  const [rejectReason, setRejectReason] = useState("");
  const [rejectNotes, setRejectNotes] = useState("");

  // 通过对话框
  const [approveTarget, setApproveTarget] = useState<PluginSubmissionItem | null>(null);
  const [approveNotes, setApproveNotes] = useState("");

  // 撤回确认
  const [revokeTarget, setRevokeTarget] = useState<PluginSubmissionItem | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const resp = await pluginsApi.listSubmissions({ page: 1, page_size: 100 });
      setItems(resp?.items ?? []);
    } catch (e) {
      setError(e instanceof Error ? e.message : t("loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    void load();
  }, [load]);

  const startReview = async (item: PluginSubmissionItem) => {
    setActing(item.id);
    try {
      await pluginsApi.startReview(item.id);
      toast.success(t("toast.claimed", { name: item.name }));
      await load();
    } catch (e) {
      toast.error(t("toast.claimFailed", { msg: e instanceof Error ? e.message : String(e) }));
    } finally {
      setActing(null);
    }
  };

  const doApprove = async () => {
    if (!approveTarget) return;
    setActing(approveTarget.id);
    try {
      const r = await pluginsApi.approveSubmission(approveTarget.id, approveNotes);
      toast.success(r.message || t("toast.approved", { name: approveTarget.name }));
      setApproveTarget(null);
      setApproveNotes("");
      await load();
    } catch (e) {
      toast.error(t("toast.approveFailed", { msg: e instanceof Error ? e.message : String(e) }));
    } finally {
      setActing(null);
    }
  };

  const doReject = async () => {
    if (!rejectTarget) return;
    if (!rejectReason.trim()) {
      toast.error(t("review.reject.reasonRequired"));
      return;
    }
    setActing(rejectTarget.id);
    try {
      const r = await pluginsApi.rejectSubmission(rejectTarget.id, rejectReason, rejectNotes);
      toast.success(r.message || t("toast.rejected", { name: rejectTarget.name }));
      setRejectTarget(null);
      setRejectReason("");
      setRejectNotes("");
      await load();
    } catch (e) {
      toast.error(t("toast.rejectFailed", { msg: e instanceof Error ? e.message : String(e) }));
    } finally {
      setActing(null);
    }
  };

  const doRevoke = async () => {
    if (!revokeTarget) return;
    setActing(revokeTarget.id);
    try {
      const r = await pluginsApi.revokeSubmission(revokeTarget.id);
      toast.success(r.message || t("toast.revoked", { name: revokeTarget.name }));
      setRevokeTarget(null);
      await load();
    } catch (e) {
      toast.error(t("toast.revokeFailed", { msg: e instanceof Error ? e.message : String(e) }));
    } finally {
      setActing(null);
    }
  };

  const pending = items.filter((i) => i.status === "pending");
  const reviewing = items.filter((i) => i.status === "reviewing");
  const history = items.filter((i) =>
    ["approved", "rejected", "published", "revoked"].includes(i.status),
  );

  const filtered = useMemo(() => {
    switch (groupFilter) {
      case "pending":
        return pending;
      case "reviewing":
        return reviewing;
      case "history":
        return history;
      default:
        return items;
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [groupFilter, items]);

  /** 状态相关行内操作(与详情 Dialog 内操作共用)。 */
  const renderActions = (item: PluginSubmissionItem) => (
    <div
      className="flex flex-wrap justify-end gap-1"
      onClick={(e) => e.stopPropagation()}
    >
      {item.status === "pending" ? (
        <Button
          variant="outline"
          size="sm"
          className="h-7 gap-1 text-[11px]"
          disabled={acting === item.id}
          onClick={() => void startReview(item)}
        >
          {acting === item.id ? (
            <Loader2 className="h-3 w-3 animate-spin" />
          ) : (
            <Eye className="h-3 w-3" />
          )}
          {t("review.actions.claim")}
        </Button>
      ) : null}
      {item.status === "reviewing" ? (
        <>
          <Button
            variant="outline"
            size="sm"
            className="h-7 gap-1 text-[11px] text-success hover:text-success"
            disabled={acting === item.id}
            onClick={() => setApproveTarget(item)}
          >
            <CheckCircle2 className="h-3 w-3" />
            {t("review.actions.approve")}
          </Button>
          <Button
            variant="outline"
            size="sm"
            className="h-7 gap-1 text-[11px] text-danger hover:text-danger"
            disabled={acting === item.id}
            onClick={() => {
              setRejectTarget(item);
              setRejectReason("");
              setRejectNotes("");
            }}
          >
            <XCircle className="h-3 w-3" />
            {t("review.actions.reject")}
          </Button>
        </>
      ) : null}
      {item.status === "published" ? (
        <Button
          variant="outline"
          size="sm"
          className="h-7 gap-1 text-[11px] text-danger hover:text-danger"
          disabled={acting === item.id}
          onClick={() => setRevokeTarget(item)}
        >
          <Power className="h-3 w-3" />
          {t("review.actions.revoke")}
        </Button>
      ) : null}
    </div>
  );

  const columns: ColumnDef<PluginSubmissionItem>[] = [
    {
      key: "plugin",
      header: t("review.table.plugin"),
      render: (item) => (
        <div className="flex min-w-0 items-center gap-2">
          <FileCode2 className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="truncate font-mono text-sm text-foreground" title={item.name}>
                {item.name}
              </span>
              <Badge variant="outline" className="text-[11px]">
                v{item.version}
              </Badge>
            </div>
            <div className="truncate text-[11px] text-muted-foreground">
              {item.type || "unknown"} · {formatSize(item.size_bytes)}
            </div>
          </div>
        </div>
      ),
      className: "max-w-[260px]",
    },
    {
      key: "status",
      header: tc("status"),
      render: (item) => (
        <Badge variant={submissionStatusVariant(item.status)} className="whitespace-nowrap text-[11px]">
          {t(`review.status.${item.status}`)}
        </Badge>
      ),
    },
    {
      key: "author",
      header: t("review.table.author"),
      hideOnMobile: true,
      render: (item) => (
        <span className="text-xs text-muted-foreground">
          {item.author_display || item.author_email}
        </span>
      ),
    },
    {
      key: "submitted",
      header: t("review.table.submittedAt"),
      hideOnMobile: true,
      render: (item) => (
        <span className="whitespace-nowrap text-xs text-muted-foreground">
          {formatTime(item.submitted_at)}
        </span>
      ),
    },
    {
      key: "actions",
      header: tc("actions"),
      align: "right",
      render: renderActions,
    },
  ];

  return (
    <div className="space-y-4">
      <KpiStrip
        items={[
          { label: t("review.kpi.total"), value: items.length },
          { label: t("review.kpi.pending"), value: pending.length, tone: pending.length > 0 ? "down" : "neutral" },
          { label: t("review.kpi.reviewing"), value: reviewing.length },
          { label: t("review.kpi.history"), value: history.length },
        ]}
      />

      {error ? (
        <div className="mb-4 flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger">
          <AlertCircle className="h-4 w-4 shrink-0" />
          {error}
        </div>
      ) : null}

      {/* 状态分组筛选 */}
      <Section variant="bare" className="mb-4">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-xs text-muted-foreground">{t("review.filter.label")}</span>
          {(
            [
              { value: "all", label: t("review.filter.all"), count: items.length },
              { value: "pending", label: t("review.filter.pending"), count: pending.length },
              { value: "reviewing", label: t("review.filter.reviewing"), count: reviewing.length },
              { value: "history", label: t("review.filter.history"), count: history.length },
            ] as const
          ).map((f) => (
            <button
              key={f.value}
              type="button"
              onClick={() => setGroupFilter(f.value)}
              className={cn(
                "rounded-full border px-2.5 py-0.5 text-xs transition-colors",
                groupFilter === f.value
                  ? "border-primary bg-primary text-primary-foreground"
                  : "border-border bg-surface-2 text-muted-foreground hover:bg-accent hover:text-foreground",
              )}
            >
              {f.label}({f.count})
            </button>
          ))}
        </div>
      </Section>

      <Section title={t("review.table.title")} icon={<ShieldCheck className="h-4 w-4" />} padded={false}>
        <DataTable
          columns={columns}
          rows={filtered}
          rowKey={(item) => item.id}
          loading={loading && items.length === 0}
          emptyTitle={t("review.table.empty")}
          emptyDescription={t("review.table.emptyDesc")}
          onRowClick={(item) => setDetailTarget(item)}
        />
      </Section>

      {/* 提交详情 Dialog:行点击展开,聚合全部字段 + 状态操作 */}
      <Dialog open={detailTarget !== null} onOpenChange={(o) => !o && setDetailTarget(null)}>
        <DialogContent className="max-h-[90vh] max-w-2xl overflow-y-auto">
          <DialogHeader>
            <DialogTitle className="flex flex-wrap items-center gap-2 pr-8">
              <FileCode2 className="h-4 w-4 text-primary" />
              <span className="truncate font-mono">{detailTarget?.name}</span>
              {detailTarget ? (
                <>
                  <Badge variant="outline" className="text-[11px]">
                    v{detailTarget.version}
                  </Badge>
                  <Badge variant={submissionStatusVariant(detailTarget.status)} className="text-[11px]">
                    {t(`review.status.${detailTarget.status}`)}
                  </Badge>
                </>
              ) : null}
            </DialogTitle>
            <DialogDescription>
              {detailTarget
                ? t("review.detail.subtitle", {
                    author: detailTarget.author_display || detailTarget.author_email,
                    time: formatTime(detailTarget.submitted_at),
                  })
                : ""}
            </DialogDescription>
          </DialogHeader>

          {detailTarget ? (
            <div className="space-y-4 py-2">
              {/* 元信息 Badge 行 */}
              <div className="flex flex-wrap gap-1.5">
                <Badge variant="outline" className="text-[11px]">
                  {detailTarget.type || "unknown"}
                </Badge>
                <Badge variant="muted" className="text-[11px]">
                  {formatSize(detailTarget.size_bytes)}
                </Badge>
                <Badge variant="muted" className="max-w-full truncate font-mono text-[11px]">
                  SHA: {detailTarget.file_sha256.slice(0, 16)}…
                </Badge>
                {detailTarget.reviewed_at ? (
                  <Badge variant="info" className="text-[11px]">
                    {t("review.detail.reviewedAt")}: {formatTime(detailTarget.reviewed_at)}
                  </Badge>
                ) : null}
              </div>

              {detailTarget.description ? (
                <p className="text-sm text-foreground/90">{detailTarget.description}</p>
              ) : null}
              {detailTarget.notes ? (
                <p className="text-xs text-muted-foreground">
                  {t("review.detail.notes")}: {detailTarget.notes}
                </p>
              ) : null}
              {detailTarget.reject_reason ? (
                <p className="text-xs text-danger">
                  {t("review.detail.rejectReason")}: {detailTarget.reject_reason}
                </p>
              ) : null}
              {detailTarget.reviewer_notes ? (
                <p className="text-xs text-muted-foreground">
                  {t("review.detail.reviewerNotes")}: {detailTarget.reviewer_notes}
                </p>
              ) : null}
              {detailTarget.published_plugin_name ? (
                <p className="text-xs text-success">
                  {t("review.detail.publishedAs")}: {detailTarget.published_plugin_name}
                </p>
              ) : null}

              {/* 依赖检查结果(辅助审核决策) */}
              <DependencyCheckAlert check={detailTarget.dependency_check} compact />
            </div>
          ) : null}

          <DialogFooter className="flex-col gap-2 sm:flex-row sm:justify-between">
            <div className="flex flex-wrap gap-1">
              {detailTarget ? renderActions(detailTarget) : null}
            </div>
            <Button variant="outline" onClick={() => setDetailTarget(null)}>
              {tc("close")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* 拒绝对话框 */}
      <Dialog open={rejectTarget !== null} onOpenChange={(o) => !o && setRejectTarget(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{t("review.reject.title")}</DialogTitle>
            <DialogDescription>
              {rejectTarget
                ? t("review.reject.desc", { name: rejectTarget.name, version: rejectTarget.version })
                : ""}
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-3 py-2">
            <div className="space-y-1">
              <Label htmlFor="reject-reason" className="text-xs">
                {t("review.reject.reasonLabel")} <span className="text-danger">*</span>
              </Label>
              <Input
                id="reject-reason"
                value={rejectReason}
                onChange={(e) => setRejectReason(e.target.value)}
                placeholder={t("review.reject.reasonPlaceholder")}
              />
            </div>
            <div className="space-y-1">
              <Label htmlFor="reject-notes" className="text-xs">
                {t("review.reject.notesLabel")}
              </Label>
              <Textarea
                id="reject-notes"
                value={rejectNotes}
                onChange={(e) => setRejectNotes(e.target.value)}
                placeholder={t("review.reject.notesPlaceholder")}
                rows={3}
              />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setRejectTarget(null)}>
              {tc("cancel")}
            </Button>
            <Button variant="destructive" disabled={acting !== null} onClick={() => void doReject()}>
              {acting !== null ? tc("processing") : t("review.reject.confirm")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* 通过对话框 */}
      <Dialog open={approveTarget !== null} onOpenChange={(o) => !o && setApproveTarget(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{t("review.approve.title")}</DialogTitle>
            <DialogDescription>
              {approveTarget
                ? t("review.approve.desc", { name: approveTarget.name, version: approveTarget.version })
                : ""}
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-3 py-2">
            {/* 依赖检查:阻断时禁用确认,避免发起注定失败的请求 */}
            {approveTarget ? (
              <DependencyCheckAlert check={approveTarget.dependency_check} />
            ) : null}
            <div className="space-y-1">
              <Label htmlFor="approve-notes" className="text-xs">
                {t("review.approve.notesLabel")}
              </Label>
              <Textarea
                id="approve-notes"
                value={approveNotes}
                onChange={(e) => setApproveNotes(e.target.value)}
                placeholder={t("review.approve.notesPlaceholder")}
                rows={3}
              />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setApproveTarget(null)}>
              {tc("cancel")}
            </Button>
            <Button
              disabled={acting !== null || !!approveTarget?.dependency_check?.blocking}
              onClick={() => void doApprove()}
            >
              {acting !== null
                ? tc("processing")
                : approveTarget?.dependency_check?.blocking
                  ? t("review.approve.blocked")
                  : t("review.approve.confirm")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* 撤回确认 */}
      <ConfirmDialog
        open={revokeTarget !== null}
        onOpenChange={(o) => !o && setRevokeTarget(null)}
        title={t("review.revoke.title")}
        description={
          revokeTarget
            ? t("review.revoke.desc", { name: revokeTarget.name, version: revokeTarget.version })
            : ""
        }
        confirmText={t("review.revoke.confirm")}
        onConfirm={doRevoke}
        loading={acting !== null}
      />
    </div>
  );
}

/* ============================ Tab 3:上传 ============================ */

function UploadTab() {
  const t = useTranslations("adminPluginsPage");

  const [file, setFile] = useState<File | null>(null);
  const [notes, setNotes] = useState("");
  const [uploading, setUploading] = useState(false);
  const [result, setResult] = useState<PluginUploadResult | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const MAX_SIZE = 10 * 1024 * 1024; // 10MB,与后端 MAX_UPLOAD_SIZE 对齐

  const onSelect = (e: React.ChangeEvent<HTMLInputElement>) => {
    const f = e.target.files?.[0] ?? null;
    if (f) {
      const lower = f.name.toLowerCase();
      const isZip = lower.endsWith(".zip");
      const isPy = lower.endsWith(".py");
      if (!isZip && !isPy) {
        toast.error(t("upload.errors.badType"));
        return;
      }
      if (f.size > MAX_SIZE) {
        toast.error(t("upload.errors.tooLarge"));
        return;
      }
      if (isZip) {
        toast.info(t("upload.zipHint"));
      }
    }
    setFile(f);
    setResult(null);
  };

  const doUpload = async () => {
    if (!file) {
      toast.error(t("upload.errors.noFile"));
      return;
    }
    setUploading(true);
    try {
      const r = await pluginsApi.uploadSubmission(file, notes);
      setResult(r);
      toast.success(t("toast.uploaded", { name: r.name, version: r.version }));
      // 清空表单,允许继续上传
      setFile(null);
      setNotes("");
      if (fileInputRef.current) fileInputRef.current.value = "";
    } catch (e) {
      toast.error(t("toast.uploadFailed", { msg: e instanceof Error ? e.message : String(e) }));
    } finally {
      setUploading(false);
    }
  };

  const clearForm = () => {
    setFile(null);
    setNotes("");
    setResult(null);
    if (fileInputRef.current) fileInputRef.current.value = "";
  };

  return (
    <Section title={t("upload.title")} icon={<Upload className="h-4 w-4" />}>
      {/* 上传安全说明 */}
      <div className="mb-4 rounded-md border border-info/30 bg-info/10 px-3 py-2 text-xs text-info">
        <div className="flex items-start gap-2">
          <ShieldCheck className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          <div className="space-y-1">
            <p className="font-medium">{t("upload.security.title")}</p>
            <p>{t("upload.security.line1")}</p>
            <p>{t("upload.security.line2")}</p>
            <p>{t("upload.security.line3")}</p>
            <p>{t("upload.security.line4")}</p>
          </div>
        </div>
      </div>

      <div className="space-y-4">
        {/* 文件选择 */}
        <div className="space-y-1.5">
          <Label className="text-xs">
            {t("upload.fileLabel")} <span className="text-danger">*</span>
          </Label>
          <div className="flex items-center gap-2">
            <Input
              ref={fileInputRef}
              type="file"
              accept=".py,.zip"
              onChange={onSelect}
              className="flex-1"
            />
            {file ? (
              <Badge variant="outline" className="gap-1 whitespace-nowrap text-[11px]">
                <FileCode2 className="h-3 w-3" />
                {formatSize(file.size)}
              </Badge>
            ) : null}
          </div>
          {file ? (
            <p className="text-[11px] text-muted-foreground">
              {t("upload.fileSelected", { name: file.name })}
              {file.name.toLowerCase().endsWith(".zip") ? ` ${t("upload.zipSuffix")}` : ""}
            </p>
          ) : null}
        </div>

        {/* 提交说明 */}
        <div className="space-y-1.5">
          <Label htmlFor="upload-notes" className="text-xs">
            {t("upload.notesLabel")}
          </Label>
          <Textarea
            id="upload-notes"
            value={notes}
            onChange={(e) => setNotes(e.target.value)}
            placeholder={t("upload.notesPlaceholder")}
            rows={3}
          />
        </div>

        {/* 上传按钮 */}
        <div className="flex items-center gap-2">
          <Button disabled={!file || uploading} onClick={() => void doUpload()} className="gap-1.5">
            {uploading ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <Upload className="h-4 w-4" />
            )}
            {uploading ? t("upload.uploading") : t("upload.submit")}
          </Button>
          {file && !uploading ? (
            <Button variant="outline" size="sm" onClick={clearForm}>
              {t("upload.clear")}
            </Button>
          ) : null}
        </div>

        {/* 上传结果 */}
        {result ? (
          <div className="rounded-md border border-success/40 bg-success/10 p-3 text-xs">
            <div className="mb-2 flex items-center gap-2 font-medium text-success">
              <CheckCircle2 className="h-4 w-4" />
              {t("upload.result.title")}
            </div>
            <div className="grid grid-cols-1 gap-x-4 gap-y-1 text-foreground/80 lg:grid-cols-2">
              <span>{t("upload.result.name")}: {result.name}</span>
              <span>{t("upload.result.version")}: {result.version}</span>
              <span>{t("upload.result.type")}: {result.type}</span>
              <span>{t("upload.result.size")}: {formatSize(result.size_bytes)}</span>
              <span className="break-all font-mono text-xs lg:col-span-2">
                SHA256: {result.file_sha256}
              </span>
              <span className="break-all font-mono text-xs lg:col-span-2">
                {t("upload.result.submissionId")}: {result.submission_id}
              </span>
            </div>
            <div className="mt-2">
              <DependencyCheckAlert check={result.dependency_check} compact />
            </div>
            <p className="mt-2 text-[11px] text-muted-foreground">
              {t("upload.result.nextStep")}
            </p>
          </div>
        ) : null}
      </div>
    </Section>
  );
}

/* ============================ Tab 4:市场 ============================ */

function MarketplaceTab() {
  const t = useTranslations("adminPluginsPage");
  const tc = useTranslations("common");

  const [submissions, setSubmissions] = useState<PluginSubmissionItem[]>([]);
  /** 已安装插件:name -> 当前运行版本(version 可能为 undefined,降级为空字符串)。 */
  const [installed, setInstalled] = useState<Map<string, string>>(new Map());
  /** 详情 Dialog 中选中的目标版本(按插件名索引,默认最新版本)。 */
  const [selectedVersion, setSelectedVersion] = useState<Map<string, string>>(new Map());
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [installing, setInstalling] = useState<Set<string>>(new Set());
  const [uninstalling, setUninstalling] = useState<Set<string>>(new Set());
  const [detailTarget, setDetailTarget] = useState<MarketGroup | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [subsRes, instRes] = await Promise.all([
        pluginsApi.listSubmissions({ status: "published", page_size: 100 }),
        pluginsApi.listInstalled(),
      ]);
      setSubmissions(subsRes.items);
      const versionMap = new Map<string, string>();
      for (const p of instRes) {
        versionMap.set(p.name, p.version ?? "");
      }
      setInstalled(versionMap);
      // 初始化每个插件的"选中版本"为最新版本(用户可在详情 Dialog 中改选)
      const selMap = new Map<string, string>();
      const groupedByName = new Map<string, PluginSubmissionItem[]>();
      for (const s of subsRes.items) {
        const key = s.published_plugin_name || s.name;
        if (!groupedByName.has(key)) groupedByName.set(key, []);
        groupedByName.get(key)!.push(s);
      }
      for (const [name, versions] of groupedByName) {
        const sorted = [...versions].sort((a, b) => {
          const ta = new Date(a.reviewed_at ?? a.submitted_at).getTime();
          const tb = new Date(b.reviewed_at ?? b.submitted_at).getTime();
          return tb - ta;
        });
        if (sorted[0]) selMap.set(name, sorted[0].version);
      }
      setSelectedVersion(selMap);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("market.loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    void load();
  }, [load]);

  /** 按 name 聚合版本(同插件不同版本聚到一组),组内按 reviewed_at 倒序。 */
  const grouped = useMemo<MarketGroup[]>(() => {
    const map = new Map<string, MarketGroup>();
    for (const s of submissions) {
      const key = s.published_plugin_name || s.name;
      if (!map.has(key)) {
        map.set(key, {
          name: key,
          type: s.type,
          description: s.description,
          author_display: s.author_display,
          versions: [],
        });
      }
      const g = map.get(key)!;
      // 用最新一条记录的 description/author_display 覆盖
      if (s.version === g.versions[0]?.version || g.versions.length === 0) {
        g.description = s.description || g.description;
        g.author_display = s.author_display || g.author_display;
        g.type = s.type || g.type;
      }
      g.versions.push(s);
    }
    for (const g of map.values()) {
      g.versions.sort((a, b) => {
        const ta = new Date(a.reviewed_at ?? a.submitted_at).getTime();
        const tb = new Date(b.reviewed_at ?? b.submitted_at).getTime();
        return tb - ta;
      });
    }
    return Array.from(map.values()).sort((a, b) => a.name.localeCompare(b.name));
  }, [submissions]);

  async function handleInstall(name: string, version?: string) {
    setInstalling((prev) => new Set(prev).add(name));
    try {
      // 指定 version 时,后端查找对应已发布版本并 hot_reload 该版本实现
      await pluginsApi.install(name, version ? { version } : undefined);
      toast.success(t("toast.installed", { name, version: version ? ` v${version}` : "" }));
      setInstalled((prev) => {
        const next = new Map(prev);
        const ver =
          version ??
          grouped.find((g) => g.name === name)?.versions[0]?.version ??
          "";
        next.set(name, ver);
        return next;
      });
    } catch (err) {
      toast.error(t("toast.installFailed", { msg: err instanceof Error ? err.message : String(err) }));
    } finally {
      setInstalling((prev) => {
        const next = new Set(prev);
        next.delete(name);
        return next;
      });
    }
  }

  async function handleUninstall(name: string) {
    setUninstalling((prev) => new Set(prev).add(name));
    try {
      await pluginsApi.uninstall(name);
      toast.success(t("toast.uninstalled", { name }));
      setInstalled((prev) => {
        const next = new Map(prev);
        next.delete(name);
        return next;
      });
    } catch (err) {
      toast.error(t("toast.uninstallFailed", { msg: err instanceof Error ? err.message : String(err) }));
    } finally {
      setUninstalling((prev) => {
        const next = new Set(prev);
        next.delete(name);
        return next;
      });
    }
  }

  const installedInMarket = grouped.filter((g) => installed.has(g.name)).length;
  const updateAvailable = grouped.filter((g) => {
    const iv = installed.get(g.name);
    return !!iv && !!g.versions[0] && iv !== g.versions[0].version;
  }).length;

  const columns: ColumnDef<MarketGroup>[] = [
    {
      key: "plugin",
      header: t("market.table.plugin"),
      render: (g) => (
        <div className="flex min-w-0 items-center gap-2">
          <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-md bg-primary/10 text-primary">
            <Package className="h-4 w-4" />
          </span>
          <div className="min-w-0">
            <div className="truncate text-sm font-semibold text-foreground" title={g.name}>
              {g.name}
            </div>
            <div className="truncate text-[11px] text-muted-foreground">
              {g.type || "—"} · {g.author_display || t("market.unknownAuthor")}
            </div>
          </div>
        </div>
      ),
      className: "max-w-[260px]",
    },
    {
      key: "latest",
      header: t("market.table.latest"),
      render: (g) => (
        <span className="font-mono text-xs text-foreground">
          v{g.versions[0]?.version ?? "—"}
        </span>
      ),
    },
    {
      key: "installed",
      header: t("market.table.installed"),
      render: (g) => {
        const isInstalled = installed.has(g.name);
        const installedVersion = installed.get(g.name) ?? "";
        const latest = g.versions[0];
        const hasUpdate = isInstalled && installedVersion && latest && installedVersion !== latest.version;
        if (!isInstalled) {
          return <span className="text-xs text-muted-foreground">—</span>;
        }
        return (
          <div className="flex flex-col items-start gap-1">
            <Badge variant="success" className="whitespace-nowrap text-[11px]">
              v{installedVersion || "?"}
            </Badge>
            {hasUpdate ? (
              <Badge variant="warning" className="whitespace-nowrap text-[11px]">
                {t("market.updateAvailable", { version: latest.version })}
              </Badge>
            ) : null}
          </div>
        );
      },
    },
    {
      key: "versions",
      header: t("market.table.versions"),
      align: "right",
      hideOnMobile: true,
      render: (g) => g.versions.length,
    },
    {
      key: "actions",
      header: tc("actions"),
      align: "right",
      render: (g) => {
        const isInstalled = installed.has(g.name);
        const isInstalling = installing.has(g.name);
        const isUninstalling = uninstalling.has(g.name);
        const latest = g.versions[0];
        const installedVersion = installed.get(g.name) ?? "";
        const hasUpdate = isInstalled && installedVersion && latest && installedVersion !== latest.version;
        return (
          <div
            className="flex flex-wrap justify-end gap-1"
            onClick={(e) => e.stopPropagation()}
          >
            <Button
              variant="ghost"
              size="sm"
              className="h-7 gap-1 px-2 text-[11px]"
              onClick={() => setDetailTarget(g)}
            >
              <Eye className="h-3 w-3" />
              {t("market.actions.detail")}
            </Button>
            {isInstalled ? (
              <>
                {hasUpdate ? (
                  <Button
                    variant="outline"
                    size="sm"
                    className="h-7 gap-1 px-2 text-[11px]"
                    onClick={() => void handleInstall(g.name, latest.version)}
                    disabled={isInstalling}
                  >
                    {isInstalling ? (
                      <Loader2 className="h-3 w-3 animate-spin" />
                    ) : (
                      <Download className="h-3 w-3" />
                    )}
                    {t("market.actions.update")}
                  </Button>
                ) : null}
                <Button
                  variant="ghost"
                  size="sm"
                  className="h-7 gap-1 px-2 text-[11px] text-danger hover:text-danger"
                  onClick={() => void handleUninstall(g.name)}
                  disabled={isUninstalling}
                >
                  {isUninstalling ? (
                    <Loader2 className="h-3 w-3 animate-spin" />
                  ) : (
                    <Trash2 className="h-3 w-3" />
                  )}
                  {t("market.actions.uninstall")}
                </Button>
              </>
            ) : (
              <Button
                size="sm"
                className="h-7 gap-1 px-2 text-[11px]"
                onClick={() => void handleInstall(g.name, latest?.version)}
                disabled={isInstalling || !latest}
              >
                {isInstalling ? (
                  <Loader2 className="h-3 w-3 animate-spin" />
                ) : (
                  <Download className="h-3 w-3" />
                )}
                {t("market.actions.install")}
              </Button>
            )}
          </div>
        );
      },
    },
  ];

  // 详情 Dialog 派生状态
  const detailInstalled = detailTarget ? installed.has(detailTarget.name) : false;
  const detailInstalledVersion = detailTarget ? (installed.get(detailTarget.name) ?? "") : "";
  const detailLatest = detailTarget?.versions[0];
  const detailTargetVersion = detailTarget
    ? (selectedVersion.get(detailTarget.name) ?? detailLatest?.version ?? "")
    : "";
  const detailCanSwitch =
    detailInstalled && detailTargetVersion && detailTargetVersion !== detailInstalledVersion;
  const detailInstalling = detailTarget ? installing.has(detailTarget.name) : false;
  const detailUninstalling = detailTarget ? uninstalling.has(detailTarget.name) : false;

  return (
    <div className="space-y-4">
      <KpiStrip
        items={[
          { label: t("market.kpi.total"), value: grouped.length },
          { label: t("market.kpi.versions"), value: submissions.length },
          { label: t("market.kpi.installed"), value: installedInMarket, tone: "up" },
          { label: t("market.kpi.updates"), value: updateAvailable, tone: updateAvailable > 0 ? "down" : "neutral" },
        ]}
      />

      {error ? (
        <div className="mb-4 flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger">
          <AlertCircle className="h-4 w-4 shrink-0" />
          {error}
        </div>
      ) : null}

      <Section
        title={t("market.table.title")}
        icon={<Store className="h-4 w-4" />}
        padded={false}
        actions={
          <Button variant="outline" size="sm" onClick={() => void load()} disabled={loading && grouped.length === 0}>
            <RefreshCw className={cn("h-4 w-4", loading && grouped.length === 0 && "animate-spin")} />
            {tc("refresh")}
          </Button>
        }
      >
        <DataTable
          columns={columns}
          rows={grouped}
          rowKey={(g) => g.name}
          loading={loading && grouped.length === 0}
          emptyTitle={t("market.table.empty")}
          emptyDescription={t("market.table.emptyDesc")}
          onRowClick={(g) => setDetailTarget(g)}
        />
      </Section>

      {/* 插件详情 Dialog:完整介绍 + 元信息 + 版本历史 + 版本切换/安装/卸载 */}
      <Dialog open={detailTarget !== null} onOpenChange={(o) => !o && setDetailTarget(null)}>
        <DialogContent className="max-h-[90vh] max-w-2xl overflow-y-auto">
          <DialogHeader>
            <DialogTitle className="flex flex-wrap items-center gap-2 pr-8">
              <Package className="h-4 w-4 text-primary" />
              <span className="truncate">{detailTarget?.name}</span>
              {detailTarget?.type ? (
                <Badge variant="outline" className="text-[11px]">
                  {detailTarget.type}
                </Badge>
              ) : null}
              {detailTarget && detailInstalled ? (
                <Badge variant="success" className="text-[11px]">
                  <CheckCircle2 className="mr-1 h-3 w-3" />
                  {t("market.installedBadge", { version: detailInstalledVersion || "?" })}
                </Badge>
              ) : null}
            </DialogTitle>
            <DialogDescription>
              {t("market.detail.subtitle", { count: detailTarget?.versions.length ?? 0 })}
            </DialogDescription>
          </DialogHeader>

          {detailTarget ? (
            <div className="space-y-4 py-2">
              {/* 完整描述 */}
              <p className="text-sm text-foreground/90">
                {detailTarget.description || t("market.detail.noDescription")}
              </p>

              {/* 元信息 */}
              <section className="grid grid-cols-1 gap-x-4 gap-y-2 rounded-md border border-border bg-muted/20 p-3 text-xs lg:grid-cols-2">
                <div className="flex items-center gap-1.5">
                  <User className="h-3 w-3 text-muted-foreground" />
                  <span className="text-muted-foreground">{t("market.detail.author")}:</span>
                  <span className="font-medium text-foreground">
                    {detailTarget.author_display || t("market.unknownAuthor")}
                  </span>
                </div>
                <div className="flex items-center gap-1.5">
                  <Package className="h-3 w-3 text-muted-foreground" />
                  <span className="text-muted-foreground">{t("market.detail.type")}:</span>
                  <span className="font-medium text-foreground">
                    {detailTarget.type || "unknown"}
                  </span>
                </div>
                <div className="flex items-center gap-1.5">
                  <GitBranch className="h-3 w-3 text-muted-foreground" />
                  <span className="text-muted-foreground">{t("market.detail.versionCount")}:</span>
                  <span className="font-medium text-foreground">
                    {detailTarget.versions.length}
                  </span>
                </div>
                <div className="flex items-center gap-1.5">
                  <Clock className="h-3 w-3 text-muted-foreground" />
                  <span className="text-muted-foreground">{t("market.detail.latestPublished")}:</span>
                  <span className="font-medium text-foreground">
                    {formatTime(
                      detailTarget.versions[0]?.reviewed_at ??
                        detailTarget.versions[0]?.submitted_at ??
                        null,
                    )}
                  </span>
                </div>
              </section>

              {/* 版本历史(完整,可选择目标版本) */}
              <section className="space-y-2 border-t border-border pt-3">
                <div className="flex items-center gap-1.5 text-xs font-medium text-foreground">
                  <GitBranch className="h-3.5 w-3.5 text-primary" />
                  {t("market.detail.versionHistory", { count: detailTarget.versions.length })}
                </div>
                <div className="max-h-60 space-y-1.5 overflow-y-auto scrollbar-thin">
                  {detailTarget.versions.map((v) => {
                    const isCurrent = detailInstalled && detailInstalledVersion === v.version;
                    const isSelected = detailTargetVersion === v.version;
                    return (
                      <button
                        key={v.id}
                        type="button"
                        onClick={() =>
                          setSelectedVersion((prev) => {
                            const next = new Map(prev);
                            next.set(detailTarget.name, v.version);
                            return next;
                          })
                        }
                        className={cn(
                          "w-full rounded-md border p-2 text-left text-xs transition-colors",
                          isSelected
                            ? "border-primary/60 bg-primary/5"
                            : "border-border/60 hover:bg-accent/40",
                        )}
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-mono font-medium text-foreground">
                            v{v.version}
                            {isCurrent ? (
                              <span className="ml-1 text-success">· {t("market.detail.current")}</span>
                            ) : null}
                            {detailLatest?.version === v.version ? (
                              <span className="ml-1 text-muted-foreground">· {t("market.detail.latest")}</span>
                            ) : null}
                          </span>
                          <span className="text-muted-foreground">
                            {formatTime(v.reviewed_at ?? v.submitted_at)}
                          </span>
                        </div>
                        {v.description ? (
                          <p className="mt-1 text-muted-foreground">{v.description}</p>
                        ) : null}
                        {v.notes ? (
                          <p className="mt-0.5 text-[11px] text-muted-foreground/80">
                            {t("review.detail.notes")}: {v.notes}
                          </p>
                        ) : null}
                        <div className="mt-1 flex items-center gap-2 text-[11px] text-muted-foreground">
                          <span>SHA: {v.file_sha256.slice(0, 12)}…</span>
                          <span>·</span>
                          <span>{formatSize(v.size_bytes)}</span>
                          <span>·</span>
                          <span>
                            {t("market.detail.author")}: {v.author_display || v.author_email}
                          </span>
                        </div>
                        <div className="mt-1.5">
                          <DependencyCheckAlert check={v.dependency_check} compact />
                        </div>
                      </button>
                    );
                  })}
                </div>
              </section>
            </div>
          ) : null}

          <DialogFooter className="flex-col gap-2 sm:flex-row sm:justify-between">
            <div className="flex flex-wrap gap-2">
              {detailTarget ? (
                detailInstalled ? (
                  <>
                    {detailCanSwitch ? (
                      <Button
                        size="sm"
                        onClick={() => {
                          void handleInstall(detailTarget.name, detailTargetVersion);
                          setDetailTarget(null);
                        }}
                        disabled={detailInstalling}
                      >
                        {detailInstalling ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <RotateCw className="h-3.5 w-3.5" />
                        )}
                        {t("market.actions.switchTo", { version: detailTargetVersion })}
                      </Button>
                    ) : null}
                    <Button
                      variant="destructive"
                      size="sm"
                      onClick={() => {
                        void handleUninstall(detailTarget.name);
                        setDetailTarget(null);
                      }}
                      disabled={detailUninstalling}
                    >
                      {detailUninstalling ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <Trash2 className="h-3.5 w-3.5" />
                      )}
                      {t("market.actions.uninstall")}
                    </Button>
                  </>
                ) : (
                  <Button
                    size="sm"
                    onClick={() => {
                      void handleInstall(detailTarget.name, detailTargetVersion || detailLatest?.version);
                      setDetailTarget(null);
                    }}
                    disabled={detailInstalling}
                  >
                    {detailInstalling ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <Download className="h-3.5 w-3.5" />
                    )}
                    {t("market.actions.installVersion", { version: detailTargetVersion || detailLatest?.version || "" })}
                  </Button>
                )
              ) : null}
            </div>
            <Button variant="outline" onClick={() => setDetailTarget(null)}>
              {tc("close")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

/* ============================ 主页面 ============================ */

export default function AdminPluginsPage() {
  const t = useTranslations("adminPluginsPage");
  const tc = useTranslations("common");
  const [refreshKey, setRefreshKey] = useState(0);

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<Puzzle className="h-5 w-5" />}
      actions={
        <Button variant="outline" size="sm" onClick={() => setRefreshKey((k) => k + 1)}>
          <RefreshCw className="h-4 w-4" />
          {tc("refresh")}
        </Button>
      }
    >
      <Tabs defaultValue="installed">
        <TabsList className="grid h-auto w-full grid-cols-4 gap-1 p-1">
          <TabsTrigger value="installed" className="flex-col gap-0.5 px-0.5 py-1.5 text-[10px] sm:flex-row sm:gap-1.5 sm:px-3 sm:text-xs">
            <Puzzle className="h-3 w-3 shrink-0" />
            <span className="truncate">{t("tabs.installed")}</span>
          </TabsTrigger>
          <TabsTrigger value="review" className="flex-col gap-0.5 px-0.5 py-1.5 text-[10px] sm:flex-row sm:gap-1.5 sm:px-3 sm:text-xs">
            <ShieldCheck className="h-3 w-3 shrink-0" />
            <span className="truncate">{t("tabs.review")}</span>
          </TabsTrigger>
          <TabsTrigger value="upload" className="flex-col gap-0.5 px-0.5 py-1.5 text-[10px] sm:flex-row sm:gap-1.5 sm:px-3 sm:text-xs">
            <Upload className="h-3 w-3 shrink-0" />
            <span className="truncate">{t("tabs.upload")}</span>
          </TabsTrigger>
          <TabsTrigger value="marketplace" className="flex-col gap-0.5 px-0.5 py-1.5 text-[10px] sm:flex-row sm:gap-1.5 sm:px-3 sm:text-xs">
            <Store className="h-3 w-3 shrink-0" />
            <span className="truncate">{t("tabs.marketplace")}</span>
          </TabsTrigger>
        </TabsList>

        <TabsContent value="installed" className="mt-4">
          {/* key 触发子组件重新挂载以刷新数据 */}
          <InstalledTab key={`installed-${refreshKey}`} />
        </TabsContent>

        <TabsContent value="review" className="mt-4">
          <ReviewTab key={`review-${refreshKey}`} />
        </TabsContent>

        <TabsContent value="upload" className="mt-4">
          <UploadTab />
        </TabsContent>

        <TabsContent value="marketplace" className="mt-4">
          <MarketplaceTab />
        </TabsContent>
      </Tabs>
    </PageShell>
  );
}
