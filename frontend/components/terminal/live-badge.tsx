"use client";

import { cn } from "@/lib/utils";

/**
 * LiveBadge — 实时连接状态呼吸灯(设计系统 v2)
 *
 * 科幻感靠动效:连接中=绿点呼吸扩散环;断开=灰点;重连中=黄点闪烁。
 * 用于页首状态区/实时面板角标。
 */
export interface LiveBadgeProps {
  state: "live" | "offline" | "connecting";
  /** 文案(默认按状态:LIVE/离线/连接中) */
  label?: string;
  className?: string;
}

const styles = {
  live: { dot: "bg-success", ring: "text-success", text: "text-success" },
  offline: { dot: "bg-muted-foreground", ring: "text-muted-foreground", text: "text-muted-foreground" },
  connecting: { dot: "bg-warning", ring: "text-warning", text: "text-warning" },
} as const;

const defaultLabels = { live: "LIVE", offline: "OFFLINE", connecting: "SYNC" } as const;

export function LiveBadge({ state, label, className }: LiveBadgeProps) {
  const s = styles[state];
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 whitespace-nowrap rounded-full border border-border bg-surface-3 px-2 py-0.5 text-[11px] font-semibold tracking-wider",
        s.text,
        className,
      )}
      role="status"
      aria-live="polite"
    >
      <span className={cn("status-ring", s.ring)}>
        <span className={cn("block h-1.5 w-1.5 rounded-full", s.dot, state !== "offline" && "status-dot-pulse")} />
      </span>
      {label ?? defaultLabels[state]}
    </span>
  );
}
