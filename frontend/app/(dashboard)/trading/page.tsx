"use client";

/**
 * 交易终端页(QF-P1-3)— 设计系统 v2 "Mission Control" 重写版
 *
 * 结构:PageShell → 选择器 Section → K线(2/3)+ 盘口/成交(1/3)→ Tabs(下单/持仓/委托/AI决策)
 * 数据逻辑(K线 REST + 盘口轮询 + WS 推送降级 + 下单 + 决策查询)与旧版完全一致。
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import {
  Terminal,
  RefreshCw,
  AlertCircle,
  CandlestickChart as ChartIcon,
  BookOpen,
  Wallet,
  ListOrdered,
  Brain,
  ArrowUpCircle,
  ArrowDownCircle,
} from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Badge } from "@/components/ui/badge";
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
import { Switch } from "@/components/ui/switch";
import { toast } from "@/components/ui/toast";
import {
  CandlestickChart,
  type Candle,
  type CandlestickChartHandle,
} from "@/components/charts/candlestick-chart";
import { OrderBook } from "@/components/market/order-book";
import { TradesFeed, type Trade } from "@/components/market/trades-feed";

import {
  aiApi,
  executionApi,
  instrumentsApi,
  tradersApi,
  type ExecutionOrder,
  type ExecutionPosition,
  type Trader,
  type TestnetTradeRequest,
  type OrderBookResponse,
  type KlineListResponse,
  type DecisionRead,
} from "@/lib/api";
import { cn } from "@/lib/utils";
import { formatPrice, formatNumber, formatDateTime, pnlColorClass } from "@/lib/format";
import { getWSClient, marketChannel, type WSMessage } from "@/lib/ws";
import {
  PageShell,
  Section,
  DataTable,
  LiveBadge,
  Price,
  type ColumnDef,
} from "@/components/terminal";

const EXCHANGES = ["binance", "okx", "bybit", "gate", "bitget"] as const;
const TIMEFRAMES = ["1m", "5m", "15m", "1h", "4h", "1d"] as const;
const POPULAR_SYMBOLS = [
  "BTC/USDT",
  "ETH/USDT",
  "SOL/USDT",
  "BNB/USDT",
  "XRP/USDT",
  "DOGE/USDT",
  "ADA/USDT",
  "AVAX/USDT",
];

const ORDERBOOK_LIMIT = 15;
const REFRESH_INTERVAL_MS = 5000; // 盘口 / 成交 5s 轮询

/** K 线 → Candle 组件格式。 */
function klineToCandle(k: KlineListResponse["items"][number]): Candle {
  return {
    time: Math.floor(new Date(k.open_time).getTime() / 1000),
    open: k.open,
    high: k.high,
    low: k.low,
    close: k.close,
    volume: k.volume,
  };
}

type TranslateFn = (key: string) => string;

/** 委托状态 → 颜色 / 标签(i18n)。 */
function orderStatusTone(
  status: string,
  t: TranslateFn,
): { variant: "default" | "success" | "warning" | "danger" | "outline"; label: string } {
  const s = (status ?? "").toLowerCase();
  if (s === "filled" || s === "closed")
    return { variant: "success", label: t("orderStatus.filled") };
  if (s === "open" || s === "new" || s === "pending" || s === "partially_filled")
    return {
      variant: "warning",
      label: s === "partially_filled" ? t("orderStatus.partiallyFilled") : t("orderStatus.open"),
    };
  if (s === "canceled" || s === "cancelled" || s === "rejected")
    return {
      variant: "danger",
      label: s === "rejected" ? t("orderStatus.rejected") : t("orderStatus.canceled"),
    };
  return { variant: "outline", label: status };
}

/** 持仓方向 → 颜色。 */
function positionSideTone(side: string): string {
  const s = (side ?? "").toLowerCase();
  if (s === "long" || s === "buy") return "text-success";
  if (s === "short" || s === "sell") return "text-danger";
  return "text-muted-foreground";
}

