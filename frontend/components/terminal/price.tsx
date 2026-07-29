"use client";

import { ArrowDown, ArrowUp } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { cn } from "@/lib/utils";

/**
 * Price — 实时价格(设计系统 v2)
 *
 * 科幻感靠动效:数值变化瞬间红绿 flash + 方向箭头闪现。
 * flash 动画类复用 globals.css 的 price-flash-up/down(0.6s ease-out)。
 * 数值等宽 tabular-nums 防止跳动时布局抖动。
 */
export interface PriceProps {
  value: number | null | undefined;
  /** 格式化(默认 toLocaleString 2-8 位有效小数) */
  format?: (v: number) => string;
  /** 前缀(如 $) */
  prefix?: string;
  /** 后缀(如 USDT) */
  suffix?: string;
  /** 变动方向箭头(默认 true) */
  arrow?: boolean;
  /** 常驻着色:按相对 reference 涨跌红绿;不传则仅 flash 时着色 */
  tone?: "auto" | "neutral";
  className?: string;
}

function defaultFormat(v: number): string {
  const abs = Math.abs(v);
  const digits = abs >= 1000 ? 2 : abs >= 1 ? 4 : 8;
  return v.toLocaleString(undefined, { maximumFractionDigits: digits });
}

export function Price({
  value,
  format = defaultFormat,
  prefix,
  suffix,
  arrow = true,
  tone = "auto",
  className,
}: PriceProps) {
  const prevRef = useRef<number | null>(null);
  const [dir, setDir] = useState<"up" | "down" | null>(null);

  useEffect(() => {
    if (value == null || !Number.isFinite(value)) return;
    const prev = prevRef.current;
    if (prev != null && value !== prev) {
      setDir(value > prev ? "up" : "down");
      const t = setTimeout(() => setDir(null), 700);
      prevRef.current = value;
      return () => clearTimeout(t);
    }
    prevRef.current = value;
  }, [value]);

  if (value == null || !Number.isFinite(value)) {
    return <span className={cn("font-mono tabular-nums text-muted-foreground", className)}>—</span>;
  }

  const toneClass =
    tone === "neutral"
      ? "text-foreground"
      : dir === "up"
        ? "text-success"
        : dir === "down"
          ? "text-danger"
          : "text-foreground";

  return (
    <span
      className={cn(
        "inline-flex items-center gap-1 font-mono tabular-nums transition-colors",
        toneClass,
        dir === "up" && "price-flash-up",
        dir === "down" && "price-flash-down",
        className,
      )}
    >
      {arrow && dir === "up" ? <ArrowUp className="h-3 w-3 text-success" aria-hidden /> : null}
      {arrow && dir === "down" ? <ArrowDown className="h-3 w-3 text-danger" aria-hidden /> : null}
      {prefix}
      {format(value)}
      {suffix ? <span className="ml-0.5 text-xs text-muted-foreground">{suffix}</span> : null}
    </span>
  );
}
