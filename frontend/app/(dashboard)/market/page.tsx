"use client";

/**
 * 行情看板(设计系统 v2 "Mission Control" 重写)。
 *
 * 功能保留(与旧版逐项对齐):
 * - 交易所 / 交易对 / 周期 三联选择器(动态加载交易所 + 交易对列表)
 * - 最新价实时跳动(WS 推送 + price flash)
 * - K 线图(REST 历史快照 + WS 增量)
 * - 盘口(OrderBook)+ 成交流水(TradesFeed)
 * - WS 连接状态指示(LiveBadge)+ 加载/错误/空态提示
 *
 * 结构:PageShell → KpiStrip(最新价/K线数/档位数/成交笔数)→ K线+盘口 → 成交流水
 */

import { useEffect, useMemo, useRef, useState } from "react";
import {
  CandlestickChart,
  type Candle,
  type CandlestickChartHandle,
} from "@/components/charts/candlestick-chart";
import { OrderBook, type PriceLevel } from "@/components/market/order-book";
import { TradesFeed, type Trade } from "@/components/market/trades-feed";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  getWSClient,
  WS_URL,
  marketChannel,
  type WSStatus,
  type WSMessage,
} from "@/lib/ws";
import { cn } from "@/lib/utils";
import {
  Activity,
  WifiOff,
  Loader2,
  CandlestickChart as CandleIcon,
  BookOpen,
  Zap,
} from "lucide-react";
import { instrumentsApi, pluginsApi } from "@/lib/api";
import {
  PageShell,
  Section,
  KpiStrip,
  LiveBadge,
  Price,
} from "@/components/terminal";

// 默认交易对(用户选择交易所后,若未加载到交易对列表则用默认)
const DEFAULT_SYMBOLS = ["BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT", "XRP/USDT"];
const TIMEFRAMES = ["1m", "5m", "15m", "1h", "4h", "1d"];

// 交易所显示名映射(后端 exchange_id → 前端展示)
const EXCHANGE_LABEL: Record<string, string> = {
  binance: "Binance",
  okx: "OKX",
  bybit: "Bybit",
  gate: "Gate",
  bitget: "Bitget",
  deribit: "Deribit",
  kraken: "Kraken",
  kucoin: "KuCoin",
  hyperliquid: "Hyperliquid",
  bitmex: "BitMEX",
  mexc: "MEXC",
  htx: "HTX",
  coinbase: "Coinbase",
};

function normalizeOrderBook(data: unknown): {
  bids: PriceLevel[];
  asks: PriceLevel[];
} {
  const empty = { bids: [], asks: [] };
  if (!data || typeof data !== "object") return empty;
  const d = data as Record<string, unknown>;
  const toLevels = (v: unknown): PriceLevel[] => {
    if (!Array.isArray(v)) return [];
    return v
      .map((item) => {
        if (Array.isArray(item)) {
          return { price: Number(item[0]), amount: Number(item[1]) };
        }
        if (item && typeof item === "object") {
          const o = item as Record<string, unknown>;
          return {
            price: Number(o.price ?? o.p),
            amount: Number(o.amount ?? o.a ?? o.size),
          };
        }
        return null;
      })
      .filter(
        (x): x is PriceLevel =>
          !!x && !Number.isNaN(x.price) && !Number.isNaN(x.amount),
      );
  };
  return {
    bids: toLevels(d.bids ?? d.b),
    asks: toLevels(d.asks ?? d.a),
  };
}

/**
 * 将后端 KlineItem(ISO 字符串)转换为前端 Candle(秒级时间戳)。
 */
function klineItemToCandle(item: {
  open_time: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}): Candle {
  // solo-20260728-001 缺口修复:后端 open_time 为 DateTime(timezone=True),
  // 序列化已带 "+00:00" 时区;旧实现再拼 "Z" → "…+00:00Z" 非法日期 → NaN,
  // 被下游 c.time > 0 全量过滤,行情看板永远"等待行情数据"。与 trading 页对齐直解析。
  const t = Math.floor(new Date(item.open_time).getTime() / 1000);
  return {
    time: t,
    open: item.open,
    high: item.high,
    low: item.low,
    close: item.close,
    volume: item.volume,
  };
}

