"use client";

/**
 * AI 交易员列表页 — 设计系统 v2 "Mission Control" 重写版
 *
 * 结构:PageShell → KpiStrip(总数/运行中/总资金/累计盈亏)→ Section + DataTable(交易员列表)
 * 数据逻辑(tradersApi.list + pluginsApi.listStrategies + 启停/对账/删除操作)与旧版一致。
 */

import { useEffect, useState, useCallback, useMemo, type ReactNode } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  Bot,
  Plus,
  RefreshCw,
  Play,
  Square,
  Pause,
  Trash2,
  Loader2,
  AlertCircle,
  Cpu,
  Send,
  RefreshCcwDot,
  Pencil,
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
  type Trader,
  type TraderStatus,
  type StrategyPlugin,
  tradersApi,
  executionApi,
  pluginsApi,
} from "@/lib/api";
import { toast } from "@/components/ui/toast";
import { ManualTradeDialog } from "@/components/traders/manual-trade-dialog";
import { TraderEditDialog } from "@/components/traders/trader-edit-dialog";
import {
  formatNumber,
  formatPnL,
  formatPercent,
  pnlColorClass,
} from "@/lib/format";
import { cn } from "@/lib/utils";
import { useTranslations } from "next-intl";
import {
  PageShell,
  Section,
  KpiStrip,
  DataTable,
  LiveBadge,
  AnimatedNumber,
  type ColumnDef,
} from "@/components/terminal";

