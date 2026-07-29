"use client";

/**
 * 策略自进化页(QF-P1-2d,设计系统 v2 "Mission Control" 重写)。
 *
 * 功能(与旧版逐项对齐,无遗漏):
 *  - RL 训练触发(POST /rl/train,字段对齐 RLTrainRequest)
 *  - GA 寻优触发(POST /ga/optimize,字段对齐 GAOptimizeRequest)
 *  - 进化日志列表(GET /logs,展示 type/status/approved/metrics,分页)
 *  - 手动晋升(POST /promote,字段对齐 PromoteRequest)
 *
 * 数据来自 evolutionApi:trainRL / optimizeGA / logs / promote。
 * 结构:PageShell → KpiStrip → RL/GA 双表单 Section → 日志 DataTable → 晋升 Dialog。
 */

import * as React from "react";
import { useCallback, useEffect, useState } from "react";
import { useTranslations } from "next-intl";
import {
  Dna,
  RefreshCw,
  Loader2,
  AlertCircle,
  Sparkles,
  TrendingUp,
  Rocket,
  History,
  CheckCircle2,
  XCircle,
  Play,
} from "lucide-react";
import { toast } from "@/components/ui/toast";

import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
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
  DialogFooter,
} from "@/components/ui/dialog";

import { evolutionApi, tradersApi, type Trader } from "@/lib/api";
import { formatNumber, formatDateTime } from "@/lib/format";
import { cn } from "@/lib/utils";
import {
  PageShell,
  Section,
  KpiStrip,
  DataTable,
  type ColumnDef,
} from "@/components/terminal";

/** 进化日志(后端 EvolutionLogRead,扩展自宽松 EvolutionLog)。 */
interface EvolutionLogItem {
  id: string;
  type: string;
  status: string;
  approved: boolean;
  trader_id?: string | null;
  before_metrics: Record<string, unknown>;
  after_metrics: Record<string, unknown>;
  detail: Record<string, unknown>;
  created_at: string;
}

/** 训练状态徽章色调。 */
function statusTone(status: string): {
  variant: "default" | "success" | "warning" | "danger" | "outline";
  label: string;
} {
  const s = (status ?? "").toLowerCase();
  if (s === "succeeded" || s === "completed" || s === "done")
    return { variant: "success", label: "成功" };
  if (s === "running" || s === "training")
    return { variant: "default", label: "运行中" };
  if (s === "failed" || s === "error")
    return { variant: "danger", label: "失败" };
  if (s === "pending" || s === "queued")
    return { variant: "warning", label: "排队中" };
  return { variant: "outline", label: status };
}

const ALGORITHMS = ["ppo", "sac"] as const;
const PRESETS = ["trend", "grid", "rl_env"] as const;

