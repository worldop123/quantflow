"use client";

/**
 * 市场涨跌热力图(solo-016 S-3 重构 + QF-P2-7 升级)。
 *
 * 旧实现用 ECharts treemap 方块样式,用户反馈"太抽象""看不清楚""不美观"。
 * 新实现改为"实时跳动数据条"样式:
 *  - 每个币种一行横向数据条,长度映射成交量,颜色映射涨跌幅
 *  - 实时 WS 推送价格变动时,数据条长度/颜色/排序平滑过渡(framer-motion animation)
 *  - 清晰显示:币种名 / 最新价 / 24h 涨跌幅 / 成交量
 *  - 涨跌幅用渐变色条直观展示(左红右绿,中间中性)
 *
 * QF-P2-7(2026-07-26)升级:
 *  - 点击任一数据条展开详情 Dialog(显示完整市场数据 + 排名 + 排序模式 + 跳转交易终端)
 *  - Dialog 内容随 WS 推送自动更新(因 selectedSymbol 只是 key,实际数据从 data 中实时查找)
 *  - 数据条 hover 时显示边框高亮 + cursor-pointer 提示可点击
 *
 * 设计参考:TradingView 市场热力图 / 股票涨幅排行棒状图
 */

import { useMemo, useState, useEffect, useRef } from "react";
import Link from "next/link";
import { motion, AnimatePresence } from "framer-motion";
import {
  TrendingUp,
  TrendingDown,
  Minus,
  ExternalLink,
  BarChart3,
  Activity,
  DollarSign,
  Layers,
} from "lucide-react";

import { CryptoIcon } from "@/components/ui/crypto-icon";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
  DialogFooter,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { formatCompact, formatPercent, formatPrice } from "@/lib/format";
import { cn } from "@/lib/utils";

export interface MarketHeatmapItem {
  symbol: string;
  change_pct: number;
  volume: number;
  price: number;
}

export interface MarketHeatmapProps {
  data: MarketHeatmapItem[];
  loading?: boolean;
}

/** 涨跌幅 → 颜色渐变(红→中性→绿)。
 * ±10% 封顶,超出按边界色。 */
function changeToColor(pct: number): string {
  const clamped = Math.max(-10, Math.min(10, pct));
  // -10 → hue 0(红),0 → hue 50(黄),+10 → hue 130(绿)
  const hue = ((clamped + 10) / 20) * 130;
  const sat = Math.min(80, 40 + Math.abs(clamped) * 4);
  const light = pct >= 0 ? 45 : 50;
  return `hsl(${hue}, ${sat}%, ${light}%)`;
}

/** 涨跌幅 → 条形宽度百分比(0-100)。
 * |pct| 越大条越满,±10% 封顶。 */
function changeToBarWidth(pct: number): number {
  const clamped = Math.max(-10, Math.min(10, Math.abs(pct)));
  return 20 + (clamped / 10) * 80; // 20% ~ 100%
}

