"use client";

/**
 * 策略热力图:策略(行)× 品种(列)的胜率矩阵。
 *
 * 颜色:蓝(低胜率)→ 绿(高胜率)渐变。
 * 基于 Apache ECharts(参考文档库/echarts.md 第三节)渲染。
 *
 * 依据:参考文档库/echarts.md 第三节 + WINRATE_COLOR_BAND。
 */

import { useMemo } from "react";
import type { EChartsOption } from "echarts";

import { EChartDynamic as EChart } from "@/components/charts/echart-dynamic";
import { WINRATE_COLOR_BAND } from "@/components/charts/echarts-setup";
import { formatNumber } from "@/lib/format";

export interface StrategyHeatmapCell {
  symbol: string;
  win_rate: number;
  trades: number;
}

export interface StrategyHeatmapRow {
  strategy: string;
  cells: StrategyHeatmapCell[];
}

export interface StrategyHeatmapProps {
  data: StrategyHeatmapRow[];
  loading?: boolean;
}

/** 策略热力图组件(基于 ECharts)。 */
export function StrategyHeatmap({ data, loading }: StrategyHeatmapProps) {
  const { rows, cols, seriesData, tradeMap } = useMemo(() => {
    const rowSet = new Set<string>();
    const colSet = new Set<string>();
    const cells: Array<[number, number, number]> = [];
    const trades: Record<string, number> = {};
    for (const row of data) {
      rowSet.add(row.strategy);
      for (const c of row.cells) {
        colSet.add(c.symbol);
      }
    }
    const sortedRows = Array.from(rowSet).sort();
    const sortedCols = Array.from(colSet).sort();
    const rowIndex = new Map(sortedRows.map((r, i) => [r, i]));
    const colIndex = new Map(sortedCols.map((c, i) => [c, i]));
    for (const row of data) {
      const ri = rowIndex.get(row.strategy);
      if (ri === undefined) continue;
      for (const c of row.cells) {
        const ci = colIndex.get(c.symbol);
        if (ci === undefined) continue;
        // win_rate 0~1,转为百分比作为 visualMap 值
        const wr = Number.isFinite(c.win_rate) ? c.win_rate * 100 : 0;
        cells.push([ci, ri, wr]);
        trades[`${ri}|${ci}`] = c.trades;
      }
    }
    return {
      rows: sortedRows,
      cols: sortedCols,
      seriesData: cells,
      tradeMap: trades,
    };
  }, [data]);

  if (loading) {
    return (
      <div className="flex h-64 items-center justify-center text-sm text-muted-foreground">
        加载中...
      </div>
    );
  }

  if (data.length === 0 || cols.length === 0) {
    return (
      <div className="flex h-64 items-center justify-center text-sm text-muted-foreground">
        暂无策略胜率数据
      </div>
    );
  }

  const option: EChartsOption = {
    // QF-P2-7:平滑过渡动画
    animation: true,
    animationDuration: 800,
    animationDurationUpdate: 600,
    animationEasing: "cubicOut",
    animationEasingUpdate: "cubicOut",
    tooltip: {
      position: "top",
      formatter: (p: unknown) => {
        const params = p as { value: [number, number, number] };
        const [ci, ri, wr] = params.value;
        const strategy = rows[ri] ?? "—";
        const symbol = cols[ci] ?? "—";
        const trades = tradeMap[`${ri}|${ci}`] ?? 0;
        return `${strategy} · ${symbol}<br/>胜率:${formatNumber(wr, 1)}%<br/>交易笔数:${trades}`;
      },
    },
    grid: {
      height: "60%",
      top: "8%",
      left: "3%",
      right: "3%",
      containLabel: true,
    },
    xAxis: {
      type: "category",
      data: cols,
      splitArea: { show: true },
      axisLabel: { fontSize: 10 },
    },
    yAxis: {
      type: "category",
      data: rows,
      splitArea: { show: true },
      axisLabel: { fontSize: 10 },
    },
    visualMap: {
      min: 0,
      max: 100,
      calculable: true,
      orient: "horizontal",
      left: "center",
      bottom: "2%",
      inRange: { color: WINRATE_COLOR_BAND },
    },
    series: [
      {
        name: "胜率",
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

  return (
    <div className="w-full" aria-label="策略胜率热力图" role="grid">
      <EChart
        option={option}
        height={360}
        ariaLabel="策略胜率热力图,横轴为品种,纵轴为策略,颜色由蓝(低胜率)渐变到绿(高胜率)"
      />
      <p className="mt-2 text-[11px] text-muted-foreground">
        颜色越蓝胜率越低,越绿胜率越高。hover 可看胜率与交易笔数。
      </p>
    </div>
  );
}
