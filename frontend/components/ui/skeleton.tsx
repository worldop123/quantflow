import { cn } from "@/lib/utils";

/**
 * 骨架屏组件 — 页面/卡片/表格加载态占位。
 *
 * QF-UI-2026:改用 shimmer 流光动画(替代默认 animate-pulse 脉冲),
 * 视觉更现代(类似 Linear/Vercel 风格),流动方向从左到右。
 *
 * 用法:
 *   <Skeleton className="h-4 w-24" />           // 单行占位
 *   <Skeleton className="h-32 w-full rounded-lg" /> // 卡片占位
 */
function Skeleton({ className, ...props }: React.HTMLAttributes<HTMLDivElement>) {
  return (
    <div
      className={cn("skeleton-shimmer rounded-md", className)}
      {...props}
    />
  );
}

export { Skeleton };
