"use client";

/**
 * 批量操作工具栏(ASO-3.5)。
 *
 * 用法:
 *   const { selectedIds, toggle, toggleAll, clear } = useSelection();
 *   <BatchToolbar
 *     entity="users"           // tenants / users / traders
 *     selectedIds={selectedIds}
 *     onCleared={clear}
 *     onCompleted={(resp) => { refresh(); }}
 *     actions={["enable","disable","delete"]}  // 可选操作子集,默认全 4 种
 *   />
 *
 * 行为:
 * - 选中数 >= 1 时显示工具栏,贴表格上方固定不动;
 * - 危险操作(disable / delete / stop)弹 ConfirmDialog 二次确认;
 * - 操作中显示 Loader2 spinner,完成后 toast 反馈成功/失败数;
 * - 完成后 onCompleted 回调,调用方负责刷新数据 + 清空选择。
 *
 * 后端契约:POST /api/v1/admin/batch/{entity} (admin/routes.py:2655)
 *   payload: { ids: string[]; action: "enable"|"disable"|"delete"|"stop"; confirm?: boolean }
 *   response: { entity; action; success_count; failed_count; errors: string[] }
 */

import { useState } from "react";
import {
  CheckCircle2,
  Ban,
  Trash2,
  Square,
  Loader2,
  X,
  AlertTriangle,
} from "lucide-react";

import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/alert-dialog";
import { toast } from "@/components/ui/toast";
import { cn } from "@/lib/utils";
import { adminApi, type BatchOperateResponse } from "@/lib/api";

/** 批量操作类型(与后端 admin/routes.py BatchOperatePayload.action 对齐)。 */
export type BatchAction = "enable" | "disable" | "delete" | "stop";

interface BatchActionMeta {
  label: string;
  icon: typeof CheckCircle2;
  variant: "outline" | "ghost" | "destructive";
  danger: boolean;
  /** 危险操作需 confirm=true 后端才会执行(见 admin/routes.py:2675)。 */
  requireConfirm: boolean;
}

const ACTION_META: Record<BatchAction, BatchActionMeta> = {
  enable: {
    label: "批量启用",
    icon: CheckCircle2,
    variant: "outline",
    danger: false,
    requireConfirm: false,
  },
  disable: {
    label: "批量禁用",
    icon: Ban,
    variant: "outline",
    danger: true,
    requireConfirm: true,
  },
  delete: {
    label: "批量删除",
    icon: Trash2,
    variant: "destructive",
    danger: true,
    requireConfirm: true,
  },
  stop: {
    label: "批量停止",
    icon: Square,
    variant: "outline",
    danger: true,
    requireConfirm: true,
  },
};

interface BatchToolbarProps {
  /** 操作实体类型(后端 /admin/batch/{entity} 路径参数)。 */
  entity: "tenants" | "users" | "traders";
  /** 当前选中的资源 ID 列表。 */
  selectedIds: string[];
  /** 默认全 4 种操作,可传入子集只显示部分操作按钮。 */
  actions?: BatchAction[];
  /** 操作完成后回调(刷新数据 + 清空选择)。 */
  onCompleted: (resp: BatchOperateResponse) => void;
  /** 取消选择(关闭工具栏)。 */
  onClear: () => void;
  /** 容器 className(便于位置定制)。 */
  className?: string;
}

export function BatchToolbar({
  entity,
  selectedIds,
  actions = ["enable", "disable", "delete", "stop"],
  onCompleted,
  onClear,
  className,
}: BatchToolbarProps) {
  const [pendingAction, setPendingAction] = useState<BatchAction | null>(null);
  const [loading, setLoading] = useState<BatchAction | null>(null);
  const count = selectedIds.length;

  /** 执行批量操作。 */
  const runAction = async (action: BatchAction) => {
    setLoading(action);
    try {
      const meta = ACTION_META[action];
      const resp = await adminApi.batchOperate(entity, {
        ids: selectedIds,
        action,
        confirm: meta.requireConfirm,
      });
      const ok = resp.success_count;
      const fail = resp.failed_count;
      if (fail === 0) {
        toast.success(`${meta.label}完成:成功 ${ok} 条`);
      } else if (ok === 0) {
        toast.error(`${meta.label}失败:失败 ${fail} 条,详情见日志`);
      } else {
        toast.info(`${meta.label}部分成功:成功 ${ok} / 失败 ${fail}`);
      }
      onCompleted(resp);
    } catch (err) {
      toast.error(
        `${ACTION_META[action].label}请求失败:${err instanceof Error ? err.message : String(err)}`,
      );
    } finally {
      setLoading(null);
      setPendingAction(null);
    }
  };

  if (count === 0) return null;

  return (
    <div
      className={cn(
        "flex flex-wrap items-center gap-2 rounded-md border border-primary/30 bg-primary/5 p-3",
        className,
      )}
    >
      <span className="mr-2 inline-flex items-center gap-1 text-sm font-medium text-primary">
        <AlertTriangle className="h-4 w-4" />
        已选 {count} 项
      </span>

      {actions.map((action) => {
        const meta = ACTION_META[action];
        const Icon = meta.icon;
        const isLoading = loading === action;
        return (
          <Button
            key={action}
            variant={meta.variant}
            size="sm"
            disabled={loading !== null}
            onClick={() => {
              if (meta.requireConfirm) {
                setPendingAction(action);
              } else {
                void runAction(action);
              }
            }}
            className={cn(meta.danger && "text-destructive")}
          >
            {isLoading ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <Icon className="h-4 w-4" />
            )}
            {meta.label}
          </Button>
        );
      })}

      <Button
        variant="ghost"
        size="sm"
        onClick={onClear}
        disabled={loading !== null}
        className="ml-auto"
      >
        <X className="h-4 w-4" />
        取消选择
      </Button>

      {/* 危险操作确认弹窗 */}
      <ConfirmDialog
        open={pendingAction !== null}
        onOpenChange={(open) => {
          if (!open) setPendingAction(null);
        }}
        title={pendingAction ? ACTION_META[pendingAction].label : ""}
        description={
          pendingAction
            ? `将对 ${count} 个${entityLabel(entity)}执行${
                ACTION_META[pendingAction].label
              }操作。${ACTION_META[pendingAction].danger ? "此操作不可撤销,请确认。" : ""}`
            : ""
        }
        confirmText={pendingAction ? ACTION_META[pendingAction].label : "确认"}
        confirmDisabled={loading !== null}
        onConfirm={() => {
          if (pendingAction) void runAction(pendingAction);
        }}
      />
    </div>
  );
}

/** 实体中文名(用于确认弹窗描述)。 */
function entityLabel(entity: string): string {
  switch (entity) {
    case "tenants":
      return "租户";
    case "users":
      return "用户";
    case "traders":
      return "交易员";
    default:
      return entity;
  }
}
