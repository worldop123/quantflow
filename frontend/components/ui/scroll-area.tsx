"use client";

import * as React from "react";
import * as ScrollAreaPrimitive from "@radix-ui/react-scroll-area";

import { cn } from "@/lib/utils";

/**
 * 2026-07-26 STAB-续5(solo-016 S-1):修复 ScrollArea 表格滚动问题。
 *
 * 根因:旧实现 Viewport 用 `h-full`,但 Root 只有 `overflow-hidden` + 用户传入的
 * `max-h-[xxx]`。`h-full` = 100% of parent height,但 Root 无显式 height(只有 max-h),
 * 所以 Viewport 的高度随内容增长,永远不会被约束 → Radix 不显示滚动条 → 内容被
 * `overflow-hidden` 截断(用户看到"只显示一半,滑不动")。
 *
 * 修复:Viewport 改用 `max-h-[inherit]`,继承 Root 的 max-h 约束。
 * 当用户设 `max-h-[640px]` 时,Viewport 也被限制在 640px,内容超出时 Radix
 * 正常显示滚动条并启用滚动。同时保留 `h-full` 作为无 max-h 时的兜底(flex 布局场景)。
 *
 * 参考:https://github.com/shadcn-ui/ui/issues/2738#issuecomment-2086846756
 */
const ScrollArea = React.forwardRef<
  React.ElementRef<typeof ScrollAreaPrimitive.Root>,
  React.ComponentPropsWithoutRef<typeof ScrollAreaPrimitive.Root>
>(({ className, children, ...props }, ref) => (
  <ScrollAreaPrimitive.Root
    ref={ref}
    className={cn(
      "relative overflow-hidden [&>[data-radix-scroll-area-viewport]]:max-h-[inherit]",
      className,
    )}
    {...props}
  >
    <ScrollAreaPrimitive.Viewport className="h-full w-full rounded-[inherit] [&>div]:!block">
      {children}
    </ScrollAreaPrimitive.Viewport>
    <ScrollBar />
    <ScrollAreaPrimitive.Corner />
  </ScrollAreaPrimitive.Root>
));
ScrollArea.displayName = ScrollAreaPrimitive.Root.displayName;

const ScrollBar = React.forwardRef<
  React.ElementRef<typeof ScrollAreaPrimitive.ScrollAreaScrollbar>,
  React.ComponentPropsWithoutRef<typeof ScrollAreaPrimitive.ScrollAreaScrollbar>
>(({ className, orientation = "vertical", ...props }, ref) => (
  <ScrollAreaPrimitive.ScrollAreaScrollbar
    ref={ref}
    orientation={orientation}
    className={cn(
      "flex touch-none select-none transition-colors",
      orientation === "vertical" &&
        "h-full w-2 border-l border-l-transparent p-[1px]",
      orientation === "horizontal" &&
        "h-2 flex-col border-t border-t-transparent p-[1px]",
      className,
    )}
    {...props}
  >
    <ScrollAreaPrimitive.ScrollAreaThumb className="relative flex-1 rounded-full bg-border hover:bg-muted-foreground/40" />
  </ScrollAreaPrimitive.ScrollAreaScrollbar>
));
ScrollBar.displayName = ScrollAreaPrimitive.ScrollAreaScrollbar.displayName;

export { ScrollArea, ScrollBar };
