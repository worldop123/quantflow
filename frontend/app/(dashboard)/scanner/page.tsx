"use client";

/**
 * 机会扫描页(设计系统 v2 "Mission Control" 重写)。
 *
 * 功能保留(与旧版逐项对齐):
 * - 机会列表(分页 + signal_type/symbol/exchange/status 过滤 + 重置)
 * - 机会详情 Dialog(展示 detail/score/confidence/expires_at + 立即调度)
 * - 手动调度按钮(POST /{id}/dispatch)
 * - 调度日志(本租户视角)
 * - 顶部 KPI 指标带(总数 / 活跃 / 已调度 / 当前页)
 *
 * 数据来自 scannerApi:opportunities / detail / dispatch / logs。
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslations } from "next-intl";
import {
  Radar,
  RefreshCw,
  Loader2,
  Filter,
  Send,
  Eye,
  Activity,
} from "lucide-react";

import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
} from "@/components/ui/dialog";
import { ScrollArea } from "@/components/ui/scroll-area";
import { toast } from "@/components/ui/toast";

import {
  scannerApi,
  type OpportunityItem,
  type OpportunityListResponse,
  type OpportunityLogListResponse,
  type DispatchResponse,
} from "@/lib/api";
import { formatNumber, formatPercent, formatDateTime } from "@/lib/format";
import { cn } from "@/lib/utils";
import {
  PageShell,
  Section,
  KpiStrip,
  DataTable,
  type ColumnDef,
} from "@/components/terminal";

/** signal_type → 中文展示。 */
const SIGNAL_LABELS: Record<string, string> = {
  bullish_divergence: "看涨背离",
  bearish_divergence: "看跌背离",
  breakout: "突破",
  breakdown: "破位",
  oversold: "超卖",
  overbought: "超买",
  volume_surge: "放量",
  whale_alert: "鲸鱼警报",
  momentum: "动量",
  mean_reversion: "均值回归",
  making_signal: "做市信号",
  taking_signal: "吃单信号",
  rsi_oversold: "RSI超卖",
  rsi_overbought: "RSI超买",
  macd_cross: "MACD金叉",
  macd_cross_down: "MACD死叉",
  ma_cross: "均线金叉",
  bollinger_break: "布林突破",
  support_bounce: "支撑反弹",
  resistance_reject: "阻力回落",
  gap_fill: "缺口回补",
};

/** status → 颜色 / 标签。 */
function statusTone(status: string): {
  variant: "default" | "success" | "warning" | "danger" | "outline";
  label: string;
} {
  const s = (status ?? "").toLowerCase();
  if (s === "active" || s === "open") return { variant: "success", label: "活跃" };
  if (s === "expired") return { variant: "outline", label: "已过期" };
  if (s === "dispatched") return { variant: "default", label: "已调度" };
  if (s === "closed") return { variant: "outline", label: "已关闭" };
  return { variant: "default", label: status };
}

/** side → 颜色。 */
function sideTone(side: string): string {
  const s = (side ?? "").toLowerCase();
  if (s === "buy" || s === "long") return "text-success";
  if (s === "sell" || s === "short") return "text-danger";
  return "text-muted-foreground";
}

const PAGE_SIZE = 20;

type LogItem = OpportunityLogListResponse["items"][number];

