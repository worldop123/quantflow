/**
 * ECharts 按需引入统一注册中心 (ECharts Setup / ECharts 設置)。
 *
 * 集中注册本项目用到的图表/组件/渲染器,避免每个使用点重复注册。
 * 任何使用 ECharts 的组件只需 import 本文件即可获得已注册的实例。
 *
 * 依据:参考文档库/echarts.md 第五节"基本组件封装"。
 * 来源:https://www.npmjs.com/package/echarts-for-react (按需引入示例)
 *
 * 注册范围(按需,最小化 bundle):
 * - charts: HeatmapChart / TreemapChart(本项目热力图体系)
 * - components: GridComponent / TooltipComponent / VisualMapComponent /
 *   TitleComponent / LegendComponent / DatasetComponent
 * - renderers: CanvasRenderer(大数据量性能更优)
 */

import * as echarts from "echarts/core";

import { HeatmapChart, TreemapChart } from "echarts/charts";

import {
  GridComponent,
  TooltipComponent,
  VisualMapComponent,
  TitleComponent,
  LegendComponent,
  DatasetComponent,
} from "echarts/components";

import { CanvasRenderer } from "echarts/renderers";

// 一次性注册所有用到的 charts/components/renderers。
// echarts.use 内部幂等,重复 import 本文件不会重复注册。
echarts.use([
  HeatmapChart,
  TreemapChart,
  GridComponent,
  TooltipComponent,
  VisualMapComponent,
  TitleComponent,
  LegendComponent,
  DatasetComponent,
  CanvasRenderer,
]);

/**
 * 注册项目交易深色主题(可选 theme="trading-dark" 使用)。
 * 来源:参考文档库/echarts.md 第六节"暗色主题"建议。
 */
echarts.registerTheme("trading-dark", {
  backgroundColor: "transparent",
  textStyle: {
    color: "#e5e7eb",
  },
  title: {
    textStyle: { color: "#e5e7eb" },
    subtextStyle: { color: "#9ca3af" },
  },
  tooltip: {
    backgroundColor: "rgba(15, 23, 42, 0.92)",
    borderColor: "rgba(148, 163, 184, 0.3)",
    textStyle: { color: "#e5e7eb" },
  },
  grid: {
    containLabel: true,
  },
  categoryAxis: {
    axisLine: { lineStyle: { color: "#374151" } },
    axisTick: { lineStyle: { color: "#374151" } },
    axisLabel: { color: "#9ca3af" },
    splitLine: { show: false },
    splitArea: {
      areaStyle: {
        color: ["rgba(31, 41, 55, 0.4)", "rgba(15, 23, 42, 0.4)"],
      },
    },
  },
  valueAxis: {
    axisLine: { lineStyle: { color: "#374151" } },
    axisLabel: { color: "#9ca3af" },
    splitLine: { lineStyle: { color: "rgba(55, 65, 81, 0.4)" } },
  },
  visualMap: {
    textStyle: { color: "#9ca3af" },
  },
});

export { echarts };

/**
 * 项目统一颜色色带(盈亏场景):亏红 → 中性 → 盈绿。
 * 依据:参考文档库/echarts.md 第八节"颜色规范"。
 */
export const PNL_COLOR_BAND = ["#ef4444", "#1f2937", "#22c55e"];

/**
 * 项目统一颜色色带(胜率场景):蓝(低) → 青绿 → 绿(高)。
 */
export const WINRATE_COLOR_BAND = ["#1e3a8a", "#06b6d4", "#22c55e"];

/**
 * 项目统一颜色色带(涨跌场景):跌红 → 中性 → 涨绿。
 */
export const CHANGE_COLOR_BAND = ["#ef4444", "#1f2937", "#22c55e"];
