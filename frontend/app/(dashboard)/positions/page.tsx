"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import {
  Wallet,
  RefreshCw,
  AlertCircle,
  AlertTriangle,
  Shield,
  ShieldCheck,
  XCircle,
  Eye,
  Activity,
  PieChart as PieChartIcon,
  Layers,
  Loader2,
} from "lucide-react";

import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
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
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  positionsApi,
  executionApi,
  protectionApi,
  type AggregatedPositionItem,
  type PositionsResponse,
} from "@/lib/api";
import { toast } from "@/components/ui/toast";
import { getCurrentUser } from "@/lib/auth";
import { getWSClient, WS_URL, type WSMessage } from "@/lib/ws";
import { formatNumber, formatPrice, formatPnL } from "@/lib/format";
import { cn } from "@/lib/utils";
import { LineChart, PieChart } from "@/components/charts/mini-charts";
import { useTranslations } from "next-intl";
import {
  PageShell,
  Section,
  KpiStrip,
  DataTable,
  LiveBadge,
  Price,
  Sparkline,
  type ColumnDef,
} from "@/components/terminal";

/** 盈亏曲线采样点。 */
type PnlPoint = { time: string; total: number; unrealized: number };

/** 告警原因(待调用方翻译)。 */
type AlertReason = {
  key: string;
  params?: Record<string, unknown>;
};

/** 计算单条持仓的告警等级。返回原因 key 由调用方用 t() 翻译。 */
function classifyAlert(p: AggregatedPositionItem): {
  level: "danger" | "warning" | "ok";
  reasons: AlertReason[];
} {
  const reasons: AlertReason[] = [];
  let level: "danger" | "warning" | "ok" = "ok";

  // 1. 亏损阈值:未实现亏损超过保证金的 30%
  const pnl = p.unrealized_pnl ?? 0;
  const margin = p.margin ?? 0;
  if (margin > 0 && pnl < 0 && Math.abs(pnl) / margin > 0.3) {
    level = "danger";
    reasons.push({
      key: "alert.lossRatio",
      params: { ratio: ((Math.abs(pnl) / margin) * 100).toFixed(1) },
    });
  } else if (margin > 0 && pnl < 0 && Math.abs(pnl) / margin > 0.15) {
    level = "warning";
    reasons.push({
      key: "alert.lossRatio",
      params: { ratio: ((Math.abs(pnl) / margin) * 100).toFixed(1) },
    });
  }

  // 2. 临近强平:当前价距离强平价小于 5%
  const cur = p.current_price ?? 0;
  const liq = p.liquidation_price ?? 0;
  if (cur > 0 && liq > 0) {
    const dist = Math.abs(cur - liq) / cur;
    if (dist < 0.05) {
      level = "danger";
      reasons.push({
        key: "alert.liquidationDistance",
        params: { distance: (dist * 100).toFixed(1) },
      });
    } else if (dist < 0.1) {
      if (level !== "danger") level = "warning";
      reasons.push({
        key: "alert.liquidationDistance",
        params: { distance: (dist * 100).toFixed(1) },
      });
    }
  }

  // 3. 高杠杆
  const lev = p.leverage ?? 0;
  if (lev >= 20) {
    if (level !== "danger") level = "warning";
    reasons.push({ key: "alert.leverage", params: { lev } });
  }

  return { level, reasons };
}

