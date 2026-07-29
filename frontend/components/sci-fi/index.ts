/**
 * 科幻 UI 组件库统一导出(solo-005 S-4;2026-07-28 S-11 精简)
 *
 * 设计系统 v2 "Mission Control" 落地后,本族仅保留两个仍被消费的组件:
 * - TickerTape:控制台概览行情无缝滚动条(app/(dashboard)/page.tsx)
 * - EmptyState:DashboardCardShell 空态(components/dashboard/dashboard-card-shell.tsx)
 *
 * 已删除的死代码(零引用,2026-07-28 全仓 import 扫描实证):
 * GlowCard / HolographicPanel / DataStream / StatusGrid / ParticleBg /
 * live-value(AnimatedNumber/FlashValue/LivePnl/LivePercent/LiveDot)/
 * Sparkline / MetricCard / TerminalPanel。
 * 等效能力由 components/terminal/(AnimatedNumber、EmptyState、LiveBadge 等)提供。
 */

export { TickerTape } from "./ticker-tape";
export { EmptyState } from "./empty-state";

export type { TickerTapeProps, TickerItem } from "./ticker-tape";
export type { EmptyStateProps } from "./empty-state";
