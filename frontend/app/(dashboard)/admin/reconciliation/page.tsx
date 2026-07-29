"use client";

/**
 * 对账中心(设计系统 v2 "Mission Control" 重写,G5 重构)
 *
 * 功能保留(与旧版逐项对齐):
 * - getReconciliationOverview + listReconciliationLogs 加载,手动刷新(并行)
 * - runReconciliation 手动对账 + 结果面板(每租户差异数 / 错误)
 * - KpiStrip:总账户 / 健康 / 已熔断 / 未初始化 / 未解决差异
 * - 账户总览 Tab:连接状态排序(熔断优先 → 未初始化 → 健康,同状态差异多优先),
 *   交易所深链(getExchangeDeepLink 真实盘/模拟盘分域名),巡检状态(never/clean/diffs)
 * - 差异日志 Tab:kind / unresolved / exchange 过滤 + limit/offset 分页
 * - 处理差异 Dialog(resolution 选择 + 备注),详情 Dialog(全字段 + detail pre)
 *
 * 结构:PageShell(立即对账页首)→ KpiStrip → Tabs(账户总览 DataTable / 差异日志 DataTable)。
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslations } from "next-intl";
import {
  AlertCircle,
  AlertTriangle,
  CheckCircle2,
  Clock,
  ExternalLink,
  Eye,
  GitCompareArrows,
  Loader2,
  MinusCircle,
  Play,
  RefreshCw,
  Search,
} from "lucide-react";

import {
  DataTable,
  KpiStrip,
  PageShell,
  Section,
  type ColumnDef,
} from "@/components/terminal";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  adminApi,
  type ReconciliationOverviewResponse,
  type ReconciliationAccountItem,
  type AdminReconciliationLogsResponse,
  type AdminReconciliationLogItem,
  type RunReconciliationResponse,
  type ResolveReconciliationLogPayload,
} from "@/lib/api";
import { toast } from "@/components/ui/toast";
import { formatTime, formatRelativeTime } from "@/lib/format";
import { cn } from "@/lib/utils";

/**
 * 连接状态徽章变体(对应后端 ConnectionManager 状态)。
 * - healthy:连接池存在且 is_healthy=True(绿)
 * - circuit_open:健康检查熔断中或连接不健康(红)
 * - not_initialized:从未创建过连接(灰)
 */
function connectionVariant(
  status: ReconciliationAccountItem["connection_status"],
): "success" | "danger" | "muted" {
  if (status === "healthy") return "success";
  if (status === "circuit_open") return "danger";
  return "muted";
}

/** 差异类型 Badge 变体(label 走 i18n)。 */
function kindVariant(kind: string): "danger" | "warning" | "info" | "muted" {
  if (kind === "phantom_position" || kind === "phantom_order") return "danger";
  if (kind === "missing_position" || kind === "missing_order") return "warning";
  if (kind === "amount_mismatch" || kind === "side_mismatch") return "info";
  return "muted";
}

/** 处理结果徽章变体。 */
function resolutionVariant(resolution: string | null): "success" | "info" | "muted" {
  if (resolution === "marked_closed") return "success";
  if (resolution === "amount_updated") return "info";
  if (resolution === "taken_over") return "info";
  return "muted";
}

/**
 * 获取交易所持仓/资产页深链,便于 admin 一键跳转验证。
 * 真实盘 + 模拟盘分开,部分交易所模拟盘域名独立;OKX demo 走 /demo 路径前缀。
 * 返回 null 表示该交易所深链未配置,前端不渲染链接按钮。
 */
function getExchangeDeepLink(exchange: string, isTestnet: boolean): string | null {
  const ex = exchange.toLowerCase();
  if (ex === "binance") {
    return isTestnet
      ? "https://testnet.binancefuture.com/en/futures"
      : "https://www.binance.com/en/futures";
  }
  if (ex === "okx") {
    return isTestnet
      ? "https://www.okx.com/demo/positions"
      : "https://www.okx.com/account/positions";
  }
  if (ex === "bybit") {
    return isTestnet
      ? "https://testnet.bybit.com/user/assets/futures"
      : "https://www.bybit.com/user/assets/futures";
  }
  if (ex === "deribit") {
    return isTestnet
      ? "https://testnet.deribit.com/portfolio"
      : "https://www.deribit.com/portfolio";
  }
  // bitget / gate / kraken 等:暂未配置深链
  return null;
}

