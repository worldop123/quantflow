import * as React from "react";

import { cn } from "@/lib/utils";

/**
 * Textarea 组件 — 多行文本输入框。
 *
 * 样式与 Input 保持一致(同边框/背景/圆角/focus ring),
 * 仅高度自适应内容(rows 控制),用于描述、JSON 编辑等场景。
 *
 * 用法:
 *   <Textarea value={text} onChange={...} rows={4} placeholder="..." />
 */
export interface TextareaProps
  extends React.TextareaHTMLAttributes<HTMLTextAreaElement> {}

const Textarea = React.forwardRef<HTMLTextAreaElement, TextareaProps>(
  ({ className, ...props }, ref) => {
    return (
      <textarea
        ref={ref}
        className={cn(
          "flex min-h-[80px] w-full rounded-md border border-input bg-background/40 px-3 py-2 text-sm shadow-sm transition-colors placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring focus-visible:border-ring disabled:cursor-not-allowed disabled:opacity-50",
          className,
        )}
        {...props}
      />
    );
  },
);
Textarea.displayName = "Textarea";

export { Textarea };
