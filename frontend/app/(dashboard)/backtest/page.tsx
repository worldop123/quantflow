"use client";

/**
 * 策略回测页(设计系统 v2 "Mission Control" 重写)。
 *
 * 四个 Tab(同一页面,不新增菜单项,避免菜单堆叠):
 * - 回测:策略选择(动态 /strategies)+ 动态参数表单(config_schema 渲染)+
 *   交易所/周期(动态 /meta)-> backtestApi.run -> KpiStrip 绩效带 + SVG 净值曲线 + 交易明细。
 * - 寻优:参数网格编辑 -> backtestApi.runSweep -> 排序结果表(Top N)。
 * - 前推:滚动窗口 -> backtestApi.runWalkForward -> 逐窗指标 + 一致性比率聚合。
 * - 历史:回测历史列表(分页),点击"查看"回填到回测 Tab。
 *
 * 零硬编码:交易所/周期/策略/默认值全部从后端 /meta + /strategies 动态获取。
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  FlaskConical,
  Loader2,
  Play,
  RefreshCw,
  AlertCircle,
  FileBarChart,
  History,
  ChevronLeft,
  ChevronRight,
  Search,
  GitBranch,
  Settings2,
  TrendingUp,
  BarChart3,
  Trophy,
  Layers,
} from "lucide-react";

import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Separator } from "@/components/ui/separator";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  PageShell,
  Section,
  KpiStrip,
  DataTable,
  EmptyState,
  type ColumnDef,
  type KpiItem,
} from "@/components/terminal";
import {
  backtestApi,
  type BacktestRequest,
  type BacktestRunResponse,
  type BacktestEquityPoint,
  type BacktestTrade,
  type BacktestHistoryItem,
  type BacktestMeta,
  type StrategyInfo,
  type BacktestSweepRequest,
  type BacktestSweepResponse,
  type SweepResultItem,
  type BacktestWalkForwardRequest,
  type BacktestWalkForwardResponse,
  type WalkForwardWindowResult,
} from "@/lib/api";
import { formatNumber, formatPercent, formatPrice, pnlColorClass } from "@/lib/format";
import { cn } from "@/lib/utils";
import { useTranslations } from "next-intl";

/** next-intl 翻译函数类型(供子组件复用,避免重复 useTranslations)。 */
type TFunc = ReturnType<typeof useTranslations>;

/** 将 Date 格式化为 datetime-local 输入框值(YYYY-MM-DDTHH:MM,本地时区)。 */
function toDatetimeLocal(d: Date): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

/** 默认时间区间:最近 30 天。 */
const defaultStartTime = toDatetimeLocal(new Date(Date.now() - 30 * 24 * 3600 * 1000));
const defaultEndTime = toDatetimeLocal(new Date());

/** Toast 通知(无外部依赖,固定定位 + 自动消失)。 */
interface ToastState {
  msg: string;
  type: "success" | "error";
  id: number;
}

/** 毫秒时间戳 -> 本地时间短字符串。 */
function fmtTime(ms: number): string {
  if (!ms) return "—";
  return new Date(ms).toLocaleString("zh-CN", { hour12: false });
}

/** 策略参数值类型(动态表单用)。 */
type ParamValue = number | string | boolean;

/* --------------------------- 纯 SVG 净值曲线 --------------------------- */

interface EquityChartProps {
  data: BacktestEquityPoint[];
  initialBalance: number;
}

function EquityChart({ data, initialBalance }: EquityChartProps) {
  const t = useTranslations("backtestPage");
  const W = 820;
  const H = 320;
  const padL = 64;
  const padR = 16;
  const padT = 16;
  const padB = 36;
  const innerW = W - padL - padR;
  const innerH = H - padT - padB;

  if (!data.length) {
    return (
      <div className="flex h-[320px] items-center justify-center text-sm text-muted-foreground">
        {t("noEquityData")}
      </div>
    );
  }

  const equities = data.map((p) => p.equity);
  const timestamps = data.map((p) => p.timestamp);
  let minE = Math.min(...equities, initialBalance);
  let maxE = Math.max(...equities, initialBalance);
  const span = maxE - minE || maxE * 0.01 || 1;
  minE -= span * 0.05;
  maxE += span * 0.05;
  const minT = Math.min(...timestamps);
  const maxT = Math.max(...timestamps);
  const tSpan = maxT - minT || 1;

  const xOf = (t: number) => padL + ((t - minT) / tSpan) * innerW;
  const yOf = (e: number) => padT + (1 - (e - minE) / (maxE - minE)) * innerH;

  const linePath = data
    .map((p, i) => `${i === 0 ? "M" : "L"} ${xOf(p.timestamp).toFixed(2)} ${yOf(p.equity).toFixed(2)}`)
    .join(" ");
  const areaPath = `${linePath} L ${xOf(maxT).toFixed(2)} ${(padT + innerH).toFixed(2)} L ${xOf(minT).toFixed(2)} ${(padT + innerH).toFixed(2)} Z`;

  const yTicks = [0, 0.25, 0.5, 0.75, 1].map((r) => {
    const e = maxE - r * (maxE - minE);
    return { e, y: padT + r * innerH };
  });
  const xTicks = [0, 0.25, 0.5, 0.75, 1].map((r) => {
    const t = minT + r * tSpan;
    return { t, x: padL + r * innerW };
  });

  const lastEquity = equities[equities.length - 1];
  const isUp = lastEquity >= initialBalance;

  return (
    <div className="w-full">
      <svg
        viewBox={`0 0 ${W} ${H}`}
        className="h-[260px] w-full sm:h-[320px]"
        preserveAspectRatio="none"
        role="img"
        aria-label={t("equityChartAria")}
      >
        <defs>
          <linearGradient id="equityFill" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor={isUp ? "hsl(var(--success))" : "hsl(var(--danger))"} stopOpacity="0.28" />
            <stop offset="100%" stopColor={isUp ? "hsl(var(--success))" : "hsl(var(--danger))"} stopOpacity="0" />
          </linearGradient>
        </defs>
        {yTicks.map((tk, i) => (
          <g key={`y${i}`}>
            <line x1={padL} y1={tk.y} x2={W - padR} y2={tk.y} stroke="hsl(var(--border))" strokeWidth={1} strokeDasharray="3 3" />
            <text x={padL - 8} y={tk.y + 4} textAnchor="end" className="fill-muted-foreground" fontSize={11}>
              {formatPrice(tk.e, 0)}
            </text>
          </g>
        ))}
        {xTicks.map((tk, i) => (
          <text key={`x${i}`} x={tk.x} y={H - padB + 20} textAnchor="middle" className="fill-muted-foreground" fontSize={11}>
            {fmtTime(tk.t).slice(5, 16)}
          </text>
        ))}
        <line x1={padL} y1={yOf(initialBalance)} x2={W - padR} y2={yOf(initialBalance)} stroke="hsl(var(--muted-foreground))" strokeWidth={1} strokeDasharray="6 4" opacity={0.5} />
        <path d={areaPath} fill="url(#equityFill)" />
        <path d={linePath} fill="none" stroke={isUp ? "hsl(var(--success))" : "hsl(var(--danger))"} strokeWidth={1.8} strokeLinejoin="round" strokeLinecap="round" />
        <circle cx={xOf(timestamps[0])} cy={yOf(equities[0])} r={3} fill="hsl(var(--foreground))" />
        <circle cx={xOf(timestamps[timestamps.length - 1])} cy={yOf(lastEquity)} r={3.5} fill={isUp ? "hsl(var(--success))" : "hsl(var(--danger))"} />
      </svg>
    </div>
  );
}

