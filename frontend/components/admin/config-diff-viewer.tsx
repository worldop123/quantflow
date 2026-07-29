"use client";

/**
 * 配置变更对比查看器(ASO-4.4 / Phase 4.4)。
 *
 * 纯展示组件:接收 ``changes`` 列表,渲染变更统计徽章 + 变更明细表。
 * 不含 Dialog 外壳,由调用方包 ``<Dialog>`` 控制打开/关闭,
 * 便于在 ``VisualConfigEditor``(schema 表单)与 ``JsonConfigEditor``(JSON 文本)
 * 两种编辑器中复用同一份 Diff 渲染逻辑。
 *
 * 同时导出:
 * - ``computeConfigChanges``:深度对比两个配置对象,返回叶子节点变更列表;
 * - ``formatChangeValue``:格式化 diff 值为可显示字符串(截断长值);
 * - ``changeTypeMeta``:变更类型 → {label, variant, Icon};
 * - ``ConfigChange``:单个字段变更类型。
 *
 * 变更类型:
 * - ``added``:after 中存在但 before 中不存在(绿色);
 * - ``removed``:before 中存在但 after 中不存在(红色);
 * - ``modified``:两者都存在但值不同(黄色)。
 *
 * 数组按索引比较(逐元素),对象按 key 递归比较。
 */

import {
  Plus,
  Minus,
  Edit3,
  type LucideIcon,
} from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { cn } from "@/lib/utils";

// ----------------------- 类型定义 -----------------------

/** 单个字段变更。 */
export interface ConfigChange {
  /** 字段 dot-path(如 "deepseek.rpm" 或 "models[0].name")。 */
  path: string;
  /** 变更类型:added(新增)/ removed(删除)/ modified(修改)。 */
  type: "added" | "removed" | "modified";
  /** 原值(removed/modified 时为变更前值;added 时为 undefined)。 */
  before: unknown;
  /** 新值(added/modified 时为变更后值;removed 时为 undefined)。 */
  after: unknown;
}

// ----------------------- 工具函数 -----------------------

/**
 * 深度对比两个配置对象,返回所有变更的叶子节点列表。
 *
 * 仅比较值不同的叶子节点:
 * - added:after 中存在但 before 中不存在;
 * - removed:before 中存在但 after 中不存在;
 * - modified:两者都存在但值不同。
 *
 * 数组按索引比较(逐元素),对象按 key 递归比较。
 * 用于「保存前 Diff 预览」,让管理员在应用配置变更前二次确认。
 *
 * @param before 原配置(上次加载/保存的快照)。
 * @param after 新配置(当前编辑后的待保存值)。
 * @param prefix 当前路径前缀(递归用)。
 * @returns 变更列表(无变更时为空数组)。
 */
export function computeConfigChanges(
  before: unknown,
  after: unknown,
  prefix = "",
): ConfigChange[] {
  const path = prefix;
  // 两者都为 null/undefined → 无变更
  if (before == null && after == null) return [];
  // 新增
  if (before == null && after != null) {
    return [{ path: path || "(root)", type: "added", before, after }];
  }
  // 删除
  if (before != null && after == null) {
    return [{ path: path || "(root)", type: "removed", before, after }];
  }
  // 类型不同 → 视为修改(不递归)
  if (typeof before !== typeof after) {
    return [{ path: path || "(root)", type: "modified", before, after }];
  }
  // 基本类型(string/number/boolean)直接比较
  if (typeof before !== "object") {
    return before === after
      ? []
      : [{ path: path || "(root)", type: "modified", before, after }];
  }
  // 数组:按索引逐元素比较(长度差异产生 added/removed)
  if (Array.isArray(before) && Array.isArray(after)) {
    const changes: ConfigChange[] = [];
    const max = Math.max(before.length, after.length);
    for (let i = 0; i < max; i++) {
      const childPath = `${path}[${i}]`;
      changes.push(...computeConfigChanges(before[i], after[i], childPath));
    }
    return changes;
  }
  // 对象:按 key 递归比较
  if (
    typeof before === "object" &&
    typeof after === "object" &&
    before !== null &&
    after !== null
  ) {
    const changes: ConfigChange[] = [];
    const bObj = before as Record<string, unknown>;
    const aObj = after as Record<string, unknown>;
    const keys = new Set([...Object.keys(bObj), ...Object.keys(aObj)]);
    for (const k of keys) {
      const childPath = path ? `${path}.${k}` : k;
      changes.push(...computeConfigChanges(bObj[k], aObj[k], childPath));
    }
    return changes;
  }
  return [];
}

