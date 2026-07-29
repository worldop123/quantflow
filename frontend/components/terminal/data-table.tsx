"use client";

import { type ReactNode } from "react";

import { cn } from "@/lib/utils";

import { EmptyState } from "./empty-state";

/**
 * DataTable — 专业数据表格(设计系统 v2 核心)
 *
 * 金融数据的主角组件,根因治理"数据塞卡片/表格无规范":
 * - 行高 36px、表头 12px 次要文字、数值右对齐 tabular-nums
 * - 移动端:responsive-table-wrap 横滑 + sticky 首列(已有全局 CSS)
 * - 内置 loading 骨架行 / empty 统一空态
 * - 声明式列定义,禁止页面里手写散乱 table
 */

export interface ColumnDef<T> {
  /** 列 key(唯一) */
  key: string;
  /** 表头内容 */
  header: ReactNode;
  /** 对齐(数值列用 right) */
  align?: "left" | "right" | "center";
  /** 单元格渲染 */
  render: (row: T, index: number) => ReactNode;
  /** 表头/单元格附加类名 */
  className?: string;
  /** 移动端隐藏该列(次要列) */
  hideOnMobile?: boolean;
}

export interface DataTableProps<T> {
  columns: ColumnDef<T>[];
  rows: T[];
  /** 行唯一 key */
  rowKey: (row: T, index: number) => string | number;
  /** 加载中:渲染骨架行 */
  loading?: boolean;
  /** 骨架行数(默认 5) */
  skeletonRows?: number;
  /** 空态 */
  emptyTitle?: string;
  emptyDescription?: string;
  emptyAction?: ReactNode;
  /** 行点击 */
  onRowClick?: (row: T) => void;
  /** 末列 sticky(操作列) */
  stickyActions?: boolean;
  /** 行 hover 高亮(默认 true) */
  hoverable?: boolean;
  className?: string;
}

const alignClass = { left: "text-left", right: "text-right", center: "text-center" } as const;

export function DataTable<T>({
  columns,
  rows,
  rowKey,
  loading = false,
  skeletonRows = 5,
  emptyTitle = "暂无数据",
  emptyDescription,
  emptyAction,
  onRowClick,
  stickyActions = false,
  hoverable = true,
  className,
}: DataTableProps<T>) {
  return (
    <div
      className={cn(
        "responsive-table-wrap",
        stickyActions && "has-sticky-actions",
        className,
      )}
    >
      <table className="w-full caption-bottom text-sm">
        <thead>
          <tr className="border-b border-border bg-surface-3">
            {columns.map((col) => (
              <th
                key={col.key}
                className={cn(
                  "h-9 px-3 text-xs font-medium text-muted-foreground first:pl-4 last:pr-4",
                  alignClass[col.align ?? "left"],
                  col.hideOnMobile && "hidden md:table-cell",
                  col.className,
                )}
                scope="col"
              >
                {col.header}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {loading
            ? Array.from({ length: skeletonRows }).map((_, r) => (
                <tr key={`sk-${r}`} className="border-b border-border/60">
                  {columns.map((col) => (
                    <td
                      key={col.key}
                      className={cn(
                        "h-9 px-3 first:pl-4 last:pr-4",
                        col.hideOnMobile && "hidden md:table-cell",
                      )}
                    >
                      <div className="skeleton-shimmer h-3.5 w-4/5 rounded" />
                    </td>
                  ))}
                </tr>
              ))
            : rows.map((row, i) => (
                <tr
                  key={rowKey(row, i)}
                  className={cn(
                    "border-b border-border/60 last:border-0",
                    hoverable && "transition-colors hover:bg-accent/40",
                    onRowClick && "cursor-pointer",
                  )}
                  onClick={onRowClick ? () => onRowClick(row) : undefined}
                >
                  {columns.map((col) => (
                    <td
                      key={col.key}
                      className={cn(
                        "h-9 px-3 py-1 align-middle first:pl-4 last:pr-4",
                        alignClass[col.align ?? "left"],
                        col.align === "right" && "font-mono tabular-nums",
                        col.hideOnMobile && "hidden md:table-cell",
                        col.className,
                      )}
                    >
                      {col.render(row, i)}
                    </td>
                  ))}
                </tr>
              ))}
        </tbody>
      </table>
      {!loading && rows.length === 0 ? (
        <EmptyState title={emptyTitle} description={emptyDescription} action={emptyAction} compact />
      ) : null}
    </div>
  );
}
