"use client";

/**
 * 热力图汇总页(设计系统 v2 "Mission Control" 重写)。
 *
 * 功能保留(与旧版逐项对齐):
 * - 4 个标签切换(1×4 紧凑):交易热力图 / 策略热力图 / 记忆热力图 / 市场热力图
 * - 前 3 个标签支持时间范围选择器(7/30/90 天)
 * - 市场热力图:REST 快照 + market WS 频道实时更新(对象/字符串双兼容原样保留)
 * - WS 实时状态徽标(LIVE / STATIC,5s 无推送自动降级)
 * - 手动刷新 + 错误提示
 */

import { useCallback, useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  Grid3x3,
  Loader2,
  RefreshCw,
  CandlestickChart,
  Trophy,
  Brain,
  LayoutGrid,
} from "lucide-react";

import { TradingHeatmap } from "@/components/heatmap/TradingHeatmap";
import { StrategyHeatmap } from "@/components/heatmap/StrategyHeatmap";
import { MemoryHeatmap } from "@/components/heatmap/MemoryHeatmap";
import { MarketHeatmap } from "@/components/heatmap/MarketHeatmap";
import { Button } from "@/components/ui/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  heatmapApi,
  type MarketHeatmapItem,
  type MemoryHeatmapRow,
  type StrategyHeatmapRow,
  type TradingHeatmapRow,
} from "@/lib/api";
import { getWSClient, type WSMessage } from "@/lib/ws";
import { cn } from "@/lib/utils";
import { PageShell, Section, LiveBadge } from "@/components/terminal";

type TabKey = "trading" | "strategy" | "memory" | "market";

const TAB_META: Record<
  TabKey,
  { label: string; title: string; desc: string; icon: typeof Grid3x3 }
> = {
  trading: {
    label: "交易",
    title: "交易盈亏热力图",
    desc: "品种 × 时间段 的盈亏矩阵,绿盈红亏,深浅表示幅度",
    icon: CandlestickChart,
  },
  strategy: {
    label: "策略",
    title: "策略胜率热力图",
    desc: "策略 × 品种 的胜率矩阵,蓝低绿高渐变",
    icon: Trophy,
  },
  memory: {
    label: "记忆",
    title: "决策复盘热力图",
    desc: "时间 × 品种 的决策评级矩阵,Buy / Overweight / Hold / Underweight / Sell",
    icon: Brain,
  },
  market: {
    label: "市场",
    title: "市场涨跌热力图",
    desc: "品种方块网格,绿涨红跌,按成交量降序排列",
    icon: LayoutGrid,
  },
};

const DAY_OPTIONS = [
  { value: "7", label: "近 7 天" },
  { value: "30", label: "近 30 天" },
  { value: "90", label: "近 90 天" },
];

