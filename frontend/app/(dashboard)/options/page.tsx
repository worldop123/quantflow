"use client";

/**
 * 期权 Greek 看板(设计系统 v2 "Mission Control" 重写)。
 *
 * 功能(与旧版逐项对齐,无遗漏):
 *  - 期权持仓列表(含 Delta / Gamma / Theta / Vega / Rho),optionsApi.getPositions()
 *  - 总体 Greek 敞口(后端 total_greeks,缺失时前端按方向加权汇总)
 *  - 期权策略构建器(单腿 / 价差 / 跨式 / 勒式 / 备兑 / 保护性,到期 payoff 实时计算)
 *  - 多模型定价(/pricing-models 元数据驱动动态表单 + /price 计算)
 *  - 波动率曲面热力图(getVolSurface,ECharts heatmap)
 *
 * 结构:PageShell → Tabs(持仓与 Greek / 策略构建器 / 定价模型 / 波动率曲面)。
 * 散装希腊字母卡片 → KpiStrip;手写 table → DataTable;GlowCard → Section。
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import {
  Sigma,
  RefreshCw,
  Loader2,
  AlertCircle,
  Layers,
  Grid3x3,
  Calculator,
  FlaskConical,
  KeyRound,
} from "lucide-react";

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
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
} from "@/components/ui/tabs";
import { keysApi, optionsApi } from "@/lib/api";
import type {
  PricingModelInfo,
  PricingParamSchema,
  PricingModelsResponse,
  OptionPriceRequest,
  OptionPriceResponse,
} from "@/lib/api";
import { formatNumber, formatPrice, formatPercent } from "@/lib/format";
import { cn } from "@/lib/utils";
import {
  LineChart,
  type HeatmapCell,
} from "@/components/charts/mini-charts";
import { EChartDynamic as EChart } from "@/components/charts/echart-dynamic";
import type { EChartsOption } from "echarts";
import { useTranslations } from "next-intl";
import {
  PageShell,
  Section,
  KpiStrip,
  DataTable,
  EmptyState,
  type ColumnDef,
} from "@/components/terminal";

/** next-intl 翻译函数类型(供子组件复用,避免重复 useTranslations)。 */
type TFunc = ReturnType<typeof useTranslations>;

/* ------------------------------ 安全取值 ------------------------------ */

/** 把 unknown 安全转为有限数字(无法解析返回 0)。 */
function num(v: unknown): number {
  const n =
    typeof v === "string"
      ? parseFloat(v)
      : typeof v === "number"
        ? v
        : NaN;
  return Number.isFinite(n) ? n : 0;
}

/** 把 unknown 转为字符串。 */
function str(v: unknown): string {
  if (typeof v === "string") return v;
  if (v == null) return "";
  return String(v);
}

/** 从对象中按候选 key 列表取第一个存在的值。 */
function pick(obj: Record<string, unknown>, keys: string[]): unknown {
  for (const k of keys) {
    if (obj[k] !== undefined && obj[k] !== null) return obj[k];
  }
  return undefined;
}

/* ------------------------------ 类型定义 ------------------------------ */

/** 单条期权持仓(归一化后)。 */
interface OptionPositionView {
  exchange: string;
  symbol: string;
  underlying: string;
  optionType: string; // call / put
  strike: number;
  expiry: string;
  side: string; // long / short
  amount: number;
  entryPrice: number;
  markPrice: number;
  delta: number;
  gamma: number;
  theta: number;
  vega: number;
  rho: number;
  pnl: number;
}

/** 总体 Greek 敞口。 */
interface TotalGreeks {
  delta: number;
  gamma: number;
  theta: number;
  vega: number;
  rho: number;
}

/* --------------------------- 持仓归一化 ---------------------------- */

/** 把后端宽松结构归一化为 OptionPositionView。 */
function normalizePosition(raw: Record<string, unknown>): OptionPositionView {
  const greeks = (pick(raw, ["greeks", "greeks_dict", "risk"]) ??
    {}) as Record<string, unknown>;
  return {
    exchange: str(pick(raw, ["exchange", "ex"])),
    symbol: str(pick(raw, ["symbol", "instrument", "instrument_name", "id"])),
    underlying: str(pick(raw, ["underlying", "base_currency"])),
    optionType: str(pick(raw, ["option_type", "type", "kind"])).toLowerCase(),
    strike: num(pick(raw, ["strike", "strike_price", "k"])),
    expiry: str(pick(raw, ["expiry", "expiration", "expiration_time", "expiry_time"])),
    side: str(pick(raw, ["side", "direction"])).toLowerCase(),
    amount: num(pick(raw, ["amount", "size", "contracts", "qty", "quantity"])),
    entryPrice: num(pick(raw, ["entry_price", "avg_price", "price", "premium"])),
    markPrice: num(pick(raw, ["mark_price", "current_price", "last_price"])),
    delta: num(greeks.delta),
    gamma: num(greeks.gamma),
    theta: num(greeks.theta),
    vega: num(greeks.vega),
    rho: num(greeks.rho),
    pnl: num(pick(raw, ["unrealized_pnl", "pnl", "uPnl"])),
  };
}

/** 从后端响应中提取持仓数组(兼容数组或 { positions: [] })。 */
function extractPositions(data: unknown): OptionPositionView[] {
  if (Array.isArray(data)) {
    return data.map((d) => normalizePosition(d as Record<string, unknown>));
  }
  if (data && typeof data === "object") {
    const obj = data as Record<string, unknown>;
    const arr = obj.positions;
    if (Array.isArray(arr)) {
      return arr.map((d) => normalizePosition(d as Record<string, unknown>));
    }
  }
  return [];
}

/** 从后端响应中提取 total_greeks。 */
function extractTotalGreeks(data: unknown): TotalGreeks | null {
  if (data && typeof data === "object") {
    const obj = data as Record<string, unknown>;
    const g = (obj.total_greeks ?? obj.greeks ?? obj.portfolio_greeks) as
      | Record<string, unknown>
      | undefined;
    if (g) {
      return {
        delta: num(g.delta),
        gamma: num(g.gamma),
        theta: num(g.theta),
        vega: num(g.vega),
        rho: num(g.rho),
      };
    }
  }
  return null;
}

/* --------------------------- 策略构建器 ---------------------------- */

type StrategyPreset =
  | "single"
  | "bull_call_spread"
  | "bear_put_spread"
  | "straddle"
  | "strangle"
  | "covered_call"
  | "protective_put";

