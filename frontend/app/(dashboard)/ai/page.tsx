"use client";

/**
 * AI 决策中心主页面(设计系统 v2 "Mission Control" 重写)。
 *
 * 功能层级(4-tab 菜单,与旧版逐项对齐,无遗漏):
 * 1. 发起分析 — 表单(symbol/exchange/trader/date) + SSE 进度条 + 分析结果
 * 2. 决策引擎配置 — AgentConfig(debate_rounds / analysts / memory 等)
 * 3. 实时价格 — 当前交易对盘口(bid/ask/spread/mid)+ 48h 趋势 + 五档深度
 * 4. 历史决策 — 决策列表 + 过滤 + 跳转回放页 + 策略记忆表
 *
 * 结构:PageShell → Tabs;MetricCard 散卡 → KpiStrip;手写 table → DataTable;
 * TerminalPanel → Section;硬编码中文 → i18n(ai 命名空间新增键)。
 */

import * as React from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { useTranslations } from "next-intl";
import {
  Brain,
  Loader2,
  AlertCircle,
  Play,
  RefreshCw,
  TrendingUp,
  TrendingDown,
  Minus,
  ScrollText,
  ShieldCheck,
  FileText,
  Lightbulb,
  Settings,
  Database,
  Save,
  ExternalLink,
  DollarSign,
  Activity,
  Target,
  Gauge,
} from "lucide-react";

import { Label } from "@/components/ui/label";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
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
  DialogHeader,
  DialogTitle,
  DialogDescription,
} from "@/components/ui/dialog";
import { ScrollArea } from "@/components/ui/scroll-area";
import { Separator } from "@/components/ui/separator";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";

import {
  aiApi,
  tradersApi,
  instrumentsApi,
  type AnalyzeResponse,
  type DecisionRead,
  type Trader,
  type AgentConfig,
  type StrategyMemoryRead,
  type AiStreamEvent,
  type OrderBookResponse,
} from "@/lib/api";
import { useStaticRefresh } from "@/lib/use-static-refresh";
import { PipelineProgressBar, type StageDef } from "@/components/ai/pipeline-progress-bar";
import { formatPrice } from "@/lib/format";
import { cn } from "@/lib/utils";
import {
  PageShell,
  Section,
  KpiStrip,
  DataTable,
  EmptyState,
  LiveBadge,
  Sparkline,
  type ColumnDef,
} from "@/components/terminal";

/** SSE 管线阶段顺序(供进度条按序展示)。 */
const PIPELINE_STAGES: StageDef[] = [
  { key: "market_data", label: "marketData", shortLabel: "行情" },
  { key: "analysts", label: "analysts", shortLabel: "分析" },
  { key: "debate", label: "debate", shortLabel: "辩论" },
  { key: "research", label: "research", shortLabel: "研究" },
  { key: "trader", label: "traderProposal", shortLabel: "下单" },
  { key: "risk", label: "riskDebate", shortLabel: "风控" },
  { key: "reflection", label: "reflection", shortLabel: "反思" },
  { key: "portfolio", label: "portfolioManager", shortLabel: "组合" },
  { key: "persist", label: "persist", shortLabel: "成交" },
];

type StageStatus = "pending" | "running" | "done" | "error";

/** 评级 → 颜色 / 图标映射。 */
function ratingTone(rating: string | null): {
  className: string;
  Icon: typeof TrendingUp;
} {
  const r = (rating ?? "").toLowerCase();
  if (r.includes("buy") || r.includes("overweight"))
    return { className: "text-success", Icon: TrendingUp };
  if (r.includes("sell") || r.includes("underweight"))
    return { className: "text-danger", Icon: TrendingDown };
  return { className: "text-muted-foreground", Icon: Minus };
}

function signalBadgeVariant(signal: string | null) {
  const s = (signal ?? "").toLowerCase();
  if (s.includes("buy") || s.includes("long")) return "success" as const;
  if (s.includes("sell") || s.includes("short")) return "danger" as const;
  return "muted" as const;
}

/** 从 decision_json 提取辩论上下文(2026-07-25 后持久化)。 */
function getDebateContext(d: DecisionRead): {
  hasContext: boolean;
  debate: Record<string, unknown> | null;
  analystReports: Record<string, unknown> | null;
} {
  const ctx = (d.decision_json as Record<string, Record<string, unknown>>)
    .context;
  if (!ctx || typeof ctx !== "object") {
    return { hasContext: false, debate: null, analystReports: null };
  }
  return {
    hasContext: true,
    debate: (ctx.debate as Record<string, unknown>) ?? null,
    analystReports: (ctx.analystReports as Record<string, unknown>) ?? null,
  };
}

