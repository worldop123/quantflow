"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Boxes,
  Search,
  RefreshCw,
  Loader2,
  AlertCircle,
  Plus,
  Users,
  GitCompare,
  X,
  Check,
  Wand2,
  Sparkles,
  Activity,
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
import {
  strategyMarketApi,
  tradersApi,
  type StrategyListingSummary,
  type BrowseResponse,
  type PerformancePoint,
  type CompareItem,
  type Trader,
} from "@/lib/api";
import {
  formatNumber,
  formatPercent,
  formatPrice,
  formatRelativeTime,
} from "@/lib/format";
import { cn } from "@/lib/utils";
import { useAdminGuard } from "@/lib/admin-guard";
import { LineChart } from "@/components/charts/mini-charts";
import { useTranslations } from "next-intl";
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

/** next-intl 翻译函数类型(供子组件复用,避免重复 useTranslations)。 */
type TFunc = ReturnType<typeof useTranslations>;

/** 风险等级判定:基于最大回撤(label 由 i18n 渲染)。 */
function riskLevel(
  maxDd: number,
  t: TFunc,
): { label: string; variant: "success" | "warning" | "danger" } {
  if (maxDd < 0.1) return { label: t("riskLevel.low"), variant: "success" };
  if (maxDd < 0.3) return { label: t("riskLevel.medium"), variant: "warning" };
  return { label: t("riskLevel.high"), variant: "danger" };
}

/** 从策略 perf_metrics 中安全取数。 */
function metricOf(m: Record<string, unknown>, key: string): number {
  const v = m[key];
  const n =
    typeof v === "string" ? parseFloat(v) : typeof v === "number" ? v : NaN;
  return Number.isFinite(n) ? n : 0;
}

/** 从 perf_metrics 提取 sparkline 数据(curve 数组优先,否则按 returns 合成)。 */
function sparkOf(s: StrategyListingSummary): number[] {
  const returns = metricOf(s.perf_metrics, "returns");
  const curveRaw = s.perf_metrics["curve"];
  if (Array.isArray(curveRaw)) {
    const arr = curveRaw.map((x) => Number(x)).filter((n) => Number.isFinite(n));
    if (arr.length > 1) return arr;
  }
  return [0, returns * 0.3, returns * 0.6, returns * 0.8, returns];
}