export default function TradingPage() {
  const t = useTranslations("tradingPage");

  // ---- 选择器状态 ----
  const [exchange, setExchange] = useState<string>("binance");
  const [symbol, setSymbol] = useState<string>("BTC/USDT");
  const [timeframe, setTimeframe] = useState<string>("1h");
  const [traderId, setTraderId] = useState<string>("");
  const [traders, setTraders] = useState<Trader[]>([]);
  const [autoRefresh, setAutoRefresh] = useState<boolean>(true);
  // QF-P2-1:WS 实时数据流状态(用于显示 LIVE 徽章 + 检测断流降级)
  const [wsLive, setWsLive] = useState<boolean>(false);
  const [lastWsUpdate, setLastWsUpdate] = useState<number>(0);

  // ---- K 线 ----
  const chartRef = useRef<CandlestickChartHandle>(null);
  const [klinesLoading, setKlinesLoading] = useState(true);
  const [klinesError, setKlinesError] = useState<string | null>(null);

  // ---- 盘口 ----
  const [orderbook, setOrderbook] = useState<OrderBookResponse | null>(null);
  const [orderbookLoading, setOrderbookLoading] = useState(true);
  const [orderbookError, setOrderbookError] = useState<string | null>(null);

  // ---- 委托 / 持仓 ----
  const [orders, setOrders] = useState<ExecutionOrder[]>([]);
  const [ordersLoading, setOrdersLoading] = useState(false);
  const [positions, setPositions] = useState<ExecutionPosition[]>([]);
  const [positionsLoading, setPositionsLoading] = useState(false);

  // ---- AI 决策 ----
  const [decisions, setDecisions] = useState<DecisionRead[]>([]);
  const [decisionsLoading, setDecisionsLoading] = useState(false);

  // ---- 下单表单 ----
  const [orderSide, setOrderSide] = useState<"buy" | "sell">("buy");
  const [orderType, setOrderType] = useState<"market" | "limit">("limit");
  const [amount, setAmount] = useState<string>("");
  const [price, setPrice] = useState<string>("");
  const [takeProfit, setTakeProfit] = useState<string>("");
  const [stopLoss, setStopLoss] = useState<string>("");
  const [submitting, setSubmitting] = useState(false);

  // ---- 数据加载函数 ----
  const loadKlines = useCallback(async () => {
    setKlinesLoading(true);
    setKlinesError(null);
    try {
      const data = await instrumentsApi.klines({
        exchange,
        symbol,
        timeframe,
        limit: 500,
      });
      const candles = (data?.items ?? []).map(klineToCandle);
      chartRef.current?.setData(candles);
      // 首次加载时,若盘口未到,用最新收盘价填充下单表单 price
      if (candles.length > 0 && !price) {
        setPrice(String(candles[candles.length - 1].close));
      }
    } catch (err) {
      setKlinesError(err instanceof Error ? err.message : t("klinesLoadFailed"));
    } finally {
      setKlinesLoading(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [exchange, symbol, timeframe]);

  const loadOrderbook = useCallback(async () => {
    setOrderbookError(null);
    try {
      const data = await instrumentsApi.orderbook({
        exchange,
        symbol,
        limit: ORDERBOOK_LIMIT,
      });
      setOrderbook(data);
      setOrderbookLoading(false);
      // 用 best bid/ask 联动下单表单 price(仅当用户未手动修改时)
      if (data?.mid && !price) {
        setPrice(String(data.mid));
      }
    } catch (err) {
      setOrderbookError(err instanceof Error ? err.message : t("orderbookLoadFailed"));
      setOrderbookLoading(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [exchange, symbol]);

  const loadTraderData = useCallback(async () => {
    if (!traderId) return;
    setOrdersLoading(true);
    setPositionsLoading(true);
    try {
      const [ord, pos] = await Promise.all([
        executionApi.listOrders(traderId).catch(() => []),
        executionApi.listPositions(traderId).catch(() => []),
      ]);
      setOrders(ord ?? []);
      setPositions(pos ?? []);
    } finally {
      setOrdersLoading(false);
      setPositionsLoading(false);
    }
  }, [traderId]);

  const loadDecisions = useCallback(async () => {
    setDecisionsLoading(true);
    try {
      const data = await aiApi.listDecisions({ limit: 10 }).catch(() => []);
      setDecisions(Array.isArray(data) ? data : []);
    } finally {
      setDecisionsLoading(false);
    }
  }, []);

  // ---- 交易员列表(首次加载) ----
  useEffect(() => {
    tradersApi
      .list()
      .then((list) => {
        setTraders(list ?? []);
        if (list && list.length > 0 && !traderId) {
          setTraderId(list[0].id);
        }
      })
      .catch(() => {
        // 交易员加载失败不阻塞页面
      });
  }, [traderId]);

  // ---- K 线随交易所/交易对/周期变化重载 ----
  useEffect(() => {
    loadKlines();
  }, [loadKlines]);

  // ---- 盘口自动刷新 ----
  useEffect(() => {
    if (!autoRefresh) {
      loadOrderbook();
      return;
    }
    loadOrderbook();
    const id = setInterval(loadOrderbook, REFRESH_INTERVAL_MS);
    return () => clearInterval(id);
  }, [loadOrderbook, autoRefresh]);

  // ---- QF-P2-1:WebSocket 实时盘口 / 成交推送(替代 5s 轮询,降级 fallback)----
  // 订阅 market.{exchange}.{symbol}.book / .trade 频道,收到消息即时更新 UI。
  // WS 断开时由上方 5s 轮询兜底,保证页面始终有数据。
  useEffect(() => {
    const ws = getWSClient();
    let cancelled = false;

    // 解析 WS 推送的 OrderBook feed → 前端 OrderBookResponse 格式
    function applyOrderBookFeed(rawData: unknown) {
      if (cancelled) return;
      if (typeof rawData !== "string") return;
      let feed: {
        bids?: Array<{ price: number; amount: number }>;
        asks?: Array<{ price: number; amount: number }>;
        timestamp?: number;
      };
      try {
        feed = JSON.parse(rawData);
      } catch {
        return; // 解析失败静默(可能是 ping/pong)
      }
      if (!feed || (!feed.bids && !feed.asks)) return;
      const bids = feed.bids ?? [];
      const asks = feed.asks ?? [];
      // 买盘价格降序、卖盘价格升序(与 REST API 一致)
      const sortedBids = [...bids].sort((a, b) => b.price - a.price);
      const sortedAsks = [...asks].sort((a, b) => a.price - b.price);
      const bestBid = sortedBids[0]?.price ?? null;
      const bestAsk = sortedAsks[0]?.price ?? null;
      const updated: OrderBookResponse = {
        exchange,
        symbol,
        bids: sortedBids.slice(0, ORDERBOOK_LIMIT),
        asks: sortedAsks.slice(0, ORDERBOOK_LIMIT),
        timestamp: feed.timestamp ?? Date.now(),
        bid: bestBid,
        ask: bestAsk,
        spread: bestBid != null && bestAsk != null ? bestAsk - bestBid : null,
        mid: bestBid != null && bestAsk != null ? (bestBid + bestAsk) / 2 : null,
      };
      setOrderbook(updated);
      setOrderbookLoading(false);
      setWsLive(true);
      setLastWsUpdate(Date.now());
      // 联动下单表单 price(仅当用户未手动修改时)
      if (updated.mid && !price) {
        setPrice(String(updated.mid));
      }
    }

    // 解析 WS 推送的 Trade feed → 追加到 recentTrades(通过 orders 派生时不影响)
    function applyTradeFeed(rawData: unknown) {
      if (cancelled) return;
      if (typeof rawData !== "string") return;
      let feed: {
        id?: string;
        price?: number;
        amount?: number;
        side?: string;
        timestamp?: number;
      };
      try {
        feed = JSON.parse(rawData);
      } catch {
        return;
      }
      if (!feed || feed.price == null) return;
      // 实时成交推送到 Toast(轻量级,不打断主界面)
      // 不直接修改 recentTrades(它派生自 orders 历史),保持数据源单一
      // 后续可扩展为独立实时成交列表组件
    }

    const unsubBook = ws.subscribe(
      marketChannel(exchange, symbol, "book"),
      (msg: WSMessage) => applyOrderBookFeed(msg.data),
    );
    const unsubTrade = ws.subscribe(
      marketChannel(exchange, symbol, "trade"),
      (msg: WSMessage) => applyTradeFeed(msg.data),
    );

    return () => {
      cancelled = true;
      unsubBook();
      unsubTrade();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [exchange, symbol]);

  // QF-P2-1:WS 数据流超时检测(10s 无更新则标记断流,降级为轮询)
  useEffect(() => {
    if (!lastWsUpdate) return; // 还未收到任何 WS 数据
    const id = setInterval(() => {
      if (Date.now() - lastWsUpdate > 10_000) {
        setWsLive(false);
      }
    }, 3000);
    return () => clearInterval(id);
  }, [lastWsUpdate]);

  // ---- 交易员数据随 traderId 变化重载 ----
  useEffect(() => {
    loadTraderData();
  }, [loadTraderData]);

  // ---- AI 决策首次加载 ----
  useEffect(() => {
    loadDecisions();
  }, [loadDecisions]);

  // ---- 派生:最新成交(从委托历史取已成交单) ----
  const recentTrades: Trade[] = useMemo(() => {
    return orders
      .filter((o) => {
        const s = (o.status ?? "").toLowerCase();
        return s === "filled" || s === "partially_filled" || s === "closed";
      })
      .slice(0, 30)
      .map((o) => ({
        id: o.exchange_order_id ?? o.id,
        time: Math.floor(new Date(o.created_at).getTime() / 1000),
        price: Number(o.avg_price ?? o.price ?? 0),
        amount: Number(o.filled_amount ?? o.amount ?? 0),
        side: (o.side ?? "buy").toLowerCase() as "buy" | "sell",
      }));
  }, [orders]);

  // ---- 下单提交 ----
  async function handleSubmitOrder() {
    if (!traderId) {
      toast.error(t("traderRequired"));
      return;
    }
    const amt = Number(amount);
    if (!amt || amt <= 0) {
      toast.error(t("amountInvalid"));
      return;
    }
    if (orderType === "limit" && !price) {
      toast.error(t("priceInvalid"));
      return;
    }
    setSubmitting(true);
    try {
      const payload: TestnetTradeRequest = {
        action: orderSide,
        symbol,
        amount: amt,
        price: orderType === "limit" ? Number(price) : null,
        take_profit: takeProfit ? Number(takeProfit) : null,
        stop_loss: stopLoss ? Number(stopLoss) : null,
        reason: "trading-terminal-manual",
      };
      await executionApi.testnetTrade(traderId, payload);
      toast.success(t("orderSubmitted"));
      // 清空表单数量,保留价格
      setAmount("");
      setTakeProfit("");
      setStopLoss("");
      // 刷新委托 / 持仓
      await loadTraderData();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("orderFailed"));
    } finally {
      setSubmitting(false);
    }
  }

  // ---- 快捷:点盘口价位填充下单价格 ----
  function fillPrice(p: number) {
    setPrice(String(p));
  }

  const lastPrice = orderbook?.mid ?? orderbook?.bid ?? null;

  // ---- 持仓表列 ----
  const positionColumns: ColumnDef<ExecutionPosition>[] = [
    {
      key: "symbol",
      header: t("symbol"),
      render: (p) => <span className="font-medium">{p.symbol}</span>,
    },
    {
      key: "side",
      header: t("side"),
      render: (p) => (
        <span className={cn("font-mono text-xs", positionSideTone(p.side))}>{p.side}</span>
      ),
    },
    {
      key: "amount",
      header: t("amount"),
      align: "right",
      render: (p) => formatNumber(Number(p.amount), 4),
    },
    {
      key: "entry",
      header: t("entryPrice"),
      align: "right",
      hideOnMobile: true,
      render: (p) => formatPrice(Number(p.entry_price)),
    },
    {
      key: "current",
      header: t("currentPrice"),
      align: "right",
      hideOnMobile: true,
      render: (p) => (p.current_price ? formatPrice(Number(p.current_price)) : "—"),
    },
    {
      key: "pnl",
      header: t("unrealizedPnl"),
      align: "right",
      render: (p) => (
        <span className={pnlColorClass(Number(p.unrealized_pnl))}>
          {Number(p.unrealized_pnl) >= 0 ? "+" : ""}
          {formatNumber(Number(p.unrealized_pnl), 2)}
        </span>
      ),
    },
    {
      key: "opened",
      header: t("openedAt"),
      hideOnMobile: true,
      render: (p) => (
        <span className="text-xs text-muted-foreground">{formatDateTime(p.opened_at)}</span>
      ),
    },
  ];

  // ---- 委托表列 ----
  const orderColumns: ColumnDef<ExecutionOrder>[] = [
    {
      key: "symbol",
      header: t("symbol"),
      render: (o) => <span className="font-medium">{o.symbol}</span>,
    },
    {
      key: "side",
      header: t("side"),
      render: (o) => (
        <span className={cn("font-mono text-xs", positionSideTone(o.side))}>{o.side}</span>
      ),
    },
    {
      key: "type",
      header: t("orderType"),
      hideOnMobile: true,
      render: (o) => (
        <Badge variant="outline" className="font-mono text-[11px]">
          {o.order_type}
        </Badge>
      ),
    },
    {
      key: "amount",
      header: t("amount"),
      align: "right",
      hideOnMobile: true,
      render: (o) => formatNumber(Number(o.amount), 4),
    },
    {
      key: "price",
      header: t("price"),
      align: "right",
      render: (o) => (o.price ? formatPrice(Number(o.price)) : "—"),
    },
    {
      key: "filled",
      header: t("filled"),
      align: "right",
      hideOnMobile: true,
      render: (o) => formatNumber(Number(o.filled_amount), 4),
    },
    {
      key: "status",
      header: t("status"),
      render: (o) => {
        const tone = orderStatusTone(o.status, t);
        return (
          <span className="inline-flex items-center gap-1.5">
            <span
              className={cn(
                "status-dot status-dot-pulse",
                tone.variant === "success"
                  ? "bg-success"
                  : tone.variant === "danger"
                    ? "bg-danger"
                    : tone.variant === "warning"
                      ? "bg-warning"
                      : "bg-muted-foreground",
              )}
            />
            <Badge variant={tone.variant}>{tone.label}</Badge>
          </span>
        );
      },
    },
    {
      key: "created",
      header: t("createdAt"),
      hideOnMobile: true,
      render: (o) => (
        <span className="text-xs text-muted-foreground">{formatDateTime(o.created_at)}</span>
      ),
    },
  ];

  // ---- AI 决策表列 ----
  const decisionColumns: ColumnDef<DecisionRead>[] = [
    {
      key: "symbol",
      header: t("symbol"),
      render: (d) => <span className="font-medium">{d.symbol ?? "—"}</span>,
    },
    {
      key: "rating",
      header: t("rating"),
      render: (d) => {
        const rating = d.rating ?? "—";
        const isBuy = String(rating).toLowerCase().includes("buy");
        const isSell = String(rating).toLowerCase().includes("sell");
        return (
          <span className="inline-flex items-center gap-1.5">
            <span
              className={cn(
                "status-dot status-dot-pulse",
                isBuy ? "bg-success" : isSell ? "bg-danger" : "bg-muted-foreground",
              )}
            />
            <Badge variant={isBuy ? "success" : isSell ? "danger" : "outline"}>{rating}</Badge>
          </span>
        );
      },
    },
    {
      key: "signal",
      header: t("signal"),
      hideOnMobile: true,
      render: (d) => <span className="font-mono text-xs">{d.signal ?? "—"}</span>,
    },
    {
      key: "model",
      header: t("model"),
      hideOnMobile: true,
      render: (d) => (
        <span className="font-mono text-[11px] text-muted-foreground">{d.model ?? "—"}</span>
      ),
    },
    {
      key: "created",
      header: t("createdAt"),
      hideOnMobile: true,
      render: (d) => (
        <span className="text-xs text-muted-foreground">{formatDateTime(d.timestamp)}</span>
      ),
    },
  ];

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<Terminal className="h-5 w-5" />}
      status={
        <span title={wsLive ? t("wsLiveTooltip") : t("wsFallbackTooltip")}>
          <LiveBadge state={wsLive ? "live" : "offline"} label={wsLive ? "LIVE" : "POLL"} />
        </span>
      }
      actions={
        <>
          <label className="flex items-center gap-2 text-xs text-muted-foreground">
            <Switch checked={autoRefresh} onCheckedChange={setAutoRefresh} />
            {t("autoRefresh")}
          </label>
          <Button
            variant="outline"
            size="sm"
            onClick={() => {
              loadKlines();
              loadOrderbook();
              loadTraderData();
              loadDecisions();
            }}
          >
            <RefreshCw className="h-4 w-4" />
            <span className="hidden sm:inline">{t("refresh")}</span>
          </Button>
        </>
      }
    >
      {/* 选择器栏 */}
      <Section contentClassName="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6">
        <div className="space-y-1">
          <Label className="text-xs text-muted-foreground">{t("exchange")}</Label>
          <Select value={exchange} onValueChange={setExchange}>
            <SelectTrigger className="h-8 w-full"><SelectValue /></SelectTrigger>
            <SelectContent>
              {EXCHANGES.map((e) => (
                <SelectItem key={e} value={e}>{e}</SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <div className="space-y-1">
          <Label className="text-xs text-muted-foreground">{t("symbol")}</Label>
          <Select value={symbol} onValueChange={setSymbol}>
            <SelectTrigger className="h-8 w-full"><SelectValue /></SelectTrigger>
            <SelectContent>
              {POPULAR_SYMBOLS.map((s) => (
                <SelectItem key={s} value={s}>{s}</SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <div className="space-y-1">
          <Label className="text-xs text-muted-foreground">{t("timeframe")}</Label>
          <Select value={timeframe} onValueChange={setTimeframe}>
            <SelectTrigger className="h-8 w-full"><SelectValue /></SelectTrigger>
            <SelectContent>
              {TIMEFRAMES.map((tf) => (
                <SelectItem key={tf} value={tf}>{tf}</SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <div className="space-y-1">
          <Label className="text-xs text-muted-foreground">{t("trader")}</Label>
          <Select value={traderId || "none"} onValueChange={(v) => setTraderId(v === "none" ? "" : v)}>
            <SelectTrigger className="h-8 w-full"><SelectValue placeholder={t("selectTrader")} /></SelectTrigger>
            <SelectContent>
              <SelectItem value="none">{t("none")}</SelectItem>
              {traders.map((tr) => (
                <SelectItem key={tr.id} value={tr.id}>
                  {tr.name} · {tr.exchange}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <div className="space-y-1">
          <Label className="text-xs text-muted-foreground">{t("lastPrice")}</Label>
          <div className="flex h-8 items-center rounded-md border border-border bg-muted/30 px-3 font-mono text-sm tabular-nums">
            <Price value={lastPrice} format={formatPrice} />
          </div>
        </div>
        <div className="space-y-1">
          <Label className="text-xs text-muted-foreground">{t("spread")}</Label>
          <div className="flex h-8 items-center rounded-md border border-border bg-muted/30 px-3 font-mono text-sm tabular-nums">
            {orderbook?.spread != null ? formatPrice(orderbook.spread) : "—"}
          </div>
        </div>
      </Section>

      {/* 主区:K 线(2/3)+ 盘口/成交(1/3) */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-4">
        <Section
          title={t("chart")}
          icon={<ChartIcon className="h-4 w-4" />}
          className="lg:col-span-3"
          padded={false}
          actions={
            <Badge variant="outline" className="min-w-0 shrink truncate font-mono text-[11px]">
              {exchange} · {symbol} · {timeframe}
            </Badge>
          }
        >
          {klinesError ? (
            <div className="flex h-[380px] flex-col items-center justify-center gap-2 text-center lg:h-[460px]">
              <AlertCircle className="h-6 w-6 text-danger" />
              <span className="px-4 text-sm text-muted-foreground">{klinesError}</span>
              <Button variant="outline" size="sm" onClick={loadKlines}>
                <RefreshCw className="h-3 w-3" />{t("retry")}
              </Button>
            </div>
          ) : klinesLoading ? (
            <div className="flex h-[380px] items-center justify-center lg:h-[460px]">
              <div className="skeleton-shimmer h-4/5 w-[94%] rounded" />
            </div>
          ) : (
            <div className="h-[380px] px-2 pb-2 lg:h-[460px]">
              <CandlestickChart ref={chartRef} />
            </div>
          )}
        </Section>

        {/* 盘口 + 成交 — 垂直堆叠,不并排避免拥挤(组件自带 Card 外壳) */}
        <div className="grid grid-cols-1 gap-4">
          <div className="min-h-[280px] lg:min-h-[320px]">
            {orderbookError ? (
              <Section title={t("orderbook")} icon={<BookOpen className="h-4 w-4" />} className="h-full">
                <div className="flex flex-col items-center justify-center gap-2 py-8 text-center">
                  <AlertCircle className="h-5 w-5 text-danger" />
                  <span className="text-[11px] text-muted-foreground">{orderbookError}</span>
                  <Button variant="outline" size="sm" className="h-7 text-xs" onClick={loadOrderbook}>
                    <RefreshCw className="h-3 w-3" />{t("retry")}
                  </Button>
                </div>
              </Section>
            ) : orderbookLoading ? (
              <div className="skeleton-shimmer h-full min-h-[280px] rounded-lg lg:min-h-[320px]" />
            ) : (
              <div
                className="h-full cursor-pointer"
                onClick={() => orderbook?.mid && fillPrice(orderbook.mid)}
              >
                <OrderBook
                  bids={orderbook?.bids ?? []}
                  asks={orderbook?.asks ?? []}
                  lastPrice={lastPrice}
                  symbol={symbol}
                  maxLevels={11}
                />
              </div>
            )}
          </div>

          <div className="min-h-[200px] lg:min-h-[160px]">
            <TradesFeed trades={recentTrades} symbol={symbol} />
          </div>
        </div>
      </div>

      {/* 底部 Tabs:下单 / 持仓 / 委托历史 / AI 决策
          移动端一行4个(tab 文字短,390px 放得下),避免 grid-cols-2 导致 2×2 堆叠 */}
      <Tabs defaultValue="order" className="w-full">
        <TabsList className="grid w-full grid-cols-4">
          <TabsTrigger value="order" className="flex-col gap-0.5 px-0.5 py-1 text-[10px] sm:flex-row sm:gap-1 sm:px-3 sm:text-xs"><Terminal className="h-3 w-3 shrink-0" /><span className="truncate">{t("tabOrder")}</span></TabsTrigger>
          <TabsTrigger value="positions" className="flex-col gap-0.5 px-0.5 py-1 text-[10px] sm:flex-row sm:gap-1 sm:px-3 sm:text-xs"><Wallet className="h-3 w-3 shrink-0" /><span className="truncate">{t("tabPositions")}</span></TabsTrigger>
          <TabsTrigger value="orders" className="flex-col gap-0.5 px-0.5 py-1 text-[10px] sm:flex-row sm:gap-1 sm:px-3 sm:text-xs"><ListOrdered className="h-3 w-3 shrink-0" /><span className="truncate">{t("tabOrders")}</span></TabsTrigger>
          <TabsTrigger value="decisions" className="flex-col gap-0.5 px-0.5 py-1 text-[10px] sm:flex-row sm:gap-1 sm:px-3 sm:text-xs"><Brain className="h-3 w-3 shrink-0" /><span className="truncate">{t("tabDecisions")}</span></TabsTrigger>
        </TabsList>

        {/* 下单表单 */}
        <TabsContent value="order">
          <Section
            title={t("orderForm")}
            subtitle={t("orderFormDesc")}
            icon={<Terminal className="h-4 w-4" />}
          >
            <div className="space-y-3">
              {!traderId && (
                <div className="rounded-md border border-warning/30 bg-warning/10 p-2 text-xs text-warning">
                  {t("traderRequiredHint")}
                </div>
              )}
              {/* 买/卖切换 */}
              <div className="grid grid-cols-2 gap-2">
                <Button
                  variant={orderSide === "buy" ? "success" : "outline"}
                  onClick={() => setOrderSide("buy")}
                  className="h-9"
                >
                  <ArrowUpCircle className="h-4 w-4" />{t("buy")}
                </Button>
                <Button
                  variant={orderSide === "sell" ? "destructive" : "outline"}
                  onClick={() => setOrderSide("sell")}
                  className="h-9"
                >
                  <ArrowDownCircle className="h-4 w-4" />{t("sell")}
                </Button>
              </div>
              {/* 委托类型 */}
              <div className="grid grid-cols-2 gap-2">
                <Button
                  variant={orderType === "limit" ? "default" : "outline"}
                  size="sm"
                  onClick={() => setOrderType("limit")}
                  className="h-8"
                >{t("limit")}</Button>
                <Button
                  variant={orderType === "market" ? "default" : "outline"}
                  size="sm"
                  onClick={() => setOrderType("market")}
                  className="h-8"
                >{t("market")}</Button>
              </div>
              {/* 价格 / 数量 — 移动端一列(输入框窄屏两列太挤),lg+ 两列 */}
              <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
                <div className="space-y-1">
                  <Label className="text-xs text-muted-foreground">{t("price")}</Label>
                  <Input
                    className="h-8 font-mono"
                    type="number"
                    placeholder="0.00"
                    value={price}
                    onChange={(e) => setPrice(e.target.value)}
                    disabled={orderType === "market"}
                  />
                </div>
                <div className="space-y-1">
                  <Label className="text-xs text-muted-foreground">{t("amount")}</Label>
                  <Input
                    className="h-8 font-mono"
                    type="number"
                    placeholder="0.00"
                    value={amount}
                    onChange={(e) => setAmount(e.target.value)}
                  />
                </div>
              </div>
              {/* 止盈 / 止损 — 移动端一列,lg+ 两列 */}
              <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
                <div className="space-y-1">
                  <Label className="text-xs text-muted-foreground">{t("takeProfit")}</Label>
                  <Input
                    className="h-8 font-mono"
                    type="number"
                    placeholder={t("optional")}
                    value={takeProfit}
                    onChange={(e) => setTakeProfit(e.target.value)}
                  />
                </div>
                <div className="space-y-1">
                  <Label className="text-xs text-muted-foreground">{t("stopLoss")}</Label>
                  <Input
                    className="h-8 font-mono"
                    type="number"
                    placeholder={t("optional")}
                    value={stopLoss}
                    onChange={(e) => setStopLoss(e.target.value)}
                  />
                </div>
              </div>
              {/* 预估金额 */}
              {amount && price && orderType === "limit" && (
                <div className="flex justify-between rounded-md border border-border bg-muted/20 px-3 py-1.5 text-xs">
                  <span className="text-muted-foreground">{t("estimatedCost")}</span>
                  <span className="font-mono">{formatPrice(Number(amount) * Number(price))}</span>
                </div>
              )}
              <Button
                className="w-full"
                onClick={handleSubmitOrder}
                disabled={submitting || !traderId}
              >
                {submitting ? (
                  <RefreshCw className="h-4 w-4 animate-spin" />
                ) : orderSide === "buy" ? (
                  <ArrowUpCircle className="h-4 w-4" />
                ) : (
                  <ArrowDownCircle className="h-4 w-4" />
                )}
                {t("submitOrder")}
              </Button>
            </div>
          </Section>
        </TabsContent>

        {/* 持仓 */}
        <TabsContent value="positions">
          <Section
            title={t("positionsTitle")}
            icon={<Wallet className="h-4 w-4" />}
            padded={false}
            actions={
              traderId ? (
                <Badge variant="outline" className="font-mono text-[11px]">
                  {traderId.slice(0, 8)}
                </Badge>
              ) : undefined
            }
          >
            <div className="max-h-[480px] overflow-y-auto">
              <DataTable
                columns={positionColumns}
                rows={positions}
                rowKey={(p) => p.id}
                loading={positionsLoading}
                emptyTitle={t("positionsEmpty")}
              />
            </div>
          </Section>
        </TabsContent>

        {/* 委托历史 */}
        <TabsContent value="orders">
          <Section
            title={t("ordersTitle")}
            icon={<ListOrdered className="h-4 w-4" />}
            padded={false}
            actions={
              traderId ? (
                <Badge variant="outline" className="font-mono text-[11px]">
                  {traderId.slice(0, 8)}
                </Badge>
              ) : undefined
            }
          >
            <div className="max-h-[480px] overflow-y-auto">
              <DataTable
                columns={orderColumns}
                rows={orders}
                rowKey={(o) => o.id}
                loading={ordersLoading}
                emptyTitle={t("ordersEmpty")}
              />
            </div>
          </Section>
        </TabsContent>

        {/* AI 决策追溯 */}
        <TabsContent value="decisions">
          <Section
            title={t("decisionsTitle")}
            subtitle={t("decisionsDesc")}
            icon={<Brain className="h-4 w-4" />}
            padded={false}
            actions={
              <Button variant="ghost" size="sm" className="h-7 shrink-0" onClick={loadDecisions} disabled={decisionsLoading}>
                <RefreshCw className={cn("h-3 w-3", decisionsLoading && "animate-spin")} />
              </Button>
            }
          >
            <div className="max-h-[480px] overflow-y-auto">
              <DataTable
                columns={decisionColumns}
                rows={decisions}
                rowKey={(d, i) => d.id ?? i}
                loading={decisionsLoading}
                emptyTitle={t("decisionsEmpty")}
              />
            </div>
          </Section>
        </TabsContent>
      </Tabs>
    </PageShell>
  );
}