export default function EvolutionPage() {
  const t = useTranslations("evolutionPage");

  // 交易员列表(用于 trader_id 下拉)
  const [traders, setTraders] = useState<Trader[]>([]);
  useEffect(() => {
    tradersApi
      .list()
      .then((list) => setTraders(list ?? []))
      .catch(() => {
        // 交易员加载失败不阻塞页面
      });
  }, []);

  // ---- RL 训练表单 ----
  const [rlForm, setRlForm] = useState({
    trader_id: "",
    strategy_id: "rl_ppo_btc",
    exchange: "binance",
    symbol: "BTC/USDT",
    timeframe: "1h",
    limit: 1000,
    algorithm: "ppo" as (typeof ALGORITHMS)[number],
    total_timesteps: 100_000,
    use_ccxt: false,
    is_testnet: false,
    seed: "" as string | number,
  });
  const [rlSubmitting, setRlSubmitting] = useState(false);

  // ---- GA 寻优表单 ----
  const [gaForm, setGaForm] = useState({
    strategy_id: "",
    preset: "trend" as (typeof PRESETS)[number] | "",
    klines_source: {
      exchange: "binance",
      symbol: "BTC/USDT",
      timeframe: "1h",
      limit: 1000,
      use_ccxt: false,
    },
    trader_id: "" as string,
    seed: "" as string | number,
  });
  const [gaSubmitting, setGaSubmitting] = useState(false);

  // ---- 晋升对话框 ----
  const [promoteOpen, setPromoteOpen] = useState(false);
  const [promoteForm, setPromoteForm] = useState({
    strategy_id: "",
    version: "" as string | number,
    traffic_pct: 100,
  });
  const [promoteSubmitting, setPromoteSubmitting] = useState(false);

  // ---- 日志列表 ----
  const [logs, setLogs] = useState<EvolutionLogItem[]>([]);
  const [logsLoading, setLogsLoading] = useState(true);
  const [logsError, setLogsError] = useState<string | null>(null);
  const [logPage, setLogPage] = useState(1);
  const [logTotal, setLogTotal] = useState(0);
  const LOG_PAGE_SIZE = 20;

  const loadLogs = useCallback(async () => {
    setLogsLoading(true);
    setLogsError(null);
    try {
      const data = await evolutionApi.logs({
        page: logPage,
        page_size: LOG_PAGE_SIZE,
      });
      const items = (Array.isArray(data) ? data : (data as unknown as { items?: EvolutionLogItem[] })?.items ?? []) as EvolutionLogItem[];
      setLogs(items);
      setLogTotal((data as unknown as { total?: number })?.total ?? items.length);
    } catch (err) {
      setLogsError(err instanceof Error ? err.message : "加载进化日志失败");
    } finally {
      setLogsLoading(false);
    }
  }, [logPage]);

  useEffect(() => {
    loadLogs();
  }, [loadLogs]);

  // ---- 提交 RL 训练 ----
  async function handleSubmitRL() {
    if (!rlForm.trader_id) {
      toast.error(t("rlTraderIdRequired"));
      return;
    }
    if (!rlForm.strategy_id) {
      toast.error(t("rlStrategyIdRequired"));
      return;
    }
    setRlSubmitting(true);
    try {
      const payload: Record<string, unknown> = {
        trader_id: rlForm.trader_id,
        strategy_id: rlForm.strategy_id,
        exchange: rlForm.exchange,
        symbol: rlForm.symbol,
        timeframe: rlForm.timeframe,
        limit: Number(rlForm.limit),
        algorithm: rlForm.algorithm,
        total_timesteps: Number(rlForm.total_timesteps),
        use_ccxt: rlForm.use_ccxt,
        is_testnet: rlForm.is_testnet,
      };
      if (rlForm.seed !== "") payload.seed = Number(rlForm.seed);
      const result = await evolutionApi.trainRL(payload);
      toast.success(t("rlSubmitted"));
      console.log("[Evolution] RL train result:", result);
      // 跳到日志区刷新
      setLogPage(1);
      await loadLogs();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "RL 训练提交失败");
    } finally {
      setRlSubmitting(false);
    }
  }

  // ---- 提交 GA 寻优 ----
  async function handleSubmitGA() {
    if (!gaForm.strategy_id) {
      toast.error(t("gaStrategyIdRequired"));
      return;
    }
    setGaSubmitting(true);
    try {
      const payload: Record<string, unknown> = {
        strategy_id: gaForm.strategy_id,
        klines_source: {
          exchange: gaForm.klines_source.exchange,
          symbol: gaForm.klines_source.symbol,
          timeframe: gaForm.klines_source.timeframe,
          limit: Number(gaForm.klines_source.limit),
          use_ccxt: gaForm.klines_source.use_ccxt,
        },
      };
      if (gaForm.preset) payload.preset = gaForm.preset;
      if (gaForm.trader_id) payload.trader_id = gaForm.trader_id;
      if (gaForm.seed !== "") payload.seed = Number(gaForm.seed);
      const result = await evolutionApi.optimizeGA(payload);
      toast.success(t("gaSubmitted"));
      console.log("[Evolution] GA optimize result:", result);
      setLogPage(1);
      await loadLogs();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "GA 寻优提交失败");
    } finally {
      setGaSubmitting(false);
    }
  }

  // ---- 提交晋升 ----
  async function handleSubmitPromote() {
    if (!promoteForm.strategy_id) {
      toast.error(t("promoteStrategyIdRequired"));
      return;
    }
    setPromoteSubmitting(true);
    try {
      const payload: Record<string, unknown> = {
        strategy_id: promoteForm.strategy_id,
        traffic_pct: Number(promoteForm.traffic_pct),
      };
      if (promoteForm.version !== "")
        payload.version = Number(promoteForm.version);
      const result = await evolutionApi.promote(payload);
      toast.success(t("promoteSubmitted"));
      console.log("[Evolution] promote result:", result);
      setPromoteOpen(false);
      setPromoteForm({ strategy_id: "", version: "", traffic_pct: 100 });
      await loadLogs();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "晋升失败");
    } finally {
      setPromoteSubmitting(false);
    }
  }

  // 派生
  const logTotalPages = Math.max(1, Math.ceil(logTotal / LOG_PAGE_SIZE));
  const succeededCount = logs.filter((l) =>
    ["succeeded", "completed", "done"].includes((l.status ?? "").toLowerCase()),
  ).length;
  const runningCount = logs.filter((l) =>
    ["running", "training", "pending", "queued"].includes(
      (l.status ?? "").toLowerCase(),
    ),
  ).length;
  const approvedCount = logs.filter((l) => l.approved).length;

  /** 日志表格列定义。 */
  const logColumns: ColumnDef<EvolutionLogItem>[] = [
    {
      key: "type",
      header: t("logType"),
      render: (log) => (
        <Badge variant="outline" className="font-mono text-[11px]">
          {log.type}
        </Badge>
      ),
    },
    {
      key: "status",
      header: t("logStatus"),
      render: (log) => {
        const tone = statusTone(log.status);
        return <Badge variant={tone.variant}>{tone.label}</Badge>;
      },
    },
    {
      key: "approved",
      header: t("logApproved"),
      render: (log) =>
        log.approved ? (
          <CheckCircle2 className="h-4 w-4 text-success" />
        ) : (
          <XCircle className="h-4 w-4 text-muted-foreground" />
        ),
    },
    {
      key: "trader",
      header: t("logTraderId"),
      hideOnMobile: true,
      render: (log) => (
        <span className="font-mono text-[11px]">
          {log.trader_id ? log.trader_id.slice(0, 8) : "—"}
        </span>
      ),
    },
    {
      key: "metrics",
      header: t("logMetrics"),
      hideOnMobile: true,
      render: (log) => (
        <MetricsView before={log.before_metrics} after={log.after_metrics} />
      ),
    },
    {
      key: "createdAt",
      header: t("logCreatedAt"),
      render: (log) => (
        <span className="text-xs text-muted-foreground">
          {formatDateTime(log.created_at)}
        </span>
      ),
    },
  ];

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<Dna className="h-5 w-5" />}
      actions={
        <>
          <Button
            variant="outline"
            size="sm"
            onClick={() => setPromoteOpen(true)}
          >
            <Rocket className="h-4 w-4" />
            {t("promoteButton")}
          </Button>
          <Button
            variant="outline"
            size="sm"
            onClick={loadLogs}
            disabled={logsLoading}
          >
            <RefreshCw
              className={cn("h-4 w-4", logsLoading && "animate-spin")}
            />
            {t("refresh")}
          </Button>
        </>
      }
    >
      {logsError && (
        <div className="mb-4 flex flex-wrap items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger">
          <AlertCircle className="h-4 w-4 shrink-0" />
          <span className="flex-1">{logsError}</span>
          <Button variant="outline" size="sm" onClick={loadLogs}>
            <RefreshCw className="h-3 w-3" />
            {t("retry")}
          </Button>
        </div>
      )}

      {/* 一体式 KPI 指标带:日志总数 / 成功 / 进行中 / 已通过 */}
      <KpiStrip
        items={[
          { label: t("kpiTotal"), value: String(logTotal) },
          { label: t("kpiSucceeded"), value: String(succeededCount), tone: "up" },
          { label: t("kpiRunning"), value: String(runningCount) },
          { label: t("kpiApproved"), value: String(approvedCount) },
        ]}
      />

      {/* RL 训练 + GA 寻优 双表单分区(移动端单列) */}
      <div className="grid gap-4 sm:gap-6 lg:grid-cols-2">
        {/* RL 训练 */}
        <Section
          title={t("rlTitle")}
          subtitle={t("rlDescription")}
          icon={<Sparkles className="h-4 w-4" />}
          className="mb-0"
        >
          <div className="space-y-3">
            <div className="space-y-1.5">
              <Label>{t("traderId")}</Label>
              <Select
                value={rlForm.trader_id || "none"}
                onValueChange={(v) =>
                  setRlForm({ ...rlForm, trader_id: v === "none" ? "" : v })
                }
              >
                <SelectTrigger>
                  <SelectValue placeholder={t("selectTrader")} />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="none">{t("none")}</SelectItem>
                  {traders.map((tr) => (
                    <SelectItem key={tr.id} value={tr.id}>
                      {tr.name}({tr.exchange}/{tr.symbols[0] ?? "?"})
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>

            <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
              <div className="space-y-1.5">
                <Label>{t("strategyId")}</Label>
                <Input
                  value={rlForm.strategy_id}
                  onChange={(e) =>
                    setRlForm({ ...rlForm, strategy_id: e.target.value })
                  }
                />
              </div>
              <div className="space-y-1.5">
                <Label>{t("algorithm")}</Label>
                <Select
                  value={rlForm.algorithm}
                  onValueChange={(v) =>
                    setRlForm({
                      ...rlForm,
                      algorithm: v as (typeof ALGORITHMS)[number],
                    })
                  }
                >
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {ALGORITHMS.map((a) => (
                      <SelectItem key={a} value={a}>
                        {a.toUpperCase()}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            </div>

            <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
              <div className="space-y-1.5">
                <Label>{t("exchange")}</Label>
                <Input
                  value={rlForm.exchange}
                  onChange={(e) =>
                    setRlForm({ ...rlForm, exchange: e.target.value })
                  }
                />
              </div>
              <div className="space-y-1.5">
                <Label>{t("symbol")}</Label>
                <Input
                  value={rlForm.symbol}
                  onChange={(e) =>
                    setRlForm({ ...rlForm, symbol: e.target.value })
                  }
                />
              </div>
            </div>

            <div className="grid grid-cols-1 gap-3 lg:grid-cols-3">
              <div className="space-y-1.5">
                <Label>{t("timeframe")}</Label>
                <Input
                  value={rlForm.timeframe}
                  onChange={(e) =>
                    setRlForm({ ...rlForm, timeframe: e.target.value })
                  }
                />
              </div>
              <div className="space-y-1.5">
                <Label>{t("klinesLimit")}</Label>
                <Input
                  type="number"
                  min={50}
                  max={10000}
                  value={rlForm.limit}
                  onChange={(e) =>
                    setRlForm({ ...rlForm, limit: Number(e.target.value) })
                  }
                />
              </div>
              <div className="space-y-1.5">
                <Label>{t("seed")}</Label>
                <Input
                  type="number"
                  placeholder={t("seedPlaceholder")}
                  value={rlForm.seed}
                  onChange={(e) =>
                    setRlForm({ ...rlForm, seed: e.target.value })
                  }
                />
              </div>
            </div>

            <div className="space-y-1.5">
              <Label>{t("totalTimesteps")}</Label>
              <Input
                type="number"
                min={1000}
                step={10000}
                value={rlForm.total_timesteps}
                onChange={(e) =>
                  setRlForm({
                    ...rlForm,
                    total_timesteps: Number(e.target.value),
                  })
                }
              />
              <p className="text-xs text-muted-foreground">
                {t("totalTimestepsHint")}
              </p>
            </div>

            <div className="flex items-center gap-4 pt-1">
              <label className="flex items-center gap-2 text-xs text-foreground">
                <input
                  type="checkbox"
                  checked={rlForm.use_ccxt}
                  onChange={(e) =>
                    setRlForm({ ...rlForm, use_ccxt: e.target.checked })
                  }
                  className="h-3.5 w-3.5"
                />
                {t("useCcxt")}
              </label>
              <label className="flex items-center gap-2 text-xs text-foreground">
                <input
                  type="checkbox"
                  checked={rlForm.is_testnet}
                  onChange={(e) =>
                    setRlForm({ ...rlForm, is_testnet: e.target.checked })
                  }
                  className="h-3.5 w-3.5"
                />
                {t("isTestnet")}
              </label>
            </div>

            <Button
              className="w-full"
              onClick={handleSubmitRL}
              disabled={rlSubmitting}
            >
              {rlSubmitting ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Play className="h-4 w-4" />
              )}
              {t("rlSubmit")}
            </Button>
          </div>
        </Section>

        {/* GA 寻优 */}
        <Section
          title={t("gaTitle")}
          subtitle={t("gaDescription")}
          icon={<TrendingUp className="h-4 w-4" />}
          className="mb-0"
        >
          <div className="space-y-3">
            <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
              <div className="space-y-1.5">
                <Label>{t("strategyId")}</Label>
                <Input
                  placeholder="sma_cross / bollinger"
                  value={gaForm.strategy_id}
                  onChange={(e) =>
                    setGaForm({ ...gaForm, strategy_id: e.target.value })
                  }
                />
              </div>
              <div className="space-y-1.5">
                <Label>{t("preset")}</Label>
                <Select
                  value={gaForm.preset || "none"}
                  onValueChange={(v) =>
                    setGaForm({
                      ...gaForm,
                      preset: v === "none" ? "" : (v as (typeof PRESETS)[number]),
                    })
                  }
                >
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="none">{t("customParamSpace")}</SelectItem>
                    {PRESETS.map((p) => (
                      <SelectItem key={p} value={p}>
                        {p}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            </div>

            <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
              <div className="space-y-1.5">
                <Label>{t("exchange")}</Label>
                <Input
                  value={gaForm.klines_source.exchange}
                  onChange={(e) =>
                    setGaForm({
                      ...gaForm,
                      klines_source: {
                        ...gaForm.klines_source,
                        exchange: e.target.value,
                      },
                    })
                  }
                />
              </div>
              <div className="space-y-1.5">
                <Label>{t("symbol")}</Label>
                <Input
                  value={gaForm.klines_source.symbol}
                  onChange={(e) =>
                    setGaForm({
                      ...gaForm,
                      klines_source: {
                        ...gaForm.klines_source,
                        symbol: e.target.value,
                      },
                    })
                  }
                />
              </div>
            </div>

            <div className="grid grid-cols-1 gap-3 lg:grid-cols-3">
              <div className="space-y-1.5">
                <Label>{t("timeframe")}</Label>
                <Input
                  value={gaForm.klines_source.timeframe}
                  onChange={(e) =>
                    setGaForm({
                      ...gaForm,
                      klines_source: {
                        ...gaForm.klines_source,
                        timeframe: e.target.value,
                      },
                    })
                  }
                />
              </div>
              <div className="space-y-1.5">
                <Label>{t("klinesLimit")}</Label>
                <Input
                  type="number"
                  min={50}
                  max={10000}
                  value={gaForm.klines_source.limit}
                  onChange={(e) =>
                    setGaForm({
                      ...gaForm,
                      klines_source: {
                        ...gaForm.klines_source,
                        limit: Number(e.target.value),
                      },
                    })
                  }
                />
              </div>
              <div className="space-y-1.5">
                <Label>{t("seed")}</Label>
                <Input
                  type="number"
                  placeholder={t("seedPlaceholder")}
                  value={gaForm.seed}
                  onChange={(e) =>
                    setGaForm({ ...gaForm, seed: e.target.value })
                  }
                />
              </div>
            </div>

            <div className="space-y-1.5">
              <Label>{t("traderIdOptional")}</Label>
              <Select
                value={gaForm.trader_id || "none"}
                onValueChange={(v) =>
                  setGaForm({ ...gaForm, trader_id: v === "none" ? "" : v })
                }
              >
                <SelectTrigger>
                  <SelectValue placeholder={t("selectTrader")} />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="none">{t("none")}</SelectItem>
                  {traders.map((tr) => (
                    <SelectItem key={tr.id} value={tr.id}>
                      {tr.name}({tr.exchange})
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>

            <label className="flex items-center gap-2 text-xs text-foreground">
              <input
                type="checkbox"
                checked={gaForm.klines_source.use_ccxt}
                onChange={(e) =>
                  setGaForm({
                    ...gaForm,
                    klines_source: {
                      ...gaForm.klines_source,
                      use_ccxt: e.target.checked,
                    },
                  })
                }
                className="h-3.5 w-3.5"
              />
              {t("useCcxt")}
            </label>

            <Button
              className="w-full"
              onClick={handleSubmitGA}
              disabled={gaSubmitting}
            >
              {gaSubmitting ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Play className="h-4 w-4" />
              )}
              {t("gaSubmit")}
            </Button>
          </div>
        </Section>
      </div>

      {/* 进化日志 */}
      <Section
        title={t("logsTitle")}
        subtitle={t("logsDescription")}
        icon={<History className="h-4 w-4" />}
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
        <div className="max-h-[640px] overflow-auto">
          <DataTable
            columns={logColumns}
            rows={logs}
            rowKey={(log) => log.id}
            loading={logsLoading}
            emptyTitle={t("logsEmpty")}
          />
        </div>

        {/* 分页 */}
        {!logsLoading && logs.length > 0 && (
          <div className="flex items-center justify-between border-t border-border px-3.5 py-2.5 sm:px-4">
            <span className="text-xs text-muted-foreground">
              {t("pageInfo", { page: logPage, total: logTotalPages })}
            </span>
            <div className="flex gap-2">
              <Button
                variant="outline"
                size="sm"
                className="h-7"
                onClick={() => setLogPage((p) => Math.max(1, p - 1))}
                disabled={logPage <= 1 || logsLoading}
              >
                {t("prev")}
              </Button>
              <Button
                variant="outline"
                size="sm"
                className="h-7"
                onClick={() =>
                  setLogPage((p) => Math.min(logTotalPages, p + 1))
                }
                disabled={logPage >= logTotalPages || logsLoading}
              >
                {t("next")}
              </Button>
            </div>
          </div>
        )}
      </Section>

      {/* 晋升对话框 */}
      <Dialog open={promoteOpen} onOpenChange={setPromoteOpen}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <Rocket className="h-4 w-4 text-primary" />
              {t("promoteTitle")}
            </DialogTitle>
            <DialogDescription>{t("promoteDescription")}</DialogDescription>
          </DialogHeader>
          <div className="space-y-3">
            <div className="space-y-1.5">
              <Label>{t("strategyId")}</Label>
              <Input
                placeholder="rl_ppo_btc / sma_cross"
                value={promoteForm.strategy_id}
                onChange={(e) =>
                  setPromoteForm({
                    ...promoteForm,
                    strategy_id: e.target.value,
                  })
                }
              />
            </div>
            <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
              <div className="space-y-1.5">
                <Label>{t("version")}</Label>
                <Input
                  type="number"
                  placeholder={t("versionPlaceholder")}
                  value={promoteForm.version}
                  onChange={(e) =>
                    setPromoteForm({
                      ...promoteForm,
                      version: e.target.value,
                    })
                  }
                />
              </div>
              <div className="space-y-1.5">
                <Label>{t("trafficPct")}</Label>
                <Input
                  type="number"
                  min={0}
                  max={100}
                  step={5}
                  value={promoteForm.traffic_pct}
                  onChange={(e) =>
                    setPromoteForm({
                      ...promoteForm,
                      traffic_pct: Number(e.target.value),
                    })
                  }
                />
              </div>
            </div>
          </div>
          <DialogFooter>
            <Button
              variant="outline"
              onClick={() => setPromoteOpen(false)}
              disabled={promoteSubmitting}
            >
              {t("cancel")}
            </Button>
            <Button onClick={handleSubmitPromote} disabled={promoteSubmitting}>
              {promoteSubmitting ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Rocket className="h-4 w-4" />
              )}
              {t("promoteConfirm")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </PageShell>
  );
}

/** 指标对比显示组件(展示 before/after 关键指标)。 */
function MetricsView({
  before,
  after,
}: {
  before: Record<string, unknown>;
  after: Record<string, unknown>;
}) {
  const keys = Array.from(
    new Set([...Object.keys(before), ...Object.keys(after)]),
  ).slice(0, 4);
  if (keys.length === 0) {
    return <span className="text-xs text-muted-foreground">—</span>;
  }
  return (
    <div className="flex flex-wrap gap-2">
      {keys.map((k) => {
        const bv = before[k];
        const av = after[k];
        const numBv = typeof bv === "number" ? bv : null;
        const numAv = typeof av === "number" ? av : null;
        const diff =
          numBv != null && numAv != null ? numAv - numBv : null;
        const positive = diff != null && diff >= 0;
        return (
          <span
            key={k}
            className="rounded-md border border-border bg-muted/20 px-2 py-0.5 text-[11px]"
            title={`${k}: ${bv ?? "—"} → ${av ?? "—"}`}
          >
            <span className="text-muted-foreground">{k}:</span>{" "}
            <span className="font-mono">{formatNumber(numAv ?? 0, 3)}</span>
            {diff != null && (
              <span
                className={cn(
                  "ml-1 font-mono",
                  positive ? "text-success" : "text-danger",
                )}
              >
                ({positive ? "+" : ""}
                {formatNumber(diff, 3)})
              </span>
            )}
          </span>
        );
      })}
    </div>
  );
}
