"use client";

import { Badge } from "@/components/ui/badge";
import { useTranslations } from "next-intl";
import { cn } from "@/lib/utils";

/**
 * 交易员/实例运行状态。
 * - running   运行中(绿)
 * - starting  启动中(橙)
 * - paused    已暂停(蓝)
 * - stopped   已停止(灰)
 * - warning   警告(橙)
 * - error     错误(红)
 */
export type TraderStatus =
  | "running"
  | "starting"
  | "paused"
  | "stopped"
  | "warning"
  | "error";

interface StatusMeta {
  /** i18n 键名(对应 statusBadge 命名空间下的子键)。 */
  labelKey: TraderStatus;
  dot: string;
  variant: "success" | "muted" | "warning" | "danger" | "info";
}

const STATUS_MAP: Record<TraderStatus, StatusMeta> = {
  running: { labelKey: "running", dot: "bg-success", variant: "success" },
  starting: { labelKey: "starting", dot: "bg-warning", variant: "warning" },
  paused: { labelKey: "paused", dot: "bg-primary", variant: "info" },
  stopped: { labelKey: "stopped", dot: "bg-muted-foreground", variant: "muted" },
  warning: { labelKey: "warning", dot: "bg-warning", variant: "warning" },
  error: { labelKey: "error", dot: "bg-danger", variant: "danger" },
};

export function StatusBadge({
  status,
  className,
}: {
  status: TraderStatus;
  className?: string;
}) {
  const t = useTranslations("statusBadge");
  const meta = STATUS_MAP[status] ?? STATUS_MAP.stopped;
  return (
    <Badge variant={meta.variant} className={cn("gap-1.5", className)}>
      <span className={cn("status-dot", meta.dot)} />
      {t(meta.labelKey)}
    </Badge>
  );
}
