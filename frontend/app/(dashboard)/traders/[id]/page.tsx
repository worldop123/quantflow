"use client";

/**
 * 交易员详情页 — 设计系统 v2 "Mission Control" 重写版
 *
 * 结构:PageShell → Section 运行控制 → Section 基础信息(定义列表)→
 *       Section 运行状态 → Section 当前持仓(DataTable)→ Section 最近订单(DataTable)
 * 数据逻辑(tradersApi.get + executionApi.{status,listOrders,reconcile} +
 * positionsApi.getAll 按 trader_id 过滤 + 30s 轮询)与旧版一致。
 */

import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useTranslations } from "next-intl";
import {
  ChevronLeft,
  RefreshCw,
  AlertCircle,
  Play,
  Square,
  Pause,
  PlayCircle,
  Pencil,
  Activity,
  Cpu,
  Coins,
  Wallet,
  TrendingUp,
  TrendingDown,
  Clock,
  ListOrdered,
  RefreshCcwDot,
  Bot,
} from "lucide-react";

import { StatusBadge } from "@/components/dashboard/status-badge";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import {
  tradersApi,
  executionApi,
  positionsApi,
  type Trader,
  type TraderStatus,
  type ExecutionOrder,
  type AggregatedPositionItem,
} from "@/lib/api";
import { toast } from "@/components/ui/toast";
import { TraderEditDialog } from "@/components/traders/trader-edit-dialog";
import {
  formatNumber,
  formatPnL,
  formatPercent,
  formatPrice,
  formatDateTime,
} from "@/lib/format";
import { cn } from "@/lib/utils";
import {
  PageShell,
  Section,
  KpiStrip,
  DataTable,
  EmptyState,
  LiveBadge,
  Price,
  AnimatedNumber,
  type ColumnDef,
} from "@/components/terminal";

/* ----------------------------- 页面 ----------------------------- */

