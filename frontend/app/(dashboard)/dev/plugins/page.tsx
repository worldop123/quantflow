"use client";

/**
 * 开发者「我的插件」页面(设计系统 v2 "Mission Control" 重写)。
 *
 * 列出当前用户(developer 或 super_admin)上传的插件提交记录,
 * 展示审核状态机(pending → reviewing → approved → published / rejected → revoked)。
 * 数据源:GET /api/v1/dev/plugins/my(对 super_admin 也按 author_id 过滤,
 * 聚焦「我提交的」)。
 *
 * 上传入口:右上角「上传新插件」按钮跳转 /dev/upload。
 * 审核操作在管理员端 /admin/plugins(Tab 2 审核),开发者此处只读追踪状态。
 *
 * 结构:PageShell → KpiStrip(4 项状态汇总)→ Section(DataTable 提交记录)→ 分页条。
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import {
  Puzzle,
  RefreshCw,
  Upload,
  ChevronLeft,
  ChevronRight,
  FileCode2,
} from "lucide-react";
import { useTranslations } from "next-intl";

import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { devApi, type DevMySubmissionItem } from "@/lib/api";
import { formatTime } from "@/lib/format";
import { cn } from "@/lib/utils";
import {
  PageShell,
  Section,
  KpiStrip,
  DataTable,
  type ColumnDef,
} from "@/components/terminal";

/* ----------------------------- 状态映射 ----------------------------- */

type StatusVariant = "warning" | "info" | "success" | "danger" | "muted";

/** 已知状态(与后端审核状态机对齐);未知状态原样展示,避免 i18n 缺键报错。 */
const KNOWN_STATUSES = [
  "pending",
  "reviewing",
  "approved",
  "rejected",
  "published",
  "revoked",
] as const;

function statusVariant(status: string): StatusVariant {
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

/* ----------------------------- 页面 ----------------------------- */

const PAGE_SIZE = 20;

export default function DevPluginsPage() {
  const t = useTranslations("devPluginsPage");
  const tc = useTranslations("common");
  const [items, setItems] = useState<DevMySubmissionItem[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await devApi.listMySubmissions({
        page,
        page_size: PAGE_SIZE,
      });
      setItems(res.items);
      setTotal(res.total);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [page, t]);

  useEffect(() => {
    load();
  }, [load]);

  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));

  /** 按状态聚合(供顶部统计)。 */
  const statusCounts = useMemo(() => {
    const m: Record<string, number> = {
      pending: 0,
      reviewing: 0,
      approved: 0,
      rejected: 0,
      published: 0,
      revoked: 0,
    };
    items.forEach((s) => {
      m[s.status] = (m[s.status] ?? 0) + 1;
    });
    return m;
  }, [items]);

  /** 提交记录表格列定义(声明式,DataTable 渲染)。 */
  const columns = useMemo<ColumnDef<DevMySubmissionItem>[]>(
    () => [
      {
        key: "name",
        header: t("table.name"),
        render: (s) => (
          <div className="min-w-0">
            <div className="truncate font-medium text-foreground">{s.name}</div>
            <div className="font-mono text-xs text-muted-foreground">
              v{s.version}
            </div>
          </div>
        ),
      },
      {
        key: "type",
        header: t("table.type"),
        hideOnMobile: true,
        render: (s) => (
          <Badge variant="muted" className="font-normal">
            {s.type || "—"}
          </Badge>
        ),
      },
      {
        key: "status",
        header: t("table.status"),
        render: (s) => (
          <Badge variant={statusVariant(s.status)} className="font-normal">
            {(KNOWN_STATUSES as readonly string[]).includes(s.status)
              ? t(`status.${s.status}`)
              : s.status}
          </Badge>
        ),
      },
      {
        key: "submittedAt",
        header: t("table.submittedAt"),
        render: (s) => (
          <span className="whitespace-nowrap font-mono text-xs text-muted-foreground">
            {formatTime(s.submitted_at)}
          </span>
        ),
      },
      {
        key: "reviewedAt",
        header: t("table.reviewedAt"),
        hideOnMobile: true,
        render: (s) => (
          <span className="whitespace-nowrap font-mono text-xs text-muted-foreground">
            {s.reviewed_at ? formatTime(s.reviewed_at) : "—"}
          </span>
        ),
      },
      {
        key: "reviewNote",
        header: t("table.reviewNote"),
        hideOnMobile: true,
        render: (s) => (
          <div className="max-w-[360px] text-xs text-muted-foreground">
            {s.status === "rejected" && s.reject_reason ? (
              <span className="text-danger">{s.reject_reason}</span>
            ) : s.reviewer_notes ? (
              <span className="line-clamp-2">{s.reviewer_notes}</span>
            ) : (
              <span className="text-muted-foreground/60">—</span>
            )}
            {s.published_plugin_name && (
              <div className="mt-1 text-[11px] text-success">
                {t("publishedAs")}{" "}
                <code className="font-mono">{s.published_plugin_name}</code>
              </div>
            )}
          </div>
        ),
      },
      {
        key: "file",
        header: t("table.file"),
        align: "right",
        hideOnMobile: true,
        render: (s) => (
          <div>
            <div className="flex items-center justify-end gap-1.5 font-mono text-[11px] text-muted-foreground">
              <FileCode2 className="h-3 w-3" />
              <span>{(s.size_bytes / 1024).toFixed(1)} KB</span>
            </div>
            <div className="mt-0.5 font-mono text-[11px] text-muted-foreground/70">
              {s.file_sha256.slice(0, 12)}…
            </div>
          </div>
        ),
      },
    ],
    [t],
  );

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<Puzzle className="h-5 w-5" />}
      actions={
        <>
          <Button variant="outline" size="sm" onClick={load} disabled={loading}>
            <RefreshCw className={cn("h-4 w-4", loading && "animate-spin")} />
            {tc("refresh")}
          </Button>
          <Button size="sm" asChild>
            <Link href="/dev/upload">
              <Upload className="h-4 w-4" />
              {t("uploadNew")}
            </Link>
          </Button>
        </>
      }
    >
      {error && (
        <div className="mb-4 flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger sm:mb-6">
          {error}
        </div>
      )}

      {/* 一体式 KPI 指标带:状态汇总 */}
      <KpiStrip
        items={[
          { label: t("kpi.total"), value: total, hint: t("kpi.totalHint") },
          {
            label: t("kpi.pending"),
            value: statusCounts.pending + statusCounts.reviewing,
            hint: t("kpi.pendingHint"),
          },
          {
            label: t("kpi.approved"),
            value: statusCounts.approved + statusCounts.published,
            hint: t("kpi.approvedHint"),
            tone: "up",
          },
          {
            label: t("kpi.rejected"),
            value: statusCounts.rejected + statusCounts.revoked,
            hint: t("kpi.rejectedHint"),
            tone:
              statusCounts.rejected + statusCounts.revoked > 0
                ? "down"
                : "neutral",
          },
        ]}
      />

      {/* 插件提交记录表 */}
      <Section title={t("tableTitle")} icon={<Puzzle className="h-4 w-4" />} padded={false}>
        <DataTable
          columns={columns}
          rows={items}
          rowKey={(s) => s.id}
          loading={loading}
          emptyTitle={t("emptyTitle")}
          emptyDescription={t("emptyDesc")}
          emptyAction={
            <Button size="sm" variant="outline" asChild>
              <Link href="/dev/upload">
                <Upload className="h-4 w-4" />
                {t("uploadNew")}
              </Link>
            </Button>
          }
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