/* --------------------------- 动态策略参数表单 --------------------------- */

interface DynamicParamsFormProps {
  strategy: StrategyInfo | null;
  params: Record<string, ParamValue>;
  onChange: (key: string, value: ParamValue) => void;
}

/** 根据策略 config_schema 动态渲染参数输入框(零硬编码:不在前端写死策略参数)。 */
function DynamicParamsForm({ strategy, params, onChange }: DynamicParamsFormProps) {
  const t = useTranslations("backtestPage");
  if (!strategy?.config_schema?.properties) {
    return (
      <div className="text-xs text-muted-foreground">{t("noParams")}</div>
    );
  }
  const entries = Object.entries(strategy.config_schema.properties);
  if (entries.length === 0) {
    return <div className="text-xs text-muted-foreground">{t("noParams")}</div>;
  }
  return (
    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-3">
      {entries.map(([key, schema]) => {
        const val = params[key] ?? schema.default ?? "";
        const label = schema.title || key;
        if (schema.type === "boolean") {
          return (
            <div key={key} className="space-y-1.5">
              <Label className="text-xs text-muted-foreground">{label}</Label>
              <Select
                value={String(val)}
                onValueChange={(v) => onChange(key, v === "true")}
              >
                <SelectTrigger className="h-9"><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="true">{t("bool.true")}</SelectItem>
                  <SelectItem value="false">{t("bool.false")}</SelectItem>
                </SelectContent>
              </Select>
            </div>
          );
        }
        const isNumber = schema.type === "integer" || schema.type === "number";
        return (
          <div key={key} className="space-y-1.5">
            <Label className="text-xs text-muted-foreground">{label}</Label>
            <Input
              className="h-9"
              type={isNumber ? "number" : "text"}
              min={schema.minimum}
              max={schema.maximum}
              step={schema.type === "number" ? 0.1 : 1}
              value={typeof val === "string" || typeof val === "number" ? val : String(val)}
              onChange={(e) => {
                const raw = e.target.value;
                onChange(key, isNumber ? Number(raw) : raw);
              }}
            />
          </div>
        );
      })}
    </div>
  );
}

/* --------------------------- 绩效指标带(回测结果)--------------------------- */

/**
 * 回测绩效 -> KpiStrip 项。
 * tone 按指标"好坏"阈值着色(非简单正负):如 sharpe>1 才算好,profit_factor>=1 才算好。
 */
function buildMetricItems(
  metrics: BacktestRunResponse["metrics"],
  klinesCount: number,
  t: TFunc,
): KpiItem[] {
  return [
    { label: t("metric.totalReturn"), value: formatPercent(metrics.total_return * 100, 2, true), tone: metrics.total_return > 0 ? "up" : metrics.total_return < 0 ? "down" : "neutral" },
    { label: t("metric.annualReturn"), value: formatPercent(metrics.annual_return * 100, 2, true), tone: metrics.annual_return > 0 ? "up" : metrics.annual_return < 0 ? "down" : "neutral" },
    { label: t("metric.sharpe"), value: formatNumber(metrics.sharpe, 3), tone: metrics.sharpe > 1 ? "up" : metrics.sharpe < 0 ? "down" : "neutral" },
    { label: t("metric.maxDrawdown"), value: formatPercent(metrics.max_drawdown * 100, 2), tone: metrics.max_drawdown < 0 ? "down" : "neutral" },
    { label: t("metric.winRate"), value: formatPercent(metrics.win_rate * 100, 1), tone: "neutral" },
    { label: t("metric.totalTrades"), value: formatNumber(metrics.total_trades, 0), tone: "neutral" },
    { label: t("metric.profitFactor"), value: formatNumber(metrics.profit_factor, 2), tone: metrics.profit_factor >= 1 ? "up" : "down" },
    { label: t("metric.klines"), value: formatNumber(klinesCount, 0), tone: "neutral" },
  ];
}

/* --------------------------- 历史记录辅助 --------------------------- */

function metricNum(metrics: Record<string, unknown>, key: string): number {
  const v = metrics[key];
  return typeof v === "number" ? v : 0;
}

/* =================================================================== */
/*                         主页面                                       */
/* =================================================================== */