/** 热力图汇总页。 */
export default function HeatmapPage() {
  const [tab, setTab] = useState<TabKey>("trading");
  const [days, setDays] = useState(7);

  const [trading, setTrading] = useState<TradingHeatmapRow[]>([]);
  const [strategy, setStrategy] = useState<StrategyHeatmapRow[]>([]);
  const [memory, setMemory] = useState<MemoryHeatmapRow[]>([]);
  const [market, setMarket] = useState<MarketHeatmapItem[]>([]);

  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // 市场热力图 Tab WS 实时状态
  const [wsLive, setWsLive] = useState(false);
  const wsTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      if (tab === "trading") {
        setTrading(await heatmapApi.getTradingHeatmap(days));
      } else if (tab === "strategy") {
        setStrategy(await heatmapApi.getStrategyHeatmap(days));
      } else if (tab === "memory") {
        setMemory(await heatmapApi.getMemoryHeatmap(days));
      } else {
        setMarket(await heatmapApi.getMarketHeatmap());
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : "数据加载失败";
      setError(msg);
    } finally {
      setLoading(false);
    }
  }, [tab, days]);

  useEffect(() => {
    void load();
  }, [load]);

  // 市场热力图 Tab 订阅 market.* WS 频道
  useEffect(() => {
    if (tab !== "market") return;
    const ws = getWSClient();
    let cancelled = false;

    function applyTickerFeed(rawData: unknown) {
      if (cancelled) return;
      // solo-20260728-001:后端 WS 转发已统一为解析后对象(原为原始 JSON 字符串),
      // 此处兼容两种形态:对象直接用,字符串则 JSON.parse。
      let feed: {
        symbol?: string;
        last?: number;
        bid?: number;
        ask?: number;
        volume?: number;
        percentage?: number;
        timestamp?: number;
      };
      try {
        feed =
          typeof rawData === "string"
            ? JSON.parse(rawData)
            : (rawData as typeof feed);
      } catch {
        return;
      }
      if (!feed || !feed.symbol || feed.last == null || feed.last <= 0) return;
      setWsLive(true);
      if (wsTimerRef.current) clearTimeout(wsTimerRef.current);
      wsTimerRef.current = setTimeout(() => setWsLive(false), 5000);
      const newPrice: number = feed.last;
      setMarket((prev) => {
        const idx = prev.findIndex((m) => m.symbol === feed.symbol);
        if (idx < 0) return prev;
        const old = prev[idx];
        if (Math.abs(newPrice - old.price) < 0.00000001) {
          return prev;
        }
        const updated = [...prev];
        const newChangePct =
          feed.percentage != null
            ? feed.percentage
            : old.price > 0
              ? ((newPrice - old.price) / old.price) * 100 + old.change_pct
              : old.change_pct;
        updated[idx] = {
          ...old,
          price: newPrice,
          change_pct: newChangePct,
          volume: feed.volume ?? old.volume,
        };
        return updated;
      });
    }

    const unsub = ws.subscribe("market", (msg: WSMessage) => {
      applyTickerFeed(msg.data);
    });

    return () => {
      cancelled = true;
      unsub();
      if (wsTimerRef.current) clearTimeout(wsTimerRef.current);
      setWsLive(false);
    };
  }, [tab]);

  const showDaySelector = tab !== "market";

  return (
    <PageShell
      title="热力图"
      description="交易盈亏 / 策略胜率 / 决策复盘 / 市场涨跌 多维热力图"
      icon={<Grid3x3 className="h-5 w-5" />}
      status={
        tab === "market" ? (
          <span title={wsLive ? "WebSocket 实时推送中" : "WS 未连接,数据为静态快照"}>
            <LiveBadge
              state={wsLive ? "live" : "offline"}
              label={wsLive ? "LIVE" : "STATIC"}
            />
          </span>
        ) : undefined
      }
      actions={
        <Button variant="outline" size="sm" onClick={load} disabled={loading}>
          <RefreshCw className={cn("h-4 w-4", loading && "animate-spin")} />
          刷新
        </Button>
      }
    >
      <Tabs value={tab} onValueChange={(v) => setTab(v as TabKey)}>
        <div className="mb-4 flex flex-col gap-3 sm:mb-6 sm:flex-row sm:items-center sm:justify-between">
          {/* 4-tab 1×4 紧凑布局(移动端竖排图标+文字,桌面端水平) */}
          <TabsList className="grid h-auto w-full grid-cols-4 gap-1 p-1 sm:inline-flex sm:h-10 sm:w-auto">
            {(Object.keys(TAB_META) as TabKey[]).map((k) => {
              const Meta = TAB_META[k];
              const Icon = Meta.icon;
              return (
                <TabsTrigger
                  key={k}
                  value={k}
                  className="flex-col gap-0.5 px-0.5 py-1 text-[10px] sm:flex-row sm:flex-none sm:gap-1 sm:px-3 sm:text-xs"
                >
                  <Icon className="h-3 w-3 shrink-0" />
                  <span className="truncate">{Meta.label}</span>
                </TabsTrigger>
              );
            })}
          </TabsList>
          {showDaySelector && (
            <div className="flex items-center gap-2">
              <label className="text-xs text-muted-foreground">时间范围</label>
              <Select
                value={String(days)}
                onValueChange={(v) => setDays(Number(v))}
              >
                <SelectTrigger className="h-9 w-[120px]">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {DAY_OPTIONS.map((d) => (
                    <SelectItem key={d.value} value={d.value}>
                      {d.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          )}
        </div>

        {error && (
          <div className="mb-4 flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger">
            <AlertCircle className="h-4 w-4 shrink-0" />
            {error}
          </div>
        )}

        {(Object.keys(TAB_META) as TabKey[]).map((k) => {
          const meta = TAB_META[k];
          const MetaIcon = meta.icon;
          return (
            <TabsContent key={k} value={k}>
              <Section
                title={meta.title}
                subtitle={meta.desc}
                icon={<MetaIcon className="h-4 w-4" />}
              >
                {loading ? (
                  <div className="flex h-64 items-center justify-center">
                    <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
                  </div>
                ) : k === "trading" ? (
                  <TradingHeatmap data={trading} />
                ) : k === "strategy" ? (
                  <StrategyHeatmap data={strategy} />
                ) : k === "memory" ? (
                  <MemoryHeatmap data={memory} />
                ) : (
                  <MarketHeatmap data={market} />
                )}
              </Section>
            </TabsContent>
          );
        })}
      </Tabs>
    </PageShell>
  );
}