export default function StrategiesPage() {
  const t = useTranslations("strategiesPage");
  const [browse, setBrowse] = useState<BrowseResponse | null>(null);
  const [traders, setTraders] = useState<Trader[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);

  const [keyword, setKeyword] = useState("");
  const [typeFilter, setTypeFilter] = useState("all");
  // 来源筛选:all=全部 / system=系统示范策略 / user=用户上架(SD-1)
  const [sourceFilter, setSourceFilter] = useState<"all" | "system" | "user">(
    "all",
  );
  const [sort, setSort] = useState<
    "sharpe" | "returns" | "subscription_count" | "created_at"
  >("sharpe");
  const [compareIds, setCompareIds] = useState<string[]>([]);
  const [subscribingId, setSubscribingId] = useState<string | null>(null);
  const [detail, setDetail] = useState<StrategyListingSummary | null>(null);
  const [detailPerf, setDetailPerf] = useState<PerformancePoint[]>([]);
  const [detailLoading, setDetailLoading] = useState(false);
  const [compareResult, setCompareResult] = useState<CompareItem[] | null>(null);
  const [comparing, setComparing] = useState(false);
  const [showListForm, setShowListForm] = useState(false);
  const [listForm, setListForm] = useState({
    source_trader_id: "",
    name: "",
    description: "",
    price: "0",
    monthly_fee: "0",
  });
  const [listing, setListing] = useState(false);
  const [listError, setListError] = useState<string | null>(null);

  // AI 生成策略(管理员)
  const adminGuard = useAdminGuard();
  const isAdmin = adminGuard === "allowed";
  const [showGenForm, setShowGenForm] = useState(false);
  const [genPrompt, setGenPrompt] = useState("");
  const [genType, setGenType] = useState<string>("");
  const [generating, setGenerating] = useState(false);
  const [genError, setGenError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [bR, tR] = await Promise.allSettled([
        strategyMarketApi.browseList({
          sort,
          strategy_type: typeFilter === "all" ? undefined : typeFilter,
          is_system_default:
            sourceFilter === "system"
              ? true
              : sourceFilter === "user"
                ? false
                : undefined,
        }),
        tradersApi.list(),
      ]);
      const failures: string[] = [];
      if (bR.status === "rejected") failures.push(t("failures.market"));
      if (tR.status === "rejected") failures.push(t("failures.traders"));
      const b = bR.status === "fulfilled" ? bR.value : null;
      const tr = tR.status === "fulfilled" ? tR.value : [];
      setBrowse(b);
      setTraders(Array.isArray(tr) ? tr : []);
      if (failures.length) {
        setError(t("partialFail", { endpoints: failures.join("、") }));
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : t("loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [sort, typeFilter, sourceFilter, t]);

  useEffect(() => {
    load();
  }, [load]);

  async function handleRefresh() {
    setRefreshing(true);
    await load();
    setRefreshing(false);
  }

  /** 关键字过滤(前端过滤,后端不支持 keyword)。 */
  const filteredItems = useMemo(() => {
    if (!browse?.items) return [];
    const kw = keyword.trim().toLowerCase();
    if (!kw) return browse.items;
    return browse.items.filter(
      (s) =>
        s.name.toLowerCase().includes(kw) ||
        (s.description ?? "").toLowerCase().includes(kw) ||
        s.strategy_type.toLowerCase().includes(kw),
    );
  }, [browse, keyword]);

  /** 可用策略类型(从已加载数据中提取)。 */
  const typeOptions = useMemo(() => {
    const set = new Set<string>();
    browse?.items?.forEach((s) => set.add(s.strategy_type));
    return Array.from(set).sort();
  }, [browse]);

  function toggleCompare(id: string) {
    setCompareIds((prev) => {
      if (prev.includes(id)) return prev.filter((x) => x !== id);
      if (prev.length >= 3) return [...prev.slice(1), id];
      return [...prev, id];
    });
  }

  async function handleSubscribe(s: StrategyListingSummary) {
    setSubscribingId(s.id);
    try {
      await strategyMarketApi.subscribe(s.id);
      alert(t("subscribeSuccess", { name: s.name }));
      await load();
    } catch (err) {
      alert(err instanceof Error ? err.message : t("subscribeFailed"));
    } finally {
      setSubscribingId(null);
    }
  }

  async function handleDetail(s: StrategyListingSummary) {
    setDetail(s);
    setDetailPerf([]);
    setDetailLoading(true);
    try {
      // 使用 allSettled:详情失败时仅提示错误,性能数据失败时降级为空数组,互不阻断
      const [fullR, perfR] = await Promise.allSettled([
        strategyMarketApi.getDetail(s.id),
        strategyMarketApi.getPerformance(s.id),
      ]);
      if (fullR.status === "fulfilled") {
        setDetail(fullR.value);
      } else {
        setError(
          fullR.reason instanceof Error
            ? fullR.reason.message
            : t("detailLoadFailed"),
        );
      }
      setDetailPerf(
        perfR.status === "fulfilled" && Array.isArray(perfR.value)
          ? perfR.value
          : [],
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : t("detailLoadFailed"));
    } finally {
      setDetailLoading(false);
    }
  }

  async function handleCompare() {
    if (compareIds.length < 2) {
      alert(t("compareNeedTwo"));
      return;
    }
    setComparing(true);
    try {
      const r = await strategyMarketApi.compare(compareIds);
      setCompareResult(Array.isArray(r) ? r : []);
    } catch (err) {
      alert(err instanceof Error ? err.message : t("compareFailed"));
    } finally {
      setComparing(false);
    }
  }

  async function handleList(e: React.FormEvent) {
    e.preventDefault();
    setListError(null);
    if (!listForm.source_trader_id) {
      setListError(t("needSourceTrader"));
      return;
    }
    if (!listForm.name.trim()) {
      setListError(t("needName"));
      return;
    }
    setListing(true);
    try {
      await strategyMarketApi.list({
        source_trader_id: listForm.source_trader_id,
        name: listForm.name.trim(),
        description: listForm.description.trim() || undefined,
        price: listForm.price || "0",
        monthly_fee: listForm.monthly_fee || "0",
      });
      setShowListForm(false);
      setListForm({
        source_trader_id: "",
        name: "",
        description: "",
        price: "0",
        monthly_fee: "0",
      });
      await load();
      alert(t("listSuccess"));
    } catch (err) {
      setListError(err instanceof Error ? err.message : t("listFailed"));
    } finally {
      setListing(false);
    }
  }

  /** AI 生成策略(管理员)。 */
  async function handleGenerate(e: React.FormEvent) {
    e.preventDefault();
    setGenError(null);
    if (!genPrompt.trim()) {
      setGenError(t("genNeedPrompt"));
      return;
    }
    setGenerating(true);
    try {
      await strategyMarketApi.generate({
        prompt: genPrompt.trim(),
        strategy_type: genType.trim() || undefined,
      });
      setShowGenForm(false);
      setGenPrompt("");
      setGenType("");
      await load();
      alert(t("genSuccess"));
    } catch (err) {
      setGenError(err instanceof Error ? err.message : t("genFailed"));
    } finally {
      setGenerating(false);
    }
  }

  /** 策略列表列定义(声明式,DataTable 渲染)。 */
  const columns = useMemo<ColumnDef<StrategyListingSummary>[]>(
    () => [
      {
        key: "strategy",
        header: t("colStrategy"),
        render: (s) => (
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="truncate text-sm font-medium text-foreground">
                {s.name}
              </span>
              <Badge variant="muted" className="font-mono text-[11px]">
                {s.strategy_type}
              </Badge>
              {s.is_system_default && (
                <Badge variant="info" className="gap-1 text-[11px]">
                  <Sparkles className="h-2.5 w-2.5" />
                  {t("systemDemo")}
                </Badge>
              )}
              {!!s.perf_metrics?.backtest && (
                <Badge variant="warning" className="text-[11px]">
                  {t("backtestBadge")}
                </Badge>
              )}
            </div>
            <p className="mt-0.5 max-w-[280px] truncate text-[11px] text-muted-foreground">
              {s.description || t("noDesc")}
            </p>
          </div>
        ),
      },
      {
        key: "curve",
        header: t("colCurve"),
        hideOnMobile: true,
        render: (s) => (
          <Sparkline data={sparkOf(s)} width={88} height={26} pulse={false} />
        ),
      },
      {
        key: "returns",
        header: t("metric.returns"),
        align: "right",
        render: (s) => {
          const v = metricOf(s.perf_metrics, "returns");
          return (
            <span
              className={cn(
                "font-mono tabular-nums",
                v >= 0 ? "text-success" : "text-danger",
              )}
            >
              {formatPercent(v * 100, 1, true)}
            </span>
          );
        },
      },
      {
        key: "sharpe",
        header: t("metric.sharpe"),
        align: "right",
        hideOnMobile: true,
        render: (s) => metricOf(s.perf_metrics, "sharpe").toFixed(2),
      },
      {
        key: "drawdown",
        header: t("metric.drawdown"),
        align: "right",
        hideOnMobile: true,
        render: (s) => (
          <span className="text-danger">
            {formatPercent(
              Math.abs(metricOf(s.perf_metrics, "max_drawdown")) * 100,
              1,
            )}
          </span>
        ),
      },
      {
        key: "winRate",
        header: t("metric.winRate"),
        align: "right",
        hideOnMobile: true,
        render: (s) =>
          formatPercent(metricOf(s.perf_metrics, "win_rate") * 100, 0),
      },
      {
        key: "risk",
        header: t("colRisk"),
        hideOnMobile: true,
        render: (s) => {
          const risk = riskLevel(
            Math.abs(metricOf(s.perf_metrics, "max_drawdown")),
            t,
          );
          return <Badge variant={risk.variant}>{risk.label}</Badge>;
        },
      },
      {
        key: "subs",
        header: t("colSubs"),
        align: "right",
        hideOnMobile: true,
        render: (s) => (
          <div className="flex flex-col items-end gap-0.5">
            <span className="flex items-center gap-1 text-xs text-muted-foreground">
              <Users className="h-3 w-3" />
              {formatNumber(s.subscription_count, 0)}
            </span>
            <span className="font-mono text-[11px] text-foreground">
              {s.monthly_fee && s.monthly_fee !== "0"
                ? t("perMonth", {
                    fee: formatPrice(parseFloat(s.monthly_fee) || 0),
                  })
                : t("free")}
            </span>
          </div>
        ),
      },
      {
        key: "actions",
        header: t("detailBtn"),
        align: "right",
        render: (s) => {
          const selected = compareIds.includes(s.id);
          return (
            <div className="flex items-center justify-end gap-1">
              <Button
                size="sm"
                variant="ghost"
                className="h-7 px-2 text-xs"
                onClick={() => handleDetail(s)}
              >
                {t("detailBtn")}
              </Button>
              <Button
                size="sm"
                variant={selected ? "secondary" : "ghost"}
                className="h-7 px-2 text-xs"
                onClick={() => toggleCompare(s.id)}
                aria-label={t("addToCompare")}
              >
                <GitCompare className="h-3.5 w-3.5" />
                <span className="hidden sm:inline">
                  {selected ? t("selected") : t("compare")}
                </span>
              </Button>
              <Button
                size="sm"
                className="h-7 px-2 text-xs"
                onClick={() => handleSubscribe(s)}
                disabled={subscribingId === s.id}
              >
                {subscribingId === s.id ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  t("subscribed")
                )}
              </Button>
            </div>
          );
        },
      },
    ],
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [t, compareIds, subscribingId],
  );

  /** 系统示范 / 用户上架计数。 */
  const systemCount =
    browse?.items?.filter((s) => s.is_system_default).length ?? 0;
  const userCount =
    browse?.items?.filter((s) => !s.is_system_default).length ?? 0;
  const totalSubs =
    browse?.items?.reduce((sum, it) => sum + (it.subscription_count ?? 0), 0) ??
    0;

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<Boxes className="h-5 w-5" />}
      status={<LiveBadge state="live" />}
      actions={
        <>
          <Button
            variant="outline"
            size="sm"
            onClick={handleRefresh}
            disabled={refreshing || loading}
          >
            <RefreshCw className={cn("h-4 w-4", refreshing && "animate-spin")} />
            {t("refresh")}
          </Button>
          {isAdmin && (
            <Button
              size="sm"
              variant={showGenForm ? "outline" : "secondary"}
              onClick={() => setShowGenForm((v) => !v)}
            >
              <Wand2 className="h-4 w-4" />
              {t("genAiStrategy")}
            </Button>
          )}
          {isAdmin && (
            <Button
              size="sm"
              variant={showListForm ? "outline" : "default"}
              onClick={() => setShowListForm((v) => !v)}
            >
              <Plus className="h-4 w-4" />
              {t("listStrategy")}
            </Button>
          )}
        </>
      }
    >
      {error && (
        <div className="mb-4 flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger">
          <AlertCircle className="h-4 w-4 shrink-0" />
          {error}
        </div>
      )}

      {/* 一体式 KPI 指标带:总数 / 系统示范 / 用户上架 / 总订阅 */}
      <KpiStrip
        items={[
          {
            label: t("kpiTotal"),
            value: String(browse?.total ?? 0),
            hint: t("totalCount", {
              shown: filteredItems.length,
              total: browse?.total ?? 0,
            }),
          },
          {
            label: t("systemDemo"),
            value: String(systemCount),
          },
          {
            label: t("kpiUser"),
            value: String(userCount),
          },
          {
            label: t("kpiSubs"),
            value: formatNumber(totalSubs, 0),
          },
        ]}
      />

      {/* 上架表单(管理员) */}
      {showListForm && (
        <Section title={t("listForm.title")} subtitle={t("listForm.desc")}>
          <form
            onSubmit={handleList}
            className="grid grid-cols-1 gap-4 lg:grid-cols-2"
          >
            <div className="space-y-1.5">
              <Label>{t("listForm.sourceTrader")}</Label>
              <Select
                value={listForm.source_trader_id}
                onValueChange={(v) =>
                  setListForm({ ...listForm, source_trader_id: v })
                }
              >
                <SelectTrigger>
                  <SelectValue placeholder={t("listForm.selectTrader")} />
                </SelectTrigger>
                <SelectContent>
                  {traders.length === 0 ? (
                    <SelectItem value="_none" disabled>
                      {t("listForm.noTraders")}
                    </SelectItem>
                  ) : (
                    traders.map((tr) => (
                      <SelectItem key={tr.id} value={tr.id}>
                        {tr.name}
                      </SelectItem>
                    ))
                  )}
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="strat-name">{t("listForm.name")}</Label>
              <Input
                id="strat-name"
                placeholder={t("listForm.namePlaceholder")}
                value={listForm.name}
                onChange={(e) =>
                  setListForm({ ...listForm, name: e.target.value })
                }
              />
            </div>
            <div className="space-y-1.5 lg:col-span-2">
              <Label htmlFor="strat-desc">{t("listForm.description")}</Label>
              <Input
                id="strat-desc"
                placeholder={t("listForm.descPlaceholder")}
                value={listForm.description}
                onChange={(e) =>
                  setListForm({ ...listForm, description: e.target.value })
                }
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="strat-price">{t("listForm.price")}</Label>
              <Input
                id="strat-price"
                type="number"
                min="0"
                value={listForm.price}
                onChange={(e) =>
                  setListForm({ ...listForm, price: e.target.value })
                }
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="strat-fee">{t("listForm.monthlyFee")}</Label>
              <Input
                id="strat-fee"
                type="number"
                min="0"
                value={listForm.monthly_fee}
                onChange={(e) =>
                  setListForm({ ...listForm, monthly_fee: e.target.value })
                }
              />
            </div>
            {listError && (
              <p className="flex items-center gap-1.5 text-xs text-danger lg:col-span-2">
                <AlertCircle className="h-3.5 w-3.5" />
                {listError}
              </p>
            )}
            <div className="flex justify-end gap-2 lg:col-span-2">
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => setShowListForm(false)}
              >
                {t("cancel")}
              </Button>
              <Button type="submit" size="sm" disabled={listing}>
                {listing ? (
                  <>
                    <Loader2 className="h-4 w-4 animate-spin" />
                    {t("listForm.listing")}
                  </>
                ) : (
                  t("listForm.submit")
                )}
              </Button>
            </div>
          </form>
        </Section>
      )}

      {/* AI 生成策略表单(管理员) */}
      {isAdmin && showGenForm && (
        <Section title={t("genForm.title")} subtitle={t("genForm.desc")}>
          <form onSubmit={handleGenerate} className="grid gap-4">
            <div className="space-y-1.5">
              <Label htmlFor="gen-prompt">{t("genForm.promptLabel")}</Label>
              <Input
                id="gen-prompt"
                placeholder={t("genForm.promptPlaceholder")}
                value={genPrompt}
                onChange={(e) => setGenPrompt(e.target.value)}
              />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="gen-type">{t("genForm.typeLabel")}</Label>
              <Input
                id="gen-type"
                placeholder={t("genForm.typePlaceholder")}
                value={genType}
                onChange={(e) => setGenType(e.target.value)}
              />
            </div>
            {genError && (
              <p className="flex items-center gap-1.5 text-xs text-danger">
                <AlertCircle className="h-3.5 w-3.5" />
                {genError}
              </p>
            )}
            <div className="flex justify-end gap-2">
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => setShowGenForm(false)}
              >
                {t("cancel")}
              </Button>
              <Button type="submit" size="sm" disabled={generating}>
                {generating ? (
                  <>
                    <Loader2 className="h-4 w-4 animate-spin" />
                    {t("genForm.generating")}
                  </>
                ) : (
                  <>
                    <Wand2 className="h-4 w-4" />
                    {t("genForm.submit")}
                  </>
                )}
              </Button>
            </div>
          </form>
        </Section>
      )}

      <Tabs defaultValue="list">
        <TabsList className="grid w-full grid-cols-2">
          <TabsTrigger value="list">{t("tabs.list")}</TabsTrigger>
          <TabsTrigger value="compare">
            {t("tabs.compare", { count: compareResult?.length ?? 0 })}
          </TabsTrigger>
        </TabsList>

        {/* 策略列表(表格为主角,筛选条并入分区标题栏) */}
        <TabsContent value="list" className="mt-4">
          <Section
            title={t("tabs.list")}
            icon={<Activity className="h-4 w-4" />}
            padded={false}
            actions={
              <div className="flex flex-wrap items-center gap-2">
                <div className="relative">
                  <Search className="absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
                  <Input
                    className="h-8 w-[160px] pl-8 sm:w-[200px]"
                    placeholder={t("filter.searchPlaceholder")}
                    value={keyword}
                    onChange={(e) => setKeyword(e.target.value)}
                  />
                </div>
                <Select value={typeFilter} onValueChange={setTypeFilter}>
                  <SelectTrigger className="h-8 w-[110px] sm:w-[130px]">
                    <SelectValue placeholder={t("filter.type")} />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="all">{t("filter.allTypes")}</SelectItem>
                    {typeOptions.map((typ) => (
                      <SelectItem key={typ} value={typ}>
                        {typ}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
                <Select
                  value={sourceFilter}
                  onValueChange={(v) => setSourceFilter(v as typeof sourceFilter)}
                >
                  <SelectTrigger className="h-8 w-[110px] sm:w-[120px]">
                    <SelectValue placeholder={t("filter.source")} />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="all">{t("filter.allSources")}</SelectItem>
                    <SelectItem value="system">{t("filter.system")}</SelectItem>
                    <SelectItem value="user">{t("filter.user")}</SelectItem>
                  </SelectContent>
                </Select>
                <Select
                  value={sort}
                  onValueChange={(v) => setSort(v as typeof sort)}
                >
                  <SelectTrigger className="h-8 w-[110px] sm:w-[130px]">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="sharpe">{t("filter.sortSharpe")}</SelectItem>
                    <SelectItem value="returns">
                      {t("filter.sortReturns")}
                    </SelectItem>
                    <SelectItem value="subscription_count">
                      {t("filter.sortSubs")}
                    </SelectItem>
                    <SelectItem value="created_at">
                      {t("filter.sortLatest")}
                    </SelectItem>
                  </SelectContent>
                </Select>
              </div>
            }
          >
            {/* 对比操作横带(选中策略时出现,克制的一条) */}
            {compareIds.length > 0 && (
              <div className="flex flex-wrap items-center gap-2 border-b border-primary/30 bg-primary/5 px-3.5 py-2.5">
                <span className="flex items-center gap-1.5 text-xs font-medium text-foreground">
                  <GitCompare className="h-3.5 w-3.5 text-primary" />
                  {t("selectedCount", { count: compareIds.length })}
                </span>
                <div className="flex flex-1 flex-wrap gap-1">
                  {compareIds.map((id) => {
                    const s = browse?.items?.find((x) => x.id === id);
                    return (
                      <Badge key={id} variant="info" className="gap-1">
                        {s?.name ?? id.slice(0, 6)}
                        <button
                          onClick={() => toggleCompare(id)}
                          aria-label={t("remove")}
                          className="ml-0.5"
                        >
                          <X className="h-3 w-3" />
                        </button>
                      </Badge>
                    );
                  })}
                </div>
                <Button
                  size="sm"
                  className="h-7"
                  onClick={handleCompare}
                  disabled={comparing || compareIds.length < 2}
                >
                  {comparing ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    t("startCompare")
                  )}
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  className="h-7"
                  onClick={() => {
                    setCompareIds([]);
                    setCompareResult(null);
                  }}
                >
                  {t("clear")}
                </Button>
              </div>
            )}

            <DataTable
              columns={columns}
              rows={filteredItems}
              rowKey={(s) => s.id}
              loading={loading}
              stickyActions
              emptyTitle={t("empty")}
            />
          </Section>
        </TabsContent>

        {/* 对比结果 */}
        <TabsContent value="compare" className="mt-4">
          <Section
            title={t("compareTitle")}
            subtitle={t("compareDesc")}
            icon={<GitCompare className="h-4 w-4" />}
            padded={false}
          >
            {!compareResult || compareResult.length === 0 ? (
              <EmptyState compact title={t("compareEmpty")} />
            ) : (
              <CompareTable items={compareResult} />
            )}
          </Section>

          {compareResult && compareResult.length > 0 && (
            <Section title={t("compareChartTitle")}>
              <CompareChart items={compareResult} />
            </Section>
          )}
        </TabsContent>
      </Tabs>

      {/* 详情分区(点击表格行「详情」展开) */}
      {detail && (
        <Section
          title={detail.name}
          subtitle={`${detail.description || t("noDesc")} · ${t("detail.listedAt", { time: formatRelativeTime(detail.created_at) })}`}
          icon={<Boxes className="h-4 w-4" />}
          actions={
            <div className="flex items-center gap-2">
              <Badge variant="muted" className="font-mono text-[11px]">
                {detail.strategy_type}
              </Badge>
              <Button
                size="sm"
                onClick={() => handleSubscribe(detail)}
                disabled={subscribingId === detail.id}
              >
                {subscribingId === detail.id ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <Check className="h-4 w-4" />
                )}
                {t("subscribeThis")}
              </Button>
              <Button
                size="sm"
                variant="ghost"
                onClick={() => setDetail(null)}
                aria-label={t("close")}
              >
                <X className="h-4 w-4" />
              </Button>
            </div>
          }
        >
          <KpiStrip
            items={[
              {
                label: t("metric.cumReturns"),
                value: formatPercent(
                  metricOf(detail.perf_metrics, "returns") * 100,
                  1,
                  true,
                ),
                tone:
                  metricOf(detail.perf_metrics, "returns") >= 0
                    ? "up"
                    : "down",
              },
              {
                label: t("metric.sharpeRatio"),
                value: metricOf(detail.perf_metrics, "sharpe").toFixed(2),
              },
              {
                label: t("metric.maxDrawdown"),
                value: formatPercent(
                  Math.abs(metricOf(detail.perf_metrics, "max_drawdown")) * 100,
                  1,
                ),
                tone: "down",
              },
              {
                label: t("metric.winRate"),
                value: formatPercent(
                  metricOf(detail.perf_metrics, "win_rate") * 100,
                  0,
                ),
              },
            ]}
          />

          {/* 绩效曲线 */}
          <div className="mb-4">
            <div className="mb-2 text-xs font-medium text-muted-foreground">
              {t("detail.perfCurve")}
            </div>
            {detailLoading ? (
              <div className="flex h-40 items-center justify-center">
                <Loader2 className="h-4 w-4 animate-spin text-muted-foreground" />
              </div>
            ) : detailPerf.length === 0 ? (
              <EmptyState compact title={t("detail.noPerf")} />
            ) : (
              <LineChart
                labels={detailPerf.map((p) => (p.timestamp ?? "").slice(5, 10))}
                series={[
                  {
                    name: t("detail.cumReturnsSeries"),
                    data: detailPerf.map((p) => p.returns * 100),
                    color: "hsl(var(--primary))",
                    fill: true,
                  },
                ]}
                height={220}
                formatY={(v) => `${v.toFixed(1)}%`}
              />
            )}
          </div>

          {/* 逐期绩效表 */}
          <div className="mb-2 text-xs font-medium text-muted-foreground">
            {t("detail.periodPerf")}
          </div>
          <div className="max-h-64 overflow-auto rounded-md border border-border">
            <DataTable
              columns={[
                {
                  key: "time",
                  header: t("detail.tableTime"),
                  render: (p: PerformancePoint) => (
                    <span className="font-mono text-muted-foreground">
                      {(p.timestamp ?? "").slice(0, 10)}
                    </span>
                  ),
                },
                {
                  key: "returns",
                  header: t("detail.tableReturns"),
                  align: "right",
                  render: (p: PerformancePoint) => (
                    <span
                      className={cn(
                        p.returns >= 0 ? "text-success" : "text-danger",
                      )}
                    >
                      {formatPercent(p.returns * 100, 2, true)}
                    </span>
                  ),
                },
                {
                  key: "sharpe",
                  header: t("detail.tableSharpe"),
                  align: "right",
                  render: (p: PerformancePoint) => p.sharpe.toFixed(2),
                },
                {
                  key: "drawdown",
                  header: t("detail.tableDrawdown"),
                  align: "right",
                  hideOnMobile: true,
                  render: (p: PerformancePoint) => (
                    <span className="text-danger">
                      {formatPercent(Math.abs(p.max_drawdown) * 100, 1)}
                    </span>
                  ),
                },
                {
                  key: "winRate",
                  header: t("detail.tableWinRate"),
                  align: "right",
                  hideOnMobile: true,
                  render: (p: PerformancePoint) =>
                    formatPercent(p.win_rate * 100, 0),
                },
              ]}
              rows={detailPerf}
              rowKey={(_p, i) => i}
              emptyTitle={t("detail.noPerf")}
            />
          </div>
        </Section>
      )}
    </PageShell>
  );
}

