"use client";

/**
 * 链上数据页(设计系统 v2 "Mission Control" 重写)。
 *
 * 功能保留(与旧版逐项对齐):
 * - 链上指标快照(按 snapshot_at 倒序,chain/symbol 过滤)
 * - 鲸鱼转账记录(按 timestamp 倒序,chain/symbol 过滤,tx 外链 etherscan)
 * - OnChainPoller 运行状态(running/last_run/error_count/last_scan) — KpiStrip
 * - 过滤器重置 + 手动刷新
 *
 * 数据来自 onchainApi:listSnapshots / listWhales / getStatus。
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslations } from "next-intl";
import {
  Waves,
  RefreshCw,
  Filter,
  Fish,
  Gauge,
  ExternalLink,
} from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

import {
  onchainApi,
  type OnChainSnapshotItem,
  type WhaleTransferItem,
  type OnChainPollerStatus,
} from "@/lib/api";
import { formatNumber, formatPrice, formatDateTime } from "@/lib/format";
import { cn } from "@/lib/utils";
import {
  PageShell,
  Section,
  KpiStrip,
  DataTable,
  LiveBadge,
  type ColumnDef,
} from "@/components/terminal";

/** chain → 颜色映射。 */
const CHAIN_COLORS: Record<string, string> = {
  bitcoin: "text-orange-500",
  ethereum: "text-blue-500",
  bsc: "text-yellow-500",
  solana: "text-purple-500",
  arbitrum: "text-sky-500",
  polygon: "text-purple-500",
};

function chainColor(chain: string): string {
  return CHAIN_COLORS[chain.toLowerCase()] ?? "text-foreground";
}

