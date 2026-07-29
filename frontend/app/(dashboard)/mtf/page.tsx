"use client";

/**
 * 多周期共振分析看板(设计系统 v2 "Mission Control" 重写)。
 *
 * 功能保留(与旧版逐项对齐):
 * - 查询条件:交易所 / 币种(Enter 触发)/ 周期预设 + 开始分析
 * - 共振评分 5 项(趋势 / 动量 / 结构 / 波动率 / 综合)— KpiStrip
 * - 方向偏置 Badge + 综合共振分 + 置信度加权
 * - 共振热力图(横轴=周期,纵轴=维度,红→黄→绿渐变)
 * - 预设管理(保存 / 删除 / 列表)
 * - 各周期指标明细表格(RSI / MACD / EMA / ATR / 最新价)
 * - Toast 通知 + 错误提示
 *
 * 数据来自 mtfApi.analyzeSymbol() / listPresets() / savePreset() / deletePreset()。
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Activity,
  RefreshCw,
  Loader2,
  AlertCircle,
  TrendingUp,
  TrendingDown,
  Layers,
  Save,
  Trash2,
  Plus,
  Target,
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
  mtfApi,
  type MtfResult,
  type MtfPresetsResponse,
  type MtfTimeframeIndicators,
  type MtfResonancePerTimeframe,
} from "@/lib/api";
import { formatNumber, formatPrice } from "@/lib/format";
import { cn } from "@/lib/utils";
import {
  PageShell,
  Section,
  KpiStrip,
  DataTable,
  EmptyState,
  type ColumnDef,
} from "@/components/terminal";

/** 支持的交易所(与后端 Exchange 枚举一致)。 */
const EXCHANGES = ["binance", "okx", "bybit", "gate", "bitget", "deribit"];

/** 热力图四个维度。 */
const DIMENSIONS = [
  { key: "trend", label: "趋势" },
  { key: "momentum", label: "动量" },
  { key: "structure", label: "结构" },
  { key: "volatility", label: "波动率" },
] as const;

type DimensionKey = (typeof DIMENSIONS)[number]["key"];

/** 评分 → HSL 颜色:0=红 / 50=黄 / 100=绿。 */
function scoreColor(score: number | null): string {
  if (score === null || Number.isNaN(score)) return "hsl(var(--muted))";
  const s = Math.max(0, Math.min(100, score));
  return `hsl(${(s / 100) * 120}, 70%, 42%)`;
}

const clamp = (v: number) => Math.max(0, Math.min(100, v));

/** 从指标字典中提取快 EMA(ema20 优先,降级 ema12)与慢 EMA(ema50)。 */
function getEmas(
  per: MtfResonancePerTimeframe | undefined,
  ind: MtfTimeframeIndicators | undefined,
): { fast: number | null; slow: number | null } {
  const ema = per?.ema ?? ind?.ema ?? null;
  const fast = ema?.ema20 ?? ema?.ema12 ?? null;
  const slow = ema?.ema50 ?? null;
  return { fast, slow };
}

/** 计算热力图单个格子(周期 × 维度)的评分 [0, 100],数据不足返回 null。 */
function deriveCellScore(
  dim: DimensionKey,
  tf: string,
  result: MtfResult,
): number | null {
  const per = result.resonance.per_timeframe?.[tf];
  const ind = result.per_timeframe_indicators?.[tf];
  const { fast, slow } = getEmas(per, ind);
  const price = per?.price_last ?? ind?.price_last ?? null;
  const rsi = per?.rsi14 ?? ind?.rsi14 ?? null;
  const atr = per?.atr14 ?? ind?.atr14 ?? null;

  switch (dim) {
    case "trend": {
      if (fast === null || slow === null || slow === 0) return null;
      const diffPct = ((fast - slow) / slow) * 100;
      return clamp(50 + diffPct * 5);
    }
    case "momentum": {
      if (rsi === null) return null;
      return clamp(rsi);
    }
    case "structure": {
      if (price === null || slow === null || slow === 0) return null;
      const diffPct = ((price - slow) / slow) * 100;
      return clamp(50 + diffPct * 5);
    }
    case "volatility": {
      if (atr === null || price === null || price === 0) return null;
      const atrPct = (atr / price) * 100;
      return clamp(100 - atrPct * 8);
    }
    default:
      return null;
  }
}

/** Toast 通知。 */
interface ToastState {
  msg: string;
  type: "success" | "error";
  id: number;
}

