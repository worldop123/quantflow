/**
 * 仪表盘路由级加载骨架(Next.js 自动流式渲染)。
 *
 * 结构对齐 (dashboard)/page.tsx 标杆页:
 *  - 外层 max-w-7xl 容器 + 科幻 grid-bg 背景
 *  - TickerTape 占位条
 *  - 紧凑状态条骨架
 *  - KPI 行(移动一列 → lg 两列 → xl 四列)
 *  - 8 块专业面板(3 列高密度网格)
 *  - 交易员列表骨架
 */
export default function DashboardLoading() {
  return (
    <div className="relative mx-auto w-full max-w-7xl space-y-4 px-3 py-6 sm:px-6 sm:py-8 lg:px-8">
      {/* 科幻网格背景(移动端自动隐藏) */}
      <div className="pointer-events-none absolute inset-0 -z-10 overflow-hidden opacity-40">
        <div className="grid-bg absolute inset-0" />
      </div>

      {/* PageHeader 骨架 */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="space-y-2">
          <div className="skeleton-shimmer h-7 w-40 rounded-md" />
          <div className="skeleton-shimmer h-4 w-56 rounded-md" />
        </div>
        <div className="flex items-center gap-2">
          <div className="skeleton-shimmer h-9 w-[120px] rounded-md" />
          <div className="skeleton-shimmer h-9 w-20 rounded-md" />
          <div className="skeleton-shimmer h-9 w-24 rounded-md" />
        </div>
      </div>

      {/* TickerTape 行情条骨架 */}
      <div className="skeleton-shimmer h-9 w-full rounded-lg" />

      {/* 紧凑状态条骨架 */}
      <div className="skeleton-shimmer h-10 w-full rounded-lg" />

      {/* KPI 行:移动一列 → lg 两列 → xl 四列 */}
      <div className="grid grid-cols-1 gap-3 lg:grid-cols-2 xl:grid-cols-4 lg:gap-4">
        {[0, 1, 2, 3].map((i) => (
          <div
            key={i}
            className="skeleton-shimmer h-24 rounded-lg border border-border bg-card/80 p-3.5 sm:p-4"
            style={{ animationDelay: `${i * 100}ms` }}
          >
            <div className="mb-2 h-3 w-16 rounded" />
            <div className="h-7 w-24 rounded" />
          </div>
        ))}
      </div>

      {/* 8 块专业面板骨架(3 列高密度) */}
      <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
        {[0, 1, 2, 3, 4, 5].map((i) => (
          <div
            key={i}
            className="skeleton-shimmer h-[200px] rounded-lg border border-border bg-card/80"
            style={{ animationDelay: `${i * 80}ms` }}
          />
        ))}
      </div>

      {/* 交易员列表骨架 */}
      <div className="overflow-hidden rounded-lg border border-border bg-card/80">
        <div className="skeleton-shimmer h-11 w-full rounded-none border-b border-border" />
        {[0, 1, 2, 3].map((i) => (
          <div
            key={i}
            className="flex gap-3 border-b border-border/60 p-3.5 sm:p-4"
          >
            <div className="skeleton-shimmer h-4 w-28 rounded" />
            <div className="skeleton-shimmer h-4 w-16 rounded" />
            <div className="skeleton-shimmer h-4 w-12 rounded" />
            <div className="skeleton-shimmer ml-auto h-4 w-20 rounded" />
          </div>
        ))}
      </div>
    </div>
  );
}
