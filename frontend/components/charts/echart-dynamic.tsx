"use client";

/**
 * EChart 的 SSR 安全版本 (SSR-safe EChart / SSR 安全版本)。
 *
 * ECharts 强依赖 window/document,在 Next.js SSR 期间直接 import 会报
 * `window is not defined`。本文件用 `next/dynamic` + `ssr:false` 包装,
 * 确保仅在客户端 hydrate 后加载 ECharts。
 *
 * 依据:参考文档库/echarts.md 第七节"7.4 SSR / hydration 问题"。
 * 来源:https://nextjs.org/docs/app/building-your-application/optimizing/lazy-loading
 *
 * 用法(在任意 client/server 组件中均可):
 *   import { EChartDynamic as EChart } from "@/components/charts/echart-dynamic";
 *   <EChart option={...} height={320} />
 *
 * 加载中显示骨架(默认 320px 高度,可通过 fallbackHeight 调整)。
 */

import dynamic from "next/dynamic";

import { Loader2 } from "lucide-react";

export const EChartDynamic = dynamic(
  () => import("./echart").then((m) => m.EChart),
  {
    ssr: false,
    loading: () => (
      <div className="flex h-64 w-full items-center justify-center text-muted-foreground">
        <Loader2 className="h-5 w-5 animate-spin" />
      </div>
    ),
  },
);

export default EChartDynamic;