export default function TradersPage() {
  const t = useTranslations("tradersPage");
  const router = useRouter();
  const [traders, setTraders] = useState<Trader[]>([]);
  const [strategies, setStrategies] = useState<StrategyPlugin[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [actioningId, setActioningId] = useState<string | null>(null);
  /** 手动下单 Dialog 目标交易员(null=关闭)。 */
  const [tradeTarget, setTradeTarget] = useState<Trader | null>(null);
  /** 编辑 Dialog 目标交易员(null=关闭)。 */
  const [editTarget, setEditTarget] = useState<Trader | null>(null);

  const tradeTypeLabel = (type: string): string => {
    if (type === "spot") return t("tradeType.spot");
    if (type === "futures") return t("tradeType.futures");
    if (type === "options") return t("tradeType.options");
    return type;
  };

  const strategyName = useCallback(
    (id: string) => strategies.find((s) => s.id === id)?.name ?? id,
    [strategies],
  );

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [listR, stratR] = await Promise.allSettled([
        tradersApi.list(),
        pluginsApi.listStrategies(),
      ]);
      const list = listR.status === "fulfilled" ? listR.value : [];
      const strat = stratR.status === "fulfilled" ? stratR.value : [];
      const failures: string[] = [];
      if (listR.status === "rejected") failures.push(t("traderListEndpoint"));
      if (stratR.status === "rejected") failures.push(t("strategyListEndpoint"));
      setTraders(Array.isArray(list) ? list : []);
      setStrategies(Array.isArray(strat) ? strat : []);
      if (failures.length) {
        setError(t("partialFail", { endpoints: failures.join("、") }));
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : t("loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    load();
  }, [load]);

  /* 汇总 KPI(交易员总数 / 运行中 / 总资金 / 累计盈亏) */
  const stats = useMemo(() => {
    const total = traders.length;
    const running = traders.filter((tr) => tr.status === "running").length;
    const capital = traders.reduce((s, tr) => s + (tr.capital_usd ?? 0), 0);
    const pnl = traders.reduce((s, tr) => s + (tr.pnl_usd ?? 0), 0);
    return { total, running, capital, pnl };
  }, [traders]);

  /** 对单个交易员执行操作,并乐观更新状态 + toast 反馈。 */
  async function runAction(
    id: string,
    fn: (id: string) => Promise<Trader | undefined>,
    nextStatus: TraderStatus,
    label: string,
  ) {
    setActioningId(id);
    // 乐观更新状态(如启动中)
    setTraders((prev) =>
      prev.map((tr) => (tr.id === id ? { ...tr, status: nextStatus } : tr)),
    );
    try {
      const updated = await fn(id);
      if (updated) {
        setTraders((prev) =>
          prev.map((tr) => (tr.id === id ? updated : tr)),
        );
      }
      toast.success(t("actionSuccess", { label }));
    } catch (err) {
      const msg = err instanceof Error ? err.message : t("actionFailed", { label });
      setError(msg);
      toast.error(msg);
      // 回滚需要重新加载以获取真实状态
      await load();
    } finally {
      setActioningId(null);
    }
  }

  async function handleStart(tr: Trader) {
    await runAction(tr.id, tradersApi.start, "starting", t("actionStart"));
  }
  async function handleStop(tr: Trader) {
    await runAction(tr.id, tradersApi.stop, "stopped", t("actionStop"));
  }
  async function handlePause(tr: Trader) {
    await runAction(tr.id, tradersApi.pause, "paused", t("actionPause"));
  }
  async function handleResume(tr: Trader) {
    await runAction(tr.id, tradersApi.resume, "starting", t("actionResume"));
  }
  async function handleDelete(tr: Trader) {
    if (!window.confirm(t("confirmDelete", { name: tr.name }))) return;
    setActioningId(tr.id);
    try {
      await tradersApi.remove(tr.id);
      setTraders((prev) => prev.filter((x) => x.id !== tr.id));
      toast.success(t("deletedToast", { name: tr.name }));
    } catch (err) {
      const msg = err instanceof Error ? err.message : t("deleteFailed");
      setError(msg);
      toast.error(msg);
    } finally {
      setActioningId(null);
    }
  }

  /** 手动触发订单对账(断连恢复 / 补单 / 超时撤单)。 */
  async function handleReconcile(tr: Trader) {
    setActioningId(tr.id);
    try {
      const resp = (await executionApi.reconcile(tr.id)) as Record<string, unknown>;
      const checked = Number(resp?.checked ?? 0);
      const updated = Number(resp?.updated ?? 0);
      toast.success(t("reconcileDone", { checked, updated }));
    } catch (err) {
      const msg = err instanceof Error ? err.message : t("reconcileFailed");
      toast.error(msg);
    } finally {
      setActioningId(null);
    }
  }

  /** 交易员表格列定义(声明式,DataTable 渲染)。 */
  const columns = useMemo<ColumnDef<Trader>[]>(
    () => [
      {
        key: "name",
        header: t("table.name"),
        render: (tr) => (
          <div className="flex min-w-0 items-center gap-2">
            <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md bg-primary/10 text-primary">
              <Bot className="h-3.5 w-3.5" />
            </span>
            <div className="min-w-0 flex-1">
              <Link
                href={`/traders/${encodeURIComponent(tr.id)}`}
                onClick={(e) => e.stopPropagation()}
                className="block truncate font-medium text-foreground underline-offset-2 transition-colors hover:text-primary hover:underline"
              >
                {tr.name}
              </Link>
              {tr.testnet && (
                <span className="text-[11px] text-warning">{t("testnetBadge")}</span>
              )}
            </div>
          </div>
        ),
      },
      {
        key: "exchange",
        header: t("table.exchange"),
        render: (tr) => (
          <Badge variant="outline" className="font-normal">
            {tr.exchange}
          </Badge>
        ),
      },
      {
        key: "type",
        header: t("table.type"),
        hideOnMobile: true,
        render: (tr) => (
          <span className="text-xs text-muted-foreground">
            {tradeTypeLabel(tr.trade_type)}
          </span>
        ),
      },
      {
        key: "symbols",
        header: t("table.symbol"),
        hideOnMobile: true,
        render: (tr) => (
          <div className="flex flex-wrap gap-1">
            {tr.symbols.slice(0, 2).map((s) => (
              <Badge
                key={s}
                variant="muted"
                className="font-mono font-normal text-[11px]"
              >
                {s}
              </Badge>
            ))}
            {tr.symbols.length > 2 && (
              <span className="text-[11px] text-muted-foreground">
                +{tr.symbols.length - 2}
              </span>
            )}
          </div>
        ),
      },
      {
        key: "strategy",
        header: t("table.strategy"),
        hideOnMobile: true,
        render: (tr) => (
          <span className="block max-w-[140px] truncate text-xs text-muted-foreground">
            {strategyName(tr.strategy_plugin)}
          </span>
        ),
      },
      {
        key: "aiModel",
        header: t("table.aiModel"),
        hideOnMobile: true,
        render: (tr) => (
          <span className="inline-flex max-w-[140px] items-center gap-1 font-mono text-[11px] text-muted-foreground">
            <Cpu className="h-3 w-3 shrink-0" />
            <span className="truncate">{tr.llm_model}</span>
          </span>
        ),
      },
      {
        key: "status",
        header: t("table.status"),
        render: (tr) => <StatusBadge status={tr.status} />,
      },
      {
        key: "capital",
        header: t("table.capital"),
        align: "right",
        hideOnMobile: true,
        render: (tr) => `$${formatNumber(tr.capital_usd, 0)}`,
      },
      {
        key: "pnl",
        header: t("table.pnl"),
        align: "right",
        render: (tr) => (
          <div className={cn(pnlColorClass(tr.pnl_usd ?? 0))}>
            <div>{formatPnL(tr.pnl_usd ?? 0)}</div>
            <div className="text-[11px]">{formatPercent(tr.pnl_pct ?? 0, 2, true)}</div>
          </div>
        ),
      },
      {
        key: "actions",
        header: t("table.actions"),
        align: "right",
        render: (tr) => (
          <div onClick={(e) => e.stopPropagation()}>
            <TraderActions
              status={tr.status}
              busy={actioningId === tr.id}
              onStart={() => handleStart(tr)}
              onStop={() => handleStop(tr)}
              onPause={() => handlePause(tr)}
              onResume={() => handleResume(tr)}
              onDelete={() => handleDelete(tr)}
              onTrade={() => setTradeTarget(tr)}
              onReconcile={() => handleReconcile(tr)}
              onEdit={() => setEditTarget(tr)}
            />
          </div>
        ),
      },
    ],
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [t, actioningId, strategyName],
  );

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<Bot className="h-5 w-5" />}
      status={
        !loading && traders.length > 0 ? (
          <LiveBadge
            state={stats.running > 0 ? "live" : "offline"}
            label={stats.running > 0 ? "LIVE" : "IDLE"}
          />
        ) : undefined
      }
      actions={
        <>
          <Button variant="outline" size="sm" onClick={load} disabled={loading}>
            <RefreshCw className={cn("h-4 w-4", loading && "animate-spin")} />
            {t("refresh")}
          </Button>
          <Button size="sm" asChild>
            <Link href="/traders/create">
              <Plus className="h-4 w-4" />
              {t("newTrader")}
            </Link>
          </Button>
        </>
      }
    >
      {error && (
        <div className="mb-4 flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger sm:mb-6">
          <AlertCircle className="h-4 w-4 shrink-0" />
          {error}
        </div>
      )}

      {/* 一体式 KPI 指标带(替代散装 MetricCard 网格) */}
      <KpiStrip
        items={[
          {
            label: t("summary.total"),
            value: stats.total,
            hint: t("summary.runningHint", { running: stats.running, total: stats.total }),
          },
          {
            label: t("summary.running"),
            value: stats.running,
            hint: stats.running > 0 ? t("summary.liveHint") : t("summary.idleHint"),
            tone: stats.running > 0 ? "up" : "neutral",
          },
          {
            label: t("summary.capital"),
            value: (
              <AnimatedNumber
                value={stats.capital}
                format={(v) => `$${formatNumber(v, 0)}`}
              />
            ),
          },
          {
            label: t("summary.pnl"),
            value: (
              <AnimatedNumber value={stats.pnl} format={(v) => formatPnL(v)} />
            ),
            tone: stats.pnl >= 0 ? "up" : "down",
          },
        ]}
      />

      {/* 交易员列表(Section + DataTable) */}
      <Section title={t("title")} icon={<Bot className="h-4 w-4" />} padded={false}>
        <DataTable
          columns={columns}
          rows={traders}
          rowKey={(tr) => tr.id}
          loading={loading}
          stickyActions
          emptyTitle={t("emptyTitle")}
          emptyDescription={t("emptyDesc")}
          emptyAction={
            <Button size="sm" asChild>
              <Link href="/traders/create">
                <Plus className="h-4 w-4" />
                {t("newTrader")}
              </Link>
            </Button>
          }
          onRowClick={(tr) => router.push(`/traders/${encodeURIComponent(tr.id)}`)}
        />
      </Section>

      {/* 手动下单 Dialog(受控由 tradeTarget) */}
      {tradeTarget && (
        <ManualTradeDialog
          trader={tradeTarget}
          open={!!tradeTarget}
          onOpenChange={(o) => !o && setTradeTarget(null)}
          onSuccess={load}
        />
      )}

      {/* 编辑交易员 Dialog(受控由 editTarget) */}
      {editTarget && (
        <TraderEditDialog
          trader={editTarget}
          open={!!editTarget}
          onOpenChange={(o) => !o && setEditTarget(null)}
          onSuccess={load}
        />
      )}
    </PageShell>
  );
}