export default function MtfPage() {
  const [exchange, setExchange] = useState("binance");
  const [symbol, setSymbol] = useState("BTC/USDT");
  const [presetName, setPresetName] = useState("full");
  const [result, setResult] = useState<MtfResult | null>(null);
  const [presets, setPresets] = useState<MtfPresetsResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [presetsLoading, setPresetsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [toast, setToast] = useState<ToastState | null>(null);

  const [newPresetName, setNewPresetName] = useState("");
  const [savingPreset, setSavingPreset] = useState(false);
  const [deletingPreset, setDeletingPreset] = useState<string | null>(null);

  function showToast(msg: string, type: "success" | "error" = "success") {
    setToast({ msg, type, id: Date.now() });
    setTimeout(() => setToast(null), 3000);
  }

  const loadPresets = useCallback(async () => {
    setPresetsLoading(true);
    try {
      const data = await mtfApi.listPresets();
      setPresets(data);
    } catch (err) {
      showToast(
        err instanceof Error ? err.message : "加载周期预设失败",
        "error",
      );
    } finally {
      setPresetsLoading(false);
    }
  }, []);

  useEffect(() => {
    loadPresets();
  }, [loadPresets]);

  const loadAnalysis = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await mtfApi.analyzeSymbol({
        exchange,
        symbol: symbol.trim().toUpperCase(),
        preset_name: presetName || undefined,
      });
      setResult(data);
      if (data.note) {
        showToast(data.note, "error");
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : "共振分析失败";
      setError(msg);
      showToast(msg, "error");
    } finally {
      setLoading(false);
    }
  }, [exchange, symbol, presetName]);

  const currentTimeframes = useMemo(() => {
    if (result?.timeframes?.length) return result.timeframes;
    const builtin = presets?.builtin?.[presetName];
    if (builtin?.length) return builtin;
    const tenant = presets?.tenant?.[presetName];
    if (tenant?.length) return tenant;
    return [];
  }, [result, presets, presetName]);

  const presetOptions = useMemo(() => {
    const builtin = presets?.builtin ?? {};
    const tenant = presets?.tenant ?? {};
    return { builtin, tenant };
  }, [presets]);

  async function handleSavePreset() {
    const name = newPresetName.trim();
    if (!name) {
      showToast("请输入预设名称", "error");
      return;
    }
    if (!currentTimeframes.length) {
      showToast("当前无周期组合可保存,请先执行分析", "error");
      return;
    }
    setSavingPreset(true);
    try {
      await mtfApi.savePreset({ name, timeframes: currentTimeframes });
      showToast(`预设 "${name}" 已保存`);
      setNewPresetName("");
      await loadPresets();
    } catch (err) {
      showToast(
        err instanceof Error ? err.message : "保存预设失败",
        "error",
      );
    } finally {
      setSavingPreset(false);
    }
  }

  async function handleDeletePreset(name: string) {
    setDeletingPreset(name);
    try {
      await mtfApi.deletePreset(name);
      showToast(`预设 "${name}" 已删除`);
      if (presetName === name) setPresetName("full");
      await loadPresets();
    } catch (err) {
      showToast(
        err instanceof Error ? err.message : "删除预设失败",
        "error",
      );
    } finally {
      setDeletingPreset(null);
    }
  }

  // 共振评分指标带
  const scoreItems = useMemo(() => {
    const r = result?.resonance;
    const defs = [
      { key: "trend", label: "趋势共振", value: r?.trend ?? null },
      { key: "momentum", label: "动量共振", value: r?.momentum ?? null },
      { key: "structure", label: "结构共振", value: r?.structure ?? null },
      { key: "volatility", label: "波动率共振", value: r?.volatility ?? null },
      {
        key: "composite",
        label: "综合共振",
        value: r?.composite ?? result?.composite_resonance ?? null,
      },
    ];
    return defs.map((d) => {
      const v = d.value;
      const tone: "up" | "down" | "neutral" =
        v === null ? "neutral" : v < 40 ? "down" : v < 70 ? "neutral" : "up";
      return {
        label: d.label,
        value: v === null ? "—" : formatNumber(v, 1),
        tone,
        hint:
          v === null
            ? "无数据"
            : v >= 70
              ? "强势"
              : v >= 40
                ? "中性"
                : "弱势",
      };
    });
  }, [result]);

  const heatmapCols = useMemo(() => result?.timeframes ?? [], [result]);
  const directionBias = result?.direction_bias ?? "neutral";

  /** 各周期指标明细表格列。 */
  const indicatorColumns = useMemo<ColumnDef<string>[]>(
    () => [
      {
        key: "tf",
        header: "周期",
        render: (tf) => <span className="font-mono font-medium">{tf}</span>,
      },
      {
        key: "rsi",
        header: "RSI(14)",
        align: "right",
        render: (tf) =>
          formatNumber(result?.per_timeframe_indicators?.[tf]?.rsi14 ?? null, 2),
      },
      {
        key: "macd_dif",
        header: "MACD(DIF)",
        align: "right",
        hideOnMobile: true,
        render: (tf) =>
          formatPrice(result?.per_timeframe_indicators?.[tf]?.macd?.dif ?? null, 4),
      },
      {
        key: "macd_hist",
        header: "MACD(HIST)",
        align: "right",
        hideOnMobile: true,
        render: (tf) => {
          const hist = result?.per_timeframe_indicators?.[tf]?.macd?.hist ?? null;
          return (
            <span
              className={cn(
                (hist ?? 0) > 0
                  ? "text-success"
                  : (hist ?? 0) < 0
                    ? "text-danger"
                    : undefined,
              )}
            >
              {formatPrice(hist, 4)}
            </span>
          );
        },
      },
      {
        key: "ema20",
        header: "EMA20",
        align: "right",
        render: (tf) => {
          const { fast } = getEmas(
            result?.resonance.per_timeframe?.[tf],
            result?.per_timeframe_indicators?.[tf],
          );
          return formatPrice(fast ?? null, 2);
        },
      },
      {
        key: "ema50",
        header: "EMA50",
        align: "right",
        hideOnMobile: true,
        render: (tf) => {
          const { slow } = getEmas(
            result?.resonance.per_timeframe?.[tf],
            result?.per_timeframe_indicators?.[tf],
          );
          return formatPrice(slow ?? null, 2);
        },
      },
      {
        key: "atr",
        header: "ATR(14)",
        align: "right",
        hideOnMobile: true,
        render: (tf) =>
          formatPrice(result?.per_timeframe_indicators?.[tf]?.atr14 ?? null, 4),
      },
      {
        key: "price",
        header: "最新价",
        align: "right",
        render: (tf) =>
          formatPrice(result?.per_timeframe_indicators?.[tf]?.price_last ?? null, 2),
      },
    ],
    [result],
  );

  return (
    <PageShell
      title="多周期共振分析"
      description="跨周期共振评分、热力图与方向偏置,辅助决策置信度加权"
      icon={<Target className="h-5 w-5" />}
      actions={
        <Button
          variant="outline"
          size="sm"
          onClick={loadAnalysis}
          disabled={loading}
        >
          <RefreshCw className={cn("h-4 w-4", loading && "animate-spin")} />
          分析
        </Button>
      }
    >
      {/* 查询条件 */}
      <Section
        title="查询条件"
        icon={<Activity className="h-4 w-4" />}
        actions={
          currentTimeframes.length > 0 ? (
            <span className="text-xs text-muted-foreground">
              当前周期:
              <span className="ml-1 font-mono text-foreground">
                {currentTimeframes.join(" / ")}
              </span>
            </span>
          ) : undefined
        }
      >
        <div className="flex flex-wrap items-end gap-3">
          <div className="space-y-1">
            <label className="text-xs text-muted-foreground">交易所</label>
            <Select value={exchange} onValueChange={setExchange}>
              <SelectTrigger className="h-9 w-[140px]">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {EXCHANGES.map((ex) => (
                  <SelectItem key={ex} value={ex}>
                    {ex}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="space-y-1">
            <label className="text-xs text-muted-foreground">交易对</label>
            <Input
              className="h-9 w-[180px]"
              value={symbol}
              onChange={(e) => setSymbol(e.target.value)}
              placeholder="如 BTC/USDT"
              onKeyDown={(e) => {
                if (e.key === "Enter") loadAnalysis();
              }}
            />
          </div>
          <div className="space-y-1">
            <label className="text-xs text-muted-foreground">周期预设</label>
            <Select value={presetName} onValueChange={setPresetName}>
              <SelectTrigger className="h-9 w-[180px]">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="full">full(全周期)</SelectItem>
                {Object.entries(presetOptions.builtin)
                  .filter(([name]) => name !== "full")
                  .map(([name, tfs]) => (
                    <SelectItem key={name} value={name}>
                      {name}({tfs.join(",")})
                    </SelectItem>
                  ))}
                {Object.entries(presetOptions.tenant).map(([name, tfs]) => (
                  <SelectItem key={name} value={name}>
                    {name}({tfs.join(",")})
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <Button onClick={loadAnalysis} disabled={loading}>
            {loading ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <Activity className="h-4 w-4" />
            )}
            开始分析
          </Button>
        </div>
      </Section>

      {error && (
        <div className="mb-4 flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger sm:mb-6">
          <AlertCircle className="h-4 w-4 shrink-0" />
          {error}
        </div>
      )}

      {/* 共振评分 — 一体式指标带(5 项) */}
      <KpiStrip items={scoreItems} />

      {/* 方向偏置 + 置信度 */}
      {result && (
        <Section title="方向偏置与置信度" icon={<Target className="h-4 w-4" />}>
          <div className="flex flex-wrap items-center gap-4">
            <div className="flex items-center gap-2">
              <span className="text-xs text-muted-foreground">方向偏置</span>
              <DirectionBadge bias={directionBias} />
            </div>
            <div className="flex items-center gap-2">
              <span className="text-xs text-muted-foreground">综合共振分</span>
              <span className="font-mono text-lg font-semibold tabular-nums text-foreground">
                {formatNumber(result.composite_resonance, 1)}
              </span>
            </div>
            <div className="flex items-center gap-2">
              <span className="text-xs text-muted-foreground">置信度加权</span>
              <span className="font-mono text-sm tabular-nums text-foreground">
                {formatNumber(result.confidence_weight * 100, 2)}%
              </span>
            </div>
            {result.exchange && result.symbol && (
              <div className="ml-auto text-xs text-muted-foreground">
                {result.exchange} ·{" "}
                <span className="font-mono text-foreground">{result.symbol}</span>
              </div>
            )}
          </div>
        </Section>
      )}

      <div className="grid gap-4 lg:grid-cols-3">
        {/* 共振热力图 */}
        <Section
          title="共振热力图"
          subtitle="横轴=周期,纵轴=维度,颜色按评分渐变(红→黄→绿)"
          icon={<Activity className="h-4 w-4" />}
          className="lg:col-span-2"
        >
          {loading ? (
            <div className="flex h-48 items-center justify-center">
              <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
            </div>
          ) : !result || heatmapCols.length === 0 ? (
            <EmptyState
              compact
              title={result?.note || "暂无分析数据,请选择交易所 / 币种后开始分析"}
            />
          ) : (
            <ResonanceHeatmap cols={heatmapCols} result={result} />
          )}
        </Section>

        {/* 预设管理 */}
        <Section
          title="预设管理"
          subtitle="保存当前周期组合为自定义预设"
          icon={<Save className="h-4 w-4" />}
        >
          <div className="space-y-3">
            <div className="flex items-center gap-2">
              <Input
                className="h-8"
                value={newPresetName}
                onChange={(e) => setNewPresetName(e.target.value)}
                placeholder="预设名称"
                onKeyDown={(e) => {
                  if (e.key === "Enter") handleSavePreset();
                }}
              />
              <Button
                size="sm"
                onClick={handleSavePreset}
                disabled={savingPreset || !currentTimeframes.length}
              >
                {savingPreset ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <Plus className="h-4 w-4" />
                )}
                保存
              </Button>
            </div>
            <div className="text-xs text-muted-foreground">
              将保存 {currentTimeframes.length} 个周期:
              <span className="ml-1 font-mono text-foreground">
                {currentTimeframes.join(", ") || "—"}
              </span>
            </div>

            <div className="space-y-1.5">
              <div className="text-xs font-medium text-muted-foreground">
                自定义预设
              </div>
              {presetsLoading ? (
                <div className="flex h-8 items-center text-xs text-muted-foreground">
                  <Loader2 className="mr-2 h-3.5 w-3.5 animate-spin" />
                  加载中...
                </div>
              ) : Object.keys(presetOptions.tenant).length === 0 ? (
                <div className="text-xs text-muted-foreground">暂无自定义预设</div>
              ) : (
                Object.entries(presetOptions.tenant).map(([name, tfs]) => (
                  <div
                    key={name}
                    className="flex items-center justify-between gap-2 rounded-md border border-border bg-surface-3 px-2 py-1.5"
                  >
                    <div className="min-w-0">
                      <div className="truncate text-xs font-medium text-foreground">
                        {name}
                      </div>
                      <div className="truncate font-mono text-[10px] text-muted-foreground">
                        {tfs.join(", ")}
                      </div>
                    </div>
                    <Button
                      variant="ghost"
                      size="icon-sm"
                      onClick={() => handleDeletePreset(name)}
                      disabled={deletingPreset === name}
                      title={`删除预设 ${name}`}
                    >
                      {deletingPreset === name ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <Trash2 className="h-3.5 w-3.5 text-danger" />
                      )}
                    </Button>
                  </div>
                ))
              )}
            </div>
          </div>
        </Section>
      </div>

      {/* 各周期指标明细 */}
      <Section
        title="各周期指标明细"
        subtitle="RSI / MACD / EMA / ATR / 最新价"
        icon={<Layers className="h-4 w-4" />}
        padded={false}
      >
        <DataTable
          columns={indicatorColumns}
          rows={heatmapCols}
          rowKey={(tf) => tf}
          loading={loading}
          emptyTitle="暂无指标数据"
        />
      </Section>

      {/* Toast 通知 */}
      {toast && (
        <div className="fixed bottom-4 right-4 z-50 animate-in fade-in slide-in-from-bottom-2">
          <div
            className={cn(
              "flex items-center gap-2 rounded-md border px-4 py-2.5 text-sm shadow-lg",
              toast.type === "success"
                ? "border-success/30 bg-success/10 text-success"
                : "border-danger/30 bg-danger/10 text-danger",
            )}
          >
            {toast.type === "success" ? (
              <Activity className="h-4 w-4 shrink-0" />
            ) : (
              <AlertCircle className="h-4 w-4 shrink-0" />
            )}
            {toast.msg}
          </div>
        </div>
      )}
    </PageShell>
  );
}

/* --------------------------- 方向偏置 Badge -------------------------- */

function DirectionBadge({ bias }: { bias: "bullish" | "bearish" | "neutral" }) {
  if (bias === "bullish") {
    return (
      <Badge variant="success">
        <TrendingUp className="h-3 w-3" />
        看多
      </Badge>
    );
  }
  if (bias === "bearish") {
    return (
      <Badge variant="danger">
        <TrendingDown className="h-3 w-3" />
        看空
      </Badge>
    );
  }
  return <Badge variant="muted">中性</Badge>;
}

/* --------------------------- 共振热力图(CSS Grid) ------------------- */

function ResonanceHeatmap({
  cols,
  result,
}: {
  cols: string[];
  result: MtfResult;
}) {
  if (cols.length === 0) {
    return (
      <div className="flex h-32 items-center justify-center text-sm text-muted-foreground">
        暂无周期数据
      </div>
    );
  }
  return (
    <div className="w-full overflow-x-auto">
      <div
        className="grid gap-1.5 text-xs"
        style={{
          gridTemplateColumns: `84px repeat(${cols.length}, minmax(60px, 1fr))`,
        }}
      >
        <div className="flex items-center text-muted-foreground">维度 / 周期</div>
        {cols.map((tf) => (
          <div
            key={tf}
            className="text-center font-mono font-medium text-muted-foreground"
          >
            {tf}
          </div>
        ))}

        {DIMENSIONS.map((dim) => (
          <HeatmapRow key={dim.key} dim={dim} cols={cols} result={result} />
        ))}
      </div>

      <div className="mt-3 flex items-center gap-2 text-[10px] text-muted-foreground">
        <span>低</span>
        <div
          className="h-2 w-32 rounded-full"
          style={{
            background:
              "linear-gradient(to right, hsl(0,70%,42%), hsl(60,70%,42%), hsl(120,70%,42%))",
          }}
        />
        <span>高</span>
        <span className="ml-2">(0-100)</span>
      </div>
    </div>
  );
}

/** 热力图单行(一个维度跨所有周期)。 */
function HeatmapRow({
  dim,
  cols,
  result,
}: {
  dim: { key: DimensionKey; label: string };
  cols: string[];
  result: MtfResult;
}) {
  return (
    <>
      <div className="flex items-center text-muted-foreground">{dim.label}</div>
      {cols.map((tf) => {
        const score = deriveCellScore(dim.key, tf, result);
        return (
          <div
            key={tf}
            className="flex h-10 items-center justify-center rounded-md font-mono font-semibold tabular-nums text-white shadow-sm"
            style={{ backgroundColor: scoreColor(score) }}
            title={`${dim.label} · ${tf}: ${score === null ? "无数据" : score.toFixed(1)}`}
          >
            {score === null ? "—" : score.toFixed(0)}
          </div>
        );
      })}
    </>
  );
}
