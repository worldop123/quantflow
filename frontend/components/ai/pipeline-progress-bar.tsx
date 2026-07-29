"use client";

/**
 * AI 决策管线进度条(QF-P2-8)。
 *
 * 增强 SSE 实时进度可视化:
 *  - 水平时间轴:9 个阶段节点(market_data → persist)用连接线串联
 *  - 进度填充线:随阶段完成度动画推进(framer-motion layout 动画)
 *  - 当前阶段:脉冲发光动画 + 旋转图标
 *  - 阶段状态:pending(灰)/ running(蓝脉冲)/ done(绿)/ error(红)
 *  - 阶段附载:点击节点展开详情抽屉,展示该阶段 SSE 推送的 payload
 *
 * 数据源:POST /api/v1/ai/analyze/stream(SSE 事件流)
 */

import * as React from "react";
import { motion, AnimatePresence } from "framer-motion";
import {
  Loader2,
  CheckCircle2,
  XCircle,
  Circle,
  ChevronRight,
  X,
} from "lucide-react";

import { cn } from "@/lib/utils";
import { CryptoIcon } from "@/components/ui/crypto-icon";

export type StageStatus = "pending" | "running" | "done" | "error";

export interface StageDef {
  key: string;
  label: string;
  /** 用户友好的短标签(进度条节点下方)。 */
  shortLabel?: string;
  /** 图标(可选,默认用状态图标)。 */
  icon?: React.ComponentType<{ className?: string }>;
}

export interface PipelineProgressBarProps {
  /** 管线阶段定义(按顺序)。 */
  stages: StageDef[];
  /** 各阶段状态(stage key → status)。 */
  stageStatus: Record<string, StageStatus>;
  /** 各阶段附载(stage key → payload)。 */
  stagePayload?: Record<string, unknown>;
  /** 是否正在分析中(控制整体动画)。 */
  analyzing: boolean;
  /** 当前展开详情的阶段 key(null 表示未展开)。 */
  expandedStage?: string | null;
  /** i18n 函数(用于阶段标签翻译)。 */
  t?: (key: string) => string;
}

/** 状态 → 颜色 / 图标映射。 */
function statusVisual(status: StageStatus) {
  switch (status) {
    case "done":
      return {
        Icon: CheckCircle2,
        color: "text-success",
        bg: "bg-success/15 border-success/40",
        glow: "shadow-[0_0_12px_-2px_hsl(142_71%_45%/0.6)]",
      };
    case "error":
      return {
        Icon: XCircle,
        color: "text-danger",
        bg: "bg-danger/15 border-danger/40",
        glow: "shadow-[0_0_12px_-2px_hsl(0_84%_60%/0.6)]",
      };
    case "running":
      return {
        Icon: Loader2,
        color: "text-primary",
        bg: "bg-primary/15 border-primary/50",
        glow: "shadow-[0_0_16px_-2px_hsl(217_91%_60%/0.7)]",
      };
    default:
      return {
        Icon: Circle,
        color: "text-muted-foreground",
        bg: "bg-muted/30 border-border",
        glow: "",
      };
  }
}

/** 计算已完成阶段百分比(用于进度填充线)。 */
function calcProgress(
  stages: StageDef[],
  stageStatus: Record<string, StageStatus>,
): number {
  if (stages.length === 0) return 0;
  let completed = 0;
  let runningBonus = 0;
  for (const s of stages) {
    const st = stageStatus[s.key];
    if (st === "done") completed += 1;
    else if (st === "running") runningBonus = 0.5; // 进行中算半阶段
  }
  return Math.min(100, ((completed + runningBonus) / stages.length) * 100);
}