export default function OnchainPage() {
  const t = useTranslations("onchainPage");

  // 快照状态
  const [snapshots, setSnapshots] = useState<OnChainSnapshotItem[]>([]);
  const [snapLoading, setSnapLoading] = useState(true);
  const [snapError, setSnapError] = useState<string | null>(null);

  // 鲸鱼转账
  const [whales, setWhales] = useState<WhaleTransferItem[]>([]);
  const [whaleLoading, setWhaleLoading] = useState(true);
  const [whaleError, setWhaleError] = useState<string | null>(null);

  // Poller 状态
  const [status, setStatus] = useState<OnChainPollerStatus | null>(null);
  const [statusLoading, setStatusLoading] = useState(true);

  // 过滤条件
  const [chainFilter, setChainFilter] = useState<string>("");
  const [symbolFilter, setSymbolFilter] = useState<string>("");
  const [refreshing, setRefreshing] = useState(false);

  const loadSnapshots = useCallback(async () => {
    setSnapLoading(true);
    setSnapError(null);
    try {
      const data = await onchainApi.listSnapshots({
        chain: chainFilter || undefined,
        symbol: symbolFilter || undefined,
        limit: 50,
      });
      setSnapshots(data?.items ?? []);
    } catch (err) {
      setSnapError(err instanceof Error ? err.message : "加载链上快照失败");
    } finally {
      setSnapLoading(false);
    }
  }, [chainFilter, symbolFilter]);

  const loadWhales = useCallback(async () => {
    setWhaleLoading(true);
    setWhaleError(null);
    try {
      const data = await onchainApi.listWhales({
        chain: chainFilter || undefined,
        symbol: symbolFilter || undefined,
        limit: 50,
      });
      setWhales(data?.items ?? []);
    } catch (err) {
      setWhaleError(err instanceof Error ? err.message : "加载鲸鱼转账失败");
    } finally {
      setWhaleLoading(false);
    }
  }, [chainFilter, symbolFilter]);

  const loadStatus = useCallback(async () => {
    setStatusLoading(true);
    try {
      const data = await onchainApi.getStatus();
      setStatus(data);
    } catch {
      // 状态加载失败不阻塞主列表
    } finally {
      setStatusLoading(false);
    }
  }, []);

  useEffect(() => {
    Promise.allSettled([loadSnapshots(), loadWhales(), loadStatus()]);
  }, [loadSnapshots, loadWhales, loadStatus]);

  async function handleRefresh() {
    setRefreshing(true);
    await Promise.allSettled([loadSnapshots(), loadWhales(), loadStatus()]);
    setRefreshing(false);
  }

  function handleResetFilters() {
    setChainFilter("");
    setSymbolFilter("");
  }

  // Poller 状态字段提取(宽松承接)
  const pollerRunning = Boolean(
    status && (status.running === true || status.is_running === true),
  );
  const pollerLastRun = (status?.last_run ?? status?.last_run_at ?? null) as
    | string
    | null;
  const pollerErrorCount = Number(
    status?.error_count ?? status?.errors ?? 0,
  );
  const pollerLastSymbol = (status?.last_symbol ?? null) as string | null;
  const pollerLastChain = (status?.last_chain ?? null) as string | null;

  /** 链上快照列定义。 */
  const snapshotColumns = useMemo<ColumnDef<OnChainSnapshotItem>[]>(
    () => [
      {
        key: "chain",
        header: t("chain"),
        render: (s) => (
          <span className={cn("font-mono text-xs", chainColor(s.chain))}>
            {s.chain}
          </span>
        ),
      },
      {
        key: "symbol",
        header: t("symbol"),
        render: (s) => <span className="font-medium">{s.symbol}</span>,
      },
      {
        key: "gas",
        header: t("gasGwei"),
        align: "right",
        render: (s) =>
          s.gas_price_gwei != null
            ? formatNumber(s.gas_price_gwei, 2)
            : "—",
      },
      {
        key: "addr",
        header: t("activeAddr"),
        align: "right",
        hideOnMobile: true,
        render: (s) =>
          s.active_addresses != null
            ? formatNumber(s.active_addresses, 0)
            : "—",
      },
      {
        key: "whaleCount",
        header: t("whaleCount"),
        align: "right",
        hideOnMobile: true,
        render: (s) => formatNumber(s.whale_transfer_count, 0),
      },
      {
        key: "at",
        header: t("snapshotAt"),
        hideOnMobile: true,
        render: (s) => (
          <span className="text-xs text-muted-foreground">
            {formatDateTime(s.snapshot_at)}
          </span>
        ),
      },
    ],
    [t],
  );

  /** 鲸鱼转账列定义。 */
  const whaleColumns = useMemo<ColumnDef<WhaleTransferItem>[]>(
    () => [
      {
        key: "chain",
        header: t("chain"),
        render: (w) => (
          <span className={cn("font-mono text-xs", chainColor(w.chain))}>
            {w.chain}
          </span>
        ),
      },
      {
        key: "symbol",
        header: t("symbol"),
        render: (w) => <span className="font-medium">{w.symbol}</span>,
      },
      {
        key: "value",
        header: t("value"),
        align: "right",
        hideOnMobile: true,
        render: (w) => formatNumber(w.value, 4),
      },
      {
        key: "valueUsd",
        header: t("valueUsd"),
        align: "right",
        render: (w) => (
          <span
            className={cn(
              "font-mono",
              w.value_usd > 1_000_000 ? "text-success" : "",
            )}
          >
            ${formatPrice(w.value_usd, 0)}
          </span>
        ),
      },
      {
        key: "timestamp",
        header: t("timestamp"),
        hideOnMobile: true,
        render: (w) => (
          <span className="text-xs text-muted-foreground">
            {formatDateTime(w.timestamp)}
          </span>
        ),
      },
      {
        key: "txHash",
        header: t("txHash"),
        align: "right",
        render: (w) =>
          w.tx_hash ? (
            <a
              href={`https://etherscan.io/tx/${w.tx_hash}`}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex text-muted-foreground hover:text-primary"
              title={w.tx_hash}
            >
              <ExternalLink className="h-3 w-3" />
            </a>
          ) : null,
      },
    ],
    [t],
  );

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<Waves className="h-5 w-5" />}
      status={
        <LiveBadge
          state={pollerRunning ? "live" : "offline"}
          label={pollerRunning ? t("running") : t("no")}
        />
      }
      actions={
        <Button
          variant="outline"
          size="sm"
          onClick={handleRefresh}
          disabled={refreshing}
        >
          <RefreshCw className={cn("h-4 w-4", refreshing && "animate-spin")} />
          {t("refresh")}
        </Button>
      }
    >
      {/* Poller 状态 — 一体式 KPI 指标带 */}
      <KpiStrip
        items={[
          {
            label: t("running"),
            value: statusLoading ? "—" : pollerRunning ? t("yes") : t("no"),
            tone: pollerRunning ? "up" : "neutral",
            hint: pollerRunning ? t("running") : t("no"),
          },
          {
            label: t("lastRun"),
            value: pollerLastRun ? formatDateTime(pollerLastRun) : "—",
          },
          {
            label: t("errorCount"),
            value: formatNumber(pollerErrorCount, 0),
            tone: pollerErrorCount > 0 ? "down" : "up",
            hint: pollerErrorCount > 0 ? "存在错误" : "正常",
          },
          {
            label: t("lastScan"),
            value:
              pollerLastChain || pollerLastSymbol
                ? `${pollerLastChain ?? "-"} / ${pollerLastSymbol ?? "-"}`
                : "—",
          },
        ]}
      />

      {/* 过滤器 */}
      <Section
        title={t("filters")}
        subtitle={t("filtersDesc")}
        icon={<Filter className="h-4 w-4" />}
      >
        <div className="grid grid-cols-1 gap-3 lg:grid-cols-3">
          <div className="space-y-1">
            <label className="text-xs text-muted-foreground">{t("chain")}</label>
            <Input
              className="h-8"
              placeholder="bitcoin / ethereum / solana"
              value={chainFilter}
              onChange={(e) => setChainFilter(e.target.value)}
            />
          </div>
          <div className="space-y-1">
            <label className="text-xs text-muted-foreground">{t("symbol")}</label>
            <Input
              className="h-8"
              placeholder="BTC / ETH / SOL"
              value={symbolFilter}
              onChange={(e) => setSymbolFilter(e.target.value)}
            />
          </div>
          <div className="flex items-end">
            <Button
              variant="ghost"
              size="sm"
              className="h-8"
              onClick={handleResetFilters}
            >
              {t("resetFilters")}
            </Button>
          </div>
        </div>
      </Section>

      <div className="grid gap-4 sm:gap-6 lg:grid-cols-2">
        {/* 链上快照 */}
        <Section
          title={t("snapshots")}
          subtitle={t("snapshotsDesc")}
          icon={<Gauge className="h-4 w-4" />}
          padded={false}
          className="mb-0 sm:mb-0"
        >
          {snapError ? (
            <div className="flex items-center justify-between gap-2 p-4 text-sm text-danger">
              <span>{snapError}</span>
              <Button variant="outline" size="sm" onClick={loadSnapshots}>
                {t("retry")}
              </Button>
            </div>
          ) : (
            <DataTable
              columns={snapshotColumns}
              rows={snapshots}
              rowKey={(s) => s.id}
              loading={snapLoading}
              emptyTitle={t("snapshotsEmpty")}
              className="max-h-[480px] overflow-y-auto"
            />
          )}
        </Section>

        {/* 鲸鱼转账 */}
        <Section
          title={t("whaleTransfers")}
          subtitle={t("whaleTransfersDesc")}
          icon={<Fish className="h-4 w-4" />}
          padded={false}
          className="mb-0 sm:mb-0"
        >
          {whaleError ? (
            <div className="flex items-center justify-between gap-2 p-4 text-sm text-danger">
              <span>{whaleError}</span>
              <Button variant="outline" size="sm" onClick={loadWhales}>
                {t("retry")}
              </Button>
            </div>
          ) : (
            <DataTable
              columns={whaleColumns}
              rows={whales}
              rowKey={(w) => w.id}
              loading={whaleLoading}
              emptyTitle={t("whalesEmpty")}
              className="max-h-[480px] overflow-y-auto"
            />
          )}
        </Section>
      </div>
    </PageShell>
  );
}