/**
 * last_reconciled_at 列的三种语义状态:
 * - never:从未巡检(last_patrol_at IS NULL)
 * - clean:巡检过且无差异(last_patrol_at 有值 + last_reconciled_at IS NULL)
 * - diffs:巡检过且发现差异(两者都有值)
 */
type PatrolStatus = {
  variant: "danger" | "success" | "warning" | "muted";
  icon: typeof AlertCircle;
  labelKey: string;
  time?: string;
  fullTime?: string;
};

function patrolStatus(item: ReconciliationAccountItem): PatrolStatus {
  if (item.last_reconciled_at) {
    return {
      variant: "warning",
      icon: AlertTriangle,
      labelKey: "reconciliation.patrol.hasDiffs",
      time: formatRelativeTime(item.last_reconciled_at),
      fullTime: item.last_reconciled_at,
    };
  }
  if (item.last_patrol_at) {
    return {
      variant: "success",
      icon: CheckCircle2,
      labelKey: "reconciliation.patrol.clean",
      time: formatRelativeTime(item.last_patrol_at),
      fullTime: item.last_patrol_at,
    };
  }
  return {
    variant: "muted",
    icon: MinusCircle,
    labelKey: "reconciliation.patrol.never",
  };
}

const LOGS_PAGE_SIZE = 50;

/** 差异类型过滤选项。 */
const KIND_VALUES = [
  "all",
  "phantom_position",
  "missing_position",
  "amount_mismatch",
  "side_mismatch",
  "phantom_order",
  "missing_order",
] as const;

/** 处理结果选项(标记日志已处理时选择)。 */
const RESOLUTION_VALUES: Array<ResolveReconciliationLogPayload["resolution"]> = [
  "marked_closed",
  "amount_updated",
  "taken_over",
  "skipped",
];