/** 对比表格(转置:行=指标,列=策略,DataTable 渲染)。 */
function CompareTable({ items }: { items: CompareItem[] }) {
  const t = useTranslations("strategiesPage");
  const metrics = [
    "returns",
    "sharpe",
    "max_drawdown",
    "win_rate",
    "subscription_count",
  ];
  const labels: Record<string, string> = {
    returns: t("metric.cumReturns"),
    sharpe: t("metric.sharpeRatio"),
    max_drawdown: t("metric.maxDrawdown"),
    win_rate: t("metric.winRate"),
    subscription_count: t("metric.subscriptionCount"),
  };

  const columns = useMemo<ColumnDef<{ metric: string }>[]>(
    () => [
      {
        key: "metric",
        header: t("compareMetricCol"),
        render: (row) => (
          <span className="text-xs text-muted-foreground">
            {labels[row.metric]}
          </span>
        ),
      },
      ...items.map((it) => ({
        key: it.listing.id,
        header: it.listing.name,
        align: "right" as const,
        render: (row: { metric: string }) => {
          const v = metricOf(it.perf_metrics, row.metric);
          const isPct =
            row.metric === "returns" ||
            row.metric === "max_drawdown" ||
            row.metric === "win_rate";
          const isReturns = row.metric === "returns";
          const isDrawdown = row.metric === "max_drawdown";
          return (
            <span
              className={cn(
                "font-mono text-xs tabular-nums",
                isReturns && (v >= 0 ? "text-success" : "text-danger"),
                isDrawdown && "text-danger",
              )}
            >
              {row.metric === "subscription_count"
                ? formatNumber(v, 0)
                : isPct
                  ? formatPercent(v * 100, 2, isReturns)
                  : v.toFixed(2)}
            </span>
          );
        },
      })),
    ],
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [items, t],
  );

  return (
    <DataTable
      columns={columns}
      rows={metrics.map((m) => ({ metric: m }))}
      rowKey={(row) => row.metric}
      hoverable={false}
    />
  );
}

/** 对比收益曲线。 */
function CompareChart({ items }: { items: CompareItem[] }) {
  const t = useTranslations("strategiesPage");
  // 取所有曲线中最长的长度作为 x 轴
  const maxLen = Math.max(...items.map((it) => it.curve?.length ?? 0), 0);
  if (maxLen === 0) {
    return (
      <div className="flex h-40 items-center justify-center text-sm text-muted-foreground">
        {t("compareChartEmpty")}
      </div>
    );
  }
  const labels = Array.from({ length: maxLen }, (_, i) => `T${i + 1}`);
  const series = items.map((it, i) => ({
    name: it.listing.name,
    data: Array.from({ length: maxLen }, (_, j) => {
      const p = it.curve?.[j];
      return p ? p.returns * 100 : null;
    }),
    color: ["hsl(var(--primary))", "#22c55e", "#f59e0b"][i % 3],
  }));
  return (
    <LineChart
      labels={labels}
      series={series}
      height={240}
      formatY={(v) => `${v.toFixed(1)}%`}
    />
  );
}
