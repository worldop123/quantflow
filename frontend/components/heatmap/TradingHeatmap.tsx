"use client";

/**
 * 交易热力图:品种(行)× 时间段(列)的盈亏矩阵。
 *
 * 颜色:绿(盈)→ 红(亏)渐变,深浅表示幅度。
 * 基于 Apache ECharts(参考文档库/echarts.md 第三节)渲染,按需引入。
 *
 * 依据:参考文档库/echarts.md 第三节"热力图 Heatmap" + 第八节"本项目集成要点"。
 * 来源:https://echarts.apache.org/examples/zh/editor.html?c=heatmap-cartesian
 */

import { useMemo } from "react";
import type { EChartsOption } from "echarts";

import { EChartDynamic as EChart } from "@/components/charts/echart-dynamic";
import { PNL_COLOR_BAND } from "@/components/charts/echarts-setup";
import { formatPnL } from "@/lib/format";

export interface TradingHeatmapCell {
  time: string;
  pnl: number;
  count: number;
}

export interface TradingHeatmapRow {
  symbol: string;
  cells: TradingHeatmapCell[];
}

export interface TradingHeatmapProps {
  data: TradingHeatmapRow[];
  loading?: boolean;
}

/** 交易热力图组件(基于 ECharts)。 */
export function TradingHeatmap({ data, loading }: TradingHeatmapProps) {
  const { rows, cols, seriesData, min, max } = useMemo(() => {
    const rowSet = new Set<string>();
    const colSet = new Set<string>();
    const cells: Array<[number, number, number]> = [];
    let mn = 0;
    let mx = 0;
    for (const row of data) {
      rowSet.add(row.symbol);
    }
    for (const row of data) {
      for (const c of row.cells) {
        colSet.add(c.time);
        if (Number.isFinite(c.pnl)) {
          mn = Math.min(mn, c.pnl);
          mx = Math.max(mx, c.pnl);
        }
      }
    }
    // 类目排序:品种字母序,时间字符串序
    const sortedRows = Array.from(rowSet).sort();
    const sortedCols = Array.from(colSet).sort();
    const rowIndex = new Map(sortedRows.map((r, i) => [r, i]));
    const colIndex = new Map(sortedCols.map((c, i) => [c, i]));
    for (const row of data) {
      const ri = rowIndex.get(row.symbol);
      if (ri === undefined) continue;
      for (const c of row.cells) {
        const ci = colIndex.get(c.time);
        if (ci === undefined) continue;
        // 数据格式:[xIndex, yIndex, value](参考文档 3.1 节)
        cells.push([ci, ri, Number.isFinite(c.pnl) ? c.pnl : 0]);
      }
    }
    // 对称色域:|min| 与 |max| 取大,确保 0 为中性色
    const absMax = Math.max(Math.abs(mn), Math.abs(mx), 1);
    return {
      rows: sortedRows,
      cols: sortedCols,
      seriesData: cells,
      min: -absMax,
      max: absMax,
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
        暂无交易盈亏数据
      </div>
    );
  }

  // option 构造依据:参考文档库/echarts.md 第 3.3 节"完整热力图示例"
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
        const [ci, ri, value] = params.value;
        const symbol = rows[ri] ?? "—";
        const time = cols[ci] ?? "—";
        return `${symbol} · ${time}<br/>盈亏:${formatPnL(value, 2)}`;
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
      axisLabel: {
        // 时间标签截断(去掉年份前缀)
        formatter: (val: string) => val.slice(5),
        fontSize: 10,
      },
    },
    yAxis: {
      type: "category",
      data: rows,
      splitArea: { show: true },
      axisLabel: { fontSize: 10 },
    },
    visualMap: {
      min,
      max,
      calculable: true,
      orient: "horizontal",
      left: "center",
      bottom: "2%",
      inRange: { color: PNL_COLOR_BAND },
    },
    series: [
      {
        name: "盈亏",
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
    <div className="w-full" aria-label="交易盈亏热力图" role="grid">
      <EChart
        option={option}
        height={360}
        ariaLabel="交易盈亏热力图,横轴为时间段,纵轴为品种,颜色由亏红渐变到盈绿"
      />
      <p className="mt-2 text-[11px] text-muted-foreground">
        颜色越红亏损越大,越绿盈利越大。hover 可看具体数值。
      </p>
    </div>
  );
}