/** 市场涨跌数据条组件(实时跳动 + 点击展开详情)。 */
export function MarketHeatmap({ data, loading }: MarketHeatmapProps) {
  const [sortMode, setSortMode] = useState<"volume" | "change" | "abs">("volume");
  // QF-P2-7:点击展开详情 — 仅存 symbol key,数据从 data 实时查找(WS 推送自动同步)
  const [selectedSymbol, setSelectedSymbol] = useState<string | null>(null);

  // 排序后的数据(按 USD 成交额/涨跌幅/绝对涨跌幅)
  // S-2 修复(2026-07-27 solo-004):"按成交量"改为按 USD 成交额(price × volume)排序,
  // 而非纯 volume 字段。原因:某些交易所 volume 字段是基础币数量(如 BTC 数量=7004)
  // 而非 USDT 价值,导致微价币(SHIB token 数巨大)挤掉 BTC/ETH。
  // 按 price × volume 排序确保高 USD 价值的币种(BTC $64670 × 451M = $29T)排在前面。
  const sorted = useMemo(() => {
    const items = [...data].filter((d) => d && d.symbol);
    if (sortMode === "volume") {
      // 按 USD 成交额降序(price × volume),确保高价值币种优先
      items.sort((a, b) => (b.price * (b.volume ?? 0)) - (a.price * (a.volume ?? 0)));
    } else if (sortMode === "change") {
      items.sort((a, b) => (b.change_pct ?? 0) - (a.change_pct ?? 0));
    } else {
      items.sort((a, b) => Math.abs(b.change_pct ?? 0) - Math.abs(a.change_pct ?? 0));
    }
    return items.slice(0, 50); // 最多展示 50 条,避免过长
  }, [data, sortMode]);

  // 最大成交量(用于条形长度归一化)
  const maxVolume = useMemo(() => {
    return Math.max(1, ...sorted.map((d) => d.volume ?? 0));
  }, [sorted]);

  // QF-P2-7:Dialog 显示的当前 item(从 data 实时查找,WS 推送时自动更新)
  const selectedItem = useMemo(() => {
    if (!selectedSymbol) return null;
    return data.find((d) => d.symbol === selectedSymbol) ?? null;
  }, [data, selectedSymbol]);

  // QF-P2-7:Dialog 显示的当前排名(从 sorted 查找)
  const selectedRank = useMemo(() => {
    if (!selectedSymbol) return null;
    const idx = sorted.findIndex((d) => d.symbol === selectedSymbol);
    return idx >= 0 ? idx + 1 : null;
  }, [sorted, selectedSymbol]);

  if (loading) {
    return (
      <div className="flex h-64 items-center justify-center text-sm text-muted-foreground">
        加载中...
      </div>
    );
  }

  if (sorted.length === 0) {
    return (
      <div className="flex h-64 items-center justify-center text-sm text-muted-foreground">
        暂无市场行情数据
      </div>
    );
  }

  return (
    <div className="space-y-2" aria-label="市场涨跌数据条" role="list">
      {/* 排序切换 + 图例 */}
      <div className="flex flex-wrap items-center justify-between gap-2 pb-1">
        <div className="flex items-center gap-1">
          {([
            { key: "volume", label: "按成交量" },
            { key: "change", label: "按涨跌幅" },
            { key: "abs", label: "按波动率" },
          ] as const).map((opt) => (
            <button
              key={opt.key}
              onClick={() => setSortMode(opt.key)}
              className={cn(
                "rounded-md px-2.5 py-1 text-[11px] font-medium transition-colors",
                sortMode === opt.key
                  ? "bg-primary text-primary-foreground"
                  : "bg-muted/40 text-muted-foreground hover:bg-muted",
              )}
            >
              {opt.label}
            </button>
          ))}
        </div>
        <div className="flex items-center gap-2 text-[11px] text-muted-foreground">
          <span className="flex items-center gap-1">
            <span className="h-2 w-3 rounded-sm" style={{ background: "hsl(0, 70%, 50%)" }} />
            跌
          </span>
          <span className="flex items-center gap-1">
            <span className="h-2 w-3 rounded-sm" style={{ background: "hsl(50, 60%, 45%)" }} />
            平
          </span>
          <span className="flex items-center gap-1">
            <span className="h-2 w-3 rounded-sm" style={{ background: "hsl(130, 70%, 45%)" }} />
            涨
          </span>
        </div>
      </div>

      {/* 数据条列表(AnimatePresence 实现排序动画) */}
      <div className="space-y-1 max-h-[520px] overflow-y-auto pr-1">
        <AnimatePresence mode="popLayout">
          {sorted.map((item, idx) => {
            const pct = item.change_pct ?? 0;
            const isUp = pct > 0.01;
            const isDown = pct < -0.01;
            const barColor = changeToColor(pct);
            const volumePct = ((item.volume ?? 0) / maxVolume) * 100;
            const changeBarWidth = changeToBarWidth(pct);

            return (
              <motion.div
                key={item.symbol}
                layout
                initial={{ opacity: 0, x: -20 }}
                animate={{ opacity: 1, x: 0 }}
                exit={{ opacity: 0, x: 20 }}
                transition={{
                  layout: { duration: 0.4, ease: "easeOut" },
                  opacity: { duration: 0.2 },
                  x: { duration: 0.2 },
                }}
                // QF-P2-7:点击展开详情 + 键盘可访问 + cursor 提示可点击
                onClick={() => setSelectedSymbol(item.symbol)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    setSelectedSymbol(item.symbol);
                  }
                }}
                tabIndex={0}
                role="button"
                aria-label={`查看 ${item.symbol} 详情:价格 $${formatPrice(item.price)},涨跌幅 ${pct >= 0 ? "+" : ""}${pct.toFixed(2)}%`}
                className="group relative flex cursor-pointer items-center gap-1.5 rounded-md border border-border/40 bg-card/30 p-1.5 outline-none transition-colors hover:border-primary/60 hover:bg-muted/40 hover:shadow-card-hover focus-visible:ring-2 focus-visible:ring-ring sm:gap-2"
              >
                {/* 排名 */}
                <span className="hidden w-6 shrink-0 text-center text-[11px] font-mono text-muted-foreground sm:block">
                  {idx + 1}
                </span>

                {/* 币种图标 + 名称 */}
                <div className="flex w-16 shrink-0 items-center gap-1 sm:w-24 sm:gap-1.5">
                  <CryptoIcon symbol={item.symbol} size={18} />
                  <span className="truncate text-[11px] font-medium text-foreground sm:text-xs">
                    {item.symbol.replace("/USDT", "")}
                  </span>
                </div>

                {/* 涨跌幅数据条(核心可视化) */}
                <div className="relative min-w-0 flex-1">
                  {/* 背景成交量条(浅色,表示成交量大小) */}
                  <div className="absolute inset-0 flex items-center">
                    <motion.div
                      className="h-6 rounded-sm bg-muted/30 sm:h-7"
                      animate={{ width: `${volumePct}%` }}
                      transition={{ duration: 0.6, ease: "easeOut" }}
                    />
                  </div>
                  {/* 涨跌幅条(彩色,长度映射涨跌幅度) */}
                  <div className="relative flex h-6 items-center sm:h-7">
                    <motion.div
                      className="flex h-full items-center rounded-sm"
                      style={{ backgroundColor: barColor }}
                      animate={{ width: `${changeBarWidth}%` }}
                      transition={{ duration: 0.5, ease: "easeOut" }}
                    >
                      <span className="ml-1.5 text-[11px] font-bold text-white drop-shadow sm:ml-2">
                        {pct >= 0 ? "+" : ""}
                        {pct.toFixed(2)}%
                      </span>
                    </motion.div>
                  </div>
                </div>

                {/* 价格 + 成交量 */}
                <div className="flex w-20 shrink-0 flex-col items-end sm:w-28">
                  <motion.span
                    key={item.price}
                    initial={{ scale: 1.1, color: isUp ? "#22c55e" : isDown ? "#ef4444" : undefined }}
                    animate={{ scale: 1, color: undefined }}
                    transition={{ duration: 0.3 }}
                    className="font-mono text-[11px] font-semibold text-foreground tabular-nums sm:text-xs"
                  >
                    {/* QF-UI-FIX(2026-07-27 solo-002 S-9b):不传 digits 让 formatPrice
                        智能精度生效——微价币(SATS/PEPE/SHIB 等 price<0.0001)需要 8 位
                        小数才不显示为 $0.0000,旧代码强制 4 位导致用户看到"价格都是 0"。 */}
                    {item.price > 0 ? `$${formatPrice(item.price)}` : "—"}
                  </motion.span>
                  <span className="hidden text-[11px] text-muted-foreground tabular-nums sm:block">
                    Vol {formatCompact(item.volume ?? 0)}
                  </span>
                </div>

                {/* 涨跌图标 */}
                <div className="hidden w-4 shrink-0 sm:block">
                  {isUp && <TrendingUp className="h-3 w-3 text-success" />}
                  {isDown && <TrendingDown className="h-3 w-3 text-danger" />}
                  {!isUp && !isDown && <Minus className="h-3 w-3 text-muted-foreground" />}
                </div>
              </motion.div>
            );
          })}
        </AnimatePresence>
      </div>

      {/* 底部说明 */}
      <p className="pt-1 text-[11px] text-muted-foreground">
        数据条长度=涨跌幅度,背景条=成交量,颜色=涨跌方向(红跌绿涨)。WS 实时推送,价格跳动时数据条平滑过渡。
        点击任一数据条查看详情。共 {sorted.length} 个交易对。
      </p>

      {/* QF-P2-7:点击展开详情 Dialog(WS 推送时内容自动更新) */}
      <Dialog
        open={selectedSymbol !== null && selectedItem !== undefined}
        onOpenChange={(open) => {
          if (!open) setSelectedSymbol(null);
        }}
      >
        <DialogContent className="max-w-md">
          {selectedItem ? (
            <>
              <DialogHeader>
                <div className="flex items-center gap-3">
                  <CryptoIcon symbol={selectedItem.symbol} size={40} />
                  <div className="flex-1 min-w-0">
                    <DialogTitle className="flex items-center gap-2 text-lg">
                      {selectedItem.symbol}
                      {selectedRank && (
                        <Badge variant="outline" className="text-[11px] font-mono">
                          #{selectedRank}
                        </Badge>
                      )}
                    </DialogTitle>
                    <DialogDescription className="mt-0.5">
                      排序模式:
                      {sortMode === "volume"
                        ? "按成交量"
                        : sortMode === "change"
                          ? "按涨跌幅"
                          : "按波动率"}
                    </DialogDescription>
                  </div>
                </div>
              </DialogHeader>

              {/* 大字价格 + 涨跌幅 */}
              <div className="my-4 flex items-baseline gap-3">
                <motion.span
                  key={selectedItem.price}
                  initial={{ scale: 1.05 }}
                  animate={{ scale: 1 }}
                  transition={{ duration: 0.25 }}
                  className="font-mono text-3xl font-bold tabular-nums text-foreground"
                >
                  {selectedItem.price > 0
                    ? `$${formatPrice(selectedItem.price)}`
                    : "—"}
                </motion.span>
                <motion.span
                  key={`pct-${selectedItem.change_pct}`}
                  initial={{ opacity: 0.6 }}
                  animate={{ opacity: 1 }}
                  transition={{ duration: 0.25 }}
                  className={cn(
                    "text-sm font-semibold tabular-nums",
                    selectedItem.change_pct > 0.01
                      ? "text-success"
                      : selectedItem.change_pct < -0.01
                        ? "text-danger"
                        : "text-muted-foreground",
                  )}
                >
                  {selectedItem.change_pct >= 0 ? "+" : ""}
                  {selectedItem.change_pct.toFixed(2)}%
                </motion.span>
              </div>

              {/* 涨跌幅可视化大条 */}
              <div className="my-3">
                <div className="relative h-8 overflow-hidden rounded-md bg-muted/30">
                  <motion.div
                    className="flex h-full items-center justify-end rounded-md px-2"
                    style={{ backgroundColor: changeToColor(selectedItem.change_pct) }}
                    animate={{
                      width: `${changeToBarWidth(selectedItem.change_pct)}%`,
                    }}
                    transition={{ duration: 0.5, ease: "easeOut" }}
                  >
                    <span className="text-xs font-bold text-white drop-shadow">
                      {selectedItem.change_pct >= 0 ? "+" : ""}
                      {selectedItem.change_pct.toFixed(2)}%
                    </span>
                  </motion.div>
                </div>
              </div>

              {/* 详细数据网格 */}
              <div className="grid grid-cols-1 gap-3 my-4 sm:grid-cols-2">
                <div className="rounded-md border border-border bg-card/50 p-3">
                  <div className="flex items-center gap-1.5 text-[11px] uppercase tracking-wider text-muted-foreground">
                    <DollarSign className="h-3 w-3" />
                    最新价格
                  </div>
                  <div className="mt-1 font-mono text-sm font-semibold tabular-nums text-foreground">
                    {selectedItem.price > 0
                      ? `$${formatPrice(selectedItem.price)}`
                      : "—"}
                  </div>
                </div>
                <div className="rounded-md border border-border bg-card/50 p-3">
                  <div className="flex items-center gap-1.5 text-[11px] uppercase tracking-wider text-muted-foreground">
                    <Activity className="h-3 w-3" />
                    24h 涨跌幅
                  </div>
                  <div
                    className={cn(
                      "mt-1 font-mono text-sm font-semibold tabular-nums",
                      selectedItem.change_pct > 0.01
                        ? "text-success"
                        : selectedItem.change_pct < -0.01
                          ? "text-danger"
                          : "text-foreground",
                    )}
                  >
                    {selectedItem.change_pct >= 0 ? "+" : ""}
                    {selectedItem.change_pct.toFixed(2)}%
                  </div>
                </div>
                <div className="rounded-md border border-border bg-card/50 p-3">
                  <div className="flex items-center gap-1.5 text-[11px] uppercase tracking-wider text-muted-foreground">
                    <Layers className="h-3 w-3" />
                    24h 成交量
                  </div>
                  <div className="mt-1 font-mono text-sm font-semibold tabular-nums text-foreground">
                    ${formatCompact(selectedItem.volume ?? 0)}
                  </div>
                </div>
                <div className="rounded-md border border-border bg-card/50 p-3">
                  <div className="flex items-center gap-1.5 text-[11px] uppercase tracking-wider text-muted-foreground">
                    <BarChart3 className="h-3 w-3" />
                    排名
                  </div>
                  <div className="mt-1 font-mono text-sm font-semibold tabular-nums text-foreground">
                    #{selectedRank ?? "-"} / {sorted.length}
                  </div>
                </div>
              </div>

              <DialogFooter className="gap-2">
                <Button variant="outline" onClick={() => setSelectedSymbol(null)}>
                  关闭
                </Button>
                <Button asChild>
                  <Link
                    href={`/trading?symbol=${encodeURIComponent(selectedItem.symbol)}`}
                  >
                    <ExternalLink className="h-4 w-4" />
                    打开交易终端
                  </Link>
                </Button>
              </DialogFooter>
            </>
          ) : (
            <DialogHeader>
              <DialogTitle>数据不可用</DialogTitle>
              <DialogDescription>
                该交易对已不在当前列表中(可能因排序变化被过滤)。
              </DialogDescription>
            </DialogHeader>
          )}
        </DialogContent>
      </Dialog>
    </div>
  );
}
