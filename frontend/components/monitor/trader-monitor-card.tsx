"use client";

/**
 * 实时交易员监控卡片(solo-013 / S-6)。
 *
 * 展示单个 AI 交易员的实时状态:
 * - 名称 / 交易所 / 类型 / 状态徽章(WS 推送 trader.start/stop/pause/error 即时刷新)
 * - 累计盈亏(USD + 百分比)+ 浮动盈亏(来自 positionsApi 当前持仓聚合)
 * - 胜率(已平仓持仓中 realized_pnl > 0 的占比)
 * - 活跃持仓数 / 最近决策时间
 * - 生命周期按钮:启动 / 停止 / 暂停 / 恢复 / 重启(= stop + start)
 *
 * 数据源:
 * - 静态:GET /api/v1/traders/{id}(基础信息 + pnl_usd/pnl_pct)
 * - 静态:GET /api/v1/positions?trader_id=xxx(持仓聚合,计算浮动盈亏 + 胜率 + 持仓数)
 * - 实时:WS 频道 monitor:{tid} 的 trader.* 事件(由父组件分发,经 props.event 注入)
 *
 * 刷新策略:
 * - 静态 15s 兜底 + WS 事件即时更新(状态变化立即反映,无需等下次轮询)
 * - 卡片独立 fetch,单卡失败不影响其他卡片(容错隔离)
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Play,
  Square,
  Pause,
  RotateCw,
  Loader2,
  TrendingUp,
  TrendingDown,
  Wallet,
  Target,
  Activity,
} from "lucide-react";

import {
  tradersApi,
  executionApi,
  positionsApi,
  type Trader,
  type AggregatedPositionItem,
} from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  StatusBadge,
  type TraderStatus,
} from "@/components/dashboard/status-badge";
import {
  formatPrice,
  formatPnL,
  formatPercent,
  pnlColorClass,
  formatRelativeTime,
} from "@/lib/format";
import { cn } from "@/lib/utils";
import { useTranslations } from "next-intl";

/** WS 推送的 trader.* 事件(由父组件从 monitor:{tid} 频道分发)。 */
export interface TraderMonitorEvent {
  event_type:
    | "trader.start"
    | "trader.stop"
    | "trader.pause"
    | "trader.resume"
    | "trader.error"
    | "ai.decision";
  timestamp: string;
  payload: Record<string, unknown>;
}

interface TraderMonitorCardProps {
  trader: Trader;
  /** WS 推送的最新事件(同 trader_id 才匹配),用于即时刷新状态。 */
  event?: TraderMonitorEvent | null;
  /** 父组件刷新函数(可选,用于外部触发批量刷新)。 */
  onRefresh?: () => void;
}

/** 从 trader.* 事件映射出最新的状态。 */
function statusFromEvent(
  eventType: TraderMonitorEvent["event_type"],
): TraderStatus | null {
  switch (eventType) {
    case "trader.start":
      return "running";
    case "trader.stop":
      return "stopped";
    case "trader.pause":
      return "paused";
    case "trader.resume":
      return "running";
    case "trader.error":
      return "error";
    default:
      return null;
  }
}

