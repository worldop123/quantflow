"use client";

import { useEffect, useRef, useState } from "react";

import { cn } from "@/lib/utils";

/**
 * AnimatedNumber — 数字滚动(设计系统 v2)
 *
 * 科幻感靠动效:值变化时 400ms 内插值滚动到新值,而非生硬跳变。
 * 等宽数字 + rAF 插值,性能安全;prefers-reduced-motion 时直接赋值。
 */
export interface AnimatedNumberProps {
  value: number | null | undefined;
  format?: (v: number) => string;
  /** 动画时长 ms(默认 400) */
  duration?: number;
  prefix?: string;
  suffix?: string;
  className?: string;
}

function defaultFormat(v: number): string {
  return v.toLocaleString(undefined, { maximumFractionDigits: 2 });
}

export function AnimatedNumber({
  value,
  format = defaultFormat,
  duration = 400,
  prefix,
  suffix,
  className,
}: AnimatedNumberProps) {
  const [display, setDisplay] = useState<number | null>(value ?? null);
  const fromRef = useRef<number>(value ?? 0);
  const rafRef = useRef<number>(0);

  useEffect(() => {
    if (value == null || !Number.isFinite(value)) {
      setDisplay(null);
      return;
    }
    const reduced =
      typeof window !== "undefined" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const from = fromRef.current;
    if (reduced || from === value || duration <= 0) {
      fromRef.current = value;
      setDisplay(value);
      return;
    }
    const start = performance.now();
    const tick = (now: number) => {
      const t = Math.min(1, (now - start) / duration);
      // easeOutCubic
      const eased = 1 - Math.pow(1 - t, 3);
      const current = from + (value - from) * eased;
      setDisplay(current);
      if (t < 1) {
        rafRef.current = requestAnimationFrame(tick);
      } else {
        fromRef.current = value;
      }
    };
    rafRef.current = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(rafRef.current);
  }, [value, duration]);

  if (display == null) {
    return <span className={cn("font-mono tabular-nums text-muted-foreground", className)}>—</span>;
  }
  return (
    <span className={cn("font-mono tabular-nums", className)}>
      {prefix}
      {format(display)}
      {suffix}
    </span>
  );
}