export default function PositionsPage() {
  const t = useTranslations("positionsPage");
  const tc = useTranslations("common");
  const sideLabel = (side: string): string => {
    switch (side) {
      case "long":
      case "buy":
        return t("side.long");
      case "short":
      case "sell":
        return t("side.short");
      default:
        return side;
    }
  };
  const [data, setData] = useState<PositionsResponse | null>(null);
  const [positions, setPositions] = useState<AggregatedPositionItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [tenantId, setTenantId] = useState<string | null>(null);
  const [filterExchange, setFilterExchange] = useState<string>("all");
  const [filterSymbol, setFilterSymbol] = useState<string>("all");
  /** 实时盈亏曲线(由 WebSocket 推送累积)。 */
  const [pnlHistory, setPnlHistory] = useState<PnlPoint[]>([]);
  const [lastUpdate, setLastUpdate] = useState<string | null>(null);
  /** 正在平仓的持仓 ID(null 表示无)。 */
  const [closingId, setClosingId] = useState<string | null>(null);
  /** 止盈止损修改弹窗(solo-006 续)。 */
  const [protectionDialog, setProtectionDialog] = useState<{
    open: boolean;
    position: AggregatedPositionItem | null;
    stopLoss: string;
    takeProfit: string;
    mode: string | null;
    loading: boolean;
    saving: boolean;
  }>({
    open: false,
    position: null,
    stopLoss: "",
    takeProfit: "",
    mode: null,
    loading: false,
    saving: false,
  });

  const historyRef = useRef<PnlPoint[]>([]);
  /** WebSocket 批量更新缓冲:高频推送时合并为单次渲染。 */
  const pendingPositionsRef = useRef<Map<string, AggregatedPositionItem>>(
    new Map(),
  );
  const pendingPnlRef = useRef<PnlPoint | null>(null);
  const rafRef = useRef<number | null>(null);
  /** 首次加载标记:仅首次显示骨架屏,轮询静默刷新。 */
  const initialLoadedRef = useRef(false);

  const load = useCallback(async () => {
    // solo-20260728-001:仅首次加载显示骨架屏;5s 轮询静默刷新,
    // 避免表格每 5 秒闪一次骨架(数据其实没变,视觉抖动)。
    if (!initialLoadedRef.current) setLoading(true);
    setError(null);
    try {
      const user = await getCurrentUser();
      if (user?.tenant_id) setTenantId(user.tenant_id);
      const resp = await positionsApi.getAll({ refresh: true });
      setData(resp);
      setPositions(resp.positions ?? []);
      setLastUpdate(new Date().toISOString());
      initialLoadedRef.current = true;
    } catch (err) {
      // solo-20260728-001:StrictMode 双调用/组件卸载导致的中断不属于错误,静默忽略。
      if (err instanceof Error && err.name === "AbortError") return;
      if (err instanceof Error && /aborted/i.test(err.message)) return;
      setError(err instanceof Error ? err.message : t("loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    load();
    const id = setInterval(load, 5000);
    return () => clearInterval(id);
  }, [load]);

  /** 手动刷新(强制刷新缓存)。 */
  async function handleRefresh() {
    setRefreshing(true);
    try {
      const resp = await positionsApi.getAll({ refresh: true });
      setData(resp);
      setPositions(resp.positions ?? []);
      setLastUpdate(new Date().toISOString());
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("refreshFailed"));
    } finally {
      setRefreshing(false);
    }
  }

  /** 手动平仓:side=long 卖出平多,side=short 买入平空(后端执行层统一处理)。 */
  async function handleClosePosition(
    traderId: string,
    symbol: string,
    side: string,
    amount: number,
  ) {
    const id = `${traderId}-${symbol}-${side}`;
    setClosingId(id);
    try {
      const resp = await executionApi.testnetTrade(traderId, {
        action: "close",
        symbol,
        side: side as "long" | "short",
        amount,
        reason: "manual-close-from-positions-page",
      });
      const executed = resp?.executed === true;
      if (executed) {
        toast.success(t("closeSubmitted", { symbol, side, amount }));
      } else {
        toast.info(
          t("notExecuted", {
            reason: (resp?.reason as string) ?? t("notExecutedFallback"),
          }),
        );
      }
      await handleRefresh();
    } catch (err) {
      const msg = err instanceof Error ? err.message : t("closeFailed");
      setError(msg);
      toast.error(msg);
    } finally {
      setClosingId(null);
    }
  }

  /** 打开止盈止损修改弹窗:先拉取后端最新保护状态,再回填输入框。 */
  async function handleOpenProtection(p: AggregatedPositionItem) {
    if (!p.position_id) {
      toast.error(t("noPositionId"));
      return;
    }
    setProtectionDialog({
      open: true,
      position: p,
      stopLoss: p.stop_loss_price != null ? String(p.stop_loss_price) : "",
      takeProfit:
        p.take_profit_price != null ? String(p.take_profit_price) : "",
      mode: p.protection_mode ?? null,
      loading: true,
      saving: false,
    });
    try {
      const prot = await protectionApi.get(p.position_id);
      setProtectionDialog((prev) => ({
        ...prev,
        stopLoss: prot.stop_loss != null ? String(prot.stop_loss) : "",
        takeProfit:
          prot.take_profit != null ? String(prot.take_profit) : "",
        mode: prot.protection_mode,
        loading: false,
      }));
    } catch (err) {
      const msg = err instanceof Error ? err.message : t("queryProtectionFailed");
      toast.info(t("protectionFallback", { msg }));
      setProtectionDialog((prev) => ({ ...prev, loading: false }));
    }
  }

  /** 保存止盈止损修改:撤旧单 + 重挂 + 回写。 */
  async function handleSaveProtection() {
    const { position, stopLoss, takeProfit } = protectionDialog;
    if (!position?.position_id) return;
    const sl = stopLoss.trim() === "" ? null : parseFloat(stopLoss);
    const tp = takeProfit.trim() === "" ? null : parseFloat(takeProfit);
    if (sl != null && (!Number.isFinite(sl) || sl <= 0)) {
      toast.error(t("stopLossMustBePositive"));
      return;
    }
    if (tp != null && (!Number.isFinite(tp) || tp <= 0)) {
      toast.error(t("takeProfitMustBePositive"));
      return;
    }
    if (sl == null && tp == null) {
      toast.error(t("slTpCannotBothBeEmpty"));
      return;
    }
    setProtectionDialog((prev) => ({ ...prev, saving: true }));
    try {
      const resp = await protectionApi.update(position.position_id, {
        stop_loss: sl,
        take_profit: tp,
      });
      toast.success(
        t("protectionUpdated", {
          mode: resp.protection_mode ? `(${resp.protection_mode})` : "",
        }),
      );
      setProtectionDialog((prev) => ({ ...prev, open: false }));
      await handleRefresh();
    } catch (err) {
      const msg = err instanceof Error ? err.message : t("updateProtectionFailed");
      toast.error(msg);
    } finally {
      setProtectionDialog((prev) => ({ ...prev, saving: false }));
    }
  }

  // 监听 WebSocket 推送:position.update / pnl.update
  // 高频推送时通过 requestAnimationFrame 合并缓冲,单帧只触发一次渲染
  useEffect(() => {
    const ws = getWSClient();
    if (ws.getStatus() === "idle") ws.connect(WS_URL);

    const positionKey = (p: AggregatedPositionItem) =>
      `${p.exchange}|${p.symbol}|${p.side}`;

    const flush = () => {
      rafRef.current = null;
      const posBuf = pendingPositionsRef.current;
      if (posBuf.size > 0) {
        setPositions((prev) => {
          const next = [...prev];
          posBuf.forEach((updated) => {
            const idx = next.findIndex(
              (p) =>
                p.exchange === updated.exchange &&
                p.symbol === updated.symbol &&
                p.side === updated.side,
            );
            if (idx === -1) next.push(updated);
            else next[idx] = { ...next[idx], ...updated };
          });
          return next;
        });
        posBuf.clear();
      }
      const pnlPoint = pendingPnlRef.current;
      if (pnlPoint) {
        historyRef.current = [...historyRef.current.slice(-59), pnlPoint];
        setPnlHistory(historyRef.current);
        pendingPnlRef.current = null;
      }
      setLastUpdate(new Date().toISOString());
    };

    const scheduleFlush = () => {
      if (rafRef.current !== null) return;
      rafRef.current = window.requestAnimationFrame(flush);
    };

    const unsub1 = ws.subscribe("position.update", (msg: WSMessage) => {
      const payload = (msg.data ?? msg) as Record<string, unknown>;
      const updated = normalizePosition(payload);
      if (!updated) return;
      pendingPositionsRef.current.set(positionKey(updated), updated);
      scheduleFlush();
    });

    const unsub2 = ws.subscribe("pnl.update", (msg: WSMessage) => {
      const payload = (msg.data ?? msg) as Record<string, unknown>;
      const total = toNum(payload.total_pnl ?? payload.total);
      const unrealized = toNum(payload.unrealized_pnl ?? payload.unrealized);
      const ts = (payload.timestamp as string) ?? new Date().toISOString();
      pendingPnlRef.current = { time: ts.slice(11, 19), total, unrealized };
      scheduleFlush();
    });

    return () => {
      unsub1();
      unsub2();
      if (rafRef.current !== null) {
        window.cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
    };
  }, []);

  /** 可用筛选项。 */
  const exchanges = useMemo(
    () => Array.from(new Set(positions.map((p) => p.exchange))),
    [positions],
  );
  const symbols = useMemo(
    () => Array.from(new Set(positions.map((p) => p.symbol))),
    [positions],
  );

  const filtered = useMemo(
    () =>
      positions.filter(
        (p) =>
          (filterExchange === "all" || p.exchange === filterExchange) &&
          (filterSymbol === "all" || p.symbol === filterSymbol),
      ),
    [positions, filterExchange, filterSymbol],
  );

  /** 聚合统计。 */
  const summary = useMemo(() => {
    const totalUnrealized = filtered.reduce(
      (s, p) => s + (p.unrealized_pnl ?? 0),
      0,
    );
    const totalRealized = filtered.reduce(
      (s, p) => s + (p.realized_pnl ?? 0),
      0,
    );
    const totalMargin = filtered.reduce((s, p) => s + (p.margin ?? 0), 0);
    const totalNotional = filtered.reduce((s, p) => {
      const px = p.current_price ?? p.entry_price ?? 0;
      return s + Math.abs(p.amount ?? 0) * px;
    }, 0);
    return { totalUnrealized, totalRealized, totalMargin, totalNotional };
  }, [filtered]);

  /** 仓位分布饼图:按币种。 */
  const bySymbol = useMemo(() => {
    const m = new Map<string, number>();
    filtered.forEach((p) => {
      const px = p.current_price ?? p.entry_price ?? 0;
      const notional = Math.abs(p.amount ?? 0) * px;
      m.set(p.symbol, (m.get(p.symbol) ?? 0) + notional);
    });
    return Array.from(m.entries())
      .map(([label, value]) => ({ label, value }))
      .sort((a, b) => b.value - a.value);
  }, [filtered]);

  /** 仓位分布饼图:按交易所。 */
  const byExchange = useMemo(() => {
    const m = new Map<string, number>();
    filtered.forEach((p) => {
      const px = p.current_price ?? p.entry_price ?? 0;
      const notional = Math.abs(p.amount ?? 0) * px;
      m.set(p.exchange, (m.get(p.exchange) ?? 0) + notional);
    });
    return Array.from(m.entries())
      .map(([label, value]) => ({ label, value }))
      .sort((a, b) => b.value - a.value);
  }, [filtered]);

  /** 告警条目(danger / warning)。 */
  const alerts = useMemo(() => {
    return filtered
      .map((p) => ({ p, ...classifyAlert(p) }))
      .filter((x) => x.level !== "ok");
  }, [filtered]);

  const pnlLabels = pnlHistory.map((h) => h.time);
  const pnlSeries = [
    {
      name: t("pnlSeriesUnrealized"),
      data: pnlHistory.map((h) => h.unrealized),
      color: "hsl(var(--primary))",
      fill: true,
    },
    {
      name: t("pnlSeriesTotal"),
      data: pnlHistory.map((h) => h.total),
      color: "#4ade80",
      fill: false,
    },
  ];

  /** 持仓表格列定义(声明式,DataTable 渲染) */
  const columns = useMemo<ColumnDef<AggregatedPositionItem>[]>(
    () => [
      {
        key: "exchange",
        header: t("table.exchange"),
        render: (p) => {
          const { level } = classifyAlert(p);
          return (
            <div className="flex items-center gap-1.5">
              <Badge variant="outline" className="font-normal">
                {p.exchange}
              </Badge>
              {p.is_testnet && (
                <span className="text-xs text-warning">{t("testnetBadge")}</span>
              )}
              {level === "danger" && <span className="status-dot bg-danger" />}
              {level === "warning" && <span className="status-dot bg-warning" />}
            </div>
          );
        },
      },
      {
        key: "symbol",
        header: t("table.symbol"),
        render: (p) => <span className="font-mono text-xs">{p.symbol}</span>,
      },
      {
        key: "side",
        header: t("table.side"),
        render: (p) => {
          const isShort =
            (p.side ?? "").toLowerCase().includes("short") ||
            (p.side ?? "").toLowerCase() === "sell";
          return (
            <Badge variant={isShort ? "danger" : "success"} className="font-normal">
              {sideLabel(p.side)}
            </Badge>
          );
        },
      },
      {
        key: "amount",
        header: t("table.amount"),
        align: "right",
        render: (p) => formatNumber(Math.abs(p.amount ?? 0), 4),
      },
      {
        key: "entry",
        header: t("table.entryPrice"),
        align: "right",
        render: (p) => formatPrice(p.entry_price ?? 0),
      },
      {
        key: "current",
        header: t("table.currentPrice"),
        align: "right",
        render: (p) => <Price value={p.current_price ?? 0} arrow={false} tone="neutral" />,
      },
      {
        key: "pnl",
        header: t("table.unrealizedPnl"),
        align: "right",
        render: (p) => {
          const v = p.unrealized_pnl ?? 0;
          return (
            <span className={cn("font-mono tabular-nums", v >= 0 ? "text-success" : "text-danger")}>
              {formatPnL(v)}
            </span>
          );
        },
      },
      {
        key: "margin",
        header: t("table.margin"),
        align: "right",
        hideOnMobile: true,
        render: (p) => `$${formatNumber(p.margin ?? 0, 2)}`,
      },
      {
        key: "leverage",
        header: t("table.leverage"),
        align: "right",
        hideOnMobile: true,
        render: (p) => (p.leverage ? `${p.leverage}x` : "—"),
      },
      {
        key: "liq",
        header: t("table.liquidationPrice"),
        align: "right",
        hideOnMobile: true,
        render: (p) => (p.liquidation_price ? formatPrice(p.liquidation_price) : "—"),
      },
      {
        key: "sl",
        header: t("table.stopLoss"),
        align: "right",
        hideOnMobile: true,
        render: (p) => (
          <span className={p.stop_loss_price != null ? "text-danger" : "text-muted-foreground"}>
            {p.stop_loss_price != null ? formatPrice(p.stop_loss_price) : "—"}
          </span>
        ),
      },
      {
        key: "tp",
        header: t("table.takeProfit"),
        align: "right",
        hideOnMobile: true,
        render: (p) => (
          <span className={p.take_profit_price != null ? "text-success" : "text-muted-foreground"}>
            {p.take_profit_price != null ? formatPrice(p.take_profit_price) : "—"}
          </span>
        ),
      },
      {
        key: "actions",
        header: t("table.actions"),
        align: "right",
        render: (p) => (
          <div className="flex items-center justify-end gap-1">
            {p.position_id && (
              <Button size="sm" variant="ghost" asChild title="查看持仓详情" className="h-7 px-2">
                <Link href={`/positions/${encodeURIComponent(p.position_id)}`}>
                  <Eye className="h-3.5 w-3.5" />
                </Link>
              </Button>
            )}
            <Button
              size="sm"
              variant="outline"
              disabled={!p.position_id || Math.abs(p.amount ?? 0) < 1e-12}
              onClick={() => handleOpenProtection(p)}
              title={p.position_id ? t("editProtectionBtn") : t("noLocalPositionHint")}
              className="h-7 px-2"
            >
              {p.protection_mode ? (
                <ShieldCheck className="h-3.5 w-3.5 text-success" />
              ) : (
                <Shield className="h-3.5 w-3.5" />
              )}
            </Button>
            {p.trader_id ? (
              <Button
                size="sm"
                variant="destructive"
                disabled={
                  closingId === `${p.trader_id}-${p.symbol}-${p.side}` ||
                  Math.abs(p.amount ?? 0) < 1e-12
                }
                onClick={() =>
                  handleClosePosition(
                    p.trader_id!,
                    p.symbol,
                    p.side,
                    Math.abs(p.amount ?? 0),
                  )
                }
                className="h-7 px-2"
              >
                {closingId === `${p.trader_id}-${p.symbol}-${p.side}` ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <XCircle className="h-3.5 w-3.5" />
                )}
              </Button>
            ) : null}
          </div>
        ),
      },
    ],
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [t, closingId],
  );

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<Wallet className="h-5 w-5" />}
      status={<LiveBadge state="live" />}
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
      {error && (
        <div className="mb-4 flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger">
          <AlertCircle className="h-4 w-4 shrink-0" />
          {error}
        </div>
      )}

      {/* 一体式 KPI 指标带(非散装卡片):盈亏按符号自动着色 + 迷你趋势 */}
      <KpiStrip
        items={[
          {
            label: t("summary.unrealizedPnl"),
            value: formatPnL(summary.totalUnrealized),
            tone: summary.totalUnrealized >= 0 ? "up" : "down",
            visual: <Sparkline data={pnlHistory.map((h) => h.unrealized)} width={72} height={24} />,
          },
          {
            label: t("summary.realizedPnl"),
            value: formatPnL(summary.totalRealized),
            tone: summary.totalRealized >= 0 ? "up" : "down",
          },
          {
            label: t("summary.margin"),
            value: `$${formatNumber(summary.totalMargin, 2)}`,
          },
          {
            label: t("summary.exposure"),
            value: `$${formatNumber(summary.totalNotional, 2)}`,
            hint: t("positionCount", { count: filtered.length }),
          },
        ]}
      />

      {/* 告警横带(有告警才显示,克制的一条而非大面板) */}
      {alerts.length > 0 && (
        <div className="mb-4 rounded-lg border border-warning/40 bg-warning/5 px-3.5 py-2.5 sm:mb-6">
          <div className="mb-1.5 flex items-center gap-2 text-sm font-medium text-warning">
            <AlertTriangle className="h-4 w-4" />
            {t("alertsTitle", { count: alerts.length })}
          </div>
          <div className="space-y-1">
            {alerts.map((a, i) => (
              <div
                key={`${a.p.exchange}-${a.p.symbol}-${a.p.side}-${i}`}
                className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs"
              >
                <Badge
                  variant={a.level === "danger" ? "danger" : "warning"}
                  className="shrink-0"
                >
                  {a.level === "danger" ? t("levelDanger") : t("levelWarning")}
                </Badge>
                <span className="font-mono font-medium text-foreground">
                  {a.p.exchange} · {a.p.symbol} · {sideLabel(a.p.side)}
                </span>
                <span className="text-muted-foreground">
                  {a.reasons
                    .map((r) => {
                      if (r.key === "alert.lossRatio") {
                        return t("alert.lossRatio", r.params as { ratio: string });
                      }
                      if (r.key === "alert.liquidationDistance") {
                        return t("alert.liquidationDistance", r.params as { distance: string });
                      }
                      if (r.key === "alert.leverage") {
                        return t("alert.leverage", r.params as { lev: number });
                      }
                      return "";
                    })
                    .join(" / ")}
                </span>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* 盈亏曲线(主角 2/3)+ 仓位分布(辅助 1/3) */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
        <Section
          title={t("pnlChartTitle")}
          subtitle={t("pnlChartDesc")}
          icon={<Activity className="h-4 w-4" />}
          className="lg:col-span-2"
        >
          {pnlHistory.length === 0 ? (
            <div className="py-8 text-center text-sm text-muted-foreground">
              {t("waitingPnl")}
            </div>
          ) : (
            <LineChart
              labels={pnlLabels}
              series={pnlSeries}
              height={220}
              formatY={(v) => formatPnL(v, 0)}
            />
          )}
        </Section>

        <Section
          title={t("distributionTitle")}
          subtitle={t("distributionDesc")}
          icon={<PieChartIcon className="h-4 w-4" />}
        >
          {bySymbol.length === 0 ? (
            <div className="py-8 text-center text-sm text-muted-foreground">
              {t("noPositions")}
            </div>
          ) : (
            <div className="space-y-4">
              <div className="flex flex-col items-center">
                <PieChart data={bySymbol.slice(0, 6)} size={140} showLegend />
                <div className="mt-2 text-xs text-muted-foreground">{t("bySymbol")}</div>
              </div>
              <div className="flex flex-col items-center">
                <PieChart data={byExchange.slice(0, 6)} size={140} showLegend />
                <div className="mt-2 text-xs text-muted-foreground">{t("byExchange")}</div>
              </div>
            </div>
          )}
        </Section>
      </div>

      {/* 持仓明细(表格为主角,筛选条并入分区标题栏) */}
      <Section
        title={t("tableTitle")}
        icon={<Layers className="h-4 w-4" />}
        padded={false}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <Select value={filterExchange} onValueChange={setFilterExchange}>
              <SelectTrigger className="h-8 w-[100px] sm:w-[120px]">
                <SelectValue placeholder={t("filterExchangePlaceholder")} />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">{t("allExchanges")}</SelectItem>
                {exchanges.map((e) => (
                  <SelectItem key={e} value={e}>
                    {e}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <Select value={filterSymbol} onValueChange={setFilterSymbol}>
              <SelectTrigger className="h-8 w-[110px] sm:w-[140px]">
                <SelectValue placeholder={t("filterSymbolPlaceholder")} />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">{t("allSymbols")}</SelectItem>
                {symbols.map((s) => (
                  <SelectItem key={s} value={s}>
                    {s}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        }
      >
        <DataTable
          columns={columns}
          rows={filtered}
          rowKey={(p, i) => `${p.exchange}-${p.symbol}-${p.side}-${i}`}
          loading={loading}
          stickyActions
          emptyTitle={tenantId ? t("emptyWithTenant") : t("emptyNoTenant")}
        />
      </Section>

      {/* 止盈止损修改弹窗 */}
      <Dialog
        open={protectionDialog.open}
        onOpenChange={(open) =>
          setProtectionDialog((prev) => ({
            ...prev,
            open,
            ...(open ? {} : { saving: false, loading: false }),
          }))
        }
      >
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <Shield className="h-4 w-4 text-primary" />
              {t("editProtectionTitle")}
            </DialogTitle>
            <DialogDescription>
              {protectionDialog.position
                ? t("editProtectionDesc", {
                    exchange: protectionDialog.position.exchange,
                    symbol: protectionDialog.position.symbol,
                    side: sideLabel(protectionDialog.position.side),
                  })
                : ""}
              {protectionDialog.mode
                ? t("currentProtection", {
                    mode:
                      protectionDialog.mode === "native"
                        ? t("protectionModeNative")
                        : protectionDialog.mode === "local_degraded"
                          ? t("protectionModeLocalDegraded")
                          : protectionDialog.mode,
                  })
                : t("noCurrentProtection")}
            </DialogDescription>
          </DialogHeader>

          {protectionDialog.loading ? (
            <div className="flex items-center justify-center py-6">
              <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
              <span className="ml-2 text-sm text-muted-foreground">
                {t("loadingProtection")}
              </span>
            </div>
          ) : (
            <div className="space-y-4 py-2">
              <div className="space-y-2">
                <Label htmlFor="sl-input" className="text-danger">
                  {t("stopLossLabel")}
                </Label>
                <Input
                  id="sl-input"
                  type="number"
                  inputMode="decimal"
                  step="any"
                  min="0"
                  placeholder={t("protectionPlaceholder")}
                  value={protectionDialog.stopLoss}
                  onChange={(e) =>
                    setProtectionDialog((prev) => ({
                      ...prev,
                      stopLoss: e.target.value,
                    }))
                  }
                />
                <p className="text-xs text-muted-foreground">{t("stopLossHint")}</p>
              </div>
              <div className="space-y-2">
                <Label htmlFor="tp-input" className="text-success">
                  {t("takeProfitLabel")}
                </Label>
                <Input
                  id="tp-input"
                  type="number"
                  inputMode="decimal"
                  step="any"
                  min="0"
                  placeholder={t("protectionPlaceholder")}
                  value={protectionDialog.takeProfit}
                  onChange={(e) =>
                    setProtectionDialog((prev) => ({
                      ...prev,
                      takeProfit: e.target.value,
                    }))
                  }
                />
                <p className="text-xs text-muted-foreground">{t("takeProfitHint")}</p>
              </div>
              <div className="rounded-md border border-border bg-muted/30 px-3 py-2 text-xs text-muted-foreground">
                {t("protectionNotice")}
              </div>
            </div>
          )}

          <DialogFooter>
            <Button
              variant="outline"
              onClick={() => setProtectionDialog((prev) => ({ ...prev, open: false }))}
              disabled={protectionDialog.saving}
            >
              {tc("cancel")}
            </Button>
            <Button
              onClick={handleSaveProtection}
              disabled={
                protectionDialog.loading ||
                protectionDialog.saving ||
                (protectionDialog.stopLoss.trim() === "" &&
                  protectionDialog.takeProfit.trim() === "")
              }
            >
              {protectionDialog.saving ? (
                <Loader2 className="mr-1 h-3.5 w-3.5 animate-spin" />
              ) : (
                <ShieldCheck className="mr-1 h-3.5 w-3.5" />
              )}
              {tc("save")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </PageShell>
  );
}

/** 把后端推送的宽松对象规范化为持仓条目。 */
function normalizePosition(raw: Record<string, unknown>): AggregatedPositionItem | null {
  if (!raw || typeof raw !== "object") return null;
  const str = (k: string) =>
    raw[k] !== undefined && raw[k] !== null ? String(raw[k]) : undefined;
  const numOrNull = (k: string): number | null => {
    const v = raw[k];
    if (v === null || v === undefined || v === "") return null;
    const n = typeof v === "string" ? parseFloat(v) : Number(v);
    return Number.isFinite(n) ? n : null;
  };
  const base: AggregatedPositionItem = {
    tenant_id: str("tenant_id") ?? "",
    exchange: str("exchange") ?? "",
    is_testnet: Boolean(raw["is_testnet"] ?? false),
    symbol: str("symbol") ?? "",
    trade_type: str("trade_type") ?? "",
    side: str("side") ?? "",
    amount: toNum(raw["amount"]),
    entry_price: toNum(raw["entry_price"]),
    current_price: toNum(raw["current_price"]),
    unrealized_pnl: toNum(raw["unrealized_pnl"]),
    realized_pnl: toNum(raw["realized_pnl"]),
    leverage: toNum(raw["leverage"]),
    margin: toNum(raw["margin"]),
    liquidation_price: toNum(raw["liquidation_price"]),
    source: str("source"),
    trader_id: str("trader_id") ?? null,
    api_key_id: str("api_key_id") ?? null,
  };
  if ("stop_loss_price" in raw) base.stop_loss_price = numOrNull("stop_loss_price");
  if ("take_profit_price" in raw) base.take_profit_price = numOrNull("take_profit_price");
  if ("protection_mode" in raw) base.protection_mode = str("protection_mode") ?? null;
  if ("position_id" in raw) base.position_id = str("position_id") ?? null;
  return base;
}

function toNum(v: unknown): number {
  if (v === null || v === undefined) return 0;
  const n = typeof v === "string" ? parseFloat(v) : Number(v);
  return Number.isFinite(n) ? n : 0;
}
