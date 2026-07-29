/**
 * QuantFlow 设计系统 v2 "Mission Control" — 统一组件族
 * solo-20260728-001。页面一律从这里取组件,禁止手写散乱布局。
 */

export { PageShell, type PageShellProps } from "./page-shell";
export { Section, type SectionProps } from "./section";
export { KpiStrip, type KpiStripProps, type KpiItem } from "./kpi-strip";
export { DataTable, type DataTableProps, type ColumnDef } from "./data-table";
export { EmptyState, type EmptyStateProps } from "./empty-state";
export { LiveBadge, type LiveBadgeProps } from "./live-badge";
export { Price, type PriceProps } from "./price";
export { AnimatedNumber, type AnimatedNumberProps } from "./animated-number";
// Sparkline 实现位于 charts/mini-charts,此处再导出以保持设计系统单一入口
// (sci-fi/sparkline 已删除,positions/ai/strategies 等页从本入口消费)。
export { Sparkline, type SparklineProps } from "../charts/mini-charts";