function AiDecisionPageInner() {
  const t = useTranslations("ai");
  const tc = useTranslations("common");
  const router = useRouter();
  // solo-20260728-002:/ai/decisions 列表页深链(/ai?tab=history 直达历史决策 Tab)
  const searchParams = useSearchParams();
  const initialTab = searchParams.get("tab") ?? "analyze";

  // 分析表单
  const [symbol, setSymbol] = React.useState("BTC/USDT");
  const [exchange, setExchange] = React.useState("binance");
  const [traderId, setTraderId] = React.useState("");
  const [tradeDate, setTradeDate] = React.useState("");
  const [traders, setTraders] = React.useState<Trader[]>([]);

  const [analyzing, setAnalyzing] = React.useState(false);
  const [result, setResult] = React.useState<AnalyzeResponse | null>(null);
  const [analyzeError, setAnalyzeError] = React.useState<string | null>(null);

  // 历史决策(静态刷新)+ 交易员过滤
  const [symbolFilter, setSymbolFilter] = React.useState("");
  const [traderFilter, setTraderFilter] = React.useState("");
  const { data: decisions, loading, error, refresh, lastUpdated } =
    useStaticRefresh<DecisionRead[]>(
      () =>
        aiApi.listDecisions({
          symbol: symbolFilter || undefined,
          trader_id: traderFilter || undefined,
          limit: 50,
        }),
      { intervalSec: 0, immediate: true },
    );

  // 决策详情 Dialog(展示辩论历史)
  const [detailDecision, setDetailDecision] =
    React.useState<DecisionRead | null>(null);

  // SSE 实时进度(阶段 → 状态);分析启动时重置
  const [stageStatus, setStageStatus] = React.useState<
    Record<string, StageStatus>
  >({});
  const [progressPayload, setProgressPayload] = React.useState<
    Record<string, unknown>
  >({});
  const abortRef = React.useRef<AbortController | null>(null);

  // 决策引擎配置
  const [agentCfg, setAgentCfg] = React.useState<AgentConfig | null>(null);
  const [cfgSaving, setCfgSaving] = React.useState(false);
  const [cfgMsg, setCfgMsg] = React.useState<{ ok: boolean; text: string } | null>(
    null,
  );

  // 策略记忆
  const [memory, setMemory] = React.useState<StrategyMemoryRead[]>([]);
  const [memoryLoading, setMemoryLoading] = React.useState(false);

  // 实时价格(盘口)
  const [orderbook, setOrderbook] = React.useState<OrderBookResponse | null>(
    null,
  );
  const [obLoading, setObLoading] = React.useState(false);
  const [obError, setObError] = React.useState<string | null>(null);
  const [klineCloses, setKlineCloses] = React.useState<number[]>([]);

  // 加载交易员列表(供下拉选择 trader_id)
  React.useEffect(() => {
    tradersApi.list().then(setTraders).catch(() => {});
    aiApi.getAgentConfig().then(setAgentCfg).catch(() => {});
    loadMemory();
  }, []);

  // traderFilter 变化时刷新历史
  React.useEffect(() => {
    refresh();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [traderFilter]);

  // 卸载时中止未完成 SSE
  React.useEffect(() => {
    return () => abortRef.current?.abort();
  }, []);

  function loadMemory() {
    setMemoryLoading(true);
    aiApi
      .listMemory({ limit: 50 })
      .then(setMemory)
      .catch(() => {})
      .finally(() => setMemoryLoading(false));
  }

  const loadOrderbook = React.useCallback(async () => {
    if (!symbol.trim() || !exchange) return;
    setObLoading(true);
    setObError(null);
    try {
      const [ob, kl] = await Promise.all([
        instrumentsApi.orderbook({
          exchange: exchange.toLowerCase(),
          symbol: symbol.trim().toUpperCase(),
        }),
        instrumentsApi
          .klines({
            exchange: exchange.toLowerCase(),
            symbol: symbol.trim().toUpperCase(),
            timeframe: "1h",
            limit: 48,
          })
          .catch(() => null),
      ]);
      setOrderbook(ob);
      if (kl?.items?.length) {
        setKlineCloses(kl.items.map((k) => k.close));
      } else {
        setKlineCloses([]);
      }
    } catch (e) {
      setObError(e instanceof Error ? e.message : t("orderbookLoadFailed"));
      setOrderbook(null);
    } finally {
      setObLoading(false);
    }
  }, [symbol, exchange, t]);

  async function runAnalysis() {
    if (!symbol.trim()) {
      setAnalyzeError(tc("noData"));
      return;
    }
    abortRef.current?.abort();
    setAnalyzing(true);
    setAnalyzeError(null);
    setResult(null);
    // 重置进度:所有阶段置 pending
    const init: Record<string, StageStatus> = {};
    PIPELINE_STAGES.forEach((s) => (init[s.key] = "pending"));
    setStageStatus(init);
    setProgressPayload({});

    const controller = aiApi.streamAnalyze(
      {
        symbol: symbol.trim().toUpperCase(),
        exchange: exchange || "binance",
        trader_id: traderId || undefined,
        trade_date: tradeDate || undefined,
      },
      (ev: AiStreamEvent) => {
        // 进度事件:{stage, status, data}
        if ("stage" in ev) {
          setStageStatus((prev) => ({
            ...prev,
            [ev.stage]: ev.status === "start" ? "running" : ev.status,
          }));
          if (ev.status === "done") {
            setProgressPayload((prev) => ({ ...prev, [ev.stage]: ev.data }));
          }
        } else if (ev.event === "decision") {
          setResult(ev.data);
          setAnalyzing(false);
          refresh();
          loadMemory(); // 决策完成后刷新策略记忆
        } else if (ev.event === "error") {
          setAnalyzeError(ev.error || t("noHistory"));
          setAnalyzing(false);
        }
        // ev.event === "done" → 流结束,无需额外处理(decision/error 已收尾)
      },
      (err: Error) => {
        setAnalyzeError(err.message);
        setAnalyzing(false);
      },
    );
    abortRef.current = controller;
  }

  async function saveAgentConfig() {
    if (!agentCfg) return;
    setCfgSaving(true);
    setCfgMsg(null);
    try {
      const updated = await aiApi.updateAgentConfig(agentCfg);
      setAgentCfg(updated);
      setCfgMsg({ ok: true, text: t("cfgSaved") });
    } catch (e) {
      setCfgMsg({
        ok: false,
        text: e instanceof Error ? e.message : t("cfgSaveFailed"),
      });
    } finally {
      setCfgSaving(false);
    }
  }

  const tone = ratingTone(result?.rating ?? null);

  /** 历史决策表格列定义。 */
  const decisionColumns: ColumnDef<DecisionRead>[] = [
    {
      key: "timestamp",
      header: t("timestamp"),
      render: (d) => (
        <span className="whitespace-nowrap font-mono text-xs text-muted-foreground">
          {new Date(d.timestamp).toLocaleString("zh-CN", { hour12: false })}
        </span>
      ),
    },
    {
      key: "symbol",
      header: t("symbol"),
      render: (d) => (
        <span className="font-medium text-foreground">{d.symbol ?? "—"}</span>
      ),
    },
    {
      key: "rating",
      header: t("rating"),
      render: (d) => {
        const dt = ratingTone(d.rating);
        return (
          <span className={cn("inline-flex items-center gap-1 text-xs", dt.className)}>
            <dt.Icon className="h-3 w-3" />
            {d.rating ?? "—"}
          </span>
        );
      },
    },
    {
      key: "signal",
      header: t("signal"),
      hideOnMobile: true,
      render: (d) => (
        <Badge variant={signalBadgeVariant(d.signal)} className="text-[11px]">
          {d.signal ?? "—"}
        </Badge>
      ),
    },
    {
      key: "priceTarget",
      header: t("priceTarget"),
      align: "right",
      hideOnMobile: true,
      render: (d) => (
        <span className="text-xs">
          {d.price_target != null ? `$${d.price_target}` : "—"}
        </span>
      ),
    },
    {
      key: "summary",
      header: t("summary"),
      hideOnMobile: true,
      render: (d) => (
        <span className="block max-w-[320px] truncate text-xs text-muted-foreground">
          {d.executive_summary ?? "—"}
        </span>
      ),
    },
    {
      key: "actions",
      header: t("actions"),
      align: "right",
      render: (d) => (
        <div className="flex items-center justify-end gap-1">
          <Button
            variant="ghost"
            size="sm"
            className="h-7 px-2 text-xs"
            onClick={(e) => {
              e.stopPropagation();
              setDetailDecision(d);
            }}
          >
            {t("viewDetail")}
          </Button>
          <Button
            variant="outline"
            size="sm"
            className="h-7 px-2 text-xs"
            onClick={(e) => {
              e.stopPropagation();
              router.push(`/ai/decisions/${d.id}`);
            }}
            title={t("openReplay")}
          >
            <ExternalLink className="h-3 w-3" />
          </Button>
        </div>
      ),
    },
  ];

  /** 策略记忆表格列定义。 */
  const memoryColumns: ColumnDef<StrategyMemoryRead>[] = [
    {
      key: "timestamp",
      header: t("timestamp"),
      hideOnMobile: true,
      render: (m) => (
        <span className="whitespace-nowrap font-mono text-xs text-muted-foreground">
          {new Date(m.created_at).toLocaleString("zh-CN", { hour12: false })}
        </span>
      ),
    },
    {
      key: "symbol",
      header: t("symbol"),
      render: (m) => <span className="font-medium text-foreground">{m.symbol}</span>,
    },
    {
      key: "exchange",
      header: t("exchange"),
      hideOnMobile: true,
      render: (m) => <span className="text-xs text-muted-foreground">{m.exchange}</span>,
    },
    {
      key: "rating",
      header: t("rating"),
      render: (m) => {
        const dt = ratingTone(m.rating);
        return (
          <span className={cn("inline-flex items-center gap-1 text-xs", dt.className)}>
            <dt.Icon className="h-3 w-3" />
            {m.rating}
          </span>
        );
      },
    },
    {
      key: "realizedPnl",
      header: t("realizedPnl"),
      align: "right",
      render: (m) => (
        <span
          className={cn(
            "text-xs",
            m.realized_pnl == null
              ? "text-muted-foreground"
              : m.realized_pnl >= 0
                ? "text-success"
                : "text-danger",
          )}
        >
          {m.realized_pnl != null
            ? `${m.realized_pnl >= 0 ? "+" : ""}${m.realized_pnl.toFixed(4)}`
            : "—"}
        </span>
      ),
    },
    {
      key: "alpha",
      header: t("alpha"),
      align: "right",
      hideOnMobile: true,
      render: (m) => (
        <span
          className={cn(
            "text-xs",
            m.alpha == null
              ? "text-muted-foreground"
              : m.alpha >= 0
                ? "text-success"
                : "text-danger",
          )}
        >
          {m.alpha != null
            ? `${m.alpha >= 0 ? "+" : ""}${(m.alpha * 100).toFixed(2)}%`
            : "—"}
        </span>
      ),
    },
    {
      key: "reflection",
      header: t("reflection"),
      hideOnMobile: true,
      render: (m) => (
        <span className="block max-w-[360px] truncate text-xs text-muted-foreground">
          {m.reflection || "—"}
        </span>
      ),
    },
  ];

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<Brain className="h-5 w-5" />}
      status={<LiveBadge state={analyzing ? "connecting" : "live"} />}
    >
      {/* 4-tab 菜单 */}
      <Tabs defaultValue="analyze" className="space-y-4">
        <TabsList className="grid h-auto w-full grid-cols-4">
          <TabsTrigger
            value="analyze"
            className="flex flex-col gap-0.5 px-0.5 py-1 text-[10px] sm:flex-row sm:gap-1 sm:px-3 sm:text-xs"
          >
            <Brain className="h-3.5 w-3.5" />
            <span>{t("tabAnalyze")}</span>
          </TabsTrigger>
          <TabsTrigger
            value="config"
            className="flex flex-col gap-0.5 px-0.5 py-1 text-[10px] sm:flex-row sm:gap-1 sm:px-3 sm:text-xs"
          >
            <Settings className="h-3.5 w-3.5" />
            <span>{t("tabConfig")}</span>
          </TabsTrigger>
          <TabsTrigger
            value="price"
            className="flex flex-col gap-0.5 px-0.5 py-1 text-[10px] sm:flex-row sm:gap-1 sm:px-3 sm:text-xs"
          >
            <DollarSign className="h-3.5 w-3.5" />
            <span>{t("tabPrice")}</span>
          </TabsTrigger>
          <TabsTrigger
            value="history"
            className="flex flex-col gap-0.5 px-0.5 py-1 text-[10px] sm:flex-row sm:gap-1 sm:px-3 sm:text-xs"
          >
            <Database className="h-3.5 w-3.5" />
            <span>{t("tabHistory")}</span>
          </TabsTrigger>
        </TabsList>

        {/* ===== Tab 1:发起分析 ===== */}
        <TabsContent value="analyze" className="mt-4">
          <Section
            title={t("triggerAnalysis")}
            subtitle={t("analyzing")}
            icon={<Brain className="h-4 w-4" />}
          >
            <div className="space-y-4">
              {/* 表单(移动端一列) */}
              <div className="grid grid-cols-1 gap-3 lg:grid-cols-2 xl:grid-cols-4">
                <div className="grid gap-1.5">
                  <Label className="text-xs">{t("symbol")}</Label>
                  <Input
                    value={symbol}
                    onChange={(e) => setSymbol(e.target.value)}
                    placeholder="BTC/USDT"
                  />
                </div>
                <div className="grid gap-1.5">
                  <Label className="text-xs">{t("exchange")}</Label>
                  <Select value={exchange} onValueChange={setExchange}>
                    <SelectTrigger>
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {["binance", "okx", "bybit", "gate", "bitget", "deribit"].map(
                        (ex) => (
                          <SelectItem key={ex} value={ex}>
                            {ex}
                          </SelectItem>
                        ),
                      )}
                    </SelectContent>
                  </Select>
                </div>
                <div className="grid gap-1.5">
                  <Label className="text-xs">{t("trader")}</Label>
                  <Select value={traderId} onValueChange={setTraderId}>
                    <SelectTrigger>
                      <SelectValue placeholder="—" />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value=" ">—</SelectItem>
                      {traders.map((tr) => (
                        <SelectItem key={tr.id} value={tr.id}>
                          {tr.name}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
                <div className="grid gap-1.5">
                  <Label className="text-xs">{t("tradeDate")}</Label>
                  <Input
                    type="date"
                    value={tradeDate}
                    onChange={(e) => setTradeDate(e.target.value)}
                  />
                </div>
              </div>
              <div className="flex flex-wrap items-center gap-3">
                <Button onClick={runAnalysis} disabled={analyzing}>
                  {analyzing ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    <Play className="h-4 w-4" />
                  )}
                  {analyzing ? t("analyzing") : t("startAnalysis")}
                </Button>
                {analyzing && (
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => abortRef.current?.abort()}
                  >
                    {tc("cancel")}
                  </Button>
                )}
              </div>

              {/* SSE 实时进度条 */}
              {(analyzing || Object.keys(stageStatus).length > 0) && (
                <PipelineProgressBar
                  stages={PIPELINE_STAGES}
                  stageStatus={stageStatus}
                  stagePayload={progressPayload}
                  analyzing={analyzing}
                  t={t}
                />
              )}

              {analyzeError && (
                <div className="flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-xs text-danger">
                  <AlertCircle className="h-3.5 w-3.5 shrink-0" />
                  {analyzeError}
                </div>
              )}

              {/* 分析结果 */}
              {result && (
                <div className="rounded-lg border border-border bg-surface-3 p-4">
                  <div className="mb-3 flex items-center gap-2 text-sm font-medium text-foreground">
                    <tone.Icon className={cn("h-4 w-4", tone.className)} />
                    {t("result")} · {result.symbol} @ {result.exchange}
                  </div>
                  <KpiStrip
                    className="mb-3"
                    items={[
                      {
                        label: t("rating"),
                        value: result.rating,
                        tone: tone.className === "text-success"
                          ? "up"
                          : tone.className === "text-danger"
                            ? "down"
                            : "neutral",
                      },
                      { label: t("signal"), value: result.signal },
                      {
                        label: t("priceTarget"),
                        value:
                          result.price_target != null
                            ? `$${result.price_target}`
                            : "—",
                      },
                      { label: t("confidence"), value: result.time_horizon },
                    ]}
                  />
                  {/* 执行摘要 */}
                  <div className="grid gap-1">
                    <Label className="text-xs text-muted-foreground">
                      {t("summary")}
                    </Label>
                    <p className="text-sm leading-relaxed text-foreground">
                      {result.executive_summary}
                    </p>
                  </div>
                  {/* 投资逻辑 */}
                  {result.investment_thesis && (
                    <div className="mt-3 grid gap-1">
                      <Label className="flex items-center gap-1 text-xs text-muted-foreground">
                        <Lightbulb className="h-3 w-3" />
                        {t("investmentThesis")}
                      </Label>
                      <p className="whitespace-pre-wrap break-words text-sm leading-relaxed text-foreground/90">
                        {result.investment_thesis}
                      </p>
                    </div>
                  )}
                </div>
              )}

              {/* 无结果空态 */}
              {!result && !analyzing && !analyzeError && (
                <EmptyState
                  icon={<Brain className="h-5 w-5" />}
                  title={t("analyzeEmptyTitle")}
                  description={t("analyzeEmptyDesc")}
                  compact
                />
              )}
            </div>
          </Section>
        </TabsContent>

        {/* ===== Tab 2:决策引擎配置 ===== */}
        <TabsContent value="config" className="mt-4">
          <Section
            title={t("agentConfig")}
            subtitle={t("agentConfigDesc")}
            icon={<Settings className="h-4 w-4" />}
            actions={
              <Button
                onClick={saveAgentConfig}
                disabled={cfgSaving || !agentCfg}
                size="sm"
              >
                {cfgSaving ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <Save className="h-4 w-4" />
                )}
                {t("saveConfig")}
              </Button>
            }
          >
            {!agentCfg ? (
              <div className="space-y-3">
                {Array.from({ length: 4 }).map((_, i) => (
                  <div key={i} className="skeleton-shimmer h-10 rounded-md" />
                ))}
              </div>
            ) : (
              <div className="space-y-4">
                <div className="grid grid-cols-1 gap-3 lg:grid-cols-2 xl:grid-cols-3">
                  <div className="grid gap-1.5">
                    <Label className="text-xs">{t("debateRounds")}</Label>
                    <Input
                      type="number"
                      min={1}
                      max={5}
                      value={agentCfg.max_debate_rounds}
                      onChange={(e) =>
                        setAgentCfg({
                          ...agentCfg,
                          max_debate_rounds: Number(e.target.value) || 1,
                        })
                      }
                    />
                  </div>
                  <div className="grid gap-1.5">
                    <Label className="text-xs">{t("riskRounds")}</Label>
                    <Input
                      type="number"
                      min={1}
                      max={5}
                      value={agentCfg.max_risk_discuss_rounds}
                      onChange={(e) =>
                        setAgentCfg({
                          ...agentCfg,
                          max_risk_discuss_rounds: Number(e.target.value) || 1,
                        })
                      }
                    />
                  </div>
                  <div className="grid gap-1.5">
                    <Label className="text-xs">{t("memoryHistoryLimit")}</Label>
                    <Input
                      type="number"
                      min={1}
                      max={100}
                      value={agentCfg.memory_history_limit}
                      onChange={(e) =>
                        setAgentCfg({
                          ...agentCfg,
                          memory_history_limit: Number(e.target.value) || 10,
                        })
                      }
                    />
                  </div>
                  <div className="grid gap-1.5">
                    <Label className="text-xs">{t("reportTruncateChars")}</Label>
                    <Input
                      type="number"
                      min={200}
                      max={8000}
                      value={agentCfg.report_truncate_chars}
                      onChange={(e) =>
                        setAgentCfg({
                          ...agentCfg,
                          report_truncate_chars: Number(e.target.value) || 1500,
                        })
                      }
                    />
                  </div>
                  <div className="grid gap-1.5">
                    <Label className="text-xs">{t("memoryMaxEntries")}</Label>
                    <Input
                      type="number"
                      min={1}
                      max={1000}
                      value={agentCfg.memory_max_entries}
                      onChange={(e) =>
                        setAgentCfg({
                          ...agentCfg,
                          memory_max_entries: Number(e.target.value) || 100,
                        })
                      }
                    />
                  </div>
                  <div className="grid gap-1.5">
                    <Label className="text-xs">{t("maxTokens")}</Label>
                    <Input
                      type="number"
                      min={1}
                      max={8192}
                      placeholder="auto"
                      value={agentCfg.max_tokens ?? ""}
                      onChange={(e) =>
                        setAgentCfg({
                          ...agentCfg,
                          max_tokens: e.target.value ? Number(e.target.value) : null,
                        })
                      }
                    />
                  </div>
                </div>
                <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
                  <div className="flex items-center justify-between rounded-md border border-border px-3 py-2">
                    <Label className="text-xs">{t("memoryEnabled")}</Label>
                    <Switch
                      checked={agentCfg.memory_enabled}
                      onCheckedChange={(v) =>
                        setAgentCfg({ ...agentCfg, memory_enabled: v })
                      }
                    />
                  </div>
                  <div className="flex items-center justify-between rounded-md border border-border px-3 py-2">
                    <Label className="text-xs">{t("selectedAnalysts")}</Label>
                    <div className="flex flex-wrap gap-1">
                      {["market", "sentiment", "news"].map((a) => {
                        const on = agentCfg.selected_analysts.includes(a);
                        return (
                          <Badge
                            key={a}
                            variant={on ? "default" : "outline"}
                            className="cursor-pointer text-xs"
                            onClick={() =>
                              setAgentCfg({
                                ...agentCfg,
                                selected_analysts: on
                                  ? agentCfg.selected_analysts.filter(
                                      (x) => x !== a,
                                    )
                                  : [...agentCfg.selected_analysts, a],
                              })
                            }
                          >
                            {a}
                          </Badge>
                        );
                      })}
                    </div>
                  </div>
                </div>
                {cfgMsg && (
                  <div
                    className={cn(
                      "flex items-center gap-2 rounded-md border px-3 py-2 text-xs",
                      cfgMsg.ok
                        ? "border-success/30 bg-success/10 text-success"
                        : "border-danger/30 bg-danger/10 text-danger",
                    )}
                  >
                    {cfgMsg.ok ? (
                      <ShieldCheck className="h-3.5 w-3.5 shrink-0" />
                    ) : (
                      <AlertCircle className="h-3.5 w-3.5 shrink-0" />
                    )}
                    {cfgMsg.text}
                  </div>
                )}
              </div>
            )}
          </Section>
        </TabsContent>

        {/* ===== Tab 3:实时价格 ===== */}
        <TabsContent value="price" className="mt-4">
          <Section
            title={t("orderbookTitle")}
            subtitle={`${symbol || "—"} @ ${exchange || "—"}`}
            icon={<DollarSign className="h-4 w-4" />}
            actions={
              <Button
                variant="outline"
                size="sm"
                onClick={loadOrderbook}
                disabled={obLoading}
              >
                <RefreshCw
                  className={cn("h-4 w-4", obLoading && "animate-spin")}
                />
                {tc("refresh")}
              </Button>
            }
          >
            {obLoading && !orderbook ? (
              <div className="space-y-3">
                {Array.from({ length: 3 }).map((_, i) => (
                  <div key={i} className="skeleton-shimmer h-16 rounded-md" />
                ))}
              </div>
            ) : obError ? (
              <div className="flex flex-wrap items-center gap-3 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-xs text-danger">
                <AlertCircle className="h-3.5 w-3.5 shrink-0" />
                {obError}
                <Button
                  variant="outline"
                  size="sm"
                  className="h-7"
                  onClick={loadOrderbook}
                >
                  {tc("refresh")}
                </Button>
              </div>
            ) : !orderbook ? (
              <EmptyState
                icon={<DollarSign className="h-5 w-5" />}
                title={t("orderbookEmptyTitle")}
                description={t("orderbookEmptyDesc")}
                compact
              />
            ) : (
              <div className="space-y-4">
                {/* 盘口四项(一体指标带) */}
                <KpiStrip
                  className="mb-0"
                  items={[
                    {
                      label: t("bidPrice"),
                      value: `$${formatPrice(orderbook.bid)}`,
                      tone: "up",
                      visual:
                        klineCloses.length > 1 ? (
                          <Sparkline data={klineCloses} width={80} height={24} />
                        ) : undefined,
                    },
                    {
                      label: t("askPrice"),
                      value: `$${formatPrice(orderbook.ask)}`,
                      tone: "down",
                    },
                    {
                      label: t("spreadPrice"),
                      value: `$${formatPrice(orderbook.spread)}`,
                    },
                    {
                      label: t("midPrice"),
                      value: `$${formatPrice(orderbook.mid)}`,
                    },
                  ]}
                />

                {/* 趋势线 */}
                {klineCloses.length > 1 && (
                  <div className="rounded-lg border border-border bg-surface-3 p-3.5 sm:p-4">
                    <div className="mb-2 flex items-center justify-between">
                      <span className="text-xs font-medium text-muted-foreground">
                        {t("klineTrendTitle")}
                      </span>
                      <span className="text-[11px] text-muted-foreground">
                        {t("klineTrendCount", { count: klineCloses.length })}
                      </span>
                    </div>
                    <Sparkline
                      data={klineCloses}
                      width={800}
                      height={64}
                      className="w-full"
                    />
                  </div>
                )}

                {/* 盘口深度(买卖各 5 档) */}
                <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
                  <div className="rounded-lg border border-border bg-surface-3 p-3.5 sm:p-4">
                    <div className="mb-2 text-xs font-medium text-success">
                      {t("bidsTitle")}
                    </div>
                    <div className="space-y-1">
                      {orderbook.bids.slice(0, 5).map((b, i) => (
                        <div
                          key={i}
                          className="flex items-center justify-between font-mono text-xs"
                        >
                          <span className="text-success">
                            {formatPrice(b.price)}
                          </span>
                          <span className="text-muted-foreground">
                            {b.amount.toFixed(4)}
                          </span>
                        </div>
                      ))}
                    </div>
                  </div>
                  <div className="rounded-lg border border-border bg-surface-3 p-3.5 sm:p-4">
                    <div className="mb-2 text-xs font-medium text-danger">
                      {t("asksTitle")}
                    </div>
                    <div className="space-y-1">
                      {orderbook.asks.slice(0, 5).map((a, i) => (
                        <div
                          key={i}
                          className="flex items-center justify-between font-mono text-xs"
                        >
                          <span className="text-danger">
                            {formatPrice(a.price)}
                          </span>
                          <span className="text-muted-foreground">
                            {a.amount.toFixed(4)}
                          </span>
                        </div>
                      ))}
                    </div>
                  </div>
                </div>
              </div>
            )}
          </Section>
        </TabsContent>

        {/* ===== Tab 4:历史决策 ===== */}
        <TabsContent value="history" className="mt-4 space-y-0">
          {/* 历史决策表 */}
          <Section
            title={t("history")}
            icon={<Database className="h-4 w-4" />}
            padded={false}
            actions={
              <div className="flex flex-col gap-2 sm:flex-row sm:flex-wrap sm:items-center">
                <Input
                  className="h-8 w-full sm:w-36"
                  placeholder={t("symbol")}
                  value={symbolFilter}
                  onChange={(e) => setSymbolFilter(e.target.value)}
                  onKeyDown={(e) => e.key === "Enter" && refresh()}
                />
                <Select value={traderFilter} onValueChange={setTraderFilter}>
                  <SelectTrigger className="h-8 w-full sm:w-36">
                    <SelectValue placeholder={t("traderFilter")} />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value=" ">{t("allTraders")}</SelectItem>
                    {traders.map((tr) => (
                      <SelectItem key={tr.id} value={tr.id}>
                        {tr.name}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
                <Button
                  variant="outline"
                  size="sm"
                  className="h-8 w-full sm:w-auto"
                  onClick={refresh}
                  disabled={loading}
                >
                  <RefreshCw
                    className={cn("h-3.5 w-3.5", loading && "animate-spin")}
                  />
                  {tc("refresh")}
                </Button>
              </div>
            }
          >
            {error && !decisions ? (
              <div className="flex flex-wrap items-center gap-3 px-4 py-3 text-xs text-danger">
                <AlertCircle className="h-3.5 w-3.5 shrink-0" />
                {error.message}
                <Button
                  variant="outline"
                  size="sm"
                  className="h-7"
                  onClick={refresh}
                >
                  {tc("refresh")}
                </Button>
              </div>
            ) : (
              <DataTable
                columns={decisionColumns}
                rows={decisions ?? []}
                rowKey={(d) => d.id}
                loading={loading && !decisions}
                emptyTitle={t("noHistory")}
                onRowClick={(d) => router.push(`/ai/decisions/${d.id}`)}
              />
            )}
            {lastUpdated && (
              <div className="border-t border-border px-4 py-2 text-[11px] text-muted-foreground">
                {tc("refresh")}:{" "}
                {lastUpdated.toLocaleString("zh-CN", { hour12: false })}
              </div>
            )}
          </Section>

          {/* 策略记忆表 */}
          <Section
            title={t("strategyMemory")}
            subtitle={t("memoryDesc")}
            icon={<Lightbulb className="h-4 w-4" />}
            padded={false}
            actions={
              <Button
                variant="outline"
                size="sm"
                className="h-8"
                onClick={loadMemory}
                disabled={memoryLoading}
              >
                <RefreshCw
                  className={cn("h-3.5 w-3.5", memoryLoading && "animate-spin")}
                />
                {tc("refresh")}
              </Button>
            }
          >
            <DataTable
              columns={memoryColumns}
              rows={memory}
              rowKey={(m) => m.id}
              loading={memoryLoading && memory.length === 0}
              emptyTitle={t("noMemory")}
            />
          </Section>
        </TabsContent>
      </Tabs>

      {/* 决策详情 Dialog(展示多智能体辩论历史) */}
      <DecisionDetailDialog
        decision={detailDecision}
        onClose={() => setDetailDecision(null)}
        t={t}
      />
    </PageShell>
  );
}

/** 决策详情 Dialog:展示多智能体辩论链路(多方/空方/风控/分析师/交易员提案)。 */
function DecisionDetailDialog({
  decision,
  onClose,
  t,
}: {
  decision: DecisionRead | null;
  onClose: () => void;
  t: (key: string) => string;
}) {
  if (!decision) return null;
  const { hasContext, debate, analystReports } = getDebateContext(decision);

  const bullFinal = (debate?.bull_final as string) || "";
  const bearFinal = (debate?.bear_final as string) || "";
  const riskHistory = (debate?.risk_history as unknown[]) || [];
  const reflection = (debate?.reflection as string) || "";
  const traderProposal =
    (debate?.trader_proposal as Record<string, unknown>) || null;
  const researchPlan = (debate?.research_plan as Record<string, unknown>) || null;
  const exchange = (debate?.exchange as string) || "";
  const tradeDate = (debate?.trade_date as string) || "";

  return (
    <Dialog open={!!decision} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="flex max-h-[85vh] max-w-3xl flex-col">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Brain className="h-4 w-4 text-primary" />
            {decision.symbol ?? "—"} · {decision.rating ?? "—"}
            <Badge
              variant={signalBadgeVariant(decision.signal)}
              className="ml-1"
            >
              {decision.signal ?? "—"}
            </Badge>
          </DialogTitle>
          <DialogDescription>
            {new Date(decision.timestamp).toLocaleString("zh-CN", {
              hour12: false,
            })}
            {exchange && ` · ${t("exchangeLabel")}: ${exchange}`}
            {tradeDate && ` · ${t("decisionDate")}: ${tradeDate}`}
            {decision.model && ` · ${decision.model}`}
          </DialogDescription>
        </DialogHeader>

        <ScrollArea className="flex-1 pr-4">
          <div className="space-y-4 pb-4">
            {/* 执行摘要 */}
            <div className="grid gap-1">
              <Label className="text-xs text-muted-foreground">
                {t("summary")}
              </Label>
              <p className="text-sm leading-relaxed text-foreground">
                {decision.executive_summary ?? "—"}
              </p>
            </div>

            {/* 目标价 / 入场价 / 止损价 */}
            <div className="grid grid-cols-1 gap-3 lg:grid-cols-3">
              <div className="grid gap-1">
                <Label className="text-xs text-muted-foreground">
                  {t("priceTarget")}
                </Label>
                <div className="font-mono text-sm text-foreground">
                  {decision.price_target != null
                    ? `$${decision.price_target}`
                    : "—"}
                </div>
              </div>
              <div className="grid gap-1">
                <Label className="text-xs text-muted-foreground">
                  {t("entryPrice")}
                </Label>
                <div className="font-mono text-sm text-foreground">
                  {traderProposal?.entry_price != null
                    ? `$${traderProposal.entry_price}`
                    : "—"}
                </div>
              </div>
              <div className="grid gap-1">
                <Label className="text-xs text-muted-foreground">
                  {t("stopLoss")}
                </Label>
                <div className="font-mono text-sm text-danger">
                  {traderProposal?.stop_loss != null
                    ? `$${traderProposal.stop_loss}`
                    : "—"}
                </div>
              </div>
            </div>

            <Separator />

            {!hasContext ? (
              <div className="flex items-center gap-2 rounded-md border border-border bg-muted/30 px-3 py-3 text-xs text-muted-foreground">
                <AlertCircle className="h-3.5 w-3.5" />
                {t("noDebateContext")}
              </div>
            ) : (
              <>
                {/* 多方最终陈述 */}
                {bullFinal && (
                  <DebateBlock
                    icon={<TrendingUp className="h-4 w-4 text-success" />}
                    title={t("bullFinal")}
                    content={bullFinal}
                  />
                )}
                {/* 空方最终陈述 */}
                {bearFinal && (
                  <DebateBlock
                    icon={<TrendingDown className="h-4 w-4 text-danger" />}
                    title={t("bearFinal")}
                    content={bearFinal}
                  />
                )}
                {/* 风控辩论 */}
                {riskHistory.length > 0 && (
                  <DebateBlock
                    icon={<ShieldCheck className="h-4 w-4 text-warning" />}
                    title={t("riskHistory")}
                    content={riskHistory
                      .map(
                        (r, i) =>
                          `#${i + 1}: ${typeof r === "string" ? r : JSON.stringify(r)}`,
                      )
                      .join("\n\n")}
                  />
                )}
                {/* 分析师报告 */}
                {analystReports &&
                  Object.keys(analystReports).length > 0 && (
                    <DebateBlock
                      icon={<FileText className="h-4 w-4 text-primary" />}
                      title={t("analystReports")}
                      content={Object.entries(analystReports)
                        .map(
                          ([k, v]) =>
                            `## ${k}\n${typeof v === "string" ? v : JSON.stringify(v, null, 2)}`,
                        )
                        .join("\n\n---\n\n")}
                    />
                  )}
                {/* 交易员提案 */}
                {traderProposal && (
                  <DebateBlock
                    icon={<ScrollText className="h-4 w-4 text-muted-foreground" />}
                    title={t("traderProposal")}
                    content={JSON.stringify(traderProposal, null, 2)}
                    mono
                  />
                )}
                {/* 研究计划 */}
                {researchPlan && (
                  <DebateBlock
                    icon={<FileText className="h-4 w-4 text-muted-foreground" />}
                    title={t("researchPlan")}
                    content={JSON.stringify(researchPlan, null, 2)}
                    mono
                  />
                )}
                {/* 历史反思 */}
                {reflection && (
                  <DebateBlock
                    icon={<Lightbulb className="h-4 w-4 text-warning" />}
                    title={t("reflection")}
                    content={reflection}
                  />
                )}
              </>
            )}
          </div>
        </ScrollArea>
      </DialogContent>
    </Dialog>
  );
}

/** 辩论块:图标 + 标题 + 内容(预格式化或纯文本)。 */
function DebateBlock({
  icon,
  title,
  content,
  mono = false,
}: {
  icon: React.ReactNode;
  title: string;
  content: string;
  mono?: boolean;
}) {
  return (
    <div className="grid gap-1.5">
      <Label className="flex items-center gap-1.5 text-xs font-medium text-foreground">
        {icon}
        {title}
      </Label>
      <div
        className={cn(
          "max-h-72 min-w-0 overflow-auto whitespace-pre-wrap break-all rounded-md border border-border bg-muted/20 p-3 text-xs leading-relaxed text-foreground/90",
          mono && "font-mono",
        )}
      >
        {content}
      </div>
    </div>
  );
}

/** 默认导出:Suspense 包裹(useSearchParams 深链需要,next build 硬性要求)。 */
export default function AiDecisionPage() {
  return (
    <React.Suspense fallback={null}>
      <AiDecisionPageInner />
    </React.Suspense>
  );
}
