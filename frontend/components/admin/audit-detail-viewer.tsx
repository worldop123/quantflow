"use client";

/**
 * 审计日志详情查看器(Phase 4.5:操作审计增强)。
 *
 * 渲染 ``_write_admin_audit`` / ``_write_plugin_audit`` 写入的 detail 结构:
 *
 *     {
 *       **extra,              // 额外字段(reason / notes / dependency_check 等)
 *       "before": <快照>,      // 变更前
 *       "after":  <快照>,      // 变更后
 *       "summary": [<变更摘要>] // [{key, action, before, after}, ...]
 *     }
 *
 * 设计要点:
 * - 自动探测 Phase 4.5 结构(含 summary + before/after):渲染 Diff 可视化;
 * - 旧审计日志(仅 detail 字典,无 before/after):回退到原始 JSON 展示,向后兼容;
 * - 折叠态仅显示「N 项变更」摘要条 + 关键 extra 字段(reason 等);
 * - 展开态显示完整变更表 + before/after 并排 JSON + 全部 extra 字段。
 */

import {
  Plus,
  Minus,
  Edit3,
  AlertCircle,
  Info,
  CheckCircle2,
} from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { cn } from "@/lib/utils";

// ----------------------- 类型定义 -----------------------

/** 后端 ``summarize_dict_changes`` 单项结构。 */
interface AuditChangeSummary {
  key: string;
  action: "added" | "removed" | "modified";
  before: unknown;
  after: unknown;
}

interface AuditDetailViewerProps {
  /** 审计日志 detail 字段。 */
  detail: Record<string, unknown> | null | undefined;
  /** 父级行是否展开(展开时渲染完整 Diff,折叠时仅渲染摘要条)。 */
  expanded: boolean;
  /** 紧凑模式(行内单行摘要,用于表格单元格)。 */
  compact?: boolean;
  className?: string;
}

// ----------------------- 工具函数 -----------------------

/** 判断 detail 是否为 Phase 4.5 结构(含 summary 数组 + before/after)。 */
function isPhase45Format(
  detail: Record<string, unknown> | null | undefined,
): detail is Record<string, unknown> & { summary: AuditChangeSummary[] } {
  if (!detail) return false;
  const summary = detail.summary;
  return Array.isArray(summary);
}

/** 安全 JSON 字符串化(截断超长值,处理循环引用)。 */
function safeStringify(v: unknown, maxLen = 200): string {
  if (v == null) return "—";
  if (typeof v === "string") return v === "" ? "(空)" : v;
  if (typeof v === "number" || typeof v === "boolean") return String(v);
  try {
    const s = JSON.stringify(v, null, 2);
    if (s == null) return String(v);
    return s.length > maxLen ? s.slice(0, maxLen - 1) + "…" : s;
  } catch {
    return String(v);
  }
}

/** 变更动作 → {label, variant, Icon, colorClass}。 */
function changeMeta(action: AuditChangeSummary["action"]) {
  switch (action) {
    case "added":
      return {
        label: "新增",
        variant: "success" as const,
        Icon: Plus,
        colorClass: "text-success",
        bgClass: "bg-success/10 border-success/30",
      };
    case "removed":
      return {
        label: "删除",
        variant: "danger" as const,
        Icon: Minus,
        colorClass: "text-danger",
        bgClass: "bg-danger/10 border-danger/30",
      };
    case "modified":
    default:
      return {
        label: "修改",
        variant: "warning" as const,
        Icon: Edit3,
        colorClass: "text-warning",
        bgClass: "bg-warning/10 border-warning/30",
      };
  }
}

/** 统计 summary 中的 added/removed/modified 数量。 */
function countChanges(summary: AuditChangeSummary[]) {
  let added = 0;
  let removed = 0;
  let modified = 0;
  for (const c of summary) {
    if (c.action === "added") added += 1;
    else if (c.action === "removed") removed += 1;
    else if (c.action === "modified") modified += 1;
  }
  return { added, removed, modified, total: summary.length };
}