interface OptionLeg {
  asset: "call" | "put" | "stock";
  side: "long" | "short";
  strike: number; // 期权行权价;股票腿为开仓价
  premium: number; // 期权权利金;股票腿为 0
  quantity: number;
}

/** 单腿在到期日的盈亏(不含交易成本)。 */
function legPayoffAtExpiry(leg: OptionLeg, spot: number): number {
  const dir = leg.side === "long" ? 1 : -1;
  const q = leg.quantity * dir;
  if (leg.asset === "stock") {
    return (spot - leg.strike) * q;
  }
  const intrinsic =
    leg.asset === "call"
      ? Math.max(spot - leg.strike, 0)
      : Math.max(leg.strike - spot, 0);
  return (intrinsic - leg.premium) * q;
}

/** 根据预设与参数生成期权腿。 */
function buildLegs(
  preset: StrategyPreset,
  p: {
    strike1: number;
    strike2: number;
    premium1: number;
    premium2: number;
    spot: number;
    quantity: number;
  },
): OptionLeg[] {
  const q = p.quantity;
  switch (preset) {
    case "single":
      return [
        {
          asset: "call",
          side: "long",
          strike: p.strike1,
          premium: p.premium1,
          quantity: q,
        },
      ];
    case "bull_call_spread":
      return [
        {
          asset: "call",
          side: "long",
          strike: p.strike1,
          premium: p.premium1,
          quantity: q,
        },
        {
          asset: "call",
          side: "short",
          strike: p.strike2,
          premium: p.premium2,
          quantity: q,
        },
      ];
    case "bear_put_spread":
      return [
        {
          asset: "put",
          side: "long",
          strike: p.strike1,
          premium: p.premium1,
          quantity: q,
        },
        {
          asset: "put",
          side: "short",
          strike: p.strike2,
          premium: p.premium2,
          quantity: q,
        },
      ];
    case "straddle":
      return [
        {
          asset: "call",
          side: "long",
          strike: p.strike1,
          premium: p.premium1,
          quantity: q,
        },
        {
          asset: "put",
          side: "long",
          strike: p.strike1,
          premium: p.premium2,
          quantity: q,
        },
      ];
    case "strangle":
      return [
        {
          asset: "call",
          side: "long",
          strike: p.strike1,
          premium: p.premium1,
          quantity: q,
        },
        {
          asset: "put",
          side: "long",
          strike: p.strike2,
          premium: p.premium2,
          quantity: q,
        },
      ];
    case "covered_call":
      return [
        {
          asset: "stock",
          side: "long",
          strike: p.spot,
          premium: 0,
          quantity: q,
        },
        {
          asset: "call",
          side: "short",
          strike: p.strike1,
          premium: p.premium1,
          quantity: q,
        },
      ];
    case "protective_put":
      return [
        {
          asset: "stock",
          side: "long",
          strike: p.spot,
          premium: 0,
          quantity: q,
        },
        {
          asset: "put",
          side: "long",
          strike: p.strike1,
          premium: p.premium1,
          quantity: q,
        },
      ];
    default:
      return [];
  }
}

/** 策略预设的本地化标签(由 i18n 渲染)。 */
const PRESET_KEYS: StrategyPreset[] = [
  "single",
  "bull_call_spread",
  "bear_put_spread",
  "straddle",
  "strangle",
  "covered_call",
  "protective_put",
];

/** 取策略预设的本地化标签。 */
function presetLabel(preset: StrategyPreset, t: TFunc): string {
  return t(`preset.${preset}`);
}

/** 根据预设判断是否需要第二个行权价/权利金。 */
function needsSecondStrike(preset: StrategyPreset): boolean {
  return (
    preset === "bull_call_spread" ||
    preset === "bear_put_spread" ||
    preset === "strangle"
  );
}
function needsSecondPremium(preset: StrategyPreset): boolean {
  return (
    preset === "bull_call_spread" ||
    preset === "bear_put_spread" ||
    preset === "straddle" ||
    preset === "strangle"
  );
}

/** Greek 数值正负 → 趋势色。 */
function greekTone(v: number): "up" | "down" | "neutral" {
  return v > 0 ? "up" : v < 0 ? "down" : "neutral";
}

/* ------------------------------ 主页面 ------------------------------ */

/**
 * 已配置 API Key 的交易所集合(键:`${exchange}:${is_testnet}`)。
 *
 * 2026-07-28(e2e 修复):期权页默认选 deribit,若租户未配置该所密钥,挂载即
 * 发请求 → 后端 400 → 浏览器控制台报 "Failed to load resource"(JS catch 无法
 * 抑制)。改为先拉取已配置密钥,未配置的交易所:不发请求、下拉禁用、展示配置引导。
 * 三态:undefined=加载中(不发请求,等结果) / null=列表加载失败(放行,保持旧行为)
 * / Set=就绪。
 */
function useConfiguredExchanges() {
  const [configured, setConfigured] = useState<Set<string> | null | undefined>(
    undefined,
  );
  useEffect(() => {
    let alive = true;
    // 2026-07-28(3role-e2e):密钥列表加载失败重试 2 次再降级为 null。
    // 原实现一次失败即 null → hasConfiguredKey 放行 → 未配置交易所的持仓/曲面
    // 请求照样发出 → 后端 400 → 浏览器控制台报 "Failed to load resource"
    // (JS 无法抑制网络层报错),e2e 判页面失败。DB 池瞬时抖动是列表失败主因,
    // 1s/2s 退避重试可吸收。
    (async () => {
      for (let attempt = 0; attempt < 3; attempt++) {
        try {
          const keys = await keysApi.list();
          if (!alive) return;
          setConfigured(
            new Set(keys.map((k) => `${k.exchange.toLowerCase()}:${k.is_testnet}`)),
          );
          return;
        } catch {
          if (attempt < 2) {
            await new Promise((r) => setTimeout(r, 1000 * (attempt + 1)));
          }
        }
      }
      if (alive) setConfigured(null);
    })();
    return () => {
      alive = false;
    };
  }, []);
  return configured;
}

/** 判断某交易所(含网络)是否已配置密钥;undefined(加载中)/null(失败) 时放行由调用方决定。 */
function hasConfiguredKey(
  configured: Set<string> | null | undefined,
  exchange: string,
  isTestnet: boolean,
) {
  if (configured == null) return true;
  return configured.has(`${exchange.toLowerCase()}:${isTestnet}`);
}

