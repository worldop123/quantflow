"use client";

/**
 * ECharts 通用封装组件 (ECharts Wrapper / ECharts 封裝)。
 *
 * - 内部使用 echarts-for-react/lib/core + 按需引入(见 ./echarts-setup.ts)。
 * - 默认主题 "trading-dark"(已注册于 echarts-setup.ts)。
 * - 内置容器尺寸自适应(echarts-for-react 默认带 ResizeObserver)。
 * - option 变更时 notMerge=true 全量替换,避免脏状态(参考文档第七节"7.6 notMerge")。
 *
 * 依据:参考文档库/echarts.md 第五节"与 React 集成"。
 * 来源:https://www.npmjs.com/package/echarts-for-react
 *
 * 用法:
 *   import { EChart } from "@/components/charts/echart";
 *   <EChart option={heatmapOption} height={320} />
 *
 * 注意:ECharts 依赖 DOM,在 SSR 期间不渲染。Next.js 中如需禁用 SSR,可用
 * next/dynamic 包裹本组件(`dynamic(() => import("./echart"), { ssr:false })`),
 * 但本组件已标 "use client",客户端 hydrate 后即可正常初始化。
 */

import type { CSSProperties } from "react";
import ReactEChartsCore from "echarts-for-react/lib/core";
import type { EChartsOption } from "echarts";

import { echarts } from "./echarts-setup";

export interface EChartProps {
  /** ECharts option 配置对象。 */
  option: EChartsOption;
  /** 容器高度(px 或 CSS 字符串),默认 320。 */
  height?: number | string;
  /** 容器宽度,默认 "100%"。 */
  width?: number | string;
  /** 主题名,默认 "trading-dark"(已注册)。 */
  theme?: string;
  /** 是否与上次 option 合并(默认 false 全量替换)。 */
  notMerge?: boolean;
  /** 是否延迟更新(默认 true)。 */
  lazyUpdate?: boolean;
  /** 实例就绪回调。 */
  onReady?: (instance: ReturnType<ReactEChartsCore["getEchartsInstance"]>) => void;
  /** 事件字典,如 { click: fn }。 */
  onEvents?: Record<string, (params: unknown) => void>;
  /** 自定义 className。 */
  className?: string;
  /** 自定义 style(会与默认宽高合并)。 */
  style?: CSSProperties;
  /** 无障碍 aria-label 描述(自动写入 option.aria)。 */
  ariaLabel?: string;
}

export function EChart({
  option,
  height = 320,
  width = "100%",
  theme = "trading-dark",
  notMerge = true,
  lazyUpdate = true,
  onReady,
  onEvents,
  className,
  style,
  ariaLabel,
}: EChartProps) {
  // 注入 aria 配置(参考文档第六节"6.4 无障碍 aria-label")
  const finalOption: EChartsOption = ariaLabel
    ? {
        aria: {
          enabled: true,
          label: {
            enabled: true,
            description: ariaLabel,
          },
        },
        ...option,
      }
    : option;

  return (
    <ReactEChartsCore
      echarts={echarts}
      option={finalOption}
      notMerge={notMerge}
      lazyUpdate={lazyUpdate}
      theme={theme}
      onChartReady={onReady}
      onEvents={onEvents}
      style={{ height, width, ...style }}
      className={className}
    />
  );
}

export default EChart;