export default function ScannerPage() {
  const t = useTranslations("scannerPage");

  // 过滤条件
  const [signalType, setSignalType] = useState<string>("");
  const [symbol, setSymbol] = useState<string>("");
  const [exchange, setExchange] = useState<string>("");
  const [status, setStatus] = useState<string>("");
  const [page, setPage] = useState<number>(1);

  // 列表数据
  const [list, setList] = useState<OpportunityListResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);

  // 详情抽屉
  const [detail, setDetail] = useState<OpportunityItem | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);

  // 调度日志
  const [logs, setLogs] = useState<OpportunityLogListResponse | null>(null);
  const [logsLoading, setLogsLoading] = useState(false);

  const loadList = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await scannerApi.opportunities({
        signal_type: signalType || undefined,
        symbol: symbol || undefined,
        exchange: exchange || undefined,
        status: status || undefined,
        page,
        page_size: PAGE_SIZE,
      });
      setList(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载机会列表失败");
    } finally {
      setLoading(false);
    }
  }, [signalType, symbol, exchange, status, page]);

  const loadLogs = useCallback(async () => {
    setLogsLoading(true);
    try {
      const data = await scannerApi.logs({ page: 1, page_size: 50 });
      setLogs(data);
    } catch {
      // 调度日志加载失败不阻塞主列表
    } finally {
      setLogsLoading(false);
    }
  }, []);

  useEffect(() => {
    loadList();
  }, [loadList]);

  useEffect(() => {
    loadLogs();
  }, [loadLogs]);

  async function handleRefresh() {
    setRefreshing(true);
    await Promise.allSettled([loadList(), loadLogs()]);
    setRefreshing(false);
  }

  async function handleViewDetail(id: string) {
    setDetailLoading(true);
    try {
      const data = await scannerApi.detail(id);
      setDetail(data);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "加载详情失败");
    } finally {
      setDetailLoading(false);
    }
  }

  async function handleDispatch(id: string) {
    try {
      const result: DispatchResponse = await scannerApi.dispatch(id);
      toast.success(
        `已调度:匹配 ${result.matched} 个交易员,分发 ${result.dispatched} 个`,
      );
      await Promise.allSettled([loadList(), loadLogs()]);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "调度失败");
    }
  }

  function handleResetFilters() {
    setSignalType("");
    setSymbol("");
    setExchange("");
    setStatus("");
    setPage(1);
  }

  const total = list?.total ?? 0;
  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const items = list?.items ?? [];

  // KPI 统计
  const activeCount = items.filter(
    (o) => o.status === "active" || o.status === "open",
  ).length;
  const dispatchedCount = items.filter((o) => o.status === "dispatched").length;

  /** 机会列表列定义。 */
  const opportunityColumns = useMemo<ColumnDef<OpportunityItem>[]>(
    () => [
      {
        key: "signal",
        header: t("signalType"),
        render: (op) => (
          <Badge variant="outline" className="whitespace-nowrap font-normal">
            {SIGNAL_LABELS[op.signal_type] ?? op.signal_type}
          </Badge>
        ),
      },
      {
        key: "symbol",
        header: t("symbol"),
        render: (op) => (
          <div className="flex flex-col">
            <span className="truncate font-medium">{op.symbol}</span>
            {op.exchange && (
              <span className="text-[11px] text-muted-foreground">
                {op.exchange}
              </span>
            )}
          </div>
        ),
      },
      {
        key: "side",
        header: t("side"),
        hideOnMobile: true,
        render: (op) => (
          <span className={cn("font-mono text-xs", sideTone(op.side))}>
            {op.side}
          </span>
        ),
      },
      {
        key: "score",
        header: t("score"),
        align: "right",
        hideOnMobile: true,
        render: (op) => formatNumber(op.score, 2),
      },
      {
        key: "confidence",
        header: t("confidence"),
        align: "right",
        hideOnMobile: true,
        render: (op) => formatPercent(op.confidence * 100, 1),
      },
      {
        key: "status",
        header: t("status"),
        render: (op) => {
          const tone = statusTone(op.status);
          return <Badge variant={tone.variant}>{tone.label}</Badge>;
        },
      },
      {
        key: "created",
        header: t("createdAt"),
        hideOnMobile: true,
        render: (op) => (
          <span className="text-xs text-muted-foreground">
            {formatDateTime(op.created_at)}
          </span>
        ),
      },
      {
        key: "actions",
        header: t("actions"),
        align: "right",
        render: (op) => (
          <div className="flex justify-end gap-1.5">
            <Button
              variant="ghost"
              size="sm"
              className="h-8 px-2.5"
              onClick={() => handleViewDetail(op.id)}
              disabled={detailLoading}
              title={t("view")}
            >
              <Eye className="h-4 w-4" />
              <span className="ml-1 hidden sm:inline">{t("view")}</span>
            </Button>
            <Button
              variant="outline"
              size="sm"
              className="h-8 px-2.5"
              onClick={() => handleDispatch(op.id)}
              disabled={op.status === "dispatched"}
              title={t("dispatch")}
            >
              <Send className="h-4 w-4" />
              <span className="ml-1 hidden sm:inline">{t("dispatch")}</span>
            </Button>
          </div>
        ),
      },
    ],
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [t, detailLoading],
  );

  /** 调度日志列定义。 */
  const logColumns = useMemo<ColumnDef<LogItem>[]>(
    () => [
      {
        key: "signal",
        header: t("signalType"),
        render: (log) => (
          <Badge variant="outline" className="font-mono text-[11px]">
            {SIGNAL_LABELS[log.signal_type] ?? log.signal_type}
          </Badge>
        ),
      },
      {
        key: "symbol",
        header: t("symbol"),
        render: (log) => <span className="truncate font-medium">{log.symbol}</span>,
      },
      {
        key: "action",
        header: t("action"),
        render: (log) => <span className="font-mono text-xs">{log.action}</span>,
      },
      {
        key: "dispatched",
        header: t("dispatched"),
        render: (log) => (
          <Badge variant={log.dispatched ? "success" : "outline"}>
            {log.dispatched ? t("dispatchedYes") : t("dispatchedNo")}
          </Badge>
        ),
      },
      {
        key: "created",
        header: t("createdAt"),
        render: (log) => (
          <span className="text-xs text-muted-foreground">
            {formatDateTime(log.created_at)}
          </span>
        ),
      },
    ],
    [t],
  );

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<Radar className="h-5 w-5" />}
      actions={
        <Button
          variant="outline"
          size="sm"
          onClick={handleRefresh}
          disabled={refreshing || loading}
        >
          <RefreshCw className={cn("h-4 w-4", refreshing && "animate-spin")} />
          {t("refresh")}
        </Button>
      }
    >
      {/* KPI 概览 — 一体式指标带 */}
      <KpiStrip
        items={[
          {
            label: t("totalCount", { count: total }).split("(")[0].trim(),
            value: total,
          },
          {
            label: "活跃机会",
            value: activeCount,
            tone: activeCount > 0 ? "up" : "neutral",
            hint: "本页",
          },
          {
            label: "已调度",
            value: dispatchedCount,
          },
          {
            label: "当前页",
            value: page,
            hint: `/ ${totalPages}`,
          },
        ]}
      />

      {/* 过滤器 */}
      <Section
        title={t("filters")}
        subtitle={t("filtersDesc")}
        icon={<Filter className="h-4 w-4" />}
      >
        <div className="space-y-3">
          <div className="grid grid-cols-1 gap-3 lg:grid-cols-2 xl:grid-cols-4">
            <div className="space-y-1">
              <label className="text-xs text-muted-foreground">
                {t("signalType")}
              </label>
              <Select
                value={signalType || "all"}
                onValueChange={(v) => {
                  setSignalType(v === "all" ? "" : v);
                  setPage(1);
                }}
              >
                <SelectTrigger className="h-8">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="all">{t("all")}</SelectItem>
                  {Object.entries(SIGNAL_LABELS).map(([key, label]) => (
                    <SelectItem key={key} value={key}>
                      {label}({key})
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>

            <div className="space-y-1">
              <label className="text-xs text-muted-foreground">
                {t("symbol")}
              </label>
              <Input
                className="h-8"
                placeholder="BTC/USDT"
                value={symbol}
                onChange={(e) => {
                  setSymbol(e.target.value);
                  setPage(1);
                }}
              />
            </div>

            <div className="space-y-1">
              <label className="text-xs text-muted-foreground">
                {t("exchange")}
              </label>
              <Input
                className="h-8"
                placeholder="binance / okx"
                value={exchange}
                onChange={(e) => {
                  setExchange(e.target.value);
                  setPage(1);
                }}
              />
            </div>

            <div className="space-y-1">
              <label className="text-xs text-muted-foreground">
                {t("status")}
              </label>
              <Select
                value={status || "all"}
                onValueChange={(v) => {
                  setStatus(v === "all" ? "" : v);
                  setPage(1);
                }}
              >
                <SelectTrigger className="h-8">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="all">{t("all")}</SelectItem>
                  <SelectItem value="active">{t("statusActive")}</SelectItem>
                  <SelectItem value="dispatched">
                    {t("statusDispatched")}
                  </SelectItem>
                  <SelectItem value="expired">{t("statusExpired")}</SelectItem>
                  <SelectItem value="closed">{t("statusClosed")}</SelectItem>
                </SelectContent>
              </Select>
            </div>
          </div>
          <div className="flex items-center justify-between pt-1">
            <span className="text-xs text-muted-foreground">
              {t("totalCount", { count: total })}
            </span>
            <Button
              variant="ghost"
              size="sm"
              className="h-7"
              onClick={handleResetFilters}
            >
              {t("resetFilters")}
            </Button>
          </div>
        </div>
      </Section>

      {/* 机会列表 */}
      <Section
        title={t("opportunitiesList")}
        icon={<Activity className="h-4 w-4" />}
        padded={false}
        actions={
          <Button
            variant="ghost"
            size="sm"
            className="h-7"
            onClick={loadList}
            disabled={loading}
          >
            <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} />
          </Button>
        }
      >
        {error ? (
          <div className="flex items-center gap-2 border-b border-border px-4 py-2.5 text-sm text-danger">
            <span className="flex-1">{error}</span>
            <Button variant="outline" size="sm" className="h-7" onClick={loadList}>
              {t("refresh")}
            </Button>
          </div>
        ) : null}
        <DataTable
          columns={opportunityColumns}
          rows={items}
          rowKey={(op) => op.id}
          loading={loading && items.length === 0}
          stickyActions
          emptyTitle={t("empty")}
        />

        {/* 分页 */}
        <div className="flex items-center justify-between border-t border-border p-3">
          <span className="text-xs text-muted-foreground">
            {t("pageInfo", { page, total: totalPages })}
          </span>
          <div className="flex gap-2">
            <Button
              variant="outline"
              size="sm"
              className="h-7"
              onClick={() => setPage((p) => Math.max(1, p - 1))}
              disabled={page <= 1 || loading}
            >
              {t("prev")}
            </Button>
            <Button
              variant="outline"
              size="sm"
              className="h-7"
              onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
              disabled={page >= totalPages || loading}
            >
              {t("next")}
            </Button>
          </div>
        </div>
      </Section>

      {/* 调度日志 */}
      <Section
        title={t("dispatchLogs")}
        subtitle={t("dispatchLogsDesc")}
        icon={<Send className="h-4 w-4" />}
        padded={false}
        actions={
          <Button
            variant="ghost"
            size="sm"
            className="h-7"
            onClick={loadLogs}
            disabled={logsLoading}
          >
            <RefreshCw
              className={cn("h-3 w-3", logsLoading && "animate-spin")}
            />
          </Button>
        }
      >
        <DataTable
          columns={logColumns}
          rows={logs?.items ?? []}
          rowKey={(log) => log.id}
          loading={logsLoading && !logs}
          emptyTitle={t("logsEmpty")}
        />
      </Section>

      {/* 详情 Dialog */}
      <Dialog open={!!detail} onOpenChange={(open) => !open && setDetail(null)}>
        <DialogContent className="sm:max-w-xl">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <Radar className="h-4 w-4 text-primary" />
              {t("detailTitle")}
            </DialogTitle>
            <DialogDescription>{t("detailDescription")}</DialogDescription>
          </DialogHeader>
          {detail && (
            <ScrollArea className="max-h-[70vh]">
              <div className="space-y-4 px-1">
                <div className="rounded-lg border border-border bg-surface-2 p-3.5 sm:p-4">
                  <div className="mb-2 text-sm font-semibold">{t("basicInfo")}</div>
                  <div className="grid grid-cols-1 gap-3 text-xs lg:grid-cols-2">
                    <Field label={t("symbol")} value={detail.symbol} />
                    <Field
                      label={t("exchange")}
                      value={detail.exchange ?? "-"}
                    />
                    <Field label={t("side")} value={detail.side} />
                    <Field
                      label={t("signalType")}
                      value={
                        SIGNAL_LABELS[detail.signal_type] ?? detail.signal_type
                      }
                    />
                    <Field
                      label={t("score")}
                      value={formatNumber(detail.score, 2)}
                    />
                    <Field
                      label={t("confidence")}
                      value={formatPercent(detail.confidence * 100, 1)}
                    />
                    <Field
                      label={t("status")}
                      value={statusTone(detail.status).label}
                    />
                    <Field
                      label={t("createdAt")}
                      value={formatDateTime(detail.created_at)}
                    />
                    {detail.expires_at && (
                      <Field
                        label={t("expiresAt")}
                        value={formatDateTime(detail.expires_at)}
                      />
                    )}
                  </div>
                </div>

                {detail.detail && Object.keys(detail.detail).length > 0 && (
                  <div className="rounded-lg border border-border bg-surface-2 p-3.5 sm:p-4">
                    <div className="mb-2 text-sm font-semibold">{t("detailPayload")}</div>
                    <pre className="overflow-x-auto whitespace-pre-wrap break-all rounded-md border border-border bg-surface-3 p-3 text-[11px] leading-relaxed text-foreground">
                      {JSON.stringify(detail.detail, null, 2)}
                    </pre>
                  </div>
                )}

                <Button
                  className="w-full"
                  onClick={() => {
                    handleDispatch(detail.id);
                    setDetail(null);
                  }}
                  disabled={detail.status === "dispatched"}
                >
                  <Send className="h-4 w-4" />
                  {t("dispatchThis")}
                </Button>
              </div>
            </ScrollArea>
          )}
          {!detail && detailLoading && (
            <div className="flex h-40 items-center justify-center">
              <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
            </div>
          )}
        </DialogContent>
      </Dialog>
    </PageShell>
  );
}

/** 字段显示组件(详情抽屉用)。 */
function Field({ label, value }: { label: string; value: string }) {
  return (
    <div className="space-y-1">
      <dt className="text-[11px] text-muted-foreground">{label}</dt>
      <dd className="font-mono text-xs text-foreground">{value}</dd>
    </div>
  );
}