export default function AdminReconciliationPage() {
  const t = useTranslations("admin");

  // ----- 概览状态 -----
  const [overview, setOverview] = useState<ReconciliationOverviewResponse | null>(null);
  const [overviewLoading, setOverviewLoading] = useState(false);
  const [overviewError, setOverviewError] = useState<string | null>(null);

  // ----- 手动对账 -----
  const [runLoading, setRunLoading] = useState(false);
  const [runResult, setRunResult] = useState<RunReconciliationResponse | null>(null);

  // ----- 日志列表 -----
  const [logs, setLogs] = useState<AdminReconciliationLogsResponse | null>(null);
  const [logsLoading, setLogsLoading] = useState(false);
  const [logsError, setLogsError] = useState<string | null>(null);
  const [logsFilter, setLogsFilter] = useState({
    kind: "all",
    unresolved: "all" as "all" | "true" | "false",
    exchange: "",
  });
  const [logsPage, setLogsPage] = useState(0);

  // ----- 解决日志对话框 -----
  const [resolveTarget, setResolveTarget] = useState<AdminReconciliationLogItem | null>(null);
  const [resolvePayload, setResolvePayload] = useState<ResolveReconciliationLogPayload>({
    resolution: "marked_closed",
    note: "",
  });
  const [resolveLoading, setResolveLoading] = useState(false);

  // ----- 详情查看对话框 -----
  const [detailTarget, setDetailTarget] = useState<AdminReconciliationLogItem | null>(null);

  // ----- 数据加载 -----
  const loadOverview = useCallback(async () => {
    setOverviewLoading(true);
    setOverviewError(null);
    try {
      const res = await adminApi.getReconciliationOverview();
      setOverview(res);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      setOverviewError(msg);
      toast.error(`${t("reconciliation.toast.overviewFailed")}: ${msg}`);
    } finally {
      setOverviewLoading(false);
    }
  }, [t]);

  const loadLogs = useCallback(async () => {
    setLogsLoading(true);
    setLogsError(null);
    try {
      const params: Record<string, unknown> = {
        limit: LOGS_PAGE_SIZE,
        offset: logsPage * LOGS_PAGE_SIZE,
      };
      if (logsFilter.kind !== "all") params.kind = logsFilter.kind;
      if (logsFilter.unresolved === "true") params.unresolved = true;
      if (logsFilter.unresolved === "false") params.unresolved = false;
      if (logsFilter.exchange.trim()) params.exchange = logsFilter.exchange.trim();
      const res = await adminApi.listReconciliationLogs(params);
      setLogs(res);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      setLogsError(msg);
      toast.error(`${t("reconciliation.toast.logsFailed")}: ${msg}`);
    } finally {
      setLogsLoading(false);
    }
  }, [logsFilter, logsPage, t]);

  useEffect(() => {
    void loadOverview();
  }, [loadOverview]);

  useEffect(() => {
    void loadLogs();
  }, [loadLogs]);

  // ----- 操作 -----
  const handleRunReconciliation = useCallback(async () => {
    setRunLoading(true);
    try {
      const res = await adminApi.runReconciliation({});
      setRunResult(res);
      toast.success(
        `${t("reconciliation.toast.runSuccess")} — ${t("reconciliation.toast.runSuccessDesc", {
          tenants: res.tenants_scanned,
          diffs: res.total_diffs_found,
          sec: res.elapsed_sec.toFixed(2),
        })}`,
      );
      await Promise.all([loadOverview(), loadLogs()]);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      toast.error(`${t("reconciliation.toast.runFailed")}: ${msg}`);
    } finally {
      setRunLoading(false);
    }
  }, [loadLogs, loadOverview, t]);

  const handleResolveSubmit = useCallback(async () => {
    if (!resolveTarget) return;
    setResolveLoading(true);
    try {
      await adminApi.resolveReconciliationLog(resolveTarget.id, resolvePayload);
      toast.success(t("reconciliation.toast.resolveSuccess"));
      setResolveTarget(null);
      setResolvePayload({ resolution: "marked_closed", note: "" });
      await Promise.all([loadOverview(), loadLogs()]);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      toast.error(`${t("reconciliation.toast.resolveFailed")}: ${msg}`);
    } finally {
      setResolveLoading(false);
    }
  }, [loadLogs, loadOverview, resolvePayload, resolveTarget, t]);

  const handleRefreshAll = useCallback(async () => {
    await Promise.all([loadOverview(), loadLogs()]);
  }, [loadLogs, loadOverview]);

  // ----- 派生 -----
  const summary = overview?.summary;
  const items = overview?.items ?? [];
  const logsItems = logs?.items ?? [];
  const logsTotal = logs?.total ?? 0;
  const logsPageMax = Math.max(0, Math.ceil(logsTotal / LOGS_PAGE_SIZE) - 1);

  // 按 connection_status 排序(熔断优先 → 未初始化 → 健康;同状态内差异多的优先)
  const sortedItems = useMemo(() => {
    const order: Record<string, number> = {
      circuit_open: 0,
      not_initialized: 1,
      healthy: 2,
    };
    return [...items].sort((a, b) => {
      const ao = order[a.connection_status] ?? 9;
      const bo = order[b.connection_status] ?? 9;
      if (ao !== bo) return ao - bo;
      return b.unresolved_total - a.unresolved_total;
    });
  }, [items]);

  /** kind 的 i18n 标签(缺失时降级显示原文)。 */
  const kindLabel = (kind: string): string =>
    t.has(`reconciliation.kinds.${kind}`) ? t(`reconciliation.kinds.${kind}`) : kind;

  const accountColumns: ColumnDef<ReconciliationAccountItem>[] = [
    {
      key: "tenant",
      header: t("reconciliation.accountsTable.tenant"),
      render: (item) => (
        <div className="min-w-0">
          <div className="truncate text-sm font-medium text-foreground">
            {item.tenant_name || item.tenant_id.slice(0, 8)}
          </div>
          <div className="truncate font-mono text-[11px] text-muted-foreground">
            {item.api_key_label || item.api_key_id.slice(0, 8)}
          </div>
        </div>
      ),
    },
    {
      key: "exchange",
      header: t("reconciliation.accountsTable.exchange"),
      render: (item) => {
        const href = getExchangeDeepLink(item.exchange, item.is_testnet);
        return (
          <div className="flex items-center gap-1.5">
            <Badge variant="muted" className="uppercase">
              {item.exchange}
            </Badge>
            {href ? (
              <a
                href={href}
                target="_blank"
                rel="noopener noreferrer"
                title={t("reconciliation.actions.viewOnExchange")}
                className="inline-flex items-center text-muted-foreground transition-colors hover:text-foreground"
                onClick={(e) => e.stopPropagation()}
              >
                <ExternalLink className="h-3.5 w-3.5" />
              </a>
            ) : null}
          </div>
        );
      },
    },
    {
      key: "network",
      header: t("reconciliation.accountsTable.network"),
      hideOnMobile: true,
      render: (item) => (
        <Badge variant={item.is_testnet ? "info" : "warning"}>
          {item.is_testnet
            ? t("reconciliation.network.testnet")
            : t("reconciliation.network.mainnet")}
        </Badge>
      ),
    },
    {
      key: "connection",
      header: t("reconciliation.accountsTable.connection"),
      render: (item) => (
        <Badge variant={connectionVariant(item.connection_status)} className="whitespace-nowrap">
          <span
            className={cn(
              "status-dot mr-1.5",
              item.connection_status === "healthy" && "status-dot-pulse bg-success",
              item.connection_status === "circuit_open" && "status-dot-pulse bg-danger",
              item.connection_status === "not_initialized" && "bg-muted-foreground",
            )}
          />
          {item.connection_status === "healthy"
            ? t("reconciliation.connection.healthy")
            : item.connection_status === "circuit_open"
              ? t("reconciliation.connection.circuitOpen")
              : t("reconciliation.connection.notInitialized")}
        </Badge>
      ),
    },
    {
      key: "lastReconciled",
      header: t("reconciliation.accountsTable.lastReconciled"),
      hideOnMobile: true,
      render: (item) => {
        const ps = patrolStatus(item);
        const Icon = ps.icon;
        const colorClass = {
          danger: "text-danger",
          success: "text-success",
          warning: "text-warning",
          muted: "text-muted-foreground",
        }[ps.variant];
        return (
          <div className="flex flex-col gap-0.5">
            <span className={cn("inline-flex items-center gap-1 text-xs font-medium", colorClass)}>
              <Icon className="h-3.5 w-3.5" />
              {t(ps.labelKey)}
            </span>
            {ps.time ? (
              <span
                className="pl-4 text-[11px] text-muted-foreground/70"
                title={ps.fullTime}
              >
                <Clock className="mr-0.5 inline h-2.5 w-2.5" />
                {ps.time}
              </span>
            ) : null}
          </div>
        );
      },
    },
    {
      key: "unresolved",
      header: t("reconciliation.accountsTable.unresolved"),
      align: "right",
      render: (item) => (
        <div className="flex flex-col items-end gap-1">
          {item.unresolved_total > 0 ? (
            <Badge variant="danger">{item.unresolved_total}</Badge>
          ) : (
            <span className="text-muted-foreground">0</span>
          )}
          {item.unresolved_total > 0 ? (
            <div className="mt-0.5 space-x-2 text-[11px] text-muted-foreground">
              {item.unresolved_phantom_position > 0 ? (
                <span title={kindLabel("phantom_position")}>
                  👻 {item.unresolved_phantom_position}
                </span>
              ) : null}
              {item.unresolved_missing_position > 0 ? (
                <span title={kindLabel("missing_position")}>
                  ❓ {item.unresolved_missing_position}
                </span>
              ) : null}
              {item.unresolved_amount_mismatch > 0 ? (
                <span title={kindLabel("amount_mismatch")}>
                  ⚠️ {item.unresolved_amount_mismatch}
                </span>
              ) : null}
            </div>
          ) : null}
        </div>
      ),
    },
  ];

  const logColumns: ColumnDef<AdminReconciliationLogItem>[] = [
    {
      key: "detectedAt",
      header: t("reconciliation.logsTable.detectedAt"),
      render: (log) => (
        <div className="whitespace-nowrap">
          <div className="text-xs text-muted-foreground">{formatTime(log.detected_at)}</div>
          <div className="text-[11px] text-muted-foreground/70">
            {formatRelativeTime(log.detected_at)}
          </div>
        </div>
      ),
    },
    {
      key: "tenant",
      header: t("reconciliation.logsTable.tenant"),
      hideOnMobile: true,
      render: (log) => (
        <span className="text-sm font-medium text-foreground">
          {log.tenant_name || log.tenant_id.slice(0, 8)}
        </span>
      ),
    },
    {
      key: "account",
      header: t("reconciliation.logsTable.account"),
      render: (log) => (
        <div className="flex flex-col gap-1">
          <Badge variant="muted" className="w-fit uppercase">
            {log.exchange}
          </Badge>
          <Badge variant={log.is_testnet ? "info" : "warning"} className="w-fit text-[11px]">
            {log.is_testnet
              ? t("reconciliation.network.testnet")
              : t("reconciliation.network.mainnet")}
          </Badge>
        </div>
      ),
    },
    {
      key: "kind",
      header: t("reconciliation.logsTable.kind"),
      render: (log) => (
        <div>
          <Badge variant={kindVariant(log.kind)} className="whitespace-nowrap">
            {kindLabel(log.kind)}
          </Badge>
          <div className="mt-1 text-[11px] text-muted-foreground">{log.trade_type}</div>
        </div>
      ),
    },
    {
      key: "symbol",
      header: t("reconciliation.logsTable.symbol"),
      render: (log) => (
        <div className="font-mono text-xs">
          {log.symbol}
          <div className="text-[11px] text-muted-foreground">{log.side}</div>
        </div>
      ),
    },
    {
      key: "amounts",
      header: t("reconciliation.logsTable.amounts"),
      align: "right",
      hideOnMobile: true,
      render: (log) => (
        <div className="font-mono text-xs">
          <div>
            <span className="text-muted-foreground">{t("reconciliation.detail.localAmount")}:</span>{" "}
            {log.local_amount ?? "-"}
          </div>
          <div>
            <span className="text-muted-foreground">{t("reconciliation.detail.remoteAmount")}:</span>{" "}
            {log.remote_amount ?? "-"}
          </div>
        </div>
      ),
    },
    {
      key: "status",
      header: t("reconciliation.logsTable.status"),
      render: (log) =>
        log.resolution ? (
          <Badge variant={resolutionVariant(log.resolution)} className="whitespace-nowrap">
            {t.has(`reconciliation.resolutions.${log.resolution}`)
              ? t(`reconciliation.resolutions.${log.resolution}.label`)
              : log.resolution}
          </Badge>
        ) : (
          <Badge variant="danger" className="whitespace-nowrap">
            {t("reconciliation.logsTable.unresolved")}
          </Badge>
        ),
    },
    {
      key: "actions",
      header: t("reconciliation.logsTable.actions"),
      align: "right",
      render: (log) => (
        <div className="flex justify-end gap-1">
          <Button
            variant="ghost"
            size="sm"
            className="h-8 px-2"
            onClick={() => setDetailTarget(log)}
          >
            <Eye className="h-4 w-4" />
          </Button>
          {log.resolution === null ? (
            <Button
              variant="outline"
              size="sm"
              className="h-8"
              onClick={() => {
                setResolveTarget(log);
                setResolvePayload({ resolution: "marked_closed", note: "" });
              }}
            >
              {t("reconciliation.logsTable.resolve")}
            </Button>
          ) : null}
        </div>
      ),
    },
  ];

  return (
    <PageShell
      title={t("reconciliation.title")}
      description={t("reconciliation.description")}
      icon={<GitCompareArrows className="h-5 w-5" />}
      actions={
        <>
          <Button
            variant="outline"
            size="sm"
            onClick={() => void handleRefreshAll()}
            disabled={overviewLoading || logsLoading}
          >
            {overviewLoading || logsLoading ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <RefreshCw className="h-4 w-4" />
            )}
            {t("reconciliation.actions.refresh")}
          </Button>
          <Button size="sm" onClick={() => void handleRunReconciliation()} disabled={runLoading}>
            {runLoading ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <Play className="h-4 w-4" />
            )}
            {t("reconciliation.actions.runNow")}
          </Button>
        </>
      }
    >
      {/* 概览错误 */}
      {overviewError ? (
        <div className="mb-4 flex items-start gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger">
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
          <div className="space-y-1">
            <p className="font-medium">{t("reconciliation.error.overviewLoadFailed")}</p>
            <p className="break-all font-mono text-xs opacity-80">{overviewError}</p>
          </div>
        </div>
      ) : null}

      {/* KPI 指标带 */}
      <KpiStrip
        items={[
          { label: t("reconciliation.stats.totalAccounts"), value: summary?.total_accounts ?? "—" },
          { label: t("reconciliation.stats.healthy"), value: summary?.healthy ?? "—", tone: "up" },
          {
            label: t("reconciliation.stats.circuitOpen"),
            value: summary?.circuit_open ?? "—",
            tone: summary && summary.circuit_open > 0 ? "down" : "neutral",
          },
          { label: t("reconciliation.stats.notInitialized"), value: summary?.not_initialized ?? "—" },
          {
            label: t("reconciliation.stats.unresolvedTotal"),
            value: summary?.unresolved_total ?? "—",
            tone: summary && summary.unresolved_total > 0 ? "down" : "neutral",
          },
        ]}
      />

      {/* 手动对账结果 */}
      {runResult ? (
        <Section
          title={t("reconciliation.runResult.title")}
          subtitle={t("reconciliation.runResult.desc", {
            tenants: runResult.tenants_scanned,
            diffs: runResult.total_diffs_found,
            sec: runResult.elapsed_sec.toFixed(2),
          })}
          icon={<CheckCircle2 className="h-4 w-4" />}
        >
          {runResult.results.length > 0 ? (
            <div className="space-y-2">
              {runResult.results.map((r) => (
                <div key={r.tenant_id} className="flex items-center justify-between gap-3 text-sm">
                  <span className="font-medium text-foreground">
                    {r.tenant_name || r.tenant_id}
                  </span>
                  {r.error ? (
                    <Badge variant="danger">{r.error.slice(0, 80)}</Badge>
                  ) : (
                    <Badge variant={r.diffs_found > 0 ? "warning" : "success"}>
                      {t("reconciliation.runResult.diffsFound", { count: r.diffs_found })}
                    </Badge>
                  )}
                </div>
              ))}
            </div>
          ) : null}
        </Section>
      ) : null}

      <Tabs defaultValue="accounts">
        <TabsList className="grid h-auto w-full grid-cols-2 gap-1 p-1">
          <TabsTrigger value="accounts" className="gap-1.5 px-3 py-1.5 text-xs">
            {t("reconciliation.tabs.accounts")}
          </TabsTrigger>
          <TabsTrigger value="logs" className="gap-1.5 px-3 py-1.5 text-xs">
            {t("reconciliation.tabs.logs")}
            {summary?.unresolved_total ? (
              <Badge variant="danger" className="h-5 px-1.5 text-xs">
                {summary.unresolved_total}
              </Badge>
            ) : null}
          </TabsTrigger>
        </TabsList>

        {/* 账户总览 Tab */}
        <TabsContent value="accounts" className="mt-4">
          <Section
            title={t("reconciliation.accountsTable.title")}
            subtitle={t("reconciliation.accountsTable.desc")}
            icon={<GitCompareArrows className="h-4 w-4" />}
            padded={false}
          >
            <DataTable
              columns={accountColumns}
              rows={sortedItems}
              rowKey={(item) => `${item.tenant_id}-${item.exchange}-${item.is_testnet}-${item.api_key_id}`}
              loading={overviewLoading && !overview}
              emptyTitle={t("reconciliation.accountsTable.empty")}
            />
          </Section>
        </TabsContent>

        {/* 差异日志 Tab */}
        <TabsContent value="logs" className="mt-4 space-y-4">
          {/* 日志过滤栏 */}
          <Section variant="bare" className="mb-0">
            <div className="flex flex-col gap-2 lg:flex-row lg:items-end">
              <div className="space-y-1.5">
                <Label className="text-xs">{t("reconciliation.logsFilter.kind")}</Label>
                <Select
                  value={logsFilter.kind}
                  onValueChange={(v) => {
                    setLogsFilter((p) => ({ ...p, kind: v }));
                    setLogsPage(0);
                  }}
                >
                  <SelectTrigger className="h-9 w-full lg:w-[260px]">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {KIND_VALUES.map((v) => (
                      <SelectItem key={v} value={v}>
                        {t(`reconciliation.kinds.${v}`)}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
              <div className="space-y-1.5">
                <Label className="text-xs">{t("reconciliation.logsFilter.status")}</Label>
                <Select
                  value={logsFilter.unresolved}
                  onValueChange={(v) => {
                    setLogsFilter((p) => ({ ...p, unresolved: v as "all" | "true" | "false" }));
                    setLogsPage(0);
                  }}
                >
                  <SelectTrigger className="h-9 w-full lg:w-[180px]">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="all">{t("reconciliation.logsFilter.all")}</SelectItem>
                    <SelectItem value="true">
                      {t("reconciliation.logsFilter.unresolvedOnly")}
                    </SelectItem>
                    <SelectItem value="false">
                      {t("reconciliation.logsFilter.resolvedOnly")}
                    </SelectItem>
                  </SelectContent>
                </Select>
              </div>
              <div className="min-w-0 flex-1 space-y-1.5">
                <Label className="text-xs">{t("reconciliation.logsFilter.exchange")}</Label>
                <div className="relative">
                  <Search className="absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
                  <Input
                    className="pl-8"
                    placeholder={t("reconciliation.logsFilter.exchangePlaceholder")}
                    value={logsFilter.exchange}
                    onChange={(e) => {
                      setLogsFilter((p) => ({ ...p, exchange: e.target.value }));
                      setLogsPage(0);
                    }}
                  />
                </div>
              </div>
              <Button variant="outline" size="sm" className="h-9" onClick={() => void loadLogs()}>
                {logsLoading ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <Search className="h-4 w-4" />
                )}
                {t("reconciliation.logsFilter.apply")}
              </Button>
            </div>
          </Section>

          {/* 日志错误 */}
          {logsError ? (
            <div className="flex items-start gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
              <div className="space-y-1">
                <p className="font-medium">{t("reconciliation.error.logsLoadFailed")}</p>
                <p className="break-all font-mono text-xs opacity-80">{logsError}</p>
              </div>
            </div>
          ) : null}

          {/* 日志表格 */}
          <Section title={t("reconciliation.tabs.logs")} icon={<AlertTriangle className="h-4 w-4" />} padded={false}>
            <DataTable
              columns={logColumns}
              rows={logsItems}
              rowKey={(log) => log.id}
              loading={logsLoading && !logs}
              emptyTitle={t("reconciliation.logsTable.empty")}
            />
          </Section>

          {/* 分页 */}
          {logsTotal > LOGS_PAGE_SIZE ? (
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="text-sm text-muted-foreground">
                {t("reconciliation.pagination.showing", {
                  from: logsPage * LOGS_PAGE_SIZE + 1,
                  to: Math.min((logsPage + 1) * LOGS_PAGE_SIZE, logsTotal),
                  total: logsTotal,
                })}
              </p>
              <div className="flex items-center gap-2">
                <Button
                  variant="outline"
                  size="sm"
                  disabled={logsPage === 0 || logsLoading}
                  onClick={() => setLogsPage((p) => Math.max(0, p - 1))}
                >
                  {t("reconciliation.pagination.prev")}
                </Button>
                <span className="self-center px-2 font-mono text-sm text-muted-foreground">
                  {logsPage + 1} / {logsPageMax + 1}
                </span>
                <Button
                  variant="outline"
                  size="sm"
                  disabled={logsPage >= logsPageMax || logsLoading}
                  onClick={() => setLogsPage((p) => p + 1)}
                >
                  {t("reconciliation.pagination.next")}
                </Button>
              </div>
            </div>
          ) : null}
        </TabsContent>
      </Tabs>

      {/* 详情对话框 */}
      <Dialog open={detailTarget !== null} onOpenChange={(open) => !open && setDetailTarget(null)}>
        <DialogContent className="max-h-[80vh] max-w-2xl overflow-y-auto">
          <DialogHeader>
            <DialogTitle>{t("reconciliation.detail.title")}</DialogTitle>
            <DialogDescription>
              {detailTarget
                ? `${detailTarget.exchange.toUpperCase()} · ${
                    detailTarget.is_testnet
                      ? t("reconciliation.network.testnet")
                      : t("reconciliation.network.mainnet")
                  } · ${detailTarget.symbol}`
                : ""}
            </DialogDescription>
          </DialogHeader>
          {detailTarget ? (
            <div className="space-y-4">
              <div className="grid grid-cols-1 gap-3 text-sm lg:grid-cols-2">
                <DetailField
                  label={t("reconciliation.detail.kind")}
                  value={
                    <Badge variant={kindVariant(detailTarget.kind)}>
                      {kindLabel(detailTarget.kind)}
                    </Badge>
                  }
                />
                <DetailField
                  label={t("reconciliation.detail.symbol")}
                  value={<span className="font-mono">{detailTarget.symbol}</span>}
                />
                <DetailField
                  label={t("reconciliation.detail.side")}
                  value={detailTarget.side}
                />
                <DetailField
                  label={t("reconciliation.detail.tradeType")}
                  value={detailTarget.trade_type}
                />
                <DetailField
                  label={t("reconciliation.detail.localAmount")}
                  value={<span className="font-mono">{detailTarget.local_amount ?? "-"}</span>}
                />
                <DetailField
                  label={t("reconciliation.detail.remoteAmount")}
                  value={<span className="font-mono">{detailTarget.remote_amount ?? "-"}</span>}
                />
                <DetailField
                  label={t("reconciliation.detail.tenant")}
                  value={detailTarget.tenant_name || detailTarget.tenant_id.slice(0, 8)}
                />
                <DetailField
                  label={t("reconciliation.detail.detectedAt")}
                  value={formatTime(detailTarget.detected_at)}
                />
                {detailTarget.resolved_at ? (
                  <DetailField
                    label={t("reconciliation.detail.resolvedAt")}
                    value={formatTime(detailTarget.resolved_at)}
                  />
                ) : null}
                {detailTarget.resolution ? (
                  <DetailField
                    label={t("reconciliation.detail.resolution")}
                    value={
                      <Badge variant={resolutionVariant(detailTarget.resolution)}>
                        {t.has(`reconciliation.resolutions.${detailTarget.resolution}`)
                          ? t(`reconciliation.resolutions.${detailTarget.resolution}.label`)
                          : detailTarget.resolution}
                      </Badge>
                    }
                  />
                ) : null}
                {detailTarget.trader_id ? (
                  <DetailField
                    label={t("reconciliation.detail.traderId")}
                    value={<span className="font-mono text-xs">{detailTarget.trader_id}</span>}
                  />
                ) : null}
                {detailTarget.position_id ? (
                  <DetailField
                    label={t("reconciliation.detail.positionId")}
                    value={<span className="font-mono text-xs">{detailTarget.position_id}</span>}
                  />
                ) : null}
              </div>
              <div className="space-y-1.5">
                <Label className="text-xs">{t("reconciliation.detail.detail")}</Label>
                <pre className="max-h-60 overflow-y-auto whitespace-pre-wrap break-words rounded-md bg-muted/50 p-3 font-mono text-xs">
                  {detailTarget.detail}
                </pre>
              </div>
            </div>
          ) : null}
        </DialogContent>
      </Dialog>

      {/* 解决对话框 */}
      <Dialog open={resolveTarget !== null} onOpenChange={(open) => !open && setResolveTarget(null)}>
        <DialogContent className="max-w-lg">
          <DialogHeader>
            <DialogTitle>{t("reconciliation.resolve.title")}</DialogTitle>
            <DialogDescription>
              {resolveTarget
                ? `${resolveTarget.exchange.toUpperCase()} · ${resolveTarget.symbol} · ${kindLabel(resolveTarget.kind)}`
                : ""}
            </DialogDescription>
          </DialogHeader>
          {resolveTarget ? (
            <div className="space-y-4">
              <div className="space-y-2">
                <Label>{t("reconciliation.resolve.resolution")}</Label>
                <Select
                  value={resolvePayload.resolution}
                  onValueChange={(v) =>
                    setResolvePayload((p) => ({
                      ...p,
                      resolution: v as ResolveReconciliationLogPayload["resolution"],
                    }))
                  }
                >
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {RESOLUTION_VALUES.map((v) => (
                      <SelectItem key={v} value={v}>
                        {t(`reconciliation.resolutions.${v}.label`)} — {t(`reconciliation.resolutions.${v}.desc`)}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
              <div className="space-y-2">
                <Label>{t("reconciliation.resolve.note")}</Label>
                <Textarea
                  placeholder={t("reconciliation.resolve.notePlaceholder")}
                  value={resolvePayload.note ?? ""}
                  onChange={(e) =>
                    setResolvePayload((p) => ({ ...p, note: e.target.value }))
                  }
                  rows={3}
                />
              </div>
              <div className="space-y-1 rounded-md bg-muted/50 p-3 text-xs text-muted-foreground">
                <div>
                  <span className="font-medium">detail:</span>
                </div>
                <pre className="whitespace-pre-wrap break-words font-mono">
                  {resolveTarget.detail}
                </pre>
              </div>
            </div>
          ) : null}
          <DialogFooter>
            <Button
              variant="outline"
              onClick={() => setResolveTarget(null)}
              disabled={resolveLoading}
            >
              {t("reconciliation.resolve.cancel")}
            </Button>
            <Button onClick={() => void handleResolveSubmit()} disabled={resolveLoading}>
              {resolveLoading ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : null}
              {t("reconciliation.resolve.submit")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </PageShell>
  );
}

/** 详情字段展示(标签 + 值)。 */
function DetailField({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div className="space-y-0.5">
      <p className="text-xs text-muted-foreground">{label}</p>
      <div className="text-sm text-foreground">{value}</div>
    </div>
  );
}