/** 将 diff 值格式化为可显示字符串(截断长值)。 */
export function formatChangeValue(v: unknown): string {
  if (v == null) return "—";
  if (typeof v === "string") return v === "" ? "(空)" : v;
  if (typeof v === "number" || typeof v === "boolean") return String(v);
  try {
    const s = JSON.stringify(v);
    return s && s.length > 60 ? s.slice(0, 57) + "…" : s ?? "—";
  } catch {
    return String(v);
  }
}

/** 变更类型 → {label, variant, Icon}。 */
export function changeTypeMeta(type: ConfigChange["type"]): {
  label: string;
  variant: "success" | "danger" | "warning";
  Icon: LucideIcon;
} {
  switch (type) {
    case "added":
      return { label: "新增", variant: "success", Icon: Plus };
    case "removed":
      return { label: "删除", variant: "danger", Icon: Minus };
    case "modified":
    default:
      return { label: "修改", variant: "warning", Icon: Edit3 };
  }
}

/** 计算变更统计 {added, removed, modified}。 */
export function summarizeChanges(changes: ConfigChange[]): {
  added: number;
  removed: number;
  modified: number;
} {
  const counts = { added: 0, removed: 0, modified: 0 };
  for (const c of changes) counts[c.type]++;
  return counts;
}

// ----------------------- 主组件 -----------------------

interface ConfigDiffViewerProps {
  /** 变更列表(由 computeConfigChanges 生成)。 */
  changes: ConfigChange[];
  /** 紧凑模式(减小表格行高与字号),适用于窄对话框。 */
  compact?: boolean;
  className?: string;
}

/** 配置变更对比查看器(纯展示,不含 Dialog 外壳)。 */
export function ConfigDiffViewer({
  changes,
  compact = false,
  className,
}: ConfigDiffViewerProps) {
  const counts = summarizeChanges(changes);

  if (changes.length === 0) {
    return (
      <div
        className={cn(
          "flex items-center justify-center rounded-md border border-border bg-muted/30 py-6 text-xs text-muted-foreground",
          className,
        )}
      >
        无配置变更
      </div>
    );
  }

  const cellPad = compact ? "px-2 py-1" : "px-2 py-1.5";
  const codeClass = compact ? "text-[11px]" : "text-[11px]";

  return (
    <div className={cn("space-y-3", className)}>
      {/* 变更统计徽章 */}
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <Badge variant="success" className="gap-1">
          <Plus className="h-3 w-3" />
          新增 {counts.added}
        </Badge>
        <Badge variant="danger" className="gap-1">
          <Minus className="h-3 w-3" />
          删除 {counts.removed}
        </Badge>
        <Badge variant="warning" className="gap-1">
          <Edit3 className="h-3 w-3" />
          修改 {counts.modified}
        </Badge>
        <span className="text-[11px] text-muted-foreground">
          共 {changes.length} 项变更
        </span>
      </div>

      {/* 变更明细表 */}
      <div className="max-h-[400px] overflow-auto rounded-md border border-border">
        <table className="w-full min-w-[480px] text-xs">
          <thead className="sticky top-0 bg-muted/80 backdrop-blur">
            <tr className="text-left text-[11px] uppercase tracking-wider text-muted-foreground">
              <th className={cn(cellPad, "font-medium")}>字段路径</th>
              <th className={cn(cellPad, "font-medium")}>旧值</th>
              <th className={cn(cellPad, "font-medium")}>新值</th>
              <th className={cn(cellPad, "font-medium")}>类型</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border/60">
            {changes.map((c, i) => {
              const meta = changeTypeMeta(c.type);
              return (
                <tr key={`${c.path}-${i}`} className="align-top">
                  <td className={cellPad}>
                    <code className={cn("font-mono text-foreground", codeClass)}>
                      {c.path}
                    </code>
                  </td>
                  <td className={cellPad}>
                    <span className={cn("font-mono text-muted-foreground", codeClass)}>
                      {formatChangeValue(c.before)}
                    </span>
                  </td>
                  <td className={cellPad}>
                    <span className={cn("font-mono text-foreground", codeClass)}>
                      {formatChangeValue(c.after)}
                    </span>
                  </td>
                  <td className={cellPad}>
                    <Badge variant={meta.variant} className="gap-1 text-[11px]">
                      <meta.Icon className="h-2.5 w-2.5" />
                      {meta.label}
                    </Badge>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export default ConfigDiffViewer;