export default function BacktestPage() {
  const t = useTranslations("backtestPage");
  // 元信息(动态,零硬编码)
  const [meta, setMeta] = useState<BacktestMeta | null>(null);
  const [strategies, setStrategies] = useState<StrategyInfo[]>([]);
  const [metaLoading, setMetaLoading] = useState(true);

  // 共享配置表单状态
  const [exchange, setExchange] = useState("binance");
  const [symbol, setSymbol] = useState("BTC/USDT");
  const [timeframe, setTimeframe] = useState("1h");
  const [startTime, setStartTime] = useState(defaultStartTime);
  const [endTime, setEndTime] = useState(defaultEndTime);
  const [initialBalance, setInitialBalance] = useState(10000);
  const [feeRate, setFeeRate] = useState(0.0006);
  const [slippage, setSlippage] = useState(0.0005);
  const [positionSizePct, setPositionSizePct] = useState(0.95);

  // 策略选择 + 动态参数
  const [strategyId, setStrategyId] = useState("rsi");
  const [strategyParams, setStrategyParams] = useState<Record<string, ParamValue>>({});

  // 回测结果与运行状态
  const [result, setResult] = useState<BacktestRunResponse | null>(null);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [reporting, setReporting] = useState(false);
  const [toast, setToast] = useState<ToastState | null>(null);

  // 寻优状态
  const [sweepResult, setSweepResult] = useState<BacktestSweepResponse | null>(null);
  const [sweepRunning, setSweepRunning] = useState(false);
  const [sweepGrid, setSweepGrid] = useState<Record<string, string>>({}); // 参数名 -> 逗号分隔候选值
  const [sortBy, setSortBy] = useState<string>("sharpe");

  // 前推状态
  const [wfResult, setWfResult] = useState<BacktestWalkForwardResponse | null>(null);
  const [wfRunning, setWfRunning] = useState(false);
  const [testWindow, setTestWindow] = useState(100);

  // 历史列表状态
  const [history, setHistory] = useState<BacktestHistoryItem[]>([]);
  const [historyTotal, setHistoryTotal] = useState(0);
  const [historyPage, setHistoryPage] = useState(1);
  const [historyPageSize] = useState(10);
  const [historyLoading, setHistoryLoading] = useState(false);

  function showToast(msg: string, type: "success" | "error" = "success") {
    setToast({ msg, type, id: Date.now() });
    setTimeout(() => setToast(null), 3000);
  }

  // 加载元信息 + 策略列表(动态,零硬编码)
  useEffect(() => {
    let cancelled = false;
    (async () => {
      setMetaLoading(true);
      try {
        const [metaR, stratR] = await Promise.allSettled([
          backtestApi.getMeta(),
          backtestApi.listStrategies(),
        ]);
        if (cancelled) return;
        const metaRes = metaR.status === "fulfilled" ? metaR.value : null;
        const stratList = stratR.status === "fulfilled" ? stratR.value.strategies : [];
        const failures: string[] = [];
        if (metaR.status === "rejected") failures.push(t("failures.meta"));
        if (stratR.status === "rejected") failures.push(t("failures.strategies"));
        if (metaRes) {
          setMeta(metaRes);
          // 用后端默认值初始化表单(零硬编码)
          setExchange(metaRes.supported_exchanges[0] || "binance");
          setTimeframe(metaRes.supported_timeframes[5] || "1h");
          setInitialBalance(metaRes.default_initial_balance);
          setFeeRate(metaRes.default_fee_rate);
          setSlippage(metaRes.default_slippage);
          setPositionSizePct(metaRes.default_position_size_pct);
          setStrategyId(metaRes.default_strategy_id);
          setTestWindow(metaRes.walk_forward_min_windows * 30);
        }
        setStrategies(stratList);
        if (failures.length) {
          showToast(t("partialFail", { endpoints: failures.join("、") }), "error");
        }
      } catch (err) {
        if (cancelled) return;
        if (err instanceof Error && err.name === "AbortError") return;
        showToast(err instanceof Error ? err.message : t("loadConfigFailed"), "error");
      } finally {
        if (!cancelled) setMetaLoading(false);
      }
    })();
    return () => { cancelled = true; };
  }, [t]);

  // 策略切换时重置参数为默认值
  const currentStrategy = useMemo(
    () => strategies.find((s) => s.name === strategyId) || null,
    [strategies, strategyId],
  );

  useEffect(() => {
    if (currentStrategy) {
      setStrategyParams({ ...currentStrategy.default_params });
      // 初始化寻优网格为空(用户手动填)
      setSweepGrid({});
    }
  }, [currentStrategy]);

  const loadHistory = useCallback(
    async (page: number) => {
      setHistoryLoading(true);
      try {
        const data = await backtestApi.history({ page, page_size: historyPageSize });
        setHistory(data.items);
        setHistoryTotal(data.total);
        setHistoryPage(data.page);
      } catch (err) {
        // StrictMode 双调用/组件卸载导致的中断不属于错误,静默忽略。
        if (err instanceof Error && err.name === "AbortError") return;
        if (err instanceof Error && /aborted/i.test(err.message)) return;
        showToast(err instanceof Error ? err.message : t("loadHistoryFailed"), "error");
      } finally {
        setHistoryLoading(false);
      }
    },
    [historyPageSize, t],
  );

  useEffect(() => {
    loadHistory(1);
  }, [loadHistory]);

  /* ---------------- 回测 Tab:执行回测 ---------------- */

  const runBacktest = useCallback(async () => {
    setRunning(true);
    setError(null);
    try {
      const req: BacktestRequest = {
        exchange,
        symbol: symbol.trim().toUpperCase(),
        timeframe,
        start_time: startTime,
        end_time: endTime,
        strategy_id: strategyId,
        params: strategyParams,
        initial_balance: initialBalance,
        fee_rate: feeRate,
        slippage: slippage,
        position_size_pct: positionSizePct,
      };
      const data = await backtestApi.run(req);
      setResult(data);
      if (data.klines_count === 0) {
        showToast(t("noKlines"), "error");
      } else {
        showToast(t("backtestComplete", { klines: data.klines_count, trades: data.metrics.total_trades }));
      }
      loadHistory(1);
    } catch (err) {
      const msg = err instanceof Error ? err.message : t("backtestFailed");
      setError(msg);
      showToast(msg, "error");
    } finally {
      setRunning(false);
    }
  }, [exchange, symbol, timeframe, startTime, endTime, strategyId, strategyParams, initialBalance, feeRate, slippage, positionSizePct, loadHistory, t]);

  function viewHistoryItem(item: BacktestHistoryItem) {
    const r = item.result as Partial<BacktestRunResponse> | undefined;
    if (r && Array.isArray(r.equity_curve) && r.metrics) {
      setResult(r as BacktestRunResponse);
      setExchange(item.exchange);
      setSymbol(item.symbol);
      setTimeframe(item.timeframe);
      setInitialBalance(item.initial_balance);
      showToast(t("history.loaded"));
    } else {
      showToast(t("history.incomplete"), "error");
    }
  }

  async function generateReport() {
    if (!result?.equity_curve?.length) {
      showToast(t("noEquityForReport"), "error");
      return;
    }
    setReporting(true);
    try {
      const data = await backtestApi.report({
        equity_curve: result.equity_curve,
        title: t("reportTitle", { symbol, timeframe, strategy: strategyId }),
      });
      if (!data.html) {
        showToast(t("reportEmpty"), "error");
        return;
      }
      const blob = new Blob([data.html], { type: "text/html" });
      const url = URL.createObjectURL(blob);
      const win = window.open(url, "_blank");
      if (!win) {
        const a = document.createElement("a");
        a.href = url;
        a.download = `backtest-report-${Date.now()}.html`;
        a.click();
      }
      setTimeout(() => URL.revokeObjectURL(url), 60_000);
      showToast(t("reportGenerated"));
    } catch (err) {
      showToast(err instanceof Error ? err.message : t("reportFailed"), "error");
    } finally {
      setReporting(false);
    }
  }

  /* ---------------- 寻优 Tab:参数寻优 ---------------- */

  const runSweep = useCallback(async () => {
    if (!currentStrategy) {
      showToast(t("sweep.needStrategy"), "error");
      return;
    }
    // 解析参数网格:逗号分隔字符串 -> 值数组
    const paramGrid: Record<string, Array<number | string | boolean>> = {};
    for (const [key, raw] of Object.entries(sweepGrid)) {
      const trimmed = raw.trim();
      if (!trimmed) continue;
      const schema = currentStrategy.config_schema.properties[key];
      const isNumber = schema?.type === "integer" || schema?.type === "number";
      const values = trimmed.split(",").map((v) => v.trim()).filter(Boolean);
      paramGrid[key] = isNumber ? values.map(Number) : values;
    }
    if (Object.keys(paramGrid).length === 0) {
      showToast(t("sweep.needGrid"), "error");
      return;
    }
    setSweepRunning(true);
    try {
      const req: BacktestSweepRequest = {
        exchange, symbol: symbol.trim().toUpperCase(), timeframe,
        start_time: startTime, end_time: endTime,
        strategy_id: strategyId,
        param_grid: paramGrid,
        sort_by: sortBy as BacktestSweepRequest["sort_by"],
        initial_balance: initialBalance, fee_rate: feeRate,
        slippage: slippage, position_size_pct: positionSizePct,
      };
      const data = await backtestApi.runSweep(req);
      setSweepResult(data);
      showToast(t("sweep.complete", { total: data.total_combinations, returned: data.returned }));
    } catch (err) {
      showToast(err instanceof Error ? err.message : t("sweep.failed"), "error");
    } finally {
      setSweepRunning(false);
    }
  }, [currentStrategy, sweepGrid, exchange, symbol, timeframe, startTime, endTime, strategyId, sortBy, initialBalance, feeRate, slippage, positionSizePct, t]);

  /* ---------------- 前推 Tab:前推验证 ---------------- */

  const runWalkForward = useCallback(async () => {
    setWfRunning(true);
    try {
      const req: BacktestWalkForwardRequest = {
        exchange, symbol: symbol.trim().toUpperCase(), timeframe,
        start_time: startTime, end_time: endTime,
        strategy_id: strategyId,
        params: strategyParams,
        test_window: testWindow,
        initial_balance: initialBalance, fee_rate: feeRate,
        slippage: slippage, position_size_pct: positionSizePct,
      };
      const data = await backtestApi.runWalkForward(req);
      setWfResult(data);
      showToast(t("wf.complete", { windows: data.total_windows, ratio: formatPercent(data.aggregate.consistency_ratio * 100, 1) }));
    } catch (err) {
      showToast(err instanceof Error ? err.message : t("wf.failed"), "error");
    } finally {
      setWfRunning(false);
    }
  }, [exchange, symbol, timeframe, startTime, endTime, strategyId, strategyParams, testWindow, initialBalance, feeRate, slippage, positionSizePct, t]);

  // 回测绩效指标带
  const metricItems = useMemo<KpiItem[]>(() => {
    if (!result) return [];
    return buildMetricItems(result.metrics, result.klines_count, t);
  }, [result, t]);

  const historyTotalPages = Math.max(1, Math.ceil(historyTotal / historyPageSize));

  /* ---------------- 表格列定义(声明式,DataTable 渲染)---------------- */

  /** 交易明细列。 */
  const tradeColumns = useMemo<ColumnDef<BacktestTrade>[]>(
    () => [
      {
        key: "entryTime",
        header: t("trades.entryTime"),
        render: (tr) => <span className="font-mono text-xs text-muted-foreground">{fmtTime(tr.entry_time)}</span>,
      },
      {
        key: "exitTime",
        header: t("trades.exitTime"),
        hideOnMobile: true,
        render: (tr) => <span className="font-mono text-xs text-muted-foreground">{fmtTime(tr.exit_time)}</span>,
      },
      {
        key: "side",
        header: t("trades.side"),
        render: (tr) => <Badge variant="outline" className="capitalize">{tr.side}</Badge>,
      },
      {
        key: "entryPrice",
        header: t("trades.entryPrice"),
        align: "right",
        render: (tr) => formatPrice(tr.entry_price),
      },
      {
        key: "exitPrice",
        header: t("trades.exitPrice"),
        align: "right",
        hideOnMobile: true,
        render: (tr) => formatPrice(tr.exit_price),
      },
      {
        key: "amount",
        header: t("trades.amount"),
        align: "right",
        hideOnMobile: true,
        render: (tr) => formatNumber(tr.amount, 6),
      },
      {
        key: "pnl",
        header: t("trades.pnl"),
        align: "right",
        render: (tr) => (
          <span className={cn("font-mono tabular-nums", pnlColorClass(tr.pnl))}>
            {tr.pnl >= 0 ? "+" : ""}{formatNumber(tr.pnl, 2)}
          </span>
        ),
      },
      {
        key: "pnlPct",
        header: t("trades.pnlPct"),
        align: "right",
        render: (tr) => (
          <span className={cn("font-mono tabular-nums", pnlColorClass(tr.pnl_pct))}>
            {formatPercent(tr.pnl_pct * 100, 2, true)}
          </span>
        ),
      },
    ],
    [t],
  );

  /** 寻优结果列。 */
  const sweepColumns = useMemo<ColumnDef<SweepResultItem>[]>(
    () => [
      {
        key: "rank",
        header: t("sweep.col.rank"),
        render: (_r, i) => <span className="font-mono text-xs text-muted-foreground">#{i + 1}</span>,
      },
      {
        key: "params",
        header: t("sweep.col.params"),
        render: (r) => (
          <span className="font-mono text-xs">
            {Object.entries(r.params).map(([k, v]) => `${k}=${v}`).join(", ")}
          </span>
        ),
      },
      {
        key: "totalReturn",
        header: t("sweep.col.totalReturn"),
        align: "right",
        render: (r) => (
          <span className={cn("font-mono tabular-nums", pnlColorClass(r.metrics.total_return))}>
            {formatPercent(r.metrics.total_return * 100, 2, true)}
          </span>
        ),
      },
      {
        key: "sharpe",
        header: t("sweep.col.sharpe"),
        align: "right",
        render: (r) => formatNumber(r.metrics.sharpe, 3),
      },
      {
        key: "maxDrawdown",
        header: t("sweep.col.maxDrawdown"),
        align: "right",
        hideOnMobile: true,
        render: (r) => (
          <span className={cn("font-mono tabular-nums", pnlColorClass(r.metrics.max_drawdown))}>
            {formatPercent(r.metrics.max_drawdown * 100, 2)}
          </span>
        ),
      },
      {
        key: "winRate",
        header: t("sweep.col.winRate"),
        align: "right",
        hideOnMobile: true,
        render: (r) => formatPercent(r.metrics.win_rate * 100, 1),
      },
      {
        key: "trades",
        header: t("sweep.col.trades"),
        align: "right",
        hideOnMobile: true,
        render: (r) => formatNumber(r.metrics.total_trades, 0),
      },
      {
        key: "profitFactor",
        header: t("sweep.col.profitFactor"),
        align: "right",
        render: (r) => formatNumber(r.metrics.profit_factor, 2),
      },
    ],
    [t],
  );

  /** 前推逐窗口列。 */
  const wfColumns = useMemo<ColumnDef<WalkForwardWindowResult>[]>(
    () => [
      {
        key: "window",
        header: t("wf.col.window"),
        render: (w) => <span className="font-mono text-xs text-muted-foreground">#{w.window_index + 1}</span>,
      },
      {
        key: "start",
        header: t("wf.col.start"),
        hideOnMobile: true,
        render: (w) => <span className="font-mono text-xs text-muted-foreground">{fmtTime(w.start_time).slice(5, 16)}</span>,
      },
      {
        key: "end",
        header: t("wf.col.end"),
        hideOnMobile: true,
        render: (w) => <span className="font-mono text-xs text-muted-foreground">{fmtTime(w.end_time).slice(5, 16)}</span>,
      },
      {
        key: "klines",
        header: t("wf.col.klines"),
        align: "right",
        hideOnMobile: true,
        render: (w) => formatNumber(w.klines_count, 0),
      },
      {
        key: "totalReturn",
        header: t("wf.col.totalReturn"),
        align: "right",
        render: (w) => (
          <span className={cn("font-mono tabular-nums", pnlColorClass(w.metrics.total_return))}>
            {formatPercent(w.metrics.total_return * 100, 2, true)}
          </span>
        ),
      },
      {
        key: "sharpe",
        header: t("wf.col.sharpe"),
        align: "right",
        render: (w) => formatNumber(w.metrics.sharpe, 3),
      },
      {
        key: "maxDrawdown",
        header: t("wf.col.maxDrawdown"),
        align: "right",
        render: (w) => (
          <span className={cn("font-mono tabular-nums", pnlColorClass(w.metrics.max_drawdown))}>
            {formatPercent(w.metrics.max_drawdown * 100, 2)}
          </span>
        ),
      },
      {
        key: "trades",
        header: t("wf.col.trades"),
        align: "right",
        render: (w) => formatNumber(w.metrics.total_trades, 0),
      },
    ],
    [t],
  );

  /** 历史列表列。 */
  const historyColumns = useMemo<ColumnDef<BacktestHistoryItem>[]>(
    () => [
      {
        key: "time",
        header: t("history.col.time"),
        render: (h) => <span className="font-mono text-xs text-muted-foreground">{fmtTime(new Date(h.created_at).getTime())}</span>,
      },
      {
        key: "strategy",
        header: t("history.col.strategy"),
        render: (h) => <Badge variant="secondary" className="font-mono">{h.strategy_id || "rsi"}</Badge>,
      },
      {
        key: "exchange",
        header: t("history.col.exchange"),
        hideOnMobile: true,
        render: (h) => h.exchange,
      },
      {
        key: "symbol",
        header: t("history.col.symbol"),
        render: (h) => <span className="font-mono">{h.symbol}</span>,
      },
      {
        key: "timeframe",
        header: t("history.col.timeframe"),
        hideOnMobile: true,
        render: (h) => <Badge variant="secondary">{h.timeframe}</Badge>,
      },
      {
        key: "initialBalance",
        header: t("history.col.initialBalance"),
        align: "right",
        hideOnMobile: true,
        render: (h) => formatNumber(h.initial_balance, 0),
      },
      {
        key: "totalReturn",
        header: t("history.col.totalReturn"),
        align: "right",
        render: (h) => {
          const tr = metricNum(h.metrics, "total_return");
          return (
            <span className={cn("font-mono tabular-nums", pnlColorClass(tr))}>
              {formatPercent(tr * 100, 2, true)}
            </span>
          );
        },
      },
      {
        key: "sharpe",
        header: t("history.col.sharpe"),
        align: "right",
        hideOnMobile: true,
        render: (h) => formatNumber(metricNum(h.metrics, "sharpe"), 3),
      },
      {
        key: "maxDrawdown",
        header: t("history.col.maxDrawdown"),
        align: "right",
        hideOnMobile: true,
        render: (h) => {
          const mdd = metricNum(h.metrics, "max_drawdown");
          return (
            <span className={cn("font-mono tabular-nums", pnlColorClass(mdd))}>
              {formatPercent(mdd * 100, 2)}
            </span>
          );
        },
      },
      {
        key: "trades",
        header: t("history.col.trades"),
        align: "right",
        hideOnMobile: true,
        render: (h) => formatNumber(metricNum(h.metrics, "total_trades"), 0),
      },
      {
        key: "actions",
        header: t("history.col.actions"),
        align: "right",
        render: (h) => (
          <Button variant="ghost" size="sm" onClick={() => viewHistoryItem(h)}>
            {t("history.view")}
          </Button>
        ),
      },
    ],
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [t],
  );

  // 加载中遮罩
  if (metaLoading) {
    return (
      <div className="flex h-[60vh] items-center justify-center gap-2 text-sm text-muted-foreground">
        <Loader2 className="h-5 w-5 animate-spin" />
        {t("loadingConfig")}
      </div>
    );
  }

  // 交易所/周期下拉选项(动态,零硬编码)
  const exchanges = meta?.supported_exchanges || ["binance"];
  const timeframes = meta?.supported_timeframes || ["1h"];

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<FlaskConical className="h-5 w-5" />}
      actions={
        <Badge variant="secondary" className="gap-1">
          <FlaskConical className="h-3.5 w-3.5" />
          {t("strategyCount", { count: strategies.length })}
        </Badge>
      }
    >
      <Tabs defaultValue="backtest">
        {/* 4-tab 紧凑布局:移动端 1×4(图标在上文字在下),桌面端水平排列 */}
        <TabsList className="mb-4 grid h-auto w-full grid-cols-4 gap-1 p-1 sm:mb-6 sm:inline-flex sm:h-10 sm:w-auto">
          <TabsTrigger value="backtest" className="flex-col gap-0.5 px-0.5 py-1 text-[10px] sm:flex-row sm:flex-none sm:gap-1.5 sm:px-3 sm:text-xs">
            <Play className="h-3 w-3 shrink-0" />
            <span className="truncate">{t("tabs.backtest")}</span>
          </TabsTrigger>
          <TabsTrigger value="sweep" className="flex-col gap-0.5 px-0.5 py-1 text-[10px] sm:flex-row sm:flex-none sm:gap-1.5 sm:px-3 sm:text-xs">
            <Search className="h-3 w-3 shrink-0" />
            <span className="truncate">{t("tabs.sweep")}</span>
          </TabsTrigger>
          <TabsTrigger value="walkforward" className="flex-col gap-0.5 px-0.5 py-1 text-[10px] sm:flex-row sm:flex-none sm:gap-1.5 sm:px-3 sm:text-xs">
            <GitBranch className="h-3 w-3 shrink-0" />
            <span className="truncate">{t("tabs.walkForward")}</span>
          </TabsTrigger>
          <TabsTrigger value="history" className="flex-col gap-0.5 px-0.5 py-1 text-[10px] sm:flex-row sm:flex-none sm:gap-1.5 sm:px-3 sm:text-xs">
            <History className="h-3 w-3 shrink-0" />
            <span className="truncate">{t("tabs.history")}</span>
          </TabsTrigger>
        </TabsList>

        {/* ---------------- 回测 Tab ---------------- */}
        <TabsContent value="backtest">
          <Section
            title={t("config.title")}
            subtitle={t("config.desc")}
            icon={<Settings2 className="h-4 w-4" />}
          >
            <div className="space-y-4">
              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
                <div className="space-y-1.5">
                  <Label className="text-xs text-muted-foreground">{t("field.strategy")}</Label>
                  <Select value={strategyId} onValueChange={setStrategyId}>
                    <SelectTrigger className="h-9"><SelectValue /></SelectTrigger>
                    <SelectContent>
                      {strategies.map((s) => (
                        <SelectItem key={s.name} value={s.name}>
                          {s.name} <span className="text-muted-foreground">({s.category})</span>
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
                <div className="space-y-1.5">
                  <Label className="text-xs text-muted-foreground">{t("field.exchange")}</Label>
                  <Select value={exchange} onValueChange={setExchange}>
                    <SelectTrigger className="h-9"><SelectValue /></SelectTrigger>
                    <SelectContent>
                      {exchanges.map((ex) => (
                        <SelectItem key={ex} value={ex}>{ex}</SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
                <div className="space-y-1.5">
                  <Label className="text-xs text-muted-foreground">{t("field.symbol")}</Label>
                  <Input className="h-9" value={symbol} onChange={(e) => setSymbol(e.target.value)} placeholder={t("field.symbolPlaceholder")} onKeyDown={(e) => { if (e.key === "Enter") runBacktest(); }} />
                </div>
                <div className="space-y-1.5">
                  <Label className="text-xs text-muted-foreground">{t("field.timeframe")}</Label>
                  <Select value={timeframe} onValueChange={setTimeframe}>
                    <SelectTrigger className="h-9"><SelectValue /></SelectTrigger>
                    <SelectContent>
                      {timeframes.map((tf) => (
                        <SelectItem key={tf} value={tf}>{tf}</SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
                <div className="space-y-1.5">
                  <Label className="text-xs text-muted-foreground">{t("field.initialBalance")}</Label>
                  <Input className="h-9" type="number" min={1} value={initialBalance} onChange={(e) => setInitialBalance(Number(e.target.value) || 0)} />
                </div>
                <div className="space-y-1.5">
                  <Label className="text-xs text-muted-foreground">{t("field.startTime")}</Label>
                  <Input className="h-9" type="datetime-local" value={startTime} onChange={(e) => setStartTime(e.target.value)} />
                </div>
                <div className="space-y-1.5">
                  <Label className="text-xs text-muted-foreground">{t("field.endTime")}</Label>
                  <Input className="h-9" type="datetime-local" value={endTime} onChange={(e) => setEndTime(e.target.value)} />
                </div>
                <div className="space-y-1.5">
                  <Label className="text-xs text-muted-foreground">{t("field.feeRate")}</Label>
                  <Input className="h-9" type="number" step={0.0001} min={0} max={0.01} value={feeRate} onChange={(e) => setFeeRate(Number(e.target.value) || 0)} />
                </div>
                <div className="space-y-1.5">
                  <Label className="text-xs text-muted-foreground">{t("field.slippage")}</Label>
                  <Input className="h-9" type="number" step={0.0001} min={0} max={0.01} value={slippage} onChange={(e) => setSlippage(Number(e.target.value) || 0)} />
                </div>
                <div className="space-y-1.5">
                  <Label className="text-xs text-muted-foreground">{t("field.positionSize")}</Label>
                  <Input className="h-9" type="number" step={0.05} min={0.01} max={1} value={positionSizePct} onChange={(e) => setPositionSizePct(Number(e.target.value) || 0)} />
                </div>
              </div>

              {/* 动态策略参数表单 */}
              {currentStrategy && (
                <>
                  <Separator />
                  <div className="space-y-2">
                    <div className="flex items-center gap-1.5 text-sm font-medium text-foreground">
                      <Settings2 className="h-3.5 w-3.5" />
                      {t("strategyParams", { desc: currentStrategy.description })}
                    </div>
                    <DynamicParamsForm
                      strategy={currentStrategy}
                      params={strategyParams}
                      onChange={(k, v) => setStrategyParams((prev) => ({ ...prev, [k]: v }))}
                    />
                  </div>
                </>
              )}

              <Separator />

              <div className="flex flex-wrap items-center gap-2">
                <Button onClick={runBacktest} disabled={running}>
                  {running ? <Loader2 className="h-4 w-4 animate-spin" /> : <Play className="h-4 w-4" />}
                  {running ? t("button.backtesting") : t("button.runBacktest")}
                </Button>
                <Button variant="outline" onClick={generateReport} disabled={reporting || !result?.equity_curve?.length}>
                  {reporting ? <Loader2 className="h-4 w-4 animate-spin" /> : <FileBarChart className="h-4 w-4" />}
                  {t("button.generateReport")}
                </Button>
                {result && (
                  <Badge variant="outline" className="ml-auto gap-1.5">
                    <span className="status-dot bg-success" />
                    {t("engineBadge", { engine: result.engine })}
                  </Badge>
                )}
              </div>
            </div>
          </Section>

          {error && (
            <div className="mb-4 flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger sm:mb-6">
              <AlertCircle className="h-4 w-4 shrink-0" />
              {error}
            </div>
          )}

          {result && (
            <>
              {/* 绩效指标带(非散装卡片):按指标阈值着色 */}
              <KpiStrip items={metricItems} />

              <Section
                title={t("equity.title")}
                subtitle={t("equity.desc")}
                icon={<TrendingUp className="h-4 w-4" />}
              >
                <EquityChart data={result.equity_curve} initialBalance={initialBalance} />
              </Section>

              <Section
                title={t("trades.title")}
                subtitle={t("trades.desc", { count: result.trades.length })}
                icon={<BarChart3 className="h-4 w-4" />}
                padded={false}
              >
                <DataTable
                  columns={tradeColumns}
                  rows={result.trades}
                  rowKey={(_tr, i) => i}
                  emptyTitle={t("trades.empty")}
                  className="max-h-[420px] overflow-auto"
                />
              </Section>
            </>
          )}

          {!result && !error && (
            <EmptyState
              icon={<FlaskConical className="h-5 w-5" />}
              title={t("emptyHint")}
              className="mb-4 rounded-lg border border-border bg-surface-2 sm:mb-6"
            />
          )}
        </TabsContent>

        {/* ---------------- 寻优 Tab ---------------- */}
        <TabsContent value="sweep">
          <Section
            title={t("sweep.title")}
            subtitle={t("sweep.desc")}
            icon={<Search className="h-4 w-4" />}
          >
            <div className="space-y-4">
              {currentStrategy && Object.keys(currentStrategy.config_schema.properties).length > 0 ? (
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-3">
                  {Object.entries(currentStrategy.config_schema.properties).map(([key, schema]) => (
                    <div key={key} className="space-y-1.5">
                      <Label className="text-xs text-muted-foreground">
                        {schema.title || key}
                        <span className="ml-1 text-muted-foreground/60">{t("sweep.defaultHint", { value: String(schema.default ?? "—") })}</span>
                      </Label>
                      <Input
                        className="h-9"
                        placeholder={t("sweep.placeholder")}
                        value={sweepGrid[key] || ""}
                        onChange={(e) => setSweepGrid((prev) => ({ ...prev, [key]: e.target.value }))}
                      />
                    </div>
                  ))}
                </div>
              ) : (
                <div className="text-sm text-muted-foreground">{t("noSweepParams")}</div>
              )}

              <Separator />

              <div className="flex flex-wrap items-center gap-3">
                <div className="flex items-center gap-2">
                  <Label className="text-xs text-muted-foreground">{t("sweep.sortBy")}</Label>
                  <Select value={sortBy} onValueChange={setSortBy}>
                    <SelectTrigger className="h-9 w-32"><SelectValue /></SelectTrigger>
                    <SelectContent>
                      <SelectItem value="sharpe">{t("sweep.sortSharpe")}</SelectItem>
                      <SelectItem value="total_return">{t("sweep.sortTotalReturn")}</SelectItem>
                      <SelectItem value="max_drawdown">{t("sweep.sortMaxDrawdown")}</SelectItem>
                      <SelectItem value="win_rate">{t("sweep.sortWinRate")}</SelectItem>
                      <SelectItem value="profit_factor">{t("sweep.sortProfitFactor")}</SelectItem>
                    </SelectContent>
                  </Select>
                </div>
                <Button onClick={runSweep} disabled={sweepRunning}>
                  {sweepRunning ? <Loader2 className="h-4 w-4 animate-spin" /> : <Search className="h-4 w-4" />}
                  {sweepRunning ? t("sweep.running") : t("sweep.run")}
                </Button>
                {meta && (
                  <span className="ml-auto text-xs text-muted-foreground">
                    {t("sweep.comboLimit", { count: meta.sweep_max_combinations })}
                  </span>
                )}
              </div>
            </div>
          </Section>

          {sweepResult && (
            <Section
              title={t("sweep.resultTitle")}
              subtitle={t("sweep.resultDesc", { total: sweepResult.total_combinations, sortBy: sweepResult.sort_by, returned: sweepResult.returned })}
              icon={<Trophy className="h-4 w-4" />}
              padded={false}
            >
              <DataTable
                columns={sweepColumns}
                rows={sweepResult.results}
                rowKey={(_r, i) => i}
                emptyTitle={t("sweep.noResults")}
                className="max-h-[520px] overflow-auto"
              />
            </Section>
          )}
        </TabsContent>

        {/* ---------------- 前推 Tab ---------------- */}
        <TabsContent value="walkforward">
          <Section
            title={t("wf.title")}
            subtitle={t("wf.desc")}
            icon={<GitBranch className="h-4 w-4" />}
          >
            <div className="space-y-4">
              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-3">
                <div className="space-y-1.5">
                  <Label className="text-xs text-muted-foreground">{t("wf.testWindow")}</Label>
                  <Input className="h-9" type="number" min={10} value={testWindow} onChange={(e) => setTestWindow(Number(e.target.value) || 100)} />
                </div>
                {meta && (
                  <div className="flex items-end text-xs text-muted-foreground">
                    {t("wf.minWindows", { count: meta.walk_forward_min_windows })}
                  </div>
                )}
              </div>
              <Button onClick={runWalkForward} disabled={wfRunning}>
                {wfRunning ? <Loader2 className="h-4 w-4 animate-spin" /> : <GitBranch className="h-4 w-4" />}
                {wfRunning ? t("wf.running") : t("wf.run")}
              </Button>
            </div>
          </Section>

          {wfResult && (
            <>
              {/* 聚合指标带 */}
              <KpiStrip
                items={[
                  { label: t("metric.consistency"), value: formatPercent(wfResult.aggregate.consistency_ratio * 100, 1), tone: wfResult.aggregate.consistency_ratio >= 0.6 ? "up" : "down" },
                  { label: t("metric.positive"), value: `${wfResult.aggregate.positive_windows} / ${wfResult.aggregate.total_windows}`, tone: "neutral" },
                  { label: t("metric.avgReturn"), value: formatPercent(wfResult.aggregate.avg_total_return * 100, 2, true), tone: wfResult.aggregate.avg_total_return > 0 ? "up" : "down" },
                  { label: t("metric.avgSharpe"), value: formatNumber(wfResult.aggregate.avg_sharpe, 3), tone: wfResult.aggregate.avg_sharpe > 1 ? "up" : "neutral" },
                ]}
              />

              <Section
                title={t("wf.windowsTitle")}
                subtitle={t("wf.windowsDesc", { total: wfResult.total_windows, window: wfResult.test_window })}
                icon={<Layers className="h-4 w-4" />}
                padded={false}
              >
                <DataTable
                  columns={wfColumns}
                  rows={wfResult.windows}
                  rowKey={(w) => w.window_index}
                  className="max-h-[520px] overflow-auto"
                />
              </Section>
            </>
          )}
        </TabsContent>

        {/* ---------------- 历史 Tab ---------------- */}
        <TabsContent value="history">
          <Section
            title={t("history.title")}
            subtitle={t("history.desc")}
            icon={<History className="h-4 w-4" />}
            padded={false}
            actions={
              <Button variant="outline" size="sm" onClick={() => loadHistory(historyPage)} disabled={historyLoading}>
                <RefreshCw className={cn("h-4 w-4", historyLoading && "animate-spin")} />
                {t("history.refresh")}
              </Button>
            }
          >
            <DataTable
              columns={historyColumns}
              rows={history}
              rowKey={(h) => h.id}
              loading={historyLoading && history.length === 0}
              emptyTitle={t("history.empty")}
            />
            <Separator />
            <div className="flex items-center justify-between p-3 text-sm text-muted-foreground">
              <span>{t("history.pageInfo", { total: historyTotal, page: historyPage, totalPages: historyTotalPages })}</span>
              <div className="flex items-center gap-2">
                <Button variant="outline" size="sm" onClick={() => loadHistory(historyPage - 1)} disabled={historyPage <= 1 || historyLoading}>
                  <ChevronLeft className="h-4 w-4" />
                  {t("history.prevPage")}
                </Button>
                <Button variant="outline" size="sm" onClick={() => loadHistory(historyPage + 1)} disabled={historyPage >= historyTotalPages || historyLoading}>
                  {t("history.nextPage")}
                  <ChevronRight className="h-4 w-4" />
                </Button>
              </div>
            </div>
          </Section>
        </TabsContent>
      </Tabs>

      {/* Toast 通知 */}
      {toast && (
        <div
          className={cn(
            "fixed bottom-6 right-6 z-50 flex items-center gap-2 rounded-md border px-4 py-2.5 text-sm shadow-lg",
            toast.type === "success" ? "border-success/30 bg-success/10 text-success" : "border-danger/30 bg-danger/10 text-danger",
          )}
        >
          {toast.type === "success" ? <RefreshCw className="h-4 w-4" /> : <AlertCircle className="h-4 w-4" />}
          {toast.msg}
        </div>
      )}
    </PageShell>
  );
}
