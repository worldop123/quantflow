"use client";

/**
 * 开发者「策略回测」页面(设计系统 v2 "Mission Control" 重写)。
 *
 * 调用 backtestApi(与 /backtest 共用后端):
 * - getMeta:获取交易所 / 周期 / 默认值(零硬编码,从 settings 派生);
 * - listStrategies:列出已注册策略(供下拉选择);
 * - run:执行回测,返回 metrics + equity_curve。
 *
 * 开发者角色(developer)无法访问 /analysis 组的 /backtest,
 * 此页面提供等价能力(简化版,聚焦策略验证)。
 *
 * 结构:PageShell → Section 参数表单 → 结果区(信息行 + KpiStrip 6 项)/ EmptyState。
 */

import { useCallback, useEffect, useState } from "react";
import {
  FlaskConical,
  RefreshCw,
  AlertCircle,
  Play,
  CheckCircle2,
} from "lucide-react";
import { useTranslations } from "next-intl";

import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  backtestApi,
  type BacktestMeta,
  type StrategiesResponse,
  type BacktestRunResponse,
} from "@/lib/api";
import { formatPercent, formatNumber } from "@/lib/format";
import { cn } from "@/lib/utils";
import {
  PageShell,
  Section,
  KpiStrip,
  EmptyState,
} from "@/components/terminal";

/* ----------------------------- 工具 ----------------------------- */

/** 指标方向着色。 */
function signedTone(v: number): "up" | "down" | "neutral" {
  if (v > 0) return "up";
  if (v < 0) return "down";
  return "neutral";
}

/* ----------------------------- 页面 ----------------------------- */