export default function MarketPage() {
  const [exchange, setExchange] = useState("binance");
  const [symbol, setSymbol] = useState("BTC/USDT");
  const [timeframe, setTimeframe] = useState("5m");

  const [exchanges, setExchanges] = useState<string[]>([
    "binance",
    "okx",
    "bybit",
  ]);
  const [symbols, setSymbols] = useState<string[]>(DEFAULT_SYMBOLS);

  const [candles, setCandles] = useState<Candle[]>([]);
  const [bids, setBids] = useState<PriceLevel[]>([]);
  const [asks, setAsks] = useState<PriceLevel[]>([]);
  const [trades, setTrades] = useState<Trade[]>([]);
  const [lastPrice, setLastPrice] = useState<number | null>(null);
  const [wsStatus, setWsStatus] = useState<WSStatus>("idle");
  const [loadingHistory, setLoadingHistory] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);

  const chartRef = useRef<CandlestickChartHandle>(null);
  const candlesRef = useRef<Candle[]>([]);

  // solo-20260728-001 缺口修复:订阅频道族前缀(不含 suffix)——
  // K线(.5m)/盘口(.book)/成交(.trade)/ticker 同属 market.{exch}.{sym}.*,
  // WSClient 按 startsWith 前缀派单,一次订阅全收。
  // 此前只订完整 K 线频道(market.binance.BTC/USDT.5m)→ .book/.trade 消息
  // 前缀不匹配被静默丢弃 → 盘口档位 0/0、成交流水恒 0。
  const channelPrefix = useMemo(
    () => marketChannel(exchange, symbol, "").slice(0, -1),
    [exchange, symbol],
  );

  // 加载交易所连接器列表
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const connectors = await pluginsApi.listConnectors();
        if (cancelled) return;
        const ids = Array.from(
          new Set(
            connectors
              .map((c) => c.id ?? c.name ?? "")
              .filter(Boolean)
              .map((id) => id.toLowerCase()),
          ),
        );
        if (ids.length > 0) {
          setExchanges(ids);
          if (!ids.includes(exchange)) {
            setExchange(ids[0]);
          }
        }
      } catch {
        // 加载失败保留默认 3 个
      }
    })();
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // 加载某交易所的交易对列表(切换交易所时刷新)
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        // solo-20260728-001:行情采集管道落库的是主网(is_testnet=false)公开行情,
        // 此前误传 true 查 testnet → Instrument 表无 testnet 行 → 永远走兜底列表。
        const items = await instrumentsApi
          .listAll(exchange, false)
          .catch(() => null);
        if (cancelled) return;
        if (items && items.length > 0) {
          const syms = items
            .map((i) => i.symbol)
            .filter((s) => s.endsWith("/USDT"))
            .slice(0, 100);
          if (syms.length > 0) {
            setSymbols(syms);
            if (!syms.includes(symbol)) {
              setSymbol(syms[0]);
            }
            return;
          }
        }
        setSymbols(DEFAULT_SYMBOLS);
      } catch {
        if (!cancelled) setSymbols(DEFAULT_SYMBOLS);
      }
    })();
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [exchange]);

  // 监听 WS 状态
  useEffect(() => {
    const unsub = getWSClient().onStatus(setWsStatus);
    if (getWSClient().getStatus() === "idle") {
      getWSClient().connect(WS_URL);
    }
    return unsub;
  }, []);

  // 切换标的/周期时,先调 REST klines 拉历史快照
  useEffect(() => {
    let cancelled = false;
    setLoadingHistory(true);
    setLoadError(null);

    setCandles([]);
    setBids([]);
    setAsks([]);
    setTrades([]);
    candlesRef.current = [];
    chartRef.current?.clear();

    (async () => {
      try {
        const resp = await instrumentsApi.klines({
          exchange,
          symbol,
          timeframe,
          limit: 500,
        });
        if (cancelled) return;
        const list = resp.items.map(klineItemToCandle).filter((c) => c.time > 0);
        list.sort((a, b) => a.time - b.time);
        candlesRef.current = list.slice(-500);
        setCandles(candlesRef.current);
        chartRef.current?.setData(candlesRef.current);
        if (candlesRef.current.length > 0) {
          setLastPrice(candlesRef.current[candlesRef.current.length - 1].close);
        }
      } catch (err) {
        if (!cancelled) {
          const msg = err instanceof Error ? err.message : "加载历史 K 线失败";
          setLoadError(msg);
        }
      } finally {
        if (!cancelled) setLoadingHistory(false);
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [exchange, symbol, timeframe]);

  // 订阅行情频道族(WS 增量更新:K线 + 盘口 + 成交 + ticker)
  useEffect(() => {
    const ws = getWSClient();
    const unsub = ws.subscribe(channelPrefix, (msg: WSMessage) => {
      let feedObj: Record<string, unknown>;
      if (typeof msg.data === "string") {
        try {
          feedObj = JSON.parse(msg.data) as Record<string, unknown>;
        } catch {
          return;
        }
      } else if (msg.data && typeof msg.data === "object") {
        feedObj = msg.data as Record<string, unknown>;
      } else {
        feedObj = msg as unknown as Record<string, unknown>;
      }
      const type = (msg.type ?? feedObj.type ?? msg.channel ?? "") as string;

      // K 线快照(历史批量)
      if (type.includes("snapshot") || type === "candles" || type === "klines") {
        const arr = Array.isArray(feedObj)
          ? feedObj
          : (feedObj.candles ?? feedObj.klines ?? []);
        if (Array.isArray(arr)) {
          const list: Candle[] = arr
            .map((raw) => {
              const o = (raw ?? {}) as Record<string, unknown>;
              return {
                time: Number(o.time ?? o.t ?? o.open_time ?? 0),
                open: Number(o.open ?? o.o ?? 0),
                high: Number(o.high ?? o.h ?? 0),
                low: Number(o.low ?? o.l ?? 0),
                close: Number(o.close ?? o.c ?? 0),
                volume: Number(o.volume ?? o.v ?? 0),
              };
            })
            .filter((c) => c.time > 0);
          list.sort((a, b) => a.time - b.time);
          candlesRef.current = list.slice(-500);
          setCandles(candlesRef.current);
          chartRef.current?.setData(candlesRef.current);
        }
        return;
      }

      // 单根 K 线更新
      if (type === "candle" || type === "kline") {
        const rawTime = feedObj.open_time ?? feedObj.time ?? feedObj.t ?? 0;
        let time: number;
        if (typeof rawTime === "string") {
          // solo-20260728-001:与 REST 路径对齐 —— 后端 DateTime(timezone=True) 序列化
          // 已带 "+00:00",再拼 "Z" 会得到非法日期(NaN)。带时区直解析;
          // 仅当字符串不含任何时区信息时才按 UTC 处理(补 "Z")。
          const hasTz = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(rawTime);
          time = Math.floor(new Date(hasTz ? rawTime : rawTime + "Z").getTime() / 1000);
        } else {
          time = Math.floor(Number(rawTime) / 1000);
        }
        if (!time || Number.isNaN(time)) return;
        const c: Candle = {
          time,
          open: Number(feedObj.open ?? feedObj.o ?? 0),
          high: Number(feedObj.high ?? feedObj.h ?? 0),
          low: Number(feedObj.low ?? feedObj.l ?? 0),
          close: Number(feedObj.close ?? feedObj.c ?? 0),
          volume: Number(feedObj.volume ?? feedObj.v ?? 0),
        };
        const prev = candlesRef.current;
        const last = prev[prev.length - 1];
        if (!last || c.time >= last.time) {
          if (last && last.time === c.time) {
            candlesRef.current = [...prev.slice(0, -1), c];
          } else {
            candlesRef.current = [...prev, c].slice(-500);
          }
          setCandles(candlesRef.current);
          chartRef.current?.update(c);
          setLastPrice(c.close);
        }
        return;
      }

      // 盘口
      if (type === "orderbook" || type === "order_book" || type === "depth") {
        const ob = normalizeOrderBook(feedObj);
        setBids(ob.bids);
        setAsks(ob.asks);
        return;
      }

      // 逐笔成交
      if (type === "trade" || type === "trades") {
        const arr = Array.isArray(feedObj) ? feedObj : [feedObj];
        const incoming: Trade[] = arr
          .map((raw): Trade => {
            const o = (raw ?? {}) as Record<string, unknown>;
            return {
              time: Number(o.time ?? o.t ?? Math.floor(Date.now() / 1000)),
              price: Number(o.price ?? o.p ?? 0),
              amount: Number(o.amount ?? o.a ?? o.size ?? 0),
              side: (o.side ?? (o.isBuy ? "buy" : "sell")) === "buy" ? "buy" : "sell",
            };
          })
          .filter((t) => t.price > 0);
        if (incoming.length) {
          setTrades((prev) => [...incoming.reverse(), ...prev].slice(0, 60));
          setLastPrice(incoming[0].price);
        }
        return;
      }

      // ticker:更新最新价
      if (type === "ticker") {
        const last = Number(feedObj.last ?? feedObj.price ?? 0);
        if (last > 0) setLastPrice(last);
        return;
      }
    });

    return unsub;
  }, [channelPrefix]);

  const hasData = candles.length > 0;
  const showPlaceholder = !hasData && !loadingHistory;

  const statusMeta = (() => {
    if (loadingHistory) {
      return { label: "正在加载历史 K 线…", icon: Loader2, spin: true };
    }
    if (loadError) {
      return { label: `加载失败:${loadError}`, icon: WifiOff, spin: false };
    }
    switch (wsStatus) {
      case "open":
        return hasData
          ? { label: "实时行情推送中", icon: Activity, spin: false }
          : {
              label: "等待行情数据(WS 已连接,等待推送)",
              icon: Loader2,
              spin: true,
            };
      case "connecting":
      case "reconnecting":
        return { label: "正在连接行情总线…", icon: Loader2, spin: true };
      case "error":
      case "closed":
        return { label: "行情连接已断开,正在重连…", icon: WifiOff, spin: false };
      default:
        return { label: "等待连接…", icon: Loader2, spin: true };
    }
  })();
  const StatusIcon = statusMeta.icon;

  // WS 状态 → LiveBadge 语义
  const liveState =
    wsStatus === "open"
      ? "live"
      : wsStatus === "error" || wsStatus === "closed"
        ? "offline"
        : "connecting";

  return (
    <PageShell
      title="行情看板"
      description={`${EXCHANGE_LABEL[exchange] ?? exchange} · ${symbol} · ${timeframe} · K 线 / 盘口 / 成交流水实时推送`}
      icon={<CandleIcon className="h-5 w-5" />}
      status={<LiveBadge state={liveState} />}
      actions={
        <div className="flex flex-wrap items-center gap-2">
          <Select value={exchange} onValueChange={setExchange}>
            <SelectTrigger className="h-8 w-[110px]">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {exchanges.map((id) => (
                <SelectItem key={id} value={id}>
                  {EXCHANGE_LABEL[id] ?? id}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>

          <Select value={symbol} onValueChange={setSymbol}>
            <SelectTrigger className="h-8 w-[140px]">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {symbols.map((s) => (
                <SelectItem key={s} value={s}>
                  {s}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>

          <div className="flex items-center gap-0.5 rounded-md border border-border bg-surface-3 p-0.5">
            {TIMEFRAMES.map((tf) => (
              <button
                key={tf}
                onClick={() => setTimeframe(tf)}
                className={cn(
                  "rounded px-2 py-1 text-xs font-medium transition-colors",
                  timeframe === tf
                    ? "bg-primary text-primary-foreground"
                    : "text-muted-foreground hover:text-foreground",
                )}
              >
                {tf}
              </button>
            ))}
          </div>
        </div>
      }
    >
      {/* 指标带:最新价(price flash)+ 数据规模 */}
      <KpiStrip
        items={[
          {
            label: "最新价",
            value: <Price value={lastPrice} prefix="$" arrow={false} />,
          },
          {
            label: "K 线",
            value: candles.length,
            hint: loadingHistory ? "加载中…" : `${timeframe} 周期`,
          },
          {
            label: "盘口档位",
            value: `${bids.length} / ${asks.length}`,
            hint: "买 / 卖",
          },
          {
            label: "成交流水",
            value: trades.length,
            hint: "最近 60 笔",
          },
        ]}
      />

      {loadError && !loadingHistory ? (
        <div className="mb-4 flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger sm:mb-6">
          <WifiOff className="h-4 w-4 shrink-0" />
          {statusMeta.label}
        </div>
      ) : null}

      {/* 主区:K 线(主角 3/4)+ 盘口(1/4) */}
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-4">
        <Section
          title="K 线图"
          subtitle={`${symbol} · ${timeframe}`}
          icon={<Activity className="h-4 w-4" />}
          className="xl:col-span-3"
          padded={false}
          actions={
            <span className="inline-flex items-center gap-1.5 text-xs text-muted-foreground">
              {loadingHistory ? (
                <>
                  <Loader2 className="h-3 w-3 animate-spin" />
                  加载历史…
                </>
              ) : (
                <>
                  <Activity className="h-3 w-3 text-primary" />
                  {candles.length} 根
                </>
              )}
            </span>
          }
        >
          <div className="relative p-3 pt-2 sm:p-4 sm:pt-2">
            <div className="h-[320px] w-full sm:h-[400px] lg:h-[540px]">
              <CandlestickChart ref={chartRef} />
            </div>
            {showPlaceholder && (
              <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 bg-background/40 backdrop-blur-[1px]">
                <div className="flex h-12 w-12 items-center justify-center rounded-xl border border-border bg-surface-3 text-muted-foreground">
                  <Activity className="h-5 w-5" />
                </div>
                <div className="flex items-center gap-1.5 text-sm text-muted-foreground">
                  <StatusIcon
                    className={cn("h-3.5 w-3.5", statusMeta.spin && "animate-spin")}
                  />
                  {statusMeta.label}
                </div>
                <p className="text-xs text-muted-foreground/60">
                  连接后端行情总线后将自动展示实时 K 线
                </p>
              </div>
            )}
          </div>
        </Section>

        <Section
          title="盘口"
          icon={<BookOpen className="h-4 w-4" />}
          padded={false}
          actions={<LiveBadge state={liveState} className="px-1.5" />}
        >
          <OrderBook bids={bids} asks={asks} lastPrice={lastPrice} symbol={symbol} />
        </Section>
      </div>

      {/* 成交流水 */}
      <Section
        title="成交流水"
        subtitle="逐笔成交,实时推送"
        icon={<Zap className="h-4 w-4" />}
        padded={false}
      >
        <div className="h-[240px]">
          <TradesFeed trades={trades} symbol={symbol} />
        </div>
      </Section>
    </PageShell>
  );
}