export default function TraderDetailPage() {
  const params = useParams<{ id: string }>();
  const traderId = params?.id ?? "";
  const t = useTranslations("traderDetailPage");
  const tc = useTranslations("common");

  const [trader, setTrader] = useState<Trader | null>(null);
  const [orders, setOrders] = useState<ExecutionOrder[]>([]);
  // S-2:持仓改用 aggregator 真实交易所数据(替代 executionApi.listPositions 本地 DB)
  // 避免显示本地残留的 phantom 持仓(交易所已平仓但本地未清理)
  const [positions, setPositions] = useState<AggregatedPositionItem[]>([]);
  const [positionsMeta, setPositionsMeta] = useState<{
    timestamp: string;
    cached: boolean;
  } | null>(null);
  const [refreshingPositions, setRefreshingPositions] = useState(false);
  const [runtime, setRuntime] = useState<Record<string, unknown>>({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [actioning, setActioning] = useState(false);
  const [editOpen, setEditOpen] = useState(false);

  const load = useCallback(async () => {
    if (!traderId) return;
    setLoading(true);
    setError(null);
    try {
      // S-2:持仓改用 positionsApi(aggregator 真实交易所 API),按 trader_id 过滤
      // 替代 executionApi.listPositions(本地 Position 表,可能残留 phantom)
      const [tR, oR, pR, sR] = await Promise.allSettled([
        tradersApi.get(traderId),
        executionApi.listOrders(traderId),
        positionsApi.getAll({ trader_id: traderId }),
        executionApi.status(traderId),
      ]);
      if (tR.status === "fulfilled") setTrader(tR.value);
      else setError(tR.reason?.message ?? t("loadTraderFailed"));
      if (oR.status === "fulfilled") setOrders(oR.value ?? []);
      if (pR.status === "fulfilled") {
        setPositions(pR.value.positions ?? []);
        setPositionsMeta({
          timestamp: pR.value.timestamp,
          cached: pR.value.cached,
        });
      }
      if (sR.status === "fulfilled") setRuntime(sR.value ?? {});
    } finally {
      setLoading(false);
    }
  }, [traderId, t]);

  // S-2:强制刷新持仓(跳过 Redis 15s 缓存,直接拉交易所真实 API)
  async function refreshPositions() {
    if (!traderId) return;
    setRefreshingPositions(true);
    try {
      const resp = await positionsApi.getAll({
        trader_id: traderId,
        refresh: true,
      });
      setPositions(resp.positions ?? []);
      setPositionsMeta({ timestamp: resp.timestamp, cached: resp.cached });
      toast.success(t("positionsRefreshed"));
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("positionsRefreshFailed"));
    } finally {
      setRefreshingPositions(false);
    }
  }

  useEffect(() => {
    load();
    // 30s 自动刷新运行态(轻量)
    const timer = setInterval(load, 30000);
    return () => clearInterval(timer);
  }, [load]);

  async function runAction(
    fn: (id: string) => Promise<Trader | undefined>,
    nextStatus: TraderStatus,
    label: string,
  ) {
    setActioning(true);
    try {
      const updated = await fn(traderId);
      if (updated) {
        setTrader((prev) => (prev ? { ...prev, ...updated } : updated));
      } else {
        // 重新拉取完整数据
        await load();
      }
      toast.success(t("actionSuccess", { label }));
    } catch (err) {
      const msg = err instanceof Error ? err.message : t("actionFailed", { label });
      toast.error(msg);
    } finally {
      setActioning(false);
    }
  }

  async function handleReconcile() {
    setActioning(true);
    try {
      const resp = (await executionApi.reconcile(traderId)) as Record<
        string,
        unknown
      >;
      const checked = Number(resp?.checked ?? 0);
      const updated = Number(resp?.updated ?? 0);
      toast.success(t("reconcileDone", { checked, updated }));
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("reconcileFailed"));
    } finally {
      setActioning(false);
    }
  }

  /* -------------------- 派生数据 -------------------- */

  const tradeTypeLabel = useMemo(() => {
    if (!trader) return "";
    if (trader.trade_type === "spot") return t("tradeTypeSpot");
    if (trader.trade_type === "futures") return t("tradeTypeFutures");
    if (trader.trade_type === "options") return t("tradeTypeOptions");
    return trader.trade_type;
  }, [trader, t]);

  const riskLabel = useMemo(() => {
    if (!trader) return "";
    if (trader.risk_level === "low") return t("riskLow");
    if (trader.risk_level === "medium") return t("riskMedium");
    if (trader.risk_level === "high") return t("riskHigh");
    if (trader.risk_level === "aggressive") return t("riskAggressive");
    return trader.risk_level;
  }, [trader, t]);

  const restarts = Number(runtime?.restarts ?? 0);
  const lastError = String(runtime?.last_error ?? "");
  const lastRunAt = String(runtime?.last_run_at ?? runtime?.updated_at ?? "");
  const aiModel = trader
    ? (trader.decision_model ?? trader.llm_model ?? t("noDecisionModel"))
    : "";

  /** 基础信息定义列表项。 */
  const infoItems = useMemo(() => {
    if (!trader) return [];
    const items: Array<{ key: string; label: string; node: ReactNode }> = [
      {
        key: "exchange",
        label: t("exchange"),
        node: (
          <span className="flex items-center gap-1.5">
            <Badge variant="outline" className="font-mono font-normal">
              {trader.exchange}
            </Badge>
            {trader.testnet && (
              <Badge variant="warning" className="text-[10px]">
                TESTNET
              </Badge>
            )}
          </span>
        ),
      },
      {
        key: "tradeType",
        label: t("tradeType"),
        node: tradeTypeLabel,
      },
      {
        key: "symbols",
        label: t("symbols"),
        node: (
          <span className="flex flex-wrap gap-1">
            {trader.symbols.slice(0, 3).map((s) => (
              <Badge key={s} variant="muted" className="font-mono font-normal text-[11px]">
                {s}
              </Badge>
            ))}
            {trader.symbols.length > 3 && (
              <span className="text-[11px] text-muted-foreground">
                +{trader.symbols.length - 3}
              </span>
            )}
          </span>
        ),
      },
      {
        key: "strategy",
        label: t("strategy"),
        node: (
          <span className="inline-flex items-center gap-1 font-mono text-xs">
            <Cpu className="h-3 w-3 shrink-0 text-muted-foreground" />
            {trader.strategy_plugin}
          </span>
        ),
      },
      {
        key: "aiModel",
        label: t("aiModel"),
        node: <span className="font-mono text-xs">{aiModel}</span>,
      },
    ];
    if (trader.analysis_model) {
      items.push({
        key: "analysisModel",
        label: t("analysisModel"),
        node: <span className="font-mono text-xs">{trader.analysis_model}</span>,
      });
    }
    if (trader.evolution_model) {
      items.push({
        key: "evolutionModel",
        label: t("evolutionModel"),
        node: <span className="font-mono text-xs">{trader.evolution_model}</span>,
      });
    }
    items.push({
      key: "risk",
      label: t("riskLevel"),
      node: (
        <Badge
          variant={
            trader.risk_level === "aggressive" || trader.risk_level === "high"
              ? "danger"
              : trader.risk_level === "medium"
                ? "warning"
                : "success"
          }
          className="font-normal"
        >
          {riskLabel}
        </Badge>
      ),
    });
    if (trader.take_profit_pct != null) {
      items.push({
        key: "tpPct",
        label: t("takeProfitPct"),
        node: (
          <span className="inline-flex items-center gap-1 font-mono tabular-nums text-success">
            <TrendingUp className="h-3 w-3" />+{trader.take_profit_pct}%
          </span>
        ),
      });
    }
    if (trader.stop_loss_pct != null) {
      items.push({
        key: "slPct",
        label: t("stopLossPct"),
        node: (
          <span className="inline-flex items-center gap-1 font-mono tabular-nums text-danger">
            <TrendingDown className="h-3 w-3" />-{trader.stop_loss_pct}%
          </span>
        ),
      });
    }
    if (trader.api_key_label) {
      items.push({
        key: "apiKey",
        label: t("apiKey"),
        node: <span className="text-xs">{trader.api_key_label}</span>,
      });
    }
    if (trader.created_at) {
      items.push({
        key: "createdAt",
        label: t("createdAt"),
        node: (
          <span className="inline-flex items-center gap-1 font-mono text-xs">
            <Clock className="h-3 w-3 shrink-0 text-muted-foreground" />
            {formatDateTime(trader.created_at)}
          </span>
        ),
      });
    }
    return items;
  }, [trader, tradeTypeLabel, riskLabel, aiModel, t]);

  /** 持仓表列。 */
  const positionColumns = useMemo<ColumnDef<AggregatedPositionItem>[]>(
    () => [
      {
        key: "exchange",
        header: t("colExchange"),
        render: (p) => (
          <span className="flex flex-col gap-0.5">
            <Badge variant="outline" className="w-fit font-mono text-[11px] font-normal">
              {p.exchange}
            </Badge>
            <Badge
              variant={p.is_testnet ? "warning" : "muted"}
              className="w-fit text-[11px] font-normal"
            >
              {p.is_testnet ? "TESTNET" : "MAINNET"}
            </Badge>
          </span>
        ),
      },
      {
        key: "symbol",
        header: t("colSymbol"),
        render: (p) => <span className="font-mono text-xs">{p.symbol}</span>,
      },
      {
        key: "side",
        header: t("colSide"),
        render: (p) => (
          <Badge
            variant={p.side === "long" || p.side === "buy" ? "success" : "danger"}
            className="font-normal"
          >
            {p.side}
          </Badge>
        ),
      },
      {
        key: "amount",
        header: t("colAmount"),
        align: "right",
        render: (p) => formatNumber(p.amount, 6),
      },
      {
        key: "entry",
        header: t("colEntryPrice"),
        align: "right",
        hideOnMobile: true,
        render: (p) => (p.entry_price != null ? formatPrice(p.entry_price) : "—"),
      },
      {
        key: "current",
        header: t("colCurrentPrice"),
        align: "right",
        render: (p) => (
          <Price
            value={p.current_price ?? null}
            format={formatPrice}
            arrow={false}
            tone="neutral"
          />
        ),
      },
      {
        key: "pnl",
        header: t("colUnrealizedPnl"),
        align: "right",
        render: (p) => {
          const v = p.unrealized_pnl ?? 0;
          return (
            <span
              className={cn(
                "font-mono tabular-nums",
                v >= 0 ? "text-success" : "text-danger",
              )}
            >
              {formatPnL(v)}
            </span>
          );
        },
      },
      {
        key: "source",
        header: t("colSource"),
        hideOnMobile: true,
        render: (p) => (
          <Badge
            variant={p.source === "exchange" ? "success" : "muted"}
            className="font-normal text-[11px]"
          >
            {p.source === "exchange" ? t("sourceLive") : t("sourceLocal")}
          </Badge>
        ),
      },
    ],
    [t],
  );

  /** 订单表列。 */
  const orderColumns = useMemo<ColumnDef<ExecutionOrder>[]>(
    () => [
      {
        key: "time",
        header: t("colTime"),
        render: (o) => (
          <span className="whitespace-nowrap font-mono text-[11px] text-muted-foreground">
            {formatDateTime(o.created_at)}
          </span>
        ),
      },
      {
        key: "symbol",
        header: t("colSymbol"),
        render: (o) => <span className="font-mono text-xs">{o.symbol}</span>,
      },
      {
        key: "side",
        header: t("colSide"),
        render: (o) => (
          <Badge
            variant={o.side === "buy" ? "success" : "danger"}
            className="font-normal"
          >
            {o.side}
          </Badge>
        ),
      },
      {
        key: "type",
        header: t("colType"),
        hideOnMobile: true,
        render: (o) => (
          <span className="text-xs text-muted-foreground">{o.order_type}</span>
        ),
      },
      {
        key: "amount",
        header: t("colAmount"),
        align: "right",
        render: (o) => formatNumber(Number(o.amount), 6),
      },
      {
        key: "price",
        header: t("colPrice"),
        align: "right",
        render: (o) =>
          o.price ? formatPrice(Number(o.price)) : t("marketPrice"),
      },
      {
        key: "filled",
        header: t("colFilled"),
        align: "right",
        hideOnMobile: true,
        render: (o) => formatNumber(Number(o.filled_amount), 6),
      },
      {
        key: "status",
        header: t("colStatus"),
        render: (o) => (
          <Badge
            variant={
              o.status === "filled"
                ? "success"
                : o.status === "canceled" || o.status === "rejected"
                  ? "danger"
                  : o.status === "open" || o.status === "pending"
                    ? "info"
                    : "muted"
            }
            className="font-normal text-[11px]"
          >
            {o.status}
          </Badge>
        ),
      },
    ],
    [t],
  );

  /* -------------------- 加载 / 错误态 -------------------- */

  if (loading && !trader) {
    return (
      <PageShell title={t("title")} icon={<Bot className="h-5 w-5" />}>
        <div className="space-y-4">
          <div className="skeleton-shimmer h-[74px] rounded-lg" />
          <div className="skeleton-shimmer h-40 rounded-lg" />
          <div className="skeleton-shimmer h-64 rounded-lg" />
        </div>
      </PageShell>
    );
  }

  if (error && !trader) {
    return (
      <PageShell
        title={t("title")}
        description={t("loadFailedTitle")}
        icon={<Bot className="h-5 w-5" />}
        actions={
          <Button variant="outline" size="sm" asChild>
            <Link href="/traders">
              <ChevronLeft className="h-4 w-4" />
              {t("backToList")}
            </Link>
          </Button>
        }
      >
        <Section variant="panel" padded={false}>
          <EmptyState
            icon={<AlertCircle className="h-5 w-5" />}
            title={error}
            action={
              <Button variant="outline" size="sm" asChild>
                <Link href="/traders">
                  <ChevronLeft className="h-4 w-4" />
                  {t("backToList")}
                </Link>
              </Button>
            }
          />
        </Section>
      </PageShell>
    );
  }

  if (!trader) return null;

  return (
    <PageShell
      title={trader.name}
      description={`${t("title")} · ${trader.exchange} · ${tradeTypeLabel}`}
      icon={<Bot className="h-5 w-5" />}
      status={<LiveBadge state={trader.status === "running" ? "live" : "offline"} label={trader.status} />}
      actions={
        <>
          <Button variant="outline" size="sm" onClick={load} disabled={loading}>
            <RefreshCw className={cn("h-4 w-4", loading && "animate-spin")} />
            {tc("refresh")}
          </Button>
          <Button variant="outline" size="sm" asChild>
            <Link href="/traders">
              <ChevronLeft className="h-4 w-4" />
              {t("backToList")}
            </Link>
          </Button>
        </>
      }
    >
      {error && (
        <div className="mb-4 flex items-center gap-2 rounded-md border border-warning/30 bg-warning/10 px-3 py-2 text-sm text-warning sm:mb-6">
          <AlertCircle className="h-4 w-4 shrink-0" />
          {error}
          {t("partialData")}
        </div>
      )}

      {/* 资金 / 盈亏 / 重启 / 持仓 一体式指标带 */}
      <KpiStrip
        items={[
          {
            label: t("capital"),
            value: (
              <AnimatedNumber
                value={trader.capital_usd ?? 0}
                format={(v) => `$${formatNumber(v, 0)}`}
              />
            ),
          },
          {
            label: t("totalPnl"),
            value: (
              <AnimatedNumber value={trader.pnl_usd ?? 0} format={(v) => formatPnL(v)} />
            ),
            hint: formatPercent(trader.pnl_pct ?? 0, 2, true),
            tone: (trader.pnl_usd ?? 0) >= 0 ? "up" : "down",
          },
          {
            label: t("restarts"),
            value: restarts,
          },
          {
            label: t("positionsCount"),
            value: positions.length,
            hint: positionsMeta?.cached ? t("cachedBadge") : t("liveBadge"),
          },
        ]}
      />

      {/* 运行控制 */}
      <Section title={t("controlTitle")} icon={<Activity className="h-4 w-4" />}>
        <div className="flex flex-wrap items-center gap-2">
          <StatusBadge status={trader.status} />
          <span className="text-xs text-muted-foreground">
            ID: <span className="font-mono">{trader.id.slice(0, 8)}…</span>
          </span>
          <div className="ml-auto flex flex-wrap items-center gap-1.5">
            <TooltipProvider delayDuration={200}>
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={actioning || trader.status === "running"}
                    onClick={() => runAction(tradersApi.start, "starting", t("start"))}
                  >
                    <Play className="h-3.5 w-3.5" />
                    {t("start")}
                  </Button>
                </TooltipTrigger>
                <TooltipContent>{t("startTooltip")}</TooltipContent>
              </Tooltip>
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={actioning || trader.status === "paused"}
                    onClick={() => runAction(tradersApi.pause, "paused", t("pause"))}
                  >
                    <Pause className="h-3.5 w-3.5" />
                    {t("pause")}
                  </Button>
                </TooltipTrigger>
                <TooltipContent>{t("pauseTooltip")}</TooltipContent>
              </Tooltip>
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={actioning || trader.status !== "paused"}
                    onClick={() => runAction(tradersApi.resume, "starting", t("resume"))}
                  >
                    <PlayCircle className="h-3.5 w-3.5" />
                    {t("resume")}
                  </Button>
                </TooltipTrigger>
                <TooltipContent>{t("resumeTooltip")}</TooltipContent>
              </Tooltip>
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={actioning || trader.status === "stopped"}
                    onClick={() => runAction(tradersApi.stop, "stopped", t("stop"))}
                  >
                    <Square className="h-3.5 w-3.5" />
                    {t("stop")}
                  </Button>
                </TooltipTrigger>
                <TooltipContent>{t("stopTooltip")}</TooltipContent>
              </Tooltip>
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={actioning}
                    onClick={handleReconcile}
                  >
                    <RefreshCcwDot className="h-3.5 w-3.5" />
                    {t("reconcile")}
                  </Button>
                </TooltipTrigger>
                <TooltipContent>{t("reconcileTooltip")}</TooltipContent>
              </Tooltip>
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={actioning}
                    onClick={() => setEditOpen(true)}
                  >
                    <Pencil className="h-3.5 w-3.5" />
                    {t("edit")}
                  </Button>
                </TooltipTrigger>
                <TooltipContent>{t("editTooltip")}</TooltipContent>
              </Tooltip>
            </TooltipProvider>
          </div>
        </div>
      </Section>

      {/* 基础信息(定义列表网格,非卡片堆叠) */}
      <Section title={t("basicTitle")} subtitle={t("basicDesc")} icon={<Coins className="h-4 w-4" />}>
        <dl className="grid grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-3 lg:grid-cols-4">
          {infoItems.map((item) => (
            <div key={item.key} className="min-w-0">
              <dt className="text-xs text-muted-foreground">{item.label}</dt>
              <dd className="mt-1 truncate text-sm text-foreground">{item.node}</dd>
            </div>
          ))}
        </dl>
      </Section>

      {/* 运行状态 */}
      <Section title={t("runtimeTitle")} subtitle={t("runtimeDesc")} icon={<Activity className="h-4 w-4" />}>
        <dl className="grid grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-4">
          <div className="min-w-0">
            <dt className="text-xs text-muted-foreground">{t("currentStatus")}</dt>
            <dd className="mt-1">
              <StatusBadge status={trader.status} />
            </dd>
          </div>
          <div className="min-w-0">
            <dt className="text-xs text-muted-foreground">{t("restarts")}</dt>
            <dd className="mt-1 font-mono text-sm tabular-nums">{restarts}</dd>
          </div>
          <div className="min-w-0">
            <dt className="text-xs text-muted-foreground">{t("lastHeartbeat")}</dt>
            <dd className="mt-1 truncate font-mono text-xs">
              {lastRunAt ? formatDateTime(lastRunAt) : "—"}
            </dd>
          </div>
          <div className="min-w-0">
            <dt className="text-xs text-muted-foreground">{t("workerState")}</dt>
            <dd className="mt-1 truncate text-sm">
              {String(runtime?.worker_state ?? "—")}
            </dd>
          </div>
        </dl>
        {lastError && (
          <div className="mt-3 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-xs text-danger">
            <div className="font-semibold">{t("lastError")}</div>
            <pre className="mt-1 whitespace-pre-wrap break-all font-mono">
              {lastError}
            </pre>
          </div>
        )}
      </Section>

      {/* 当前持仓(S-2:aggregator 真实交易所数据,避免 phantom) */}
      <Section
        title={t("positionsTitle")}
        subtitle={
          positionsMeta?.timestamp
            ? t("lastSync", { time: formatDateTime(positionsMeta.timestamp) })
            : t("positionsDesc")
        }
        icon={<Wallet className="h-4 w-4" />}
        padded={false}
        actions={
          <div className="flex items-center gap-2">
            {positionsMeta && (
              <Badge
                variant={positionsMeta.cached ? "muted" : "success"}
                className="text-[11px] font-normal"
              >
                {positionsMeta.cached ? t("cachedBadge") : t("liveBadge")}
              </Badge>
            )}
            <Button
              variant="ghost"
              size="sm"
              onClick={refreshPositions}
              disabled={refreshingPositions}
              className="h-7 gap-1 text-xs"
            >
              <RefreshCw className={cn("h-3 w-3", refreshingPositions && "animate-spin")} />
              {t("forceRefresh")}
            </Button>
          </div>
        }
      >
        <DataTable
          columns={positionColumns}
          rows={positions}
          rowKey={(p, idx) => p.position_id ?? `${p.exchange}-${p.symbol}-${idx}`}
          emptyTitle={t("positionsEmpty")}
        />
      </Section>

      {/* 最近订单 */}
      <Section
        title={t("ordersTitle")}
        subtitle={t("ordersDesc")}
        icon={<ListOrdered className="h-4 w-4" />}
        padded={false}
        actions={
          <Badge variant="outline" className="shrink-0 text-[11px]">
            {orders.length}
          </Badge>
        }
      >
        <DataTable
          columns={orderColumns}
          rows={orders.slice(0, 50)}
          rowKey={(o) => o.id}
          emptyTitle={t("ordersEmpty")}
        />
      </Section>

      {/* 编辑 Dialog */}
      {trader && (
        <TraderEditDialog
          trader={trader}
          open={editOpen}
          onOpenChange={setEditOpen}
          onSuccess={load}
        />
      )}
    </PageShell>
  );
}
