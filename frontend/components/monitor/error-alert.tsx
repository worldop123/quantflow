"use client";

/**
 * 实时错误告警 + 一键重启交易员(solo-013 / S-8)。
 *
 * 监控交易员运行态异常,实时 bug 修复机制:
 * - 静态拉取交易员列表,过滤 status === "error" 的异常交易员
 * - WS 推送 trader.error 事件即时插入到告警列表顶部
 * - 一键重启按钮:停止 + 启动(后端无 restart 端点,前端组合实现)
 * - 单条告警展示:交易员名 / 交易所 / 错误描述 / 重启次数 / 触发时间
 *
 * 数据源:
 * - 静态:GET /api/v1/traders(全量交易员状态)
 * - 实时:WS 频道 monitor:{tid} 的 trader.error 事件(由父组件经 props.event 注入)
 *
 * 刷新策略:
 * - 静态 30s 兜底 + WS 事件即时插入
 * - 告警列表最多 20 条,超出按时间倒序截断
 *
 * 重启机制(实时 bug 修复):
 * - 用户看到告警 → 点击重启 → 前端调 tradersApi.stop + tradersApi.start
 * - 后端 TraderEngine.supervisor 自动重启机制(连续崩溃 5 次暂停)由后端兜底
 * - 重启成功后告警标记为"已重启"并 30s 后自动从列表移除
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  RotateCw,
  Loader2,
  CheckCircle2,
  RefreshCw,
  ExternalLink,
} from "lucide-react";
import Link from "next/link";

import {
  tradersApi,
  type Trader,
  type TraderStatus,
} from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { DashboardCardShell } from "@/components/dashboard/dashboard-card-shell";
import { useStaticRefresh } from "@/lib/use-static-refresh";
import { cn } from "@/lib/utils";
import { useTranslations } from "next-intl";
import { toast } from "@/components/ui/toast";

/** WS 推送的告警事件。
 *  solo-013:告警流承接 monitor:{tid} 频道中所有非 trader.start/stop/pause/resume、
 *  非 ai.decision 的事件,包括 trader.error / risk.* / position.* / ghost.* /
 *  exception.* / data.* / system.* 等,event_type 不固定为 "trader.error"。 */
export interface ErrorAlertEvent {
  event_type: string;
  timestamp: string;
  payload: {
    trader_id?: string;
    trader_name?: string;
    symbols?: string[];
    exchange?: string;
    error_message?: string;
    restarts?: number;
    [key: string]: unknown;
  };
}

interface ErrorAlertProps {
  /** WS 推送的最新 trader.error 事件,非空时插入告警列表顶部。 */
  event?: ErrorAlertEvent | null;
}

/** 单条告警的内部状态。 */
interface AlertItem {
  id: string;
  traderId: string;
  traderName: string;
  exchange: string;
  symbols: string[];
  errorMessage: string;
  restarts: number;
  timestamp: string;
  /** 重启动作状态。 */
  actionState: "idle" | "restarting" | "restarted" | "failed";
}

/** 把静态 trader 转为告警条目(仅 status === error 的)。 */
function staticTraderToAlert(trader: Trader): AlertItem | null {
  if (trader.status !== "error") return null;
  return {
    id: `static-${trader.id}`,
    traderId: trader.id,
    traderName: trader.name,
    exchange: trader.exchange,
    symbols: trader.symbols ?? [],
    errorMessage: "交易员进入 error 状态,需检查配置或重启",
    restarts: 0,
    timestamp: trader.updated_at ?? new Date().toISOString(),
    actionState: "idle",
  };
}

/** 把 WS 事件转为告警条目。 */
function eventToAlert(ev: ErrorAlertEvent): AlertItem {
  const p = ev.payload || {};
  const traderId = (p.trader_id as string) ?? `unknown-${Date.now()}`;
  return {
    id: `ws-${ev.timestamp}-${traderId}`,
    traderId,
    traderName: (p.trader_name as string) ?? traderId,
    exchange: (p.exchange as string) ?? "—",
    symbols: (p.symbols as string[]) ?? [],
    errorMessage: (p.error_message as string) ?? "未知错误",
    restarts: (p.restarts as number) ?? 0,
    timestamp: ev.timestamp,
    actionState: "idle",
  };
}

