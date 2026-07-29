"use client";

/**
 * 账户余额总览页 — 设计系统 v2 "Mission Control" 重写版
 *
 * 结构:PageShell → KpiStrip(总估值/交易所/币种/主网估值)→
 *       Section 资产汇总(DataTable)→ Section 交易所明细(DataTable,扁平统一表)
 * 数据逻辑(balancesApi.getBalances + 15s 轮询 + refresh=true 强制刷新)与旧版一致。
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import {
  Wallet,
  RefreshCw,
  AlertCircle,
  Building2,
  Coins,
} from "lucide-react";

import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import {
  balancesApi,
  type BalancesResponse,
  type AssetTotalItem,
} from "@/lib/api";
import { toast } from "@/components/ui/toast";
import { formatNumber, formatPrice } from "@/lib/format";
import { cn } from "@/lib/utils";
import { useTranslations } from "next-intl";
import {
  PageShell,
  Section,
  KpiStrip,
  DataTable,
  EmptyState,
  LiveBadge,
  AnimatedNumber,
  type ColumnDef,
} from "@/components/terminal";

/** 扁平化的余额行(供交易所明细统一表使用)。 */
interface FlatBalanceRow {
  exchange: string;
  is_testnet: boolean;
  asset: string;
  account_type: string;
  free: number;
  used: number;
  total: number;
  price: number | null;
  usdt_value: number | null;
  /** 该交易所的 USDT 小计(仅每交易所首行显示)。 */
  exchange_subtotal: number | null;
  /** 该交易所是否拉取失败。 */
  exchange_error: string | null;
  /** 是否为该交易所分组的首行(交易所列仅首行显示名称)。 */
  is_group_first: boolean;
}

