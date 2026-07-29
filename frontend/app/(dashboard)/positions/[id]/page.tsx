"use client";

/**
 * 持仓详情页 — 设计系统 v2 "Mission Control" 重写版
 *
 * 结构:PageShell → KpiStrip(盈亏/名义/现价)→ Section 基础信息(定义列表)→ Section 止盈止损保护
 * 数据逻辑(positionsApi.getAll 匹配 position_id + protectionApi.get/update + 15s 轮询)与旧版一致。
 */

import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useTranslations } from "next-intl";
import {
  ChevronLeft,
  RefreshCw,
  AlertCircle,
  Save,
  ShieldCheck,
  Wallet,
  TrendingUp,
  TrendingDown,
  Bot,
  Loader2,
} from "lucide-react";

import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  positionsApi,
  protectionApi,
  type AggregatedPositionItem,
  type PositionProtection,
} from "@/lib/api";
import { toast } from "@/components/ui/toast";
import {
  formatNumber,
  formatPnL,
  formatPercent,
  formatPrice,
} from "@/lib/format";
import { cn } from "@/lib/utils";
import {
  PageShell,
  Section,
  KpiStrip,
  EmptyState,
  Price,
  AnimatedNumber,
} from "@/components/terminal";

/* ----------------------------- 页面 ----------------------------- */