/** 根据状态渲染操作按钮。 */
function TraderActions({
  status,
  busy,
  onStart,
  onStop,
  onPause,
  onResume,
  onDelete,
  onTrade,
  onReconcile,
  onEdit,
}: {
  status: TraderStatus;
  busy: boolean;
  onStart: () => void;
  onStop: () => void;
  onPause: () => void;
  onResume: () => void;
  onDelete: () => void;
  onTrade: () => void;
  onReconcile: () => void;
  onEdit: () => void;
}) {
  const t = useTranslations("tradersPage");
  const btn = (
    label: string,
    icon: ReactNode,
    onClick: () => void,
    opts: { variant?: "ghost" | "outline"; tone?: string; disabled?: boolean } = {},
  ) => (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button
          variant={opts.variant ?? "ghost"}
          size="icon-sm"
          disabled={busy || opts.disabled}
          onClick={onClick}
          aria-label={label}
          className={opts.tone}
        >
          {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : icon}
        </Button>
      </TooltipTrigger>
      <TooltipContent>{label}</TooltipContent>
    </Tooltip>
  );

  return (
    <TooltipProvider delayDuration={200}>
      <div className="flex items-center justify-end gap-0.5">
        {/* 启动 / 恢复 */}
        {(status === "stopped" || status === "error") &&
          btn(t("actionStartLabel"), <Play className="h-4 w-4" />, onStart, {
            tone: "text-success hover:text-success",
          })}
        {status === "paused" &&
          btn(t("actionResumeLabel"), <Play className="h-4 w-4" />, onResume, {
            tone: "text-success hover:text-success",
          })}

        {/* 暂停 */}
        {status === "running" &&
          btn(t("actionPauseLabel"), <Pause className="h-4 w-4" />, onPause)}

        {/* 停止 */}
        {(status === "running" || status === "paused" || status === "starting") &&
          btn(t("actionStopLabel"), <Square className="h-4 w-4" />, onStop, {
            tone: "text-warning hover:text-warning",
          })}

        {/* 启动中:仅显示禁用态 */}
        {status === "starting" &&
          btn(t("actionStartingLabel"), <Loader2 className="h-4 w-4 animate-spin" />, () => {}, {
            disabled: true,
          })}

        {/* 手动下单(testnet-trade 全链路验证) */}
        {btn(t("actionManualTrade"), <Send className="h-4 w-4" />, onTrade, {
          tone: "text-primary hover:text-primary/80",
        })}

        {/* 编辑配置(solo-016 S-2) */}
        {btn(t("actionEdit"), <Pencil className="h-4 w-4" />, onEdit, {
          tone: "text-muted-foreground hover:text-primary",
        })}

        {/* 订单对账(断连恢复 / 补单) */}
        {btn(t("actionReconcile"), <RefreshCcwDot className="h-4 w-4" />, onReconcile, {
          tone: "text-muted-foreground hover:text-foreground",
        })}

        {/* 删除 */}
        {btn(t("actionDelete"), <Trash2 className="h-4 w-4" />, onDelete, {
          tone: "text-muted-foreground hover:text-danger",
        })}
      </div>
    </TooltipProvider>
  );
}