export default function BalancePage() {
  const t = useTranslations("balancePage");

  const [data, setData] = useState<BalancesResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  /** 首次加载标记:仅首次显示骨架屏,轮询静默刷新。 */
  const initialLoadedRef = useRef(false);

  const load = useCallback(
    async (force = false) => {
      if (force) setRefreshing(true);
      else if (!initialLoadedRef.current) setLoading(true);
      setError(null);
      try {
        const resp = await balancesApi.getBalances({ refresh: force });
        setData(resp);
        initialLoadedRef.current = true;
      } catch (err) {
        const msg = err instanceof Error ? err.message : t("loadFailed");
        setError(msg);
        if (force) toast.error(msg);
      } finally {
        setLoading(false);
        setRefreshing(false);
      }
    },
    [t],
  );

  useEffect(() => {
    load();
    const id = setInterval(() => load(false), 15000);
    return () => clearInterval(id);
  }, [load]);

  /** 扁平化交易所明细行:按 exchange 分组,每交易所首行带 subtotal。 */
  const flatRows = useMemo<FlatBalanceRow[]>(() => {
    if (!data?.exchanges) return [];
    const rows: FlatBalanceRow[] = [];
    for (const ex of data.exchanges) {
      const balances = ex.balances ?? [];
      if (balances.length === 0) {
        // 仍保留一行占位,显示交易所名 + 空状态/错误
        rows.push({
          exchange: ex.exchange,
          is_testnet: ex.is_testnet,
          asset: "—",
          account_type: "—",
          free: 0,
          used: 0,
          total: 0,
          price: null,
          usdt_value: null,
          exchange_subtotal: ex.total_usdt_value ?? 0,
          exchange_error: ex.error,
          is_group_first: true,
        });
        continue;
      }
      balances.forEach((b, i) => {
        rows.push({
          exchange: ex.exchange,
          is_testnet: ex.is_testnet,
          asset: b.asset,
          account_type: b.account_type,
          free: b.free,
          used: b.used,
          total: b.total,
          price: b.price,
          usdt_value: b.usdt_value,
          // 仅每交易所首行带 subtotal,其余行 null(不重复显示)
          exchange_subtotal: i === 0 ? (ex.total_usdt_value ?? 0) : null,
          exchange_error: i === 0 ? ex.error : null,
          is_group_first: i === 0,
        });
      });
    }
    return rows;
  }, [data]);

  /** 主网 / 测试网估值拆分。 */
  const valueSplit = useMemo(() => {
    if (!data?.exchanges) return { mainnet: 0, testnet: 0 };
    let mainnet = 0;
    let testnet = 0;
    for (const ex of data.exchanges) {
      const v = ex.total_usdt_value ?? 0;
      if (ex.is_testnet) testnet += v;
      else mainnet += v;
    }
    return { mainnet, testnet };
  }, [data]);

  const totalValue = data?.total_usdt_value ?? 0;
  const exchangeCount = data?.exchanges?.filter((e) => !e.error).length ?? 0;
  const assetCount = data?.assets?.length ?? 0;

  /** 资产汇总表列。 */
  const assetColumns = useMemo<ColumnDef<AssetTotalItem>[]>(
    () => [
      {
        key: "asset",
        header: t("asset"),
        render: (a) => (
          <span className="font-mono text-xs font-medium">{a.asset}</span>
        ),
      },
      {
        key: "total",
        header: t("total"),
        align: "right",
        render: (a) => formatNumber(a.total_amount, 6),
      },
      {
        key: "free",
        header: t("free"),
        align: "right",
        render: (a) => (
          <span className="text-success">{formatNumber(a.total_free, 6)}</span>
        ),
      },
      {
        key: "used",
        header: t("used"),
        align: "right",
        hideOnMobile: true,
        render: (a) => (
          <span className="text-warning">{formatNumber(a.total_used, 6)}</span>
        ),
      },
      {
        key: "price",
        header: t("price"),
        align: "right",
        hideOnMobile: true,
        render: (a) =>
          a.price != null ? (
            formatPrice(a.price)
          ) : (
            <span className="text-muted-foreground">{t("noPrice")}</span>
          ),
      },
      {
        key: "usdtValue",
        header: t("usdtValue"),
        align: "right",
        render: (a) =>
          a.usdt_value != null ? (
            <span className="font-medium">${formatNumber(a.usdt_value, 2)}</span>
          ) : (
            <span className="text-muted-foreground">{t("noPrice")}</span>
          ),
      },
      {
        key: "exchangeCount",
        header: t("exchangeCount"),
        align: "right",
        hideOnMobile: true,
        render: (a) => (
          <Badge variant="outline" className="font-normal text-[11px]">
            {a.exchange_count}
          </Badge>
        ),
      },
    ],
    [t],
  );

  /** 交易所明细表列(扁平统一表,交易所列仅每所首行显示名称)。 */
  const exchangeColumns = useMemo<ColumnDef<FlatBalanceRow>[]>(
    () => [
      {
        key: "exchange",
        header: t("exchange"),
        render: (row) => {
          if (!row.is_group_first) return <span className="text-muted-foreground/30">·</span>;
          return (
            <div className="flex flex-col gap-0.5">
              <div className="flex items-center gap-1.5">
                <span className="font-mono text-xs font-medium">{row.exchange}</span>
                <Badge
                  variant="outline"
                  className={cn(
                    "shrink-0 text-[11px]",
                    row.is_testnet ? "text-warning" : "text-success",
                  )}
                >
                  {row.is_testnet ? t("testnet") : t("mainnet")}
                </Badge>
              </div>
              {row.exchange_error ? (
                <span className="text-[11px] text-danger">
                  {t("exchangeError")}: {row.exchange_error}
                </span>
              ) : (
                row.exchange_subtotal != null && (
                  <span className="text-[11px] text-muted-foreground">
                    {t("exchangeTotal")}: ${formatNumber(row.exchange_subtotal, 2)}
                  </span>
                )
              )}
            </div>
          );
        },
      },
      {
        key: "accountType",
        header: t("accountType"),
        hideOnMobile: true,
        render: (row) => (
          <Badge variant="outline" className="text-[11px] font-normal">
            {row.account_type === "spot"
              ? t("spot")
              : row.account_type === "futures"
                ? t("futures")
                : row.account_type}
          </Badge>
        ),
      },
      {
        key: "asset",
        header: t("asset"),
        render: (row) => (
          <span className="font-mono text-xs font-medium">{row.asset}</span>
        ),
      },
      {
        key: "total",
        header: t("total"),
        align: "right",
        render: (row) => formatNumber(row.total, 6),
      },
      {
        key: "free",
        header: t("free"),
        align: "right",
        render: (row) => (
          <span className="text-success">{formatNumber(row.free, 6)}</span>
        ),
      },
      {
        key: "used",
        header: t("used"),
        align: "right",
        hideOnMobile: true,
        render: (row) => (
          <span className="text-warning">{formatNumber(row.used, 6)}</span>
        ),
      },
      {
        key: "price",
        header: t("price"),
        align: "right",
        hideOnMobile: true,
        render: (row) =>
          row.price != null ? (
            formatPrice(row.price)
          ) : (
            <span className="text-muted-foreground">{t("noPrice")}</span>
          ),
      },
      {
        key: "usdtValue",
        header: t("usdtValue"),
        align: "right",
        render: (row) =>
          row.usdt_value != null ? (
            <span className="font-medium">${formatNumber(row.usdt_value, 2)}</span>
          ) : (
            <span className="text-muted-foreground">{t("noPrice")}</span>
          ),
      },
    ],
    [t],
  );

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<Wallet className="h-5 w-5" />}
      status={
        data ? (
          <LiveBadge
            state={data.cached ? "connecting" : "live"}
            label={data.cached ? t("live") : "LIVE"}
          />
        ) : undefined
      }
      actions={
        <Button
          variant="outline"
          size="sm"
          onClick={() => load(true)}
          disabled={refreshing || loading}
        >
          <RefreshCw className={cn("h-4 w-4", refreshing && "animate-spin")} />
          {t("forceRefresh")}
        </Button>
      }
    >
      {error && (
        <div className="mb-4 flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger sm:mb-6">
          <AlertCircle className="h-4 w-4 shrink-0" />
          {error}
        </div>
      )}

      {loading && !data ? (
        <div className="space-y-4">
          <div className="skeleton-shimmer h-[74px] rounded-lg" />
          <div className="skeleton-shimmer h-64 rounded-lg" />
        </div>
      ) : !loading && !error && assetCount === 0 && flatRows.length === 0 ? (
        <Section variant="panel" padded={false}>
          <EmptyState
            icon={<Wallet className="h-5 w-5" />}
            title={t("empty")}
            description={t("emptyHint")}
            action={
              <Button asChild size="sm" variant="outline">
                <Link href="/api-keys">{t("goApiKeys")}</Link>
              </Button>
            }
          />
        </Section>
      ) : (
        <>
          {/* 一体式 KPI 指标带(替代散装 MetricCard 网格) */}
          <KpiStrip
            items={[
              {
                label: t("totalValue"),
                value: (
                  <AnimatedNumber
                    value={totalValue}
                    format={(v) => `$${formatNumber(v, 2)}`}
                  />
                ),
                hint: t("totalValueDesc"),
              },
              {
                label: t("exchangeCount"),
                value: (
                  <span className="inline-flex items-center gap-1.5">
                    <Building2 className="h-4 w-4 text-muted-foreground" />
                    {exchangeCount}
                  </span>
                ),
                hint: t("exchangeCountDesc"),
              },
              {
                label: t("assetCount"),
                value: (
                  <span className="inline-flex items-center gap-1.5">
                    <Coins className="h-4 w-4 text-muted-foreground" />
                    {assetCount}
                  </span>
                ),
                hint: t("assetCountDesc"),
              },
              {
                label: t("mainnetValue"),
                value: `$${formatNumber(valueSplit.mainnet, 2)}`,
                hint: `${t("testnet")} $${formatNumber(valueSplit.testnet, 2)}`,
              },
            ]}
          />

          {/* 资产汇总表 */}
          <Section
            title={t("assetsTitle")}
            subtitle={t("assetsDesc")}
            icon={<Coins className="h-4 w-4" />}
            padded={false}
            actions={
              <Badge variant="outline" className="shrink-0 text-[11px]">
                {assetCount} {t("asset")}
              </Badge>
            }
          >
            <DataTable
              columns={assetColumns}
              rows={data?.assets ?? []}
              rowKey={(a) => a.asset}
              loading={loading}
              emptyTitle={t("empty")}
            />
          </Section>

          {/* 交易所明细表(扁平统一表,禁 per-exchange 卡片堆叠) */}
          <Section
            title={t("exchangesTitle")}
            subtitle={t("exchangesDesc")}
            icon={<Building2 className="h-4 w-4" />}
            padded={false}
            actions={
              <Badge variant="outline" className="shrink-0 text-[11px]">
                {data?.exchanges?.length ?? 0} {t("exchange")}
              </Badge>
            }
          >
            <DataTable
              columns={exchangeColumns}
              rows={flatRows}
              rowKey={(row, idx) =>
                `${row.exchange}-${row.is_testnet}-${row.asset}-${row.account_type}-${idx}`
              }
              loading={loading}
              emptyTitle={t("empty")}
            />
          </Section>
        </>
      )}
    </PageShell>
  );
}