/** 提取 extra 字段(detail 中除 before/after/summary 之外的字段)。 */
function extractExtra(
  detail: Record<string, unknown>,
): Array<{ key: string; value: unknown }> {
  const reserved = new Set(["before", "after", "summary"]);
  return Object.entries(detail)
    .filter(([k]) => !reserved.has(k))
    .map(([key, value]) => ({ key, value }));
}

/** extra 字段值格式化(用于行内展示)。 */
function formatExtraValue(v: unknown): string {
  if (v == null) return "—";
  if (typeof v === "string") return v;
  if (typeof v === "number" || typeof v === "boolean") return String(v);
  try {
    const s = JSON.stringify(v);
    return s && s.length > 80 ? s.slice(0, 77) + "…" : s ?? String(v);
  } catch {
    return String(v);
  }
}

// ----------------------- 主组件 -----------------------

export function AuditDetailViewer({
  detail,
  expanded,
  compact = false,
  className,
}: AuditDetailViewerProps) {
  // 空详情
  if (!detail || Object.keys(detail).length === 0) {
    return (
      <span className="text-xs text-muted-foreground">—</span>
    );
  }

  // 旧格式回退:无 summary 结构 → 渲染原始 JSON
  if (!isPhase45Format(detail)) {
    const text = JSON.stringify(detail);
    if (compact || !expanded) {
      return (
        <pre
          className={cn(
            "truncate font-mono text-[11px] text-muted-foreground",
            className,
          )}
          title={text}
        >
          {text}
        </pre>
      );
    }
    return (
      <pre
        className={cn(
          "whitespace-pre-wrap break-all rounded bg-muted/50 p-1.5 font-mono text-[11px] text-foreground",
          className,
        )}
      >
        {JSON.stringify(detail, null, 2)}
      </pre>
    );
  }

  // Phase 4.5 格式:Diff 可视化
  const summary = detail.summary as AuditChangeSummary[];
  const before = detail.before as Record<string, unknown> | null | undefined;
  const after = detail.after as Record<string, unknown> | null | undefined;
  const extra = extractExtra(detail);
  const counts = countChanges(summary);
  const hasChanges = counts.total > 0;

  // ---- 折叠态 / 紧凑态:仅摘要条 ----
  if (compact || !expanded) {
    return (
      <div className={cn("flex flex-wrap items-center gap-1", className)}>
        {hasChanges ? (
          <>
            <Badge variant="info" className="text-[11px] font-normal">
              {counts.total} 项变更
            </Badge>
            {counts.added > 0 && (
              <Badge variant="success" className="text-[11px] font-normal">
                <Plus className="mr-0.5 h-2.5 w-2.5" />+{counts.added}
              </Badge>
            )}
            {counts.modified > 0 && (
              <Badge variant="warning" className="text-[11px] font-normal">
                <Edit3 className="mr-0.5 h-2.5 w-2.5" />~{counts.modified}
              </Badge>
            )}
            {counts.removed > 0 && (
              <Badge variant="danger" className="text-[11px] font-normal">
                <Minus className="mr-0.5 h-2.5 w-2.5" />-{counts.removed}
              </Badge>
            )}
          </>
        ) : (
          <Badge variant="muted" className="text-[11px] font-normal">
            <CheckCircle2 className="mr-0.5 h-2.5 w-2.5" />
            无字段变更
          </Badge>
        )}
        {/* 关键 extra 字段行内展示(如 reason) */}
        {extra
          .filter((e) => e.key === "reason" || e.key === "reviewer_email")
          .slice(0, 2)
          .map((e) => (
            <span
              key={e.key}
              className="text-[11px] text-muted-foreground"
              title={`${e.key}: ${formatExtraValue(e.value)}`}
            >
              <span className="text-muted-foreground/70">{e.key}=</span>
              {formatExtraValue(e.value)}
            </span>
          ))}
      </div>
    );
  }

  // ---- 展开态:完整 Diff 可视化 ----
  return (
    <div className={cn("space-y-2", className)}>
      {/* 摘要条 */}
      <div className="flex flex-wrap items-center gap-1.5">
        {hasChanges ? (
          <>
            <span className="text-[11px] font-medium text-foreground">
              {counts.total} 项变更
            </span>
            {counts.added > 0 && (
              <Badge variant="success" className="text-[11px] font-normal">
                <Plus className="mr-0.5 h-2.5 w-2.5" />
                新增 {counts.added}
              </Badge>
            )}
            {counts.modified > 0 && (
              <Badge variant="warning" className="text-[11px] font-normal">
                <Edit3 className="mr-0.5 h-2.5 w-2.5" />
                修改 {counts.modified}
              </Badge>
            )}
            {counts.removed > 0 && (
              <Badge variant="danger" className="text-[11px] font-normal">
                <Minus className="mr-0.5 h-2.5 w-2.5" />
                删除 {counts.removed}
              </Badge>
            )}
          </>
        ) : (
          <Badge variant="muted" className="text-[11px] font-normal">
            <CheckCircle2 className="mr-0.5 h-2.5 w-2.5" />
            无字段变更(before == after)
          </Badge>
        )}
      </div>

      {/* 变更表 */}
      {hasChanges && (
        <div className="responsive-table-wrap rounded border border-border">
          <table className="w-full text-[11px]">
            <thead className="bg-muted/50">
              <tr>
                <th className="px-2 py-1 text-left font-medium text-muted-foreground">
                  字段
                </th>
                <th className="px-2 py-1 text-left font-medium text-muted-foreground">
                  变更
                </th>
                <th className="px-2 py-1 text-left font-medium text-muted-foreground">
                  变更前
                </th>
                <th className="px-2 py-1 text-left font-medium text-muted-foreground">
                  变更后
                </th>
              </tr>
            </thead>
            <tbody>
              {summary.map((c, i) => {
                const meta = changeMeta(c.action);
                const Icon = meta.Icon;
                return (
                  <tr key={`${c.key}-${i}`} className="border-t border-border/50">
                    <td className="px-2 py-1 font-mono text-foreground">
                      {c.key}
                    </td>
                    <td className="px-2 py-1">
                      <span
                        className={cn(
                          "inline-flex items-center gap-0.5 rounded px-1 py-0.5 text-[11px]",
                          meta.bgClass,
                          meta.colorClass,
                        )}
                      >
                        <Icon className="h-2.5 w-2.5" />
                        {meta.label}
                      </span>
                    </td>
                    <td className="px-2 py-1 font-mono text-muted-foreground">
                      <pre className="whitespace-pre-wrap break-all font-mono text-[11px]">
                        {safeStringify(c.before)}
                      </pre>
                    </td>
                    <td className="px-2 py-1 font-mono text-foreground">
                      <pre className="whitespace-pre-wrap break-all font-mono text-[11px]">
                        {safeStringify(c.after)}
                      </pre>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {/* before / after 并排快照 */}
      {(before != null || after != null) && (
        <div className="grid grid-cols-1 gap-2 lg:grid-cols-2">
          {before != null && (
            <div className="rounded border border-border bg-muted/30 p-1.5">
              <div className="mb-1 text-[11px] font-medium text-muted-foreground">
                变更前快照(before)
              </div>
              <pre className="whitespace-pre-wrap break-all font-mono text-[11px] text-muted-foreground">
                {JSON.stringify(before, null, 2)}
              </pre>
            </div>
          )}
          {after != null && (
            <div className="rounded border border-border bg-muted/30 p-1.5">
              <div className="mb-1 text-[11px] font-medium text-foreground">
                变更后快照(after)
              </div>
              <pre className="whitespace-pre-wrap break-all font-mono text-[11px] text-foreground">
                {JSON.stringify(after, null, 2)}
              </pre>
            </div>
          )}
        </div>
      )}

      {/* extra 字段(除 before/after/summary 之外) */}
      {extra.length > 0 && (
        <div className="rounded border border-border/50 bg-muted/20 p-1.5">
          <div className="mb-1 flex items-center gap-1 text-[11px] font-medium text-muted-foreground">
            <Info className="h-2.5 w-2.5" />
            附加信息
          </div>
          <div className="flex flex-col gap-0.5">
            {extra.map((e) => (
              <div key={e.key} className="flex gap-1 text-[11px]">
                <span className="font-mono text-muted-foreground/70">
                  {e.key}:
                </span>
                <span className="font-mono text-foreground">
                  {formatExtraValue(e.value)}
                </span>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