export function ErrorAlert({ event }: ErrorAlertProps) {
  const t = useTranslations("monitor");

  // 静态拉取交易员列表(30s 兜底,筛选 error 状态)
  const { data, loading, error, refresh, lastUpdated } = useStaticRefresh<
    Trader[]
  >(async () => (await tradersApi.list()) ?? [], {
    intervalSec: 30,
    immediate: true,
  });

  // 静态告警列表(从 trader list 筛选 status === "error")
  const staticAlerts = useMemo(() => {
    const traders = data ?? [];
    return traders
      .map(staticTraderToAlert)
      .filter((a): a is AlertItem => a !== null);
  }, [data]);

  // WS 事件队列(实时告警)
  const [wsAlerts, setWsAlerts] = useState<AlertItem[]>([]);
  useEffect(() => {
    if (!event) return;
    const alert = eventToAlert(event);
    setWsAlerts((prev) => {
      // 同 trader_id + 同时间戳去重(避免重放)
      const existsIdx = prev.findIndex(
        (a) => a.id === alert.id || a.traderId === alert.traderId,
      );
      if (existsIdx >= 0) {
        // 已存在 → 更新错误描述 / 重启次数
        const merged = [...prev];
        merged[existsIdx] = {
          ...merged[existsIdx],
          errorMessage: alert.errorMessage,
          restarts: Math.max(merged[existsIdx].restarts, alert.restarts),
          timestamp: alert.timestamp,
          actionState:
            merged[existsIdx].actionState === "restarted"
              ? "restarted"
              : "idle",
        };
        return merged;
      }
      return [alert, ...prev].slice(0, 20);
    });
  }, [event]);

  // 已重启的告警 30s 后自动从 wsAlerts 移除(避免列表堆积)
  const [removedIds, setRemovedIds] = useState<Set<string>>(new Set());
  useEffect(() => {
    const restarted = wsAlerts.filter((a) => a.actionState === "restarted");
    if (restarted.length === 0) return;
    const timer = setTimeout(() => {
      setRemovedIds((prev) => {
        const next = new Set(prev);
        for (const a of restarted) next.add(a.id);
        return next;
      });
      setWsAlerts((prev) => prev.filter((a) => a.actionState !== "restarted"));
    }, 30_000);
    return () => clearTimeout(timer);
  }, [wsAlerts]);

  // 合并静态 + WS 告警(WS 优先,按时间倒序)
  const mergedAlerts = useMemo(() => {
    const staticFiltered = staticAlerts.filter(
      (a) => !wsAlerts.some((w) => w.traderId === a.traderId),
    );
    const all = [...wsAlerts, ...staticFiltered];
    // 按时间倒序(最新告警顶部)
    return all.sort(
      (a, b) =>
        new Date(b.timestamp).getTime() - new Date(a.timestamp).getTime(),
    );
  }, [wsAlerts, staticAlerts]);

  // 一键重启
  const handleRestart = useCallback(
    async (alert: AlertItem) => {
      setWsAlerts((prev) =>
        prev.map((a) =>
          a.id === alert.id ? { ...a, actionState: "restarting" } : a,
        ),
      );
      // 静态告警也要更新(用 traderId 匹配)
      const original: AlertItem = { ...alert, actionState: "restarting" };
      try {
        await tradersApi.stop(original.traderId);
        // 短暂等待后端清理 worker
        await new Promise((r) => setTimeout(r, 800));
        await tradersApi.start(original.traderId);
        setWsAlerts((prev) =>
          prev.map((a) =>
            a.id === original.id ? { ...a, actionState: "restarted" } : a,
          ),
        );
        toast.success(
          t("errorAlert.restartedToast", { name: original.traderName }),
        );
        // 重启后 5s 主动刷新静态 trader list,反映新状态
        setTimeout(() => refresh(), 5000);
      } catch (err) {
        setWsAlerts((prev) =>
          prev.map((a) =>
            a.id === original.id ? { ...a, actionState: "failed" } : a,
          ),
        );
        const msg =
          err instanceof Error
            ? err.message
            : t("errorAlert.restartFailed");
        toast.error(msg);
      }
    },
    [refresh, t],
  );

  const isEmpty = !loading && mergedAlerts.length === 0;

  return (
    <DashboardCardShell
      title={t("errorAlert.title")}
      icon={AlertTriangle}
      source="GET /api/v1/traders + WS monitor:{tid}"
      lastUpdated={lastUpdated}
      loading={loading && mergedAlerts.length === 0}
      error={error}
      onRefresh={refresh}
      empty={isEmpty}
      emptyText={t("errorAlert.empty")}
      motionIndex={2}
    >
      {/* 顶部摘要:告警总数 */}
      <div className="mb-2 flex items-center justify-between text-[11px]">
        <span className="inline-flex items-center gap-1 text-muted-foreground">
          <AlertTriangle className="h-3 w-3 text-danger" />
          {t("errorAlert.totalCount", { count: mergedAlerts.length })}
        </span>
        {mergedAlerts.some((a) => a.actionState === "restarted") && (
          <span className="inline-flex items-center gap-1 text-success">
            <CheckCircle2 className="h-3 w-3" />
            {t("errorAlert.recentlyRestarted")}
          </span>
        )}
      </div>

      <div className="max-h-[480px] overflow-y-auto scrollbar-thin space-y-1.5 pr-1">
        {mergedAlerts.map((alert) => (
          <div
            key={alert.id}
            className={cn(
              "rounded-md border p-2 text-xs transition-all",
              alert.actionState === "restarted"
                ? "border-success/40 bg-success/5"
                : alert.actionState === "failed"
                  ? "border-danger/60 bg-danger/10"
                  : "border-danger/40 bg-danger/5",
            )}
          >
            <div className="flex items-start justify-between gap-2">
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="font-medium text-foreground truncate">
                    {alert.traderName}
                  </span>
                  <Badge
                    variant="outline"
                    className="font-mono text-[11px] font-normal"
                  >
                    {alert.exchange}
                  </Badge>
                  {alert.symbols.length > 0 && (
                    <Badge
                      variant="outline"
                      className="font-mono text-[11px] font-normal"
                    >
                      {alert.symbols[0]}
                      {alert.symbols.length > 1 &&
                        ` +${alert.symbols.length - 1}`}
                    </Badge>
                  )}
                  {alert.restarts > 0 && (
                    <Badge
                      variant="danger"
                      className="text-[11px]"
                      title={t("errorAlert.restartsHint")}
                    >
                      ×{alert.restarts}
                    </Badge>
                  )}
                  <span className="ml-auto shrink-0 font-mono text-[11px] text-muted-foreground/70">
                    {new Date(alert.timestamp).toLocaleTimeString("zh-CN", {
                      hour12: false,
                    })}
                  </span>
                </div>
                <p className="mt-1 line-clamp-2 text-muted-foreground">
                  {alert.errorMessage}
                </p>
              </div>
            </div>

            <div className="mt-2 flex items-center gap-1.5 border-t border-border/40 pt-1.5">
              {/* 一键重启按钮 */}
              {alert.actionState !== "restarted" && (
                <Button
                  size="sm"
                  variant="default"
                  className="h-6 px-2 text-[11px]"
                  onClick={() => handleRestart(alert)}
                  disabled={alert.actionState === "restarting"}
                >
                  {alert.actionState === "restarting" ? (
                    <Loader2 className="h-3 w-3 animate-spin" />
                  ) : (
                    <RotateCw className="h-3 w-3" />
                  )}
                  {t("errorAlert.restart")}
                </Button>
              )}
              {alert.actionState === "restarted" && (
                <span className="inline-flex items-center gap-1 text-[11px] text-success">
                  <CheckCircle2 className="h-3 w-3" />
                  {t("errorAlert.restartedLabel")}
                </span>
              )}
              {alert.actionState === "failed" && (
                <span className="inline-flex items-center gap-1 text-[11px] text-danger">
                  <AlertTriangle className="h-3 w-3" />
                  {t("errorAlert.failedLabel")}
                </span>
              )}
              {/* 跳转到交易员详情 */}
              <Button
                variant="ghost"
                size="sm"
                className="ml-auto h-6 px-2 text-[11px]"
                asChild
              >
                <Link href={`/traders/${alert.traderId}`}>
                  {t("errorAlert.viewDetail")}
                  <ExternalLink className="h-3 w-3" />
                </Link>
              </Button>
            </div>
          </div>
        ))}
      </div>
    </DashboardCardShell>
  );
}