export function PipelineProgressBar({
  stages,
  stageStatus,
  stagePayload = {},
  analyzing,
  expandedStage = null,
  t,
}: PipelineProgressBarProps) {
  const [internalExpanded, setInternalExpanded] = React.useState<string | null>(
    expandedStage,
  );

  const progress = calcProgress(stages, stageStatus);
  const hasAnyActivity = Object.keys(stageStatus).length > 0 || analyzing;

  if (!hasAnyActivity) return null;

  return (
    <div className="rounded-lg border border-border bg-muted/20 p-4">
      {/* 顶部:整体进度 + 百分比 */}
      <div className="mb-3 flex items-center justify-between">
        <div className="flex items-center gap-2 text-xs font-medium text-muted-foreground">
          <Loader2
            className={cn("h-3.5 w-3.5 text-primary", analyzing ? "animate-spin" : "hidden")}
          />
          <span>AI 决策管线进度</span>
        </div>
        <span className="font-mono text-xs font-semibold text-foreground">
          {progress.toFixed(0)}%
        </span>
      </div>

      {/* 进度填充线(整体) */}
      <div className="relative mb-4 h-1.5 overflow-hidden rounded-full bg-muted">
        <motion.div
          className="absolute inset-y-0 left-0 rounded-full bg-gradient-to-r from-primary to-primary/70"
          initial={{ width: 0 }}
          animate={{ width: `${progress}%` }}
          transition={{ duration: 0.5, ease: [0.22, 1, 0.36, 1] }}
        />
        {analyzing && (
          <motion.div
            className="absolute inset-y-0 w-12 rounded-full bg-gradient-to-r from-transparent via-primary/40 to-transparent"
            animate={{ x: ["-48px", "100%"] }}
            transition={{ duration: 1.5, repeat: Infinity, ease: "linear" }}
          />
        )}
      </div>

      {/* 阶段时间轴:节点 + 连接线 */}
      <div className="flex items-start justify-between gap-1 overflow-x-auto pb-1">
        {stages.map((stage, idx) => {
          const status = stageStatus[stage.key] || "pending";
          const visual = statusVisual(status);
          const Icon = stage.icon || visual.Icon;
          const isExpanded = internalExpanded === stage.key;
          const payload = stagePayload[stage.key];
          const hasPayload =
            payload != null &&
            (typeof payload !== "object" ||
              Object.keys(payload as object).length > 0);

          return (
            <React.Fragment key={stage.key}>
              {/* 阶段节点 */}
              <div className="flex flex-col items-center gap-1.5 min-w-[60px]">
                <button
                  type="button"
                  disabled={!hasPayload}
                  onClick={() =>
                    setInternalExpanded(isExpanded ? null : stage.key)
                  }
                  className={cn(
                    "relative flex h-8 w-8 items-center justify-center rounded-full border-2 transition-all",
                    visual.bg,
                    visual.color,
                    visual.glow,
                    status === "running" && "animate-pulse",
                    hasPayload && "cursor-pointer hover:scale-110",
                    !hasPayload && "cursor-default",
                  )}
                  title={hasPayload ? "点击查看详情" : undefined}
                  aria-label={`${stage.label}: ${status}`}
                >
                  <Icon
                    className={cn(
                      "h-4 w-4",
                      status === "running" && "animate-spin",
                    )}
                  />
                  {/* 运行中:外圈脉冲环 */}
                  {status === "running" && (
                    <motion.span
                      className="absolute inset-0 rounded-full border-2 border-primary"
                      animate={{ scale: [1, 1.4], opacity: [0.7, 0] }}
                      transition={{ duration: 1.2, repeat: Infinity, ease: "easeOut" }}
                    />
                  )}
                </button>
                <span
                  className={cn(
                    "text-center text-[11px] leading-tight",
                    status === "pending"
                      ? "text-muted-foreground"
                      : "text-foreground font-medium",
                  )}
                >
                  {t ? t(stage.label) : stage.label}
                </span>
                {stage.shortLabel && (
                  <span className="text-[11px] text-muted-foreground">
                    {stage.shortLabel}
                  </span>
                )}
              </div>

              {/* 连接线(最后一个不渲染) */}
              {idx < stages.length - 1 && (
                <div className="relative mt-4 h-0.5 flex-1 min-w-[16px] bg-border">
                  {/* 完成段填充 */}
                  {status === "done" &&
                    stageStatus[stages[idx + 1].key] !== undefined && (
                      <motion.div
                        className="absolute inset-y-0 left-0 bg-success"
                        initial={{ width: 0 }}
                        animate={{ width: "100%" }}
                        transition={{ duration: 0.3 }}
                      />
                    )}
                </div>
              )}
            </React.Fragment>
          );
        })}
      </div>

      {/* 阶段附载详情(展开时显示) */}
      <AnimatePresence>
        {internalExpanded && stagePayload[internalExpanded] != null && (
          <motion.div
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: "auto", opacity: 1 }}
            exit={{ height: 0, opacity: 0 }}
            transition={{ duration: 0.25 }}
            className="overflow-hidden"
          >
            <div className="mt-3 rounded-md border border-border bg-background/60 p-3">
              <div className="mb-2 flex items-center justify-between">
                <span className="text-xs font-medium text-foreground">
                  阶段详情:{internalExpanded}
                </span>
                <button
                  onClick={() => setInternalExpanded(null)}
                  className="rounded p-0.5 text-muted-foreground hover:bg-accent hover:text-foreground"
                  aria-label="关闭详情"
                >
                  <X className="h-3 w-3" />
                </button>
              </div>
              <pre className="overflow-x-auto whitespace-pre-wrap break-words rounded bg-muted/40 p-2 text-[11px] leading-relaxed text-foreground/80">
                {JSON.stringify(stagePayload[internalExpanded], null, 2)}
              </pre>
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}