export default function OptionsPage() {
  const t = useTranslations("optionsPage");
  // 交易所与网络选择(后端 /positions 必传 exchange 查询参数,缺失会 422)
  const [exchange, setExchange] = useState("deribit");
  const [isTestnet, setIsTestnet] = useState(true);
  const [positions, setPositions] = useState<OptionPositionView[]>([]);
  const [totalGreeks, setTotalGreeks] = useState<TotalGreeks | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  // 已配置密钥的交易所集合(未配置的不发请求,展示配置引导)
  const configured = useConfiguredExchanges();
  const keyMissing = !hasConfiguredKey(configured, exchange, isTestnet);

  const load = useCallback(async () => {
    // 密钥列表未就绪:等待(避免列表到达前误发请求产生 400 竞态)
    if (configured === undefined) return;
    // 未配置当前交易所密钥:跳过请求(避免 400 控制台报错),清空旧数据
    if (!hasConfiguredKey(configured, exchange, isTestnet)) {
      setPositions([]);
      setTotalGreeks(null);
      setError(null);
      setLoading(false);
      return;
    }
    setLoading(true);
    setError(null);
    try {
      // 后端 GET /api/v1/options/positions 必传 exchange 查询参数
      const data = await optionsApi.getPositions({ exchange, is_testnet: isTestnet });
      setPositions(extractPositions(data));
      setTotalGreeks(extractTotalGreeks(data));
    } catch (err) {
      setError(err instanceof Error ? err.message : t("loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [configured, exchange, isTestnet, t]);

  useEffect(() => {
    load();
  }, [load]);

  async function handleRefresh() {
    setRefreshing(true);
    await load();
    setRefreshing(false);
  }

  // 若后端未返回 total_greeks,则前端汇总
  const aggregatedGreeks: TotalGreeks = useMemo(() => {
    if (totalGreeks) return totalGreeks;
    return positions.reduce<TotalGreeks>(
      (acc, p) => {
        const dir = p.side === "short" ? -1 : 1;
        acc.delta += p.delta * p.amount * dir;
        acc.gamma += p.gamma * p.amount * dir;
        acc.theta += p.theta * p.amount * dir;
        acc.vega += p.vega * p.amount * dir;
        acc.rho += p.rho * p.amount * dir;
        return acc;
      },
      { delta: 0, gamma: 0, theta: 0, vega: 0, rho: 0 },
    );
  }, [positions, totalGreeks]);

  /** 持仓表格列定义(数值列右对齐,次要列移动端隐藏)。 */
  const positionColumns: ColumnDef<OptionPositionView>[] = [
    {
      key: "exchange",
      header: t("col.exchange"),
      hideOnMobile: true,
      render: (p) => (
        <span className="font-mono text-xs text-muted-foreground">
          {p.exchange || "—"}
        </span>
      ),
    },
    {
      key: "symbol",
      header: t("col.symbol"),
      render: (p) => (
        <span className="font-mono text-xs font-medium text-foreground">
          {p.symbol || "—"}
        </span>
      ),
    },
    {
      key: "type",
      header: t("col.type"),
      render: (p) =>
        p.optionType ? (
          <Badge
            variant={p.optionType === "call" ? "success" : "danger"}
            className="text-[11px]"
          >
            {p.optionType.toUpperCase()}
          </Badge>
        ) : (
          "—"
        ),
    },
    {
      key: "strike",
      header: t("col.strike"),
      align: "right",
      render: (p) => formatPrice(p.strike, p.strike >= 100 ? 2 : 4),
    },
    {
      key: "side",
      header: t("col.side"),
      render: (p) => (
        <Badge
          variant={p.side === "short" ? "danger" : "success"}
          className="text-[11px]"
        >
          {p.side || "long"}
        </Badge>
      ),
    },
    {
      key: "amount",
      header: t("col.amount"),
      align: "right",
      render: (p) => formatNumber(p.amount, 3),
    },
    {
      key: "markPrice",
      header: t("col.markPrice"),
      align: "right",
      hideOnMobile: true,
      render: (p) => formatPrice(p.markPrice, 4),
    },
    {
      key: "delta",
      header: t("col.delta"),
      align: "right",
      render: (p) => formatNumber(p.delta, 4),
    },
    {
      key: "gamma",
      header: t("col.gamma"),
      align: "right",
      hideOnMobile: true,
      render: (p) => formatNumber(p.gamma, 6),
    },
    {
      key: "theta",
      header: t("col.theta"),
      align: "right",
      render: (p) => (
        <span className="text-danger">{formatNumber(p.theta, 4)}</span>
      ),
    },
    {
      key: "vega",
      header: t("col.vega"),
      align: "right",
      hideOnMobile: true,
      render: (p) => formatNumber(p.vega, 4),
    },
    {
      key: "rho",
      header: t("col.rho"),
      align: "right",
      hideOnMobile: true,
      render: (p) => formatNumber(p.rho, 4),
    },
    {
      key: "pnl",
      header: t("col.pnl"),
      align: "right",
      render: (p) => (
        <span
          className={cn(
            p.pnl > 0
              ? "text-success"
              : p.pnl < 0
                ? "text-danger"
                : "text-muted-foreground",
          )}
        >
          {formatNumber(p.pnl, 2)}
        </span>
      ),
    },
  ];

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<Sigma className="h-5 w-5" />}
      actions={
        <>
          {/* 交易所选择器:后端 /positions 必传 exchange 查询参数;
              未配置 API Key 的交易所禁用并标注(防止点击后 400 报错) */}
          <Select value={exchange} onValueChange={setExchange}>
            <SelectTrigger className="h-9 w-[130px]">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {(["deribit", "okx", "binance", "bybit"] as const).map((ex) => {
                const ok = hasConfiguredKey(configured, ex, isTestnet);
                return (
                  <SelectItem key={ex} value={ex} disabled={!ok}>
                    {ex === "okx" ? "OKX" : ex.charAt(0).toUpperCase() + ex.slice(1)}
                    {!ok ? ` · ${t("keyNotConfigured")}` : ""}
                  </SelectItem>
                );
              })}
            </SelectContent>
          </Select>
          {/* 模拟盘 / 实盘切换 */}
          <Select
            value={String(isTestnet)}
            onValueChange={(v) => setIsTestnet(v === "true")}
          >
            <SelectTrigger className="h-9 w-[100px]">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="true">{t("testnet")}</SelectItem>
              <SelectItem value="false">{t("live")}</SelectItem>
            </SelectContent>
          </Select>
          <Button
            variant="outline"
            size="sm"
            onClick={handleRefresh}
            disabled={refreshing || loading}
          >
            <RefreshCw className={cn("h-4 w-4", refreshing && "animate-spin")} />
            {t("refresh")}
          </Button>
        </>
      }
    >
      {error && (
        <div className="mb-4 flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger">
          <AlertCircle className="h-4 w-4 shrink-0" />
          {error}
        </div>
      )}

      <Tabs defaultValue="positions">
        {/* 4 Tab 固定 1×4 网格,移动端图标上文字下,桌面端图标左文字右 */}
        <TabsList className="grid h-auto w-full grid-cols-4">
          <TabsTrigger value="positions" className="flex-col gap-0.5 px-0.5 py-1 text-[10px] sm:flex-row sm:gap-1 sm:px-3 sm:text-xs">
            <Layers className="h-3 w-3 shrink-0" />
            <span className="truncate">{t("tabs.positions")}</span>
          </TabsTrigger>
          <TabsTrigger value="builder" className="flex-col gap-0.5 px-0.5 py-1 text-[10px] sm:flex-row sm:gap-1 sm:px-3 sm:text-xs">
            <Calculator className="h-3 w-3 shrink-0" />
            <span className="truncate">{t("tabs.builder")}</span>
          </TabsTrigger>
          <TabsTrigger value="pricing" className="flex-col gap-0.5 px-0.5 py-1 text-[10px] sm:flex-row sm:gap-1 sm:px-3 sm:text-xs">
            <FlaskConical className="h-3 w-3 shrink-0" />
            <span className="truncate">{t("tabs.pricing")}</span>
          </TabsTrigger>
          <TabsTrigger value="volsurface" className="flex-col gap-0.5 px-0.5 py-1 text-[10px] sm:flex-row sm:gap-1 sm:px-3 sm:text-xs">
            <Grid3x3 className="h-3 w-3 shrink-0" />
            <span className="truncate">{t("tabs.volsurface")}</span>
          </TabsTrigger>
        </TabsList>

        {/* 持仓与 Greek */}
        <TabsContent value="positions" className="mt-4">
          {keyMissing ? (
            /* 未配置当前交易所 API Key:展示配置引导(不发请求,避免 400) */
            <Section
              title={t("positions.title")}
              subtitle={t("positions.desc")}
              icon={<Layers className="h-4 w-4" />}
            >
              <EmptyState
                icon={<KeyRound className="h-5 w-5" />}
                title={t("noKeyTitle")}
                description={t("noKeyDesc", { exchange })}
                action={
                  <Button asChild size="sm" variant="outline">
                    <Link href="/api-keys">{t("goApiKeys")}</Link>
                  </Button>
                }
              />
            </Section>
          ) : (
            <>
              {/* 总体 Greek 敞口(一体指标带,替代散装卡片) */}
              <KpiStrip
                items={[
                  {
                    label: "Delta",
                    value: formatNumber(aggregatedGreeks.delta, 4),
                    hint: t("greek.deltaHint"),
                    tone: greekTone(aggregatedGreeks.delta),
                  },
                  {
                    label: "Gamma",
                    value: formatNumber(aggregatedGreeks.gamma, 4),
                    hint: t("greek.gammaHint"),
                    tone: greekTone(aggregatedGreeks.gamma),
                  },
                  {
                    label: "Theta",
                    value: formatNumber(aggregatedGreeks.theta, 4),
                    hint: t("greek.thetaHint"),
                    tone: greekTone(aggregatedGreeks.theta),
                  },
                  {
                    label: "Vega",
                    value: formatNumber(aggregatedGreeks.vega, 4),
                    hint: t("greek.vegaHint"),
                    tone: greekTone(aggregatedGreeks.vega),
                  },
                  {
                    label: "Rho",
                    value: formatNumber(aggregatedGreeks.rho, 4),
                    hint: t("greek.rhoHint"),
                    tone: greekTone(aggregatedGreeks.rho),
                  },
                ]}
              />

              {/* 持仓表格 */}
              <Section
                title={t("positions.title")}
                subtitle={t("positions.desc")}
                icon={<Layers className="h-4 w-4" />}
                padded={false}
              >
                <DataTable
                  columns={positionColumns}
                  rows={positions}
                  rowKey={(p, i) => `${p.exchange}-${p.symbol}-${i}`}
                  loading={loading}
                  emptyTitle={t("emptyPositions")}
                />
              </Section>
            </>
          )}
        </TabsContent>

        {/* 策略构建器 */}
        <TabsContent value="builder" className="mt-4">
          <StrategyBuilder />
        </TabsContent>

        {/* 多模型定价 (GI-3.1) */}
        <TabsContent value="pricing" className="mt-4">
          <PricingModelCard />
        </TabsContent>

        {/* 波动率曲面 */}
        <TabsContent value="volsurface" className="mt-4">
          <VolSurfaceCard />
        </TabsContent>
      </Tabs>
    </PageShell>
  );
}

/* --------------------------- 策略构建器 ---------------------------- */

function StrategyBuilder() {
  const t = useTranslations("optionsPage");
  const [preset, setPreset] = useState<StrategyPreset>("single");
  const [form, setForm] = useState({
    spot: "50000",
    strike1: "52000",
    strike2: "48000",
    premium1: "1200",
    premium2: "900",
    quantity: "1",
  });

  const params = {
    spot: parseFloat(form.spot) || 0,
    strike1: parseFloat(form.strike1) || 0,
    strike2: parseFloat(form.strike2) || 0,
    premium1: parseFloat(form.premium1) || 0,
    premium2: parseFloat(form.premium2) || 0,
    quantity: parseFloat(form.quantity) || 1,
  };

  const legs = useMemo(() => buildLegs(preset, params), [preset, params]);

  // payoff 价格区间:围绕行权价 ±40%
  const allStrikes = legs.map((l) => l.strike).filter((s) => s > 0);
  const center = allStrikes.length > 0 ? allStrikes.reduce((a, b) => a + b, 0) / allStrikes.length : params.spot || 100;
  const span = center * 0.4 || 40;
  const pricePoints = Array.from({ length: 41 }, (_, i) => center - span + (2 * span * i) / 40);

  const payoffSeries = pricePoints.map((s) =>
    legs.reduce((sum, leg) => sum + legPayoffAtExpiry(leg, s), 0),
  );

  // 关键指标:最大盈利 / 最大亏损 / 盈亏平衡点
  const maxProfit = Math.max(...payoffSeries);
  const maxLoss = Math.min(...payoffSeries);
  // 盈亏平衡点:payoff 穿越零的点
  const breakEvens: number[] = [];
  for (let i = 1; i < payoffSeries.length; i++) {
    const prev = payoffSeries[i - 1];
    const curr = payoffSeries[i];
    if ((prev < 0 && curr >= 0) || (prev > 0 && curr <= 0)) {
      const ratio = prev / (prev - curr);
      breakEvens.push(pricePoints[i - 1] + ratio * (pricePoints[i] - pricePoints[i - 1]));
    }
  }

  const profitUnlimited =
    preset === "single" || preset === "straddle" || preset === "strangle";

  return (
    <div className="grid gap-4 sm:gap-6 lg:grid-cols-2">
      {/* 参数表单 */}
      <Section
        title={t("builder.title")}
        subtitle={t("builder.desc")}
        icon={<Calculator className="h-4 w-4" />}
        className="mb-0"
      >
        <div className="space-y-3">
          <div className="space-y-1.5">
            <Label>{t("builder.strategyType")}</Label>
            <Select value={preset} onValueChange={(v) => setPreset(v as StrategyPreset)}>
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {PRESET_KEYS.map((k) => (
                  <SelectItem key={k} value={k}>
                    {presetLabel(k, t)}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
            <div className="space-y-1.5">
              <Label htmlFor="opt-spot">{t("builder.spot")}</Label>
              <Input
                id="opt-spot"
                type="number"
                value={form.spot}
                onChange={(e) => setForm({ ...form, spot: e.target.value })}
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="opt-qty">{t("builder.quantity")}</Label>
              <Input
                id="opt-qty"
                type="number"
                min="0"
                value={form.quantity}
                onChange={(e) => setForm({ ...form, quantity: e.target.value })}
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="opt-k1">
                {preset === "strangle" ? t("builder.strike1Call") : t("builder.strike1")}
              </Label>
              <Input
                id="opt-k1"
                type="number"
                value={form.strike1}
                onChange={(e) => setForm({ ...form, strike1: e.target.value })}
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="opt-p1">{t("builder.premium1")}</Label>
              <Input
                id="opt-p1"
                type="number"
                value={form.premium1}
                onChange={(e) => setForm({ ...form, premium1: e.target.value })}
              />
            </div>
            {needsSecondStrike(preset) && (
              <div className="space-y-1.5">
                <Label htmlFor="opt-k2">
                  {preset === "strangle" ? t("builder.strike2Put") : t("builder.strike2")}
                </Label>
                <Input
                  id="opt-k2"
                  type="number"
                  value={form.strike2}
                  onChange={(e) => setForm({ ...form, strike2: e.target.value })}
                />
              </div>
            )}
            {needsSecondPremium(preset) && (
              <div className="space-y-1.5">
                <Label htmlFor="opt-p2">{t("builder.premium2")}</Label>
                <Input
                  id="opt-p2"
                  type="number"
                  value={form.premium2}
                  onChange={(e) => setForm({ ...form, premium2: e.target.value })}
                />
              </div>
            )}
          </div>

          {/* 策略腿说明 */}
          <div className="rounded-md border border-border bg-surface-3 p-3 text-xs">
            <div className="mb-1 font-medium text-foreground">{t("builder.composition")}</div>
            <ul className="space-y-1 text-muted-foreground">
              {legs.map((leg, i) => (
                <li key={i} className="font-mono">
                  {leg.side === "long" ? t("builder.buy") : t("builder.sell")} {leg.quantity}×{" "}
                  {leg.asset === "stock" ? t("builder.underlying") : leg.asset === "call" ? t("builder.call") : t("builder.put")}{" "}
                  {leg.asset !== "stock" && `@ ${formatPrice(leg.strike, 2)}`}
                  {leg.premium > 0 && ` (${t("builder.premium")} ${formatPrice(leg.premium, 2)})`}
                </li>
              ))}
            </ul>
          </div>

          {/* 关键指标(一体指标带) */}
          <KpiStrip
            className="mb-0"
            items={[
              {
                label: t("builder.maxProfit"),
                value: profitUnlimited
                  ? t("builder.unlimited")
                  : formatNumber(maxProfit, 2),
                tone: "up",
              },
              {
                label: t("builder.maxLoss"),
                value: formatNumber(maxLoss, 2),
                tone: "down",
              },
              {
                label: t("builder.breakEven"),
                value:
                  breakEvens.length > 0
                    ? breakEvens.map((b) => formatPrice(b, 2)).join(" / ")
                    : "—",
              },
            ]}
          />
        </div>
      </Section>

      {/* 盈亏图 */}
      <Section
        title={t("builder.payoffTitle")}
        subtitle={t("builder.payoffDesc")}
        icon={<Sigma className="h-4 w-4" />}
        className="mb-0"
      >
        {legs.length === 0 ? (
          <EmptyState
            compact
            title={t("builder.selectStrategy")}
          />
        ) : (
          <LineChart
            labels={pricePoints.map((p) => formatPrice(p, 0))}
            series={[
              {
                name: t("builder.seriesName"),
                data: payoffSeries,
                color: "hsl(var(--primary))",
                fill: true,
              },
            ]}
            height={280}
            formatY={(v) => formatNumber(v, 0)}
          />
        )}
        {/* 零轴提示 */}
        <p className="mt-2 text-[11px] text-muted-foreground">
          {t("builder.note")}
        </p>
      </Section>
    </div>
  );
}

/* --------------------------- 波动率曲面 ---------------------------- */

function VolSurfaceCard() {
  const t = useTranslations("optionsPage");
  const [exchange, setExchange] = useState("deribit");
  const [underlying, setUnderlying] = useState("BTC");
  const [points, setPoints] = useState<Record<string, unknown>[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // 波动率曲面不区分网络:任一网络(testnet/mainnet)配置了密钥即视为可用
  const configured = useConfiguredExchanges();
  const keyMissing =
    configured instanceof Set &&
    !configured.has(`${exchange}:true`) &&
    !configured.has(`${exchange}:false`);

  const load = useCallback(async () => {
    // 密钥列表未就绪:等待(避免竞态 400)
    if (configured === undefined) return;
    if (
      configured !== null &&
      !configured.has(`${exchange}:true`) &&
      !configured.has(`${exchange}:false`)
    ) {
      // 未配置密钥:跳过请求(避免 400 控制台报错)
      setPoints([]);
      setError(null);
      setLoading(false);
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const data = await optionsApi.getVolSurface(exchange, underlying);
      setPoints(Array.isArray(data) ? data : []);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("volsurface.loadFailed"));
      setPoints([]);
    } finally {
      setLoading(false);
    }
  }, [configured, exchange, underlying, t]);

  useEffect(() => {
    load();
  }, [load]);

  // 把后端点集归一化为热力图单元
  // 候选字段:expiry/dte(行), strike/moneyness(列), iv(值)
  const { rows, cols, cells } = useMemo(() => {
    const rowSet = new Set<string>();
    const colSet = new Set<string>();
    const cellArr: HeatmapCell[] = [];
    for (const p of points) {
      const rowRaw = pick(p, ["dte", "expiry", "expiration", "tenor"]);
      const colRaw = pick(p, ["strike", "moneyness", "delta"]);
      const ivRaw = pick(p, ["iv", "implied_vol", "mark_iv", "volatility"]);
      const row = rowRaw == null ? "—" : String(rowRaw);
      const col = colRaw == null ? "—" : String(colRaw);
      const iv = num(ivRaw);
      rowSet.add(row);
      colSet.add(col);
      cellArr.push({ row, col, value: iv });
    }
    // 行按数值升序(dte 越小越靠上),列按数值升序
    const numSort = (a: string, b: string) => {
      const na = parseFloat(a);
      const nb = parseFloat(b);
      if (Number.isFinite(na) && Number.isFinite(nb)) return na - nb;
      return a.localeCompare(b);
    };
    return {
      rows: Array.from(rowSet).sort(numSort),
      cols: Array.from(colSet).sort(numSort),
      cells: cellArr,
    };
  }, [points]);

  return (
    <Section
      title={t("volsurface.title")}
      subtitle={t("volsurface.desc")}
      icon={<Grid3x3 className="h-4 w-4" />}
      actions={
        <>
          <Select value={exchange} onValueChange={setExchange}>
            <SelectTrigger className="h-8 w-[130px]">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {(["deribit", "okx", "binance"] as const).map((ex) => {
                const ok =
                  hasConfiguredKey(configured, ex, true) ||
                  hasConfiguredKey(configured, ex, false);
                return (
                  <SelectItem key={ex} value={ex} disabled={!ok}>
                    {ex === "okx" ? "OKX" : ex.charAt(0).toUpperCase() + ex.slice(1)}
                    {!ok ? ` · ${t("keyNotConfigured")}` : ""}
                  </SelectItem>
                );
              })}
            </SelectContent>
          </Select>
          <Select value={underlying} onValueChange={setUnderlying}>
            <SelectTrigger className="h-8 w-[100px]">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="BTC">BTC</SelectItem>
              <SelectItem value="ETH">ETH</SelectItem>
              <SelectItem value="SOL">SOL</SelectItem>
            </SelectContent>
          </Select>
        </>
      }
    >
      {error && (
        <div className="mb-3 flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-xs text-danger">
          <AlertCircle className="h-3.5 w-3.5 shrink-0" />
          {error}
        </div>
      )}
      {keyMissing ? (
        <EmptyState
          icon={<KeyRound className="h-5 w-5" />}
          title={t("noKeyTitle")}
          description={t("noKeyDesc", { exchange })}
          action={
            <Button asChild size="sm" variant="outline">
              <Link href="/api-keys">{t("goApiKeys")}</Link>
            </Button>
          }
        />
      ) : loading ? (
        <div className="flex h-64 items-center justify-center">
          <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
        </div>
      ) : cells.length === 0 ? (
        <EmptyState compact title={t("volsurface.empty")} />
      ) : (
        <VolSurfaceEChart rows={rows} cols={cols} cells={cells} />
      )}
      <p className="mt-2 text-[11px] text-muted-foreground">
        {t("volsurface.note")}
      </p>
    </Section>
  );
}

/** 波动率曲面 ECharts 渲染(行=到期日,列=行权价,值=IV)。 */
function VolSurfaceEChart({
  rows,
  cols,
  cells,
}: {
  rows: string[];
  cols: string[];
  cells: HeatmapCell[];
}) {
  const t = useTranslations("optionsPage");
  const option = useMemo<EChartsOption>(() => {
    const rowIndex = new Map(rows.map((r, i) => [r, i]));
    const colIndex = new Map(cols.map((c, i) => [c, i]));
    const seriesData: Array<[number, number, number]> = [];
    let mn = Infinity;
    let mx = -Infinity;
    for (const cell of cells) {
      const ci = colIndex.get(cell.col);
      const ri = rowIndex.get(cell.row);
      if (ci === undefined || ri === undefined) continue;
      const v = Number.isFinite(cell.value) ? cell.value : 0;
      seriesData.push([ci, ri, v]);
      if (v < mn) mn = v;
      if (v > mx) mx = v;
    }
    if (!Number.isFinite(mn)) mn = 0;
    if (!Number.isFinite(mx)) mx = 1;
    if (mn === mx) {
      mn = Math.max(0, mn - 0.01);
      mx = mx + 0.01;
    }
    return {
      tooltip: {
        position: "top",
        formatter: (p: unknown) => {
          const params = p as { value: [number, number, number] };
          const [ci, ri, v] = params.value;
          const strike = cols[ci] ?? "—";
          const dte = rows[ri] ?? "—";
          return t("volsurface.tooltip", { dte, strike, iv: formatPercent(v * 100, 2) });
        },
      },
      grid: {
        height: "62%",
        top: "6%",
        left: "3%",
        right: "3%",
        containLabel: true,
      },
      xAxis: {
        type: "category",
        data: cols,
        name: t("volsurface.xAxisName"),
        nameLocation: "middle",
        nameGap: 28,
        splitArea: { show: true },
        axisLabel: { fontSize: 10 },
      },
      yAxis: {
        type: "category",
        data: rows,
        name: t("volsurface.yAxisName"),
        nameLocation: "middle",
        nameGap: 50,
        splitArea: { show: true },
        axisLabel: { fontSize: 10 },
      },
      visualMap: {
        min: mn,
        max: mx,
        calculable: true,
        orient: "horizontal",
        left: "center",
        bottom: "2%",
        // IV 从低(蓝)到高(绿)
        inRange: { color: ["#1e3a8a", "#06b6d4", "#22c55e"] },
      },
      series: [
        {
          name: t("volsurface.seriesName"),
          type: "heatmap",
          data: seriesData,
          label: { show: false },
          emphasis: {
            itemStyle: {
              shadowBlur: 10,
              shadowColor: "rgba(0,0,0,0.5)",
            },
          },
          progressive: 400,
          progressiveThreshold: 3000,
        },
      ],
    };
  }, [rows, cols, cells, t]);

  return (
    <EChart
      option={option}
      height={360}
      ariaLabel={t("volsurface.ariaLabel")}
    />
  );
}

/* --------------------------- 多模型定价 (GI-3.1) ---------------------------- */

/**
 * 期权定价模型卡片。
 *
 * - 从 ``/api/v1/options/pricing-models`` 拉取全部支持模型元数据。
 * - 模型选择后根据 ``params`` 动态渲染参数表单(数值/整数/字符串/布尔)。
 * - 提交调用 ``/api/v1/options/price`` 返回理论价格与模型信息。
 * - SABR 模型额外提供参数校准入口(从市场 IV 反推 α/ρ/ν)。
 *
 * 数据全部由后端元数据驱动,前端零硬编码模型字段。
 */
function PricingModelCard() {
  const t = useTranslations("optionsPage");
  const [modelsResp, setModelsResp] = useState<PricingModelsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // 当前选中模型 id
  const [modelId, setModelId] = useState<string>("");
  // 基础参数(所有模型共享)
  const [base, setBase] = useState({
    spot: "50000",
    strike: "52000",
    expiry_days: "30",
    risk_free_rate: "0.03",
    option_type: "call",
  });
  // 模型特定参数(动态,key=参数名,value=字符串形式值)
  const [params, setParams] = useState<Record<string, string>>({});

  const [pricing, setPricing] = useState(false);
  const [pricingError, setPricingError] = useState<string | null>(null);
  const [result, setResult] = useState<OptionPriceResponse | null>(null);

  // 加载模型元数据
  useEffect(() => {
    let cancelled = false;
    (async () => {
      setLoading(true);
      setError(null);
      try {
        const resp = await optionsApi.getPricingModels();
        if (cancelled) return;
        setModelsResp(resp);
        // 默认选中 default_model
        const defaultId = resp.default_model || Object.keys(resp.models || {})[0] || "";
        setModelId(defaultId);
      } catch (err) {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : t("pricing.loadFailed"));
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [t]);

  // 当前模型元数据
  const currentModel: PricingModelInfo | undefined = useMemo(() => {
    if (!modelsResp || !modelId) return undefined;
    return modelsResp.models[modelId];
  }, [modelsResp, modelId]);

  // 模型切换时,根据 params schema 重新初始化参数值
  useEffect(() => {
    if (!currentModel) {
      setParams({});
      return;
    }
    const next: Record<string, string> = {};
    for (const [key, schema] of Object.entries(currentModel.params)) {
      // 保留已有值,缺失则用 schema.default
      next[key] = params[key] ?? String(schema.default);
    }
    setParams(next);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [modelId, currentModel?.id]);

  /** 把字符串值按 schema 类型转换为对应 JS 类型。 */
  function coerceValue(raw: string, schema: PricingParamSchema): unknown {
    if (schema.type === "number") return parseFloat(raw);
    if (schema.type === "integer") return parseInt(raw, 10);
    if (schema.type === "boolean") return raw === "true" || raw === "1";
    return raw;
  }

  /** 构造 /price 请求体。 */
  function buildPriceRequest(): OptionPriceRequest | null {
    if (!currentModel) return null;
    const req: OptionPriceRequest = {
      model: currentModel.id,
      spot: parseFloat(base.spot) || 0,
      strike: parseFloat(base.strike) || 0,
      expiry_days: parseFloat(base.expiry_days) || 0,
      risk_free_rate: parseFloat(base.risk_free_rate) || 0,
      option_type: base.option_type,
    };
    // 模型特定参数按字段名平铺到请求体(后端 OptionPriceRequest 已预留 sigma/v0/kappa/...)
    const ext = req as unknown as Record<string, unknown>;
    for (const [key, schema] of Object.entries(currentModel.params)) {
      const raw = params[key] ?? String(schema.default);
      ext[key] = coerceValue(raw, schema);
    }
    return req;
  }

  async function handlePrice() {
    const req = buildPriceRequest();
    if (!req) return;
    setPricing(true);
    setPricingError(null);
    setResult(null);
    try {
      const resp = await optionsApi.price(req);
      setResult(resp);
    } catch (err) {
      setPricingError(err instanceof Error ? err.message : t("pricing.failed"));
    } finally {
      setPricing(false);
    }
  }

  if (loading) {
    return (
      <Section title={t("pricing.title")} icon={<FlaskConical className="h-4 w-4" />}>
        <div className="flex h-64 items-center justify-center">
          <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
        </div>
      </Section>
    );
  }

  if (error || !modelsResp) {
    return (
      <Section title={t("pricing.title")} icon={<FlaskConical className="h-4 w-4" />}>
        <div className="flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger">
          <AlertCircle className="h-4 w-4 shrink-0" />
          {error ?? t("pricing.noModels")}
        </div>
      </Section>
    );
  }

  const modelIds = Object.keys(modelsResp.models);

  return (
    <div className="grid gap-4 sm:gap-6 lg:grid-cols-2">
      {/* 左侧:模型选择 + 参数表单 */}
      <Section
        title={t("pricing.title")}
        subtitle={t("pricing.desc")}
        icon={<FlaskConical className="h-4 w-4" />}
        className="mb-0"
      >
        <div className="space-y-4">
          {/* 模型选择 */}
          <div className="space-y-1.5">
            <Label>{t("pricing.model")}</Label>
            <Select value={modelId} onValueChange={setModelId}>
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {modelIds.map((id) => {
                  const m = modelsResp.models[id];
                  return (
                    <SelectItem key={id} value={id}>
                      {m?.name ?? id}
                      <span className="ml-2 text-[11px] text-muted-foreground">
                        ({m?.category ?? "—"})
                      </span>
                    </SelectItem>
                  );
                })}
              </SelectContent>
            </Select>
            {currentModel && (
              <p className="text-[11px] text-muted-foreground">
                {currentModel.description}
              </p>
            )}
          </div>

          {/* 基础参数 */}
          <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
            <div className="space-y-1.5">
              <Label htmlFor="pm-spot">{t("pricing.spot")}</Label>
              <Input
                id="pm-spot"
                type="number"
                value={base.spot}
                onChange={(e) => setBase({ ...base, spot: e.target.value })}
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="pm-strike">{t("pricing.strike")}</Label>
              <Input
                id="pm-strike"
                type="number"
                value={base.strike}
                onChange={(e) => setBase({ ...base, strike: e.target.value })}
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="pm-expiry">{t("pricing.expiryDays")}</Label>
              <Input
                id="pm-expiry"
                type="number"
                min="0"
                value={base.expiry_days}
                onChange={(e) => setBase({ ...base, expiry_days: e.target.value })}
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="pm-rate">{t("pricing.rate")}</Label>
              <Input
                id="pm-rate"
                type="number"
                step="0.0001"
                value={base.risk_free_rate}
                onChange={(e) => setBase({ ...base, risk_free_rate: e.target.value })}
              />
            </div>
            <div className="space-y-1.5">
              <Label>{t("pricing.optionType")}</Label>
              <Select
                value={base.option_type}
                onValueChange={(v) => setBase({ ...base, option_type: v })}
              >
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="call">{t("pricing.call")}</SelectItem>
                  <SelectItem value="put">{t("pricing.put")}</SelectItem>
                </SelectContent>
              </Select>
            </div>
          </div>

          {/* 模型特定参数(动态) */}
          {currentModel && Object.keys(currentModel.params).length > 0 && (
            <div className="space-y-2">
              <div className="text-xs font-medium text-foreground">
                {t("pricing.modelParams", { name: currentModel.name })}
              </div>
              <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
                {Object.entries(currentModel.params).map(([key, schema]) => (
                  <div key={key} className="space-y-1.5">
                    <Label htmlFor={`pm-${key}`}>
                      {schema.title ?? key}
                      {currentModel.required.includes(key) && (
                        <span className="ml-1 text-danger">*</span>
                      )}
                    </Label>
                    {schema.type === "boolean" ? (
                      <Select
                        value={params[key] ?? "false"}
                        onValueChange={(v) => setParams({ ...params, [key]: v })}
                      >
                        <SelectTrigger id={`pm-${key}`}>
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent>
                          <SelectItem value="true">{t("pricing.boolTrue")}</SelectItem>
                          <SelectItem value="false">{t("pricing.boolFalse")}</SelectItem>
                        </SelectContent>
                      </Select>
                    ) : (
                      <Input
                        id={`pm-${key}`}
                        type={schema.type === "string" ? "text" : "number"}
                        step={schema.type === "integer" ? "1" : "any"}
                        min={schema.minimum}
                        max={schema.maximum}
                        value={params[key] ?? ""}
                        onChange={(e) =>
                          setParams({ ...params, [key]: e.target.value })
                        }
                      />
                    )}
                    {schema.description && (
                      <p className="text-[11px] text-muted-foreground">
                        {schema.description}
                      </p>
                    )}
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* 提交按钮 */}
          <div className="flex items-center gap-3 pt-2">
            <Button onClick={handlePrice} disabled={pricing}>
              {pricing ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <FlaskConical className="h-4 w-4" />
              )}
              {t("pricing.calculate")}
            </Button>
            {pricingError && (
              <span className="text-xs text-danger">{pricingError}</span>
            )}
          </div>
        </div>
      </Section>

      {/* 右侧:定价结果 */}
      <Section
        title={t("pricing.resultTitle")}
        subtitle={t("pricing.resultDesc")}
        icon={<Sigma className="h-4 w-4" />}
        className="mb-0"
      >
        {!result ? (
          <EmptyState compact title={t("pricing.resultEmpty")} />
        ) : (
          <div className="space-y-4">
            {/* 主价格 */}
            <div className="rounded-lg border border-primary/30 bg-primary/5 p-4">
              <div className="text-xs text-muted-foreground">{t("pricing.theoreticalPrice")}</div>
              <div className="mt-1 font-mono text-3xl font-bold tabular-nums text-foreground">
                {formatPrice(result.price, 6)}
              </div>
              <div className="mt-1 text-[11px] text-muted-foreground">
                {t("pricing.modelLabel", { name: result.model_info?.name ?? result.model })}
              </div>
            </div>

            {/* 输入回显 */}
            <div className="grid grid-cols-1 gap-2 text-xs lg:grid-cols-2">
              <ResultField label={t("pricing.resultSpot")} value={formatPrice(result.spot, 2)} />
              <ResultField label={t("pricing.resultStrike")} value={formatPrice(result.strike, 2)} />
              <ResultField
                label={t("pricing.resultExpiry")}
                value={t("pricing.resultExpiryValue", { days: result.expiry_days })}
              />
              <ResultField
                label={t("pricing.resultT")}
                value={formatNumber(result.T_years, 6)}
              />
              <ResultField
                label={t("pricing.resultRate")}
                value={formatPercent(result.risk_free_rate * 100, 2)}
              />
              <ResultField label={t("pricing.resultOptionType")} value={result.option_type.toUpperCase()} />
            </div>

            {/* 模型信息 */}
            {result.model_info && (
              <div className="rounded-md border border-border bg-surface-3 p-3 text-xs">
                <div className="mb-1 font-medium text-foreground">
                  {result.model_info.name}
                  <Badge variant="outline" className="ml-2 text-[11px]">
                    {result.model_info.category}
                  </Badge>
                </div>
                <p className="text-muted-foreground">
                  {result.model_info.description}
                </p>
              </div>
            )}

            {/* 内在价值/时间价值参考 */}
            {(() => {
              const intrinsic =
                result.option_type === "call"
                  ? Math.max(result.spot - result.strike, 0)
                  : Math.max(result.strike - result.spot, 0);
              const timeValue = result.price - intrinsic;
              return (
                <div className="grid grid-cols-1 gap-2 text-xs lg:grid-cols-2">
                  <ResultField
                    label={t("pricing.intrinsic")}
                    value={formatPrice(intrinsic, 6)}
                  />
                  <ResultField
                    label={t("pricing.timeValue")}
                    value={formatPrice(timeValue, 6)}
                  />
                </div>
              );
            })()}
          </div>
        )}
      </Section>
    </div>
  );
}

/** 结果展示小字段。 */
function ResultField({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-md border border-border bg-surface-3 p-2">
      <div className="text-[11px] text-muted-foreground">{label}</div>
      <div className="mt-0.5 font-mono text-sm font-medium tabular-nums text-foreground">
        {value}
      </div>
    </div>
  );
}
