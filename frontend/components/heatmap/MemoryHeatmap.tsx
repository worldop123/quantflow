"use client";

/**
 * 决策复盘热力图:时间(行)× 品种(列)的决策评级矩阵。
 *
 * 评级 5 档:Buy / Overweight / Hold / Underweight / Sell,对应 5 色。
 * 基于 Apache ECharts(参考文档库/echarts.md 第三节 + piecewise visualMap)渲染。
 *
 * 依据:参考文档库/echarts.md 第 3.2 节"piecewise 分段型"。
 */

import { useMemo } from "react";
import type { EChartsOption } from "echarts";

import { EChartDynamic as EChart } from "@/components/charts/echart-dynamic";
import { formatPnL } from "@/lib/format";

export interface MemoryHeatmapCell {
  symbol: string;
  rating: string;
  pnl?: number;
}

export interface MemoryHeatmapRow {
  time: string;
  cells: MemoryHeatmapCell[];
}

export interface MemoryHeatmapProps {
  data: MemoryHeatmapRow[];
  loading?: boolean;
}

/** 5 档评级映射为数值,便于 visualMap piecewise 分段(参考文档 3.2 节)。 */
const RATING_TO_VALUE: Record<string, number> = {
  Buy: 5,
  Overweight: 4,
  Hold: 3,
  Underweight: 2,
  Sell: 1,
};

const RATING_LABEL: Record<number, string> = {
  5: "买入 Buy",
  4: "超配 Overweight",
  3: "持有 Hold",
  2: "低配 Underweight",
  1: "卖出 Sell",
};

/** 评级标准化:容忍大小写与首字母,匹配 5 档枚举。 */
function normalizeRating(rating: string): string {
  if (!rating) return "";
  const lower = rating.toLowerCase();
  const map: Record<string, string> = {
    buy: "Buy",
    overweight: "Overweight",
    hold: "Hold",
    underweight: "Underweight",
    sell: "Sell",
  };
  return map[lower] ?? rating;
}

/** 决策复盘热力图组件(基于 ECharts piecewise visualMap)。 */
export function MemoryHeatmap({ data, loading }: MemoryHeatmapProps) {
  const { rows, cols, seriesData, pnlMap } = useMemo(() => {
    const rowSet = new Set<string>();
    const colSet = new Set<string>();
    const cells: Array<[number, number, number]> = [];
    const pnls: Record<string, number | undefined> = {};
    for (const row of data) {
      rowSet.add(row.time);
      for (const c of row.cells) {
        colSet.add(c.symbol);
      }
    }
    const sortedRows = Array.from(rowSet).sort();
    const sortedCols = Array.from(colSet).sort();
    const rowIndex = new Map(sortedRows.map((r, i) => [r, i]));
    const colIndex = new Map(sortedCols.map((c, i) => [c, i]));
    for (const row of data) {
      const ri = rowIndex.get(row.time);
      if (ri === undefined) continue;
      for (const c of row.cells) {
        const ci = colIndex.get(c.symbol);
        if (ci === undefined) continue;
        const norm = normalizeRating(c.rating);
        const value = RATING_TO_VALUE[norm] ?? 0;
        cells.push([ci, ri, value]);
        pnls[`${ri}|${ci}`] = c.pnl;
      }
    }
    return {
      rows: sortedRows,
      cols: sortedCols,
      seriesData: cells,
      pnlMap: pnls,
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
        暂无决策复盘数据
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
        const [ci, ri, value] = params.value;
        const time = rows[ri] ?? "—";
        const symbol = cols[ci] ?? "—";
        const rating = RATING_LABEL[value] ?? "未知";
        const pnl = pnlMap[`${ri}|${ci}`];
        const pnlText =
          pnl !== undefined && Number.isFinite(pnl)
            ? `<br/>盈亏:${formatPnL(pnl, 2)}`
            : "";
        return `${time} · ${symbol}<br/>评级:${rating}${pnlText}`;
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
      axisLabel: {
        // 时间标签截断(去掉年份前缀)
        formatter: (val: string) => val.slice(5),
        fontSize: 10,
      },
    },
    // 分段型 visualMap(参考文档 3.2 节 piecewise)
    visualMap: {
      type: "piecewise",
      min: 0,
      max: 5,
      orient: "horizontal",
      left: "center",
      bottom: "2%",
      pieces: [
        { value: 5, label: "买入 Buy", color: "hsl(152 68% 43%)" },
        { value: 4, label: "超配 Overweight", color: "hsl(140 45% 58%)" },
        { value: 3, label: "持有 Hold", color: "hsl(45 30% 55%)" },
        { value: 2, label: "低配 Underweight", color: "hsl(20 60% 58%)" },
        { value: 1, label: "卖出 Sell", color: "hsl(0 70% 43%)" },
      ],
    },
    series: [
      {
        name: "评级",
        type: "heatmap",
        data: seriesData,
        label: { show: false },
        emphasis: {
          itemStyle: {
            shadowBlur: 10,
            shadowColor: "rgba(0,0,0,0.5)",
          },
        },
      },
    ],
  };

  return (
    <div className="w-full" aria-label="决策复盘热力图" role="grid">
      <EChart
        option={option}
        height={360}
        ariaLabel="决策复盘热力图,横轴为品种,纵轴为时间,颜色对应5档评级 Buy/Overweight/Hold/Underweight/Sell"
      />
      <p className="mt-2 text-[11px] text-muted-foreground">
        评级 5 档:Buy(深绿)→ Overweight(浅绿)→ Hold(黄)→ Underweight(橙)→ Sell(深红)。hover 可看具体评级与盈亏。
      </p>
    </div>
  );
}