export default function PositionDetailPage() {
  const params = useParams<{ id: string }>();
  const positionId = params?.id ?? "";
  const t = useTranslations("positionDetailPage");
  const tc = useTranslations("common");

  const [position, setPosition] = useState<AggregatedPositionItem | null>(null);
  const [protection, setProtection] = useState<PositionProtection | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // SL/TP 编辑表单
  const [slInput, setSlInput] = useState("");
  const [tpInput, setTpInput] = useState("");
  const [saving, setSaving] = useState(false);

  /** 首次加载标记:仅首次显示骨架屏,15s 轮询静默刷新。 */
  const initialLoadedRef = useRef(false);

  const load = useCallback(async () => {
    if (!positionId) return;
    if (!initialLoadedRef.current) setLoading(true);
    setError(null);
    try {
      // 并行拉取聚合持仓(找到 position_id 匹配的条目)+ 保护状态
      const [pR, prR] = await Promise.allSettled([
        positionsApi.getAll({ refresh: true }),
        protectionApi.get(positionId),
      ]);
      if (pR.status === "fulfilled") {
        const all = pR.value?.positions ?? [];
        const found = all.find((x) => x.position_id === positionId);
        if (!found) {
          // 后端可能未在聚合响应中下发,但保护端点仍可访问
          setError(t("notFound"));
        } else {
          setPosition(found);
        }
      } else {
        setError(pR.reason?.message ?? t("loadFailed"));
      }
      if (prR.status === "fulfilled") {
        setProtection(prR.value);
        setSlInput(prR.value.stop_loss?.toString() ?? "");
        setTpInput(prR.value.take_profit?.toString() ?? "");
      }
      initialLoadedRef.current = true;
    } finally {
      setLoading(false);
    }
  }, [positionId, t]);

  useEffect(() => {
    load();
    const timer = setInterval(load, 15000); // 15s 自动刷新
    return () => clearInterval(timer);
  }, [load]);

  async function handleSaveProtection() {
    setSaving(true);
    try {
      const payload: { stop_loss?: number | null; take_profit?: number | null } = {};
      if (slInput.trim() !== "") payload.stop_loss = Number(slInput);
      else payload.stop_loss = null;
      if (tpInput.trim() !== "") payload.take_profit = Number(tpInput);
      else payload.take_profit = null;
      const updated = await protectionApi.update(positionId, payload);
      setProtection(updated);
      setSlInput(updated.stop_loss?.toString() ?? "");
      setTpInput(updated.take_profit?.toString() ?? "");
      toast.success(t("protectionUpdated"));
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("updateFailed"));
    } finally {
      setSaving(false);
    }
  }

  const pnlPct = useMemo(() => {
    if (!position) return null;
    const entry = Number(position.entry_price ?? 0);
    const cur = Number(position.current_price ?? 0);
    if (!entry || !cur) return null;
    const dir = position.side === "short" || position.side === "sell" ? -1 : 1;
    return ((cur - entry) / entry) * 100 * dir;
  }, [position]);

  // 保护面板描述(模式 + 挂单 ID)
  const protectionDesc = useMemo(() => {
    if (!protection) return t("noProtection");
    const parts: string[] = [];
    parts.push(
      protection.protection_mode
        ? t("currentMode", { mode: protection.protection_mode })
        : t("noProtection"),
    );
    if (protection.sl_order_id)
      parts.push(t("slOrder", { id: protection.sl_order_id.slice(0, 12) }));
    if (protection.tp_order_id)
      parts.push(t("tpOrder", { id: protection.tp_order_id.slice(0, 12) }));
    return parts.join(" · ");
  }, [protection, t]);

  const isShort =
    (position?.side ?? "").toLowerCase() === "short" ||
    (position?.side ?? "").toLowerCase() === "sell";

  /** 基础信息定义列表项。 */
  const infoItems = useMemo(() => {
    if (!position) return [];
    const items: Array<{ key: string; label: string; node: ReactNode }> = [
      {
        key: "exchange",
        label: t("exchange"),
        node: (
          <span className="flex items-center gap-1.5">
            {position.exchange}
            {position.is_testnet && (
              <Badge variant="warning" className="text-[10px]">
                {t("testnetBadge")}
              </Badge>
            )}
          </span>
        ),
      },
      {
        key: "symbol",
        label: t("symbol"),
        node: <span className="font-mono">{position.symbol}</span>,
      },
      {
        key: "side",
        label: t("side"),
        node: (
          <Badge variant={isShort ? "danger" : "success"} className="font-normal">
            {position.side}
          </Badge>
        ),
      },
      {
        key: "amount",
        label: t("amount"),
        node: <span className="font-mono tabular-nums">{formatNumber(Math.abs(Number(position.amount)), 6)}</span>,
      },
      {
        key: "entry",
        label: t("entryPrice"),
        node: <span className="font-mono tabular-nums">{position.entry_price ? formatPrice(Number(position.entry_price)) : "—"}</span>,
      },
      {
        key: "current",
        label: t("currentPrice"),
        node: <Price value={position.current_price ? Number(position.current_price) : null} format={formatPrice} arrow={false} tone="neutral" />,
      },
    ];
    if (position.leverage > 1) {
      items.push({
        key: "leverage",
        label: t("leverage"),
        node: <span className="font-mono tabular-nums">{position.leverage}x</span>,
      });
    }
    if (position.liquidation_price != null) {
      items.push({
        key: "liq",
        label: t("liquidationPrice"),
        node: <span className="font-mono tabular-nums text-danger">{formatPrice(Number(position.liquidation_price))}</span>,
      });
    }
    if (position.margin != null) {
      items.push({
        key: "margin",
        label: t("margin"),
        node: <span className="font-mono tabular-nums">${formatNumber(Number(position.margin), 2)}</span>,
      });
    }
    if (position.trader_id) {
      items.push({
        key: "trader",
        label: t("relatedTrader"),
        node: (
          <Button variant="link" size="sm" asChild className="h-auto p-0 font-mono text-xs">
            <Link href={`/traders/${position.trader_id}`}>
              <Bot className="h-3 w-3" />
              {position.trader_id.slice(0, 8)}…
            </Link>
          </Button>
        ),
      });
    }
    return items;
  }, [position, isShort, t]);

  if (loading) {
    return (
      <PageShell title={t("title")} icon={<Wallet className="h-5 w-5" />}>
        <div className="space-y-4">
          <div className="skeleton-shimmer h-[74px] rounded-lg" />
          <div className="skeleton-shimmer h-48 rounded-lg" />
          <div className="skeleton-shimmer h-40 rounded-lg" />
        </div>
      </PageShell>
    );
  }

  return (
    <PageShell
      title={position ? t("titleWithSymbol", { symbol: position.symbol }) : t("title")}
      description={
        position
          ? t("description", {
              exchange: position.exchange,
              testnet: position.is_testnet ? ` · ${t("testnetBadge")}` : "",
              side: position.side,
            })
          : t("loading")
      }
      icon={<Wallet className="h-5 w-5" />}
      actions={
        <>
          <Button variant="outline" size="sm" onClick={load} disabled={loading}>
            <RefreshCw className={cn("h-4 w-4", loading && "animate-spin")} />
            {tc("refresh")}
          </Button>
          <Button variant="outline" size="sm" asChild>
            <Link href="/positions">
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
        </div>
      )}

      {position ? (
        <>
          {/* 盈亏指标带(核心数据一体呈现) */}
          <KpiStrip
            items={[
              {
                label: t("unrealizedPnl"),
                value: (
                  <AnimatedNumber value={Number(position.unrealized_pnl)} format={(v) => formatPnL(v)} />
                ),
                hint: pnlPct != null ? formatPercent(pnlPct, 2, true) : undefined,
                tone: Number(position.unrealized_pnl) >= 0 ? "up" : "down",
              },
              {
                label: t("realizedPnl"),
                value: (
                  <AnimatedNumber value={Number(position.realized_pnl)} format={(v) => formatPnL(v)} />
                ),
                tone: Number(position.realized_pnl) >= 0 ? "up" : "down",
              },
              {
                label: t("notionalValue"),
                value: `$${formatNumber(
                  Math.abs(Number(position.amount)) *
                    Number(position.current_price ?? position.entry_price ?? 0),
                  2,
                )}`,
              },
              {
                label: t("currentPrice"),
                value: (
                  <Price
                    value={position.current_price ? Number(position.current_price) : null}
                    format={formatPrice}
                    arrow={false}
                    tone="neutral"
                  />
                ),
              },
            ]}
          />

          {/* 基础信息(定义列表网格,非卡片堆叠) */}
          <Section title={t("basicTitle")} subtitle={t("basicDesc")} icon={<Wallet className="h-4 w-4" />}>
            <dl className="grid grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-3 lg:grid-cols-4">
              {infoItems.map((item) => (
                <div key={item.key} className="min-w-0">
                  <dt className="text-xs text-muted-foreground">{item.label}</dt>
                  <dd className="mt-1 truncate text-sm text-foreground">{item.node}</dd>
                </div>
              ))}
            </dl>
          </Section>

          {/* 止盈止损保护 */}
          <Section
            title={t("protectionTitle")}
            subtitle={protectionDesc}
            icon={<ShieldCheck className="h-4 w-4" />}
          >
            <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
              <div className="space-y-1.5">
                <Label className="flex items-center gap-1 text-danger">
                  <TrendingDown className="h-3 w-3" />
                  {t("stopLossLabel")}
                </Label>
                <Input
                  type="number"
                  step="any"
                  placeholder={t("stopLossPlaceholder")}
                  value={slInput}
                  onChange={(e) => setSlInput(e.target.value)}
                />
                <p className="text-[11px] text-muted-foreground">{t("stopLossHint")}</p>
              </div>
              <div className="space-y-1.5">
                <Label className="flex items-center gap-1 text-success">
                  <TrendingUp className="h-3 w-3" />
                  {t("takeProfitLabel")}
                </Label>
                <Input
                  type="number"
                  step="any"
                  placeholder={t("takeProfitPlaceholder")}
                  value={tpInput}
                  onChange={(e) => setTpInput(e.target.value)}
                />
                <p className="text-[11px] text-muted-foreground">{t("takeProfitHint")}</p>
              </div>
            </div>
            <div className="mt-4 flex flex-wrap items-center gap-2">
              <Button size="sm" onClick={handleSaveProtection} disabled={saving}>
                {saving ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Save className="h-3.5 w-3.5" />
                )}
                {t("saveProtection")}
              </Button>
              <span className="text-[11px] text-muted-foreground">{t("saveNotice")}</span>
            </div>
          </Section>
        </>
      ) : (
        <Section variant="panel" padded={false}>
          <EmptyState
            icon={<AlertCircle className="h-5 w-5" />}
            title={t("emptyTitle")}
            description={t("emptyDesc")}
            action={
              <Button variant="outline" size="sm" asChild>
                <Link href="/positions">
                  <ChevronLeft className="h-4 w-4" />
                  {t("backToList")}
                </Link>
              </Button>
            }
          />
        </Section>
      )}
    </PageShell>
  );
}