export default function DevBacktestPage() {
  const t = useTranslations("devBacktestPage");
  const [meta, setMeta] = useState<BacktestMeta | null>(null);
  const [strategies, setStrategies] = useState<StrategiesResponse | null>(null);
  const [metaLoading, setMetaLoading] = useState(true);
  const [metaError, setMetaError] = useState<string | null>(null);

  // 表单状态
  const [strategyId, setStrategyId] = useState("");
  const [exchange, setExchange] = useState("");
  const [symbol, setSymbol] = useState("BTC/USDT");
  const [timeframe, setTimeframe] = useState("");
  const [startTime, setStartTime] = useState("");
  const [endTime, setEndTime] = useState("");
  const [initialBalance, setInitialBalance] = useState("10000");

  // 运行状态
  const [running, setRunning] = useState(false);
  const [runError, setRunError] = useState<string | null>(null);
  const [result, setResult] = useState<BacktestRunResponse | null>(null);

  const loadMeta = useCallback(async () => {
    setMetaLoading(true);
    setMetaError(null);
    try {
      const [m, s] = await Promise.all([
        backtestApi.getMeta(),
        backtestApi.listStrategies(),
      ]);
      setMeta(m);
      setStrategies(s);
      // 默认值:首选项
      if (m.supported_exchanges.length > 0)
        setExchange((prev) => prev || m.supported_exchanges[0]);
      if (m.supported_timeframes.length > 0)
        setTimeframe((prev) => prev || m.supported_timeframes[0]);
      if (s.strategies.length > 0)
        setStrategyId((prev) => prev || s.strategies[0].name);
    } catch (err) {
      setMetaError(err instanceof Error ? err.message : t("loadMetaFailed"));
    } finally {
      setMetaLoading(false);
    }
  }, [t]);

  useEffect(() => {
    loadMeta();
  }, [loadMeta]);

  async function handleRun() {
    if (!strategyId || !exchange || !symbol || !timeframe) {
      setRunError(t("errorIncomplete"));
      return;
    }
    if (!startTime || !endTime) {
      setRunError(t("errorNoTimeRange"));
      return;
    }
    setRunning(true);
    setRunError(null);
    setResult(null);
    try {
      const res = await backtestApi.run({
        strategy_id: strategyId,
        exchange,
        symbol,
        timeframe,
        start_time: new Date(startTime).toISOString(),
        end_time: new Date(endTime).toISOString(),
        initial_balance: Number(initialBalance) || 10000,
      });
      setResult(res);
    } catch (err) {
      setRunError(err instanceof Error ? err.message : t("runFailed"));
    } finally {
      setRunning(false);
    }
  }

  const m = result?.metrics;

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<FlaskConical className="h-5 w-5" />}
      actions={
        <Button
          variant="outline"
          size="sm"
          onClick={loadMeta}
          disabled={metaLoading}
        >
          <RefreshCw className={cn("h-4 w-4", metaLoading && "animate-spin")} />
          {t("refreshStrategies")}
        </Button>
      }
    >
      {metaError && (
        <div className="mb-4 flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger sm:mb-6">
          <AlertCircle className="h-4 w-4 shrink-0" />
          {metaError}
        </div>
      )}

      {/* 回测参数表单(移动端单列) */}
      <Section
        title={t("formTitle")}
        subtitle={t("formDesc")}
        icon={<FlaskConical className="h-4 w-4" />}
      >
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
          {/* 策略 */}
          <div className="space-y-1.5">
            <Label className="text-xs">{t("form.strategy")}</Label>
            <Select value={strategyId} onValueChange={setStrategyId}>
              <SelectTrigger>
                <SelectValue placeholder={t("form.strategyPlaceholder")} />
              </SelectTrigger>
              <SelectContent>
                {(strategies?.strategies ?? []).map((s) => (
                  <SelectItem key={s.name} value={s.name}>
                    {s.name}
                    <span className="ml-1 text-xs text-muted-foreground">
                      · {s.category}
                    </span>
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          {/* 交易所 */}
          <div className="space-y-1.5">
            <Label className="text-xs">{t("form.exchange")}</Label>
            <Select value={exchange} onValueChange={setExchange}>
              <SelectTrigger>
                <SelectValue placeholder={t("form.exchangePlaceholder")} />
              </SelectTrigger>
              <SelectContent>
                {(meta?.supported_exchanges ?? []).map((ex: string) => (
                  <SelectItem key={ex} value={ex}>
                    {ex}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          {/* 周期 */}
          <div className="space-y-1.5">
            <Label className="text-xs">{t("form.timeframe")}</Label>
            <Select value={timeframe} onValueChange={setTimeframe}>
              <SelectTrigger>
                <SelectValue placeholder={t("form.timeframePlaceholder")} />
              </SelectTrigger>
              <SelectContent>
                {(meta?.supported_timeframes ?? []).map((tf: string) => (
                  <SelectItem key={tf} value={tf}>
                    {tf}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          {/* 交易对 */}
          <div className="space-y-1.5">
            <Label htmlFor="symbol" className="text-xs">
              {t("form.symbol")}
            </Label>
            <Input
              id="symbol"
              value={symbol}
              onChange={(e) => setSymbol(e.target.value)}
              placeholder={t("form.symbolPlaceholder")}
            />
          </div>

          {/* 起止时间 */}
          <div className="space-y-1.5">
            <Label htmlFor="start" className="text-xs">
              {t("form.start")}
            </Label>
            <Input
              id="start"
              type="datetime-local"
              value={startTime}
              onChange={(e) => setStartTime(e.target.value)}
            />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="end" className="text-xs">
              {t("form.end")}
            </Label>
            <Input
              id="end"
              type="datetime-local"
              value={endTime}
              onChange={(e) => setEndTime(e.target.value)}
            />
          </div>

          {/* 初始资金 */}
          <div className="space-y-1.5">
            <Label htmlFor="balance" className="text-xs">
              {t("form.balance")}
            </Label>
            <Input
              id="balance"
              type="number"
              min="0"
              value={initialBalance}
              onChange={(e) => setInitialBalance(e.target.value)}
            />
          </div>

          {/* 运行按钮 */}
          <div className="flex items-end">
            <Button
              className="w-full"
              onClick={handleRun}
              disabled={running || metaLoading || !strategyId}
            >
              {running ? (
                <>
                  <RefreshCw className="h-4 w-4 animate-spin" />
                  {t("running")}
                </>
              ) : (
                <>
                  <Play className="h-4 w-4" />
                  {t("run")}
                </>
              )}
            </Button>
          </div>
        </div>
      </Section>

      {runError && (
        <div className="mb-4 flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger sm:mb-6">
          <AlertCircle className="h-4 w-4 shrink-0" />
          {runError}
        </div>
      )}

      {/* 回测结果 */}
      {result && m && (
        <Section
          title={t("resultTitle")}
          subtitle={t("resultSummary", {
            engine: result.engine,
            count: result.klines_count,
          })}
          icon={<CheckCircle2 className="h-4 w-4 text-success" />}
          actions={
            <span className="font-mono text-xs text-muted-foreground">
              {t("resultStrategy", { id: result.strategy_id })}
            </span>
          }
        >
          <KpiStrip
            className="mb-0"
            items={[
              {
                label: t("metrics.totalReturn"),
                value: formatPercent(m.total_return * 100, 2, true),
                tone: signedTone(m.total_return),
              },
              {
                label: t("metrics.annualReturn"),
                value: formatPercent(m.annual_return * 100, 2, true),
                tone: signedTone(m.annual_return),
              },
              {
                label: t("metrics.sharpe"),
                value: formatNumber(m.sharpe, 2),
                tone: signedTone(m.sharpe),
              },
              {
                label: t("metrics.maxDrawdown"),
                value: formatPercent(m.max_drawdown * 100),
                tone: m.max_drawdown > 0 ? "down" : "neutral",
              },
              {
                label: t("metrics.winRate"),
                value: formatPercent(m.win_rate * 100, 1),
              },
              {
                label: t("metrics.totalTrades"),
                value: m.total_trades ?? 0,
                hint: t("profitFactor", {
                  value: formatNumber(m.profit_factor, 2),
                }),
              },
            ]}
          />
        </Section>
      )}

      {/* 空态:未运行回测 */}
      {!result && !runError && (
        <EmptyState
          icon={<FlaskConical className="h-5 w-5" />}
          title={t("emptyTitle")}
          description={t("emptyDesc")}
        />
      )}
    </PageShell>
  );
}
