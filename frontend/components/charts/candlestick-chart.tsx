"use client";

import {
  forwardRef,
  useEffect,
  useImperativeHandle,
  useRef,
} from "react";
import {
  createChart,
  ColorType,
  CrosshairMode,
  type IChartApi,
  type ISeriesApi,
  type UTCTimestamp,
} from "lightweight-charts";

import { cn } from "@/lib/utils";

export interface Candle {
  time: number; // 秒级 UTC 时间戳
  open: number;
  high: number;
  low: number;
  close: number;
  volume?: number;
}

export interface CandlestickChartHandle {
  setData: (candles: Candle[]) => void;
  update: (candle: Candle) => void;
  clear: () => void;
}

interface CandlestickChartProps {
  className?: string;
}

/** 深色主题常量,与全局交易主题对齐。 */
const COLORS = {
  text: "#64748b",
  grid: "rgba(148,163,184,0.06)",
  border: "#1e2530",
  up: "#22c55e",
  down: "#ef4444",
  upVol: "rgba(34,197,94,0.4)",
  downVol: "rgba(239,68,68,0.4)",
};

/**
 * K 线图组件(封装 lightweight-charts v4)。
 * 深色主题、蜡烛图 + 成交量柱,支持实时更新最新 K 线,响应式尺寸。
 * 通过 ref 暴露 setData / update / clear 命令式接口。
 */
export const CandlestickChart = forwardRef<
  CandlestickChartHandle,
  CandlestickChartProps
>(function CandlestickChart({ className }, ref) {
  const containerRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const candleSeriesRef = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const volumeSeriesRef = useRef<ISeriesApi<"Histogram"> | null>(null);

  useEffect(() => {
    if (!containerRef.current) return;

    const chart = createChart(containerRef.current, {
      layout: {
        background: { type: ColorType.Solid, color: "transparent" },
        textColor: COLORS.text,
        fontSize: 11,
        fontFamily:
          'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace',
      },
      grid: {
        vertLines: { color: COLORS.grid },
        horzLines: { color: COLORS.grid },
      },
      rightPriceScale: {
        borderColor: COLORS.border,
        scaleMargins: { top: 0.1, bottom: 0.25 },
      },
      timeScale: {
        borderColor: COLORS.border,
        timeVisible: true,
        secondsVisible: false,
      },
      crosshair: {
        mode: CrosshairMode.Normal,
        vertLine: { color: "#475569", width: 1, style: 2, labelBackgroundColor: "#1e293b" },
        horzLine: { color: "#475569", width: 1, style: 2, labelBackgroundColor: "#1e293b" },
      },
      autoSize: true,
    });
    chartRef.current = chart;

    const candleSeries = chart.addCandlestickSeries({
      upColor: COLORS.up,
      downColor: COLORS.down,
      borderUpColor: COLORS.up,
      borderDownColor: COLORS.down,
      wickUpColor: COLORS.up,
      wickDownColor: COLORS.down,
      priceFormat: { type: "price", precision: 2, minMove: 0.01 },
    });
    candleSeriesRef.current = candleSeries;

    const volumeSeries = chart.addHistogramSeries({
      priceFormat: { type: "volume" },
      priceScaleId: "vol",
    });
    chart.priceScale("vol").applyOptions({
      scaleMargins: { top: 0.82, bottom: 0 },
    });
    volumeSeriesRef.current = volumeSeries;

    return () => {
      chart.remove();
      chartRef.current = null;
      candleSeriesRef.current = null;
      volumeSeriesRef.current = null;
    };
  }, []);

  useImperativeHandle(
    ref,
    (): CandlestickChartHandle => ({
      setData(candles) {
        if (!candleSeriesRef.current || !volumeSeriesRef.current) return;
        const sorted = [...candles].sort((a, b) => a.time - b.time);
        candleSeriesRef.current.setData(
          sorted.map((c) => ({
            time: c.time as UTCTimestamp,
            open: c.open,
            high: c.high,
            low: c.low,
            close: c.close,
          })),
        );
        volumeSeriesRef.current.setData(
          sorted.map((c) => ({
            time: c.time as UTCTimestamp,
            value: c.volume ?? 0,
            color: c.close >= c.open ? COLORS.upVol : COLORS.downVol,
          })),
        );
        chartRef.current?.timeScale().fitContent();
      },
      update(candle) {
        if (!candleSeriesRef.current || !volumeSeriesRef.current) return;
        candleSeriesRef.current.update({
          time: candle.time as UTCTimestamp,
          open: candle.open,
          high: candle.high,
          low: candle.low,
          close: candle.close,
        });
        volumeSeriesRef.current.update({
          time: candle.time as UTCTimestamp,
          value: candle.volume ?? 0,
          color: candle.close >= candle.open ? COLORS.upVol : COLORS.downVol,
        });
      },
      clear() {
        candleSeriesRef.current?.setData([]);
        volumeSeriesRef.current?.setData([]);
      },
    }),
    [],
  );

  return (
    <div
      ref={containerRef}
      className={cn("h-full w-full", className)}
    />
  );
});