export function TraderMonitorCard({
  trader,
  event,
  onRefresh,
}: TraderMonitorCardProps) {
  const t = useTranslations("monitor");

  // 实时状态:初始从 trader 静态值,WS 事件到达时覆盖
  const [liveStatus, setLiveStatus] = useState<TraderStatus>(
    (trader.status ?? "stopped") as TraderStatus,
  );
  // 持仓聚合(计算浮动盈亏 + 胜率 + 持仓数)
  const [positions, setPositions] = useState<AggregatedPositionItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<Error | null>(null);
  // 最近决策时间(从 event.ai.decision 提取)
  const [lastDecisionAt, setLastDecisionAt] = useState<string | null>(null);
  // 生命周期按钮 loading
  const [actionLoading, setActionLoading] = useState<string | null>(null);

  // WS 事件到达:更新实时状态 + 决策时间
  useEffect(() => {
    if (!event) return;
    const newStatus = statusFromEvent(event.event_type);
    if (newStatus) setLiveStatus(newStatus);
    if (event.event_type === "ai.decision") {
      setLastDecisionAt(event.timestamp);
    }
  }, [event]);

  // 拉取持仓(包含已平仓历史,用于胜率)
  const fetchPositions = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const resp = await positionsApi.getAll({ trader_id: trader.id });
      // 过滤本交易员的持仓(后端已按 trader_id 过滤,但保留前端兜底)
      setPositions(resp.positions ?? []);
    } catch (err) {
      setError(err instanceof Error ? err : new Error(String(err)));
    } finally {
      setLoading(false);
    }
  }, [trader.id]);

  // 挂载时拉一次 + 15s 兜底刷新(WS 不通时仍有数据流)
  useEffect(() => {
    fetchPositions();
    const timer = setInterval(fetchPositions, 15000);
    return () => clearInterval(timer);
  }, [fetchPositions]);

  // 聚合:浮动盈亏 + 胜率 + 活跃持仓数
  const stats = useMemo(() => {
    const open = positions.filter((p) => p.amount && p.amount > 0);
    const closed = positions.filter((p) => !p.amount || p.amount === 0);
    const unrealizedPnl = open.reduce(
      (s, p) => s + (p.unrealized_pnl ?? 0),
      0,
    );
    // 胜率:已平仓持仓中 realized_pnl > 0 的占比
    const wins = closed.filter((p) => (p.realized_pnl ?? 0) > 0).length;
    const winRate =
      closed.length > 0 ? (wins / closed.length) * 100 : null;
    return {
      openCount: open.length,
      closedCount: closed.length,
      unrealizedPnl,
      winRate,
    };
  }, [positions]);

  // 累计盈亏 = trader 静态 pnl_usd + 当前浮动盈亏(实时反映)
  const totalPnl = (trader.pnl_usd ?? 0) + stats.unrealizedPnl;
  const totalPnlPct = trader.pnl_pct ?? 0;

  // 生命周期操作
  const handleAction = useCallback(
    async (action: "start" | "stop" | "pause" | "resume" | "restart") => {
      setActionLoading(action);
      try {
        if (action === "restart") {
          // 重启 = stop + start(后端无 restart 端点,前端组合实现)
          await tradersApi.stop(trader.id);
          // 短暂等待后端清理 worker
          await new Promise((r) => setTimeout(r, 800));
          await tradersApi.start(trader.id);
          setLiveStatus("running");
        } else {
          await tradersApi[action](trader.id);
          // 乐观更新(WS 事件未到时先反映)
          // 此 else 分支仅处理 4 个非 restart 动作(restart 在 if 分支已处理)
          const statusMap: Record<
            "start" | "stop" | "pause" | "resume",
            TraderStatus
          > = {
            start: "running",
            stop: "stopped",
            pause: "paused",
            resume: "running",
          };
          setLiveStatus(
            statusMap[action as "start" | "stop" | "pause" | "resume"],
          );
        }
        onRefresh?.();
      } catch (err) {
        setError(
          err instanceof Error
            ? err
            : new Error(`${action} failed: ${String(err)}`),
        );
      } finally {
        setActionLoading(null);
      }
    },
    [trader.id, onRefresh],
  );

  const isRunning = liveStatus === "running";
  const isPaused = liveStatus === "paused";
  const isError = liveStatus === "error";

  return (
    <Card
      className={cn(
        "relative overflow-hidden transition-all",
        isError && "border-danger/60 shadow-danger/5",
        isRunning && "border-success/30",
      )}
    >
      {/* 状态色条(顶部 2px,反映 live status)*/}
      <div
        className={cn(
          "absolute left-0 right-0 top-0 h-0.5",
          liveStatus === "running" && "bg-success",
          liveStatus === "starting" && "bg-warning",
          liveStatus === "paused" && "bg-primary",
          liveStatus === "stopped" && "bg-muted-foreground/40",
          liveStatus === "error" && "bg-danger",
          liveStatus === "warning" && "bg-warning",
        )}
      />

      <CardHeader className="p-4 pb-2">
        <div className="flex items-start justify-between gap-2">
          <div className="flex flex-col gap-1">
            <CardTitle className="text-sm font-medium leading-tight">
              {trader.name}
            </CardTitle>
            <div className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
              <Badge variant="outline" className="font-mono text-[11px]">
                {trader.exchange}
              </Badge>
              <Badge variant="outline" className="font-mono text-[11px]">
                {trader.trade_type}
              </Badge>
              {trader.testnet && (
                <Badge variant="outline" className="text-[11px] text-warning">
                  testnet
                </Badge>
              )}
            </div>
          </div>
          <StatusBadge status={liveStatus} />
        </div>
      </CardHeader>

      <CardContent className="space-y-2.5 p-3 pt-2 sm:p-4 sm:space-y-3">
        {/* 累计盈亏(主指标)*/}
        <div className="rounded-md bg-card/60 p-2 sm:p-2.5">
          <div className="flex items-center justify-between gap-2 text-[11px] text-muted-foreground">
            <span className="inline-flex items-center gap-1 shrink-0">
              <Activity className="h-3 w-3" />
              {t("card.totalPnl")}
            </span>
            <span className="font-mono truncate text-right">{t("card.unrealized")}: {formatPnL(stats.unrealizedPnl)}</span>
          </div>
          <div className="mt-1 flex items-baseline gap-1.5 sm:gap-2">
            <span
              className={cn(
                "font-mono text-lg sm:text-xl font-semibold tabular-nums",
                pnlColorClass(totalPnl),
              )}
            >
              {formatPnL(totalPnl)}
            </span>
            <span
              className={cn(
                "font-mono text-xs tabular-nums",
                pnlColorClass(totalPnlPct),
              )}
            >
              {formatPercent(totalPnlPct, 2, true)}
            </span>
            {totalPnl >= 0 ? (
              <TrendingUp className="ml-auto h-3.5 w-3.5 text-success" />
            ) : (
              <TrendingDown className="ml-auto h-3.5 w-3.5 text-danger" />
            )}
          </div>
        </div>

        {/* 三项指标网格:持仓数 / 胜率 / 最近决策 — 移动端加大 gap 不挤 */}
        <div className="grid grid-cols-3 gap-2 sm:gap-3">
          <div className="rounded-md border border-border/50 p-2 sm:p-2.5 text-center">
            <Wallet className="mx-auto mb-0.5 h-3.5 w-3.5 text-muted-foreground" />
            <div className="font-mono text-sm font-medium tabular-nums">
              {stats.openCount}
            </div>
            <div className="text-[11px] text-muted-foreground leading-tight">
              {t("card.openPositions")}
            </div>
          </div>
          <div className="rounded-md border border-border/50 p-2 sm:p-2.5 text-center">
            <Target className="mx-auto mb-0.5 h-3.5 w-3.5 text-muted-foreground" />
            <div
              className={cn(
                "font-mono text-sm font-medium tabular-nums",
                stats.winRate !== null && stats.winRate >= 50
                  ? "text-success"
                  : stats.winRate !== null
                    ? "text-danger"
                    : "",
              )}
            >
              {stats.winRate !== null
                ? `${stats.winRate.toFixed(0)}%`
                : "—"}
            </div>
            <div className="text-[11px] text-muted-foreground leading-tight">
              {t("card.winRate")}{stats.closedCount > 0 && ` (${stats.closedCount})`}
            </div>
          </div>
          <div className="rounded-md border border-border/50 p-2 sm:p-2.5 text-center">
            <Activity className="mx-auto mb-0.5 h-3.5 w-3.5 text-muted-foreground" />
            <div className="font-mono text-[11px] font-medium tabular-nums leading-tight">
              {lastDecisionAt
                ? formatRelativeTime(lastDecisionAt)
                : trader.updated_at
                  ? formatRelativeTime(trader.updated_at)
                  : "—"}
            </div>
            <div className="text-[11px] text-muted-foreground leading-tight">
              {t("card.lastDecision")}
            </div>
          </div>
        </div>

        {/* 错误提示(若有)*/}
        {error && (
          <div className="rounded-md border border-danger/40 bg-danger/5 p-2 text-[11px] text-danger">
            {error.message}
          </div>
        )}

        {/* 生命周期按钮 */}
        <div className="flex flex-wrap items-center gap-1.5 border-t border-border/50 pt-2">
          {!isRunning && !isPaused && (
            <Button
              size="sm"
              variant="default"
              className="h-7 px-2 text-[11px]"
              onClick={() => handleAction("start")}
              disabled={actionLoading !== null}
            >
              {actionLoading === "start" ? (
                <Loader2 className="h-3 w-3 animate-spin" />
              ) : (
                <Play className="h-3 w-3" />
              )}
              {t("action.start")}
            </Button>
          )}
          {isRunning && (
            <>
              <Button
                size="sm"
                variant="outline"
                className="h-7 px-2 text-[11px]"
                onClick={() => handleAction("pause")}
                disabled={actionLoading !== null}
              >
                {actionLoading === "pause" ? (
                  <Loader2 className="h-3 w-3 animate-spin" />
                ) : (
                  <Pause className="h-3 w-3" />
                )}
                {t("action.pause")}
              </Button>
              <Button
                size="sm"
                variant="outline"
                className="h-7 px-2 text-[11px] text-danger"
                onClick={() => handleAction("stop")}
                disabled={actionLoading !== null}
              >
                {actionLoading === "stop" ? (
                  <Loader2 className="h-3 w-3 animate-spin" />
                ) : (
                  <Square className="h-3 w-3" />
                )}
                {t("action.stop")}
              </Button>
            </>
          )}
          {isPaused && (
            <Button
              size="sm"
              variant="default"
              className="h-7 px-2 text-[11px]"
              onClick={() => handleAction("resume")}
              disabled={actionLoading !== null}
            >
              {actionLoading === "resume" ? (
                <Loader2 className="h-3 w-3 animate-spin" />
              ) : (
                <Play className="h-3 w-3" />
              )}
              {t("action.resume")}
            </Button>
          )}
          {/* 重启按钮:任何状态都可点击(一键 bug 修复)*/}
          <Button
            size="sm"
            variant="ghost"
            className="ml-auto h-7 px-2 text-[11px] text-warning"
            onClick={() => handleAction("restart")}
            disabled={actionLoading !== null}
            title={t("card.restartHint")}
          >
            {actionLoading === "restart" ? (
              <Loader2 className="h-3 w-3 animate-spin" />
            ) : (
              <RotateCw className="h-3 w-3" />
            )}
            {t("card.restart")}
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}
