"use client";

/**
 * 轻量级纯 SVG 图表组件(不依赖 recharts)。
 *
 * 提供折线图 / 柱状图 / 饼图 / 热力图 / 迷你曲线,供各个看板页面直接复用。
 * 主题色沿用 Tailwind CSS 变量(hsl(var(--xxx))),深浅色主题自适应。
 */

import { cn } from "@/lib/utils";

/* ------------------------------ 折线图 ------------------------------ */

export interface LineSeries {
  /** 系列名称(用于 tooltip/legend)。 */
  name: string;
  /** 数据点 y 值序列(与 labels 一一对应)。 */
  data: Array<number | null>;
  /** 线条颜色(任意 CSS 颜色),不传则自动取色。 */
  color?: string;
  /** 是否填充线下区域。 */
  fill?: boolean;
}

export interface LineChartProps {
  /** x 轴标签(与每条 series 的 data 长度一致)。 */
  labels: string[];
  /** 多条曲线。 */
  series: LineSeries[];
  /** 高度(px)。 */
  height?: number;
  /** y 轴自定义格式化。 */
  formatY?: (v: number) => string;
  /** 是否显示图例。 */
  showLegend?: boolean;
  className?: string;
}

const DEFAULT_COLORS = [
  "hsl(var(--primary))",
  "#22c55e",
  "#f59e0b",
  "#3b82f6",
  "#a855f7",
  "#ec4899",
];

export function LineChart({
  labels,
  series,
  height = 240,
  formatY,
  showLegend = true,
  className,
}: LineChartProps) {
  const padL = 44;
  const padR = 12;
  const padT = 12;
  const padB = 24;
  const w = 800;
  const h = height;
  const innerW = w - padL - padR;
  const innerH = h - padT - padB;

  const allValues = series
    .flatMap((s) => s.data)
    .filter((v): v is number => v !== null && !Number.isNaN(v));
  const max = Math.max(0, ...allValues);
  const min = Math.min(0, ...allValues);
  const range = max - min || 1;
  const n = labels.length;

  const x = (i: number) => padL + (n <= 1 ? innerW / 2 : (i / (n - 1)) * innerW);
  const y = (v: number) => padT + innerH - ((v - min) / range) * innerH;

  // y 轴刻度(4 段)
  const yTicks = Array.from({ length: 5 }, (_, i) => min + (range * i) / 4);

  return (
    <div className={cn("w-full", className)}>
      {showLegend && series.length > 1 && (
        <div className="mb-2 flex flex-wrap items-center gap-3">
          {series.map((s, i) => (
            <div key={s.name} className="flex items-center gap-1.5 text-xs text-muted-foreground">
              <span
                className="inline-block h-2.5 w-2.5 rounded-sm"
                style={{ backgroundColor: s.color ?? DEFAULT_COLORS[i % DEFAULT_COLORS.length] }}
              />
              {s.name}
            </div>
          ))}
        </div>
      )}
      <svg viewBox={`0 0 ${w} ${h}`} className="w-full" preserveAspectRatio="none" style={{ height }}>
        {/* 网格线 + y 轴刻度 */}
        {yTicks.map((t, i) => (
          <g key={i}>
            <line
              x1={padL}
              x2={w - padR}
              y1={y(t)}
              y2={y(t)}
              stroke="hsl(var(--border))"
              strokeWidth={1}
              strokeDasharray={i === 0 ? "0" : "3 3"}
              opacity={0.5}
            />
            <text
              x={padL - 6}
              y={y(t)}
              textAnchor="end"
              dominantBaseline="middle"
              className="fill-muted-foreground"
              fontSize={10}
            >
              {formatY ? formatY(t) : formatTick(t)}
            </text>
          </g>
        ))}

        {/* x 轴标签(最多 8 个,避免拥挤) */}
        {labels.map((lab, i) => {
          const step = Math.max(1, Math.ceil(n / 8));
          if (i % step !== 0 && i !== n - 1) return null;
          return (
            <text
              key={i}
              x={x(i)}
              y={h - 6}
              textAnchor="middle"
              className="fill-muted-foreground"
              fontSize={10}
            >
              {lab}
            </text>
          );
        })}

        {/* 曲线 */}
        {series.map((s, si) => {
          const color = s.color ?? DEFAULT_COLORS[si % DEFAULT_COLORS.length];
          const pts = s.data
            .map((v, i) => (v === null || Number.isNaN(v) ? null : `${x(i)},${y(v)}`))
            .filter((p): p is string => p !== null);
          const path = pts.join(" ");
          // 填充区域路径
          const areaPath =
            pts.length > 0
              ? `M ${pts[0]} L ${pts.join(" L ")} L ${x(n - 1)},${y(min)} L ${x(0)},${y(min)} Z`
              : "";
          return (
            <g key={si}>
              {s.fill && pts.length > 0 && (
                <path d={areaPath} fill={color} opacity={0.12} />
              )}
              <polyline
                fill="none"
                stroke={color}
                strokeWidth={1.75}
                strokeLinejoin="round"
                strokeLinecap="round"
                points={path}
              />
              {/* 数据点 */}
              {s.data.map((v, i) =>
                v === null || Number.isNaN(v) ? null : (
                  <circle key={i} cx={x(i)} cy={y(v)} r={2.5} fill={color} />
                ),
              )}
            </g>
          );
        })}
      </svg>
    </div>
  );
}

function formatTick(v: number): string {
  if (Math.abs(v) >= 1_000_000) return `${(v / 1_000_000).toFixed(1)}M`;
  if (Math.abs(v) >= 1_000) return `${(v / 1_000).toFixed(1)}K`;
  return v.toFixed(Math.abs(v) < 1 && v !== 0 ? 2 : 0);
}

/* ------------------------------ 柱状图 ------------------------------ */

export interface BarSeriesItem {
  label: string;
  value: number;
  color?: string;
}

export interface BarChartProps {
  data: BarSeriesItem[];
  height?: number;
  formatValue?: (v: number) => string;
  /** 是否横向柱状图。 */
  horizontal?: boolean;
  className?: string;
}

export function BarChart({
  data,
  height = 240,
  formatValue,
  horizontal = false,
  className,
}: BarChartProps) {
  const max = Math.max(1, ...data.map((d) => d.value));

  if (horizontal) {
    return (
      <div className={cn("w-full space-y-1.5", className)} style={{ minHeight: height }}>
        {data.map((d, i) => {
          const pct = Math.max((d.value / max) * 100, d.value > 0 ? 1 : 0);
          const color = d.color ?? DEFAULT_COLORS[i % DEFAULT_COLORS.length];
          return (
            <div key={d.label} className="group flex items-center gap-2 text-xs">
              <span className="w-24 shrink-0 truncate text-muted-foreground" title={d.label}>
                {d.label}
              </span>
              <div className="relative h-5 flex-1 overflow-hidden rounded-sm bg-muted/40">
                <div
                  className="h-full rounded-sm transition-all"
                  style={{ width: `${pct}%`, backgroundColor: color }}
                />
                <span className="absolute inset-y-0 right-2 flex items-center font-mono text-[11px] text-foreground/80">
                  {formatValue ? formatValue(d.value) : formatTick(d.value)}
                </span>
              </div>
            </div>
          );
        })}
      </div>
    );
  }

  const w = 800;
  const padL = 44;
  const padR = 12;
  const padT = 12;
  const padB = 28;
  const innerW = w - padL - padR;
  const innerH = height - padT - padB;
  const n = data.length;
  const barW = n > 0 ? (innerW / n) * 0.6 : 0;
  const yTicks = Array.from({ length: 5 }, (_, i) => (max * i) / 4);

  return (
    <div className={cn("w-full", className)}>
      <svg viewBox={`0 0 ${w} ${height}`} className="w-full" preserveAspectRatio="none" style={{ height }}>
        {yTicks.map((t, i) => {
          const yy = padT + innerH - (t / max) * innerH;
          return (
            <g key={i}>
              <line
                x1={padL}
                x2={w - padR}
                y1={yy}
                y2={yy}
                stroke="hsl(var(--border))"
                strokeWidth={1}
                strokeDasharray={i === 0 ? "0" : "3 3"}
                opacity={0.5}
              />
              <text
                x={padL - 6}
                y={yy}
                textAnchor="end"
                dominantBaseline="middle"
                className="fill-muted-foreground"
                fontSize={10}
              >
                {formatValue ? formatValue(t) : formatTick(t)}
              </text>
            </g>
          );
        })}
        {data.map((d, i) => {
          const cx = padL + (n <= 1 ? innerW / 2 : (i + 0.5) * (innerW / n));
          const bh = (d.value / max) * innerH;
          const color = d.color ?? DEFAULT_COLORS[i % DEFAULT_COLORS.length];
          return (
            <g key={d.label}>
              <rect
                x={cx - barW / 2}
                y={padT + innerH - bh}
                width={barW}
                height={Math.max(bh, 0)}
                fill={color}
                rx={2}
              />
              <text
                x={cx}
                y={height - 8}
                textAnchor="middle"
                className="fill-muted-foreground"
                fontSize={10}
              >
                {d.label}
              </text>
              <title>
                {d.label}: {formatValue ? formatValue(d.value) : d.value}
              </title>
            </g>
          );
        })}
      </svg>
    </div>
  );
}

/* ------------------------------ 饼图 ------------------------------ */

export interface PieSlice {
  label: string;
  value: number;
  color?: string;
}

export interface PieChartProps {
  data: PieSlice[];
  /** 直径(px)。 */
  size?: number;
  /** 是否环形。 */
  donut?: boolean;
  className?: string;
  /** 是否显示右侧图例(移动端可关闭以避免溢出)。 */
  showLegend?: boolean;
}

export function PieChart({ data, size = 200, donut = true, className, showLegend = true }: PieChartProps) {
  const total = data.reduce((s, d) => s + Math.max(d.value, 0), 0) || 1;
  const r = size / 2;
  const cx = r;
  const cy = r;
  const innerR = donut ? r * 0.55 : 0;

  let acc = 0;
  const slices = data.map((d, i) => {
    const v = Math.max(d.value, 0);
    const start = (acc / total) * Math.PI * 2 - Math.PI / 2;
    acc += v;
    const end = (acc / total) * Math.PI * 2 - Math.PI / 2;
    const large = end - start > Math.PI ? 1 : 0;
    const x1 = cx + r * Math.cos(start);
    const y1 = cy + r * Math.sin(start);
    const x2 = cx + r * Math.cos(end);
    const y2 = cy + r * Math.sin(end);
    const xi2 = cx + innerR * Math.cos(end);
    const yi2 = cy + innerR * Math.sin(end);
    const xi1 = cx + innerR * Math.cos(start);
    const yi1 = cy + innerR * Math.sin(start);
    const path = donut
      ? `M ${x1} ${y1} A ${r} ${r} 0 ${large} 1 ${x2} ${y2} L ${xi2} ${yi2} A ${innerR} ${innerR} 0 ${large} 0 ${xi1} ${yi1} Z`
      : `M ${cx} ${cy} L ${x1} ${y1} A ${r} ${r} 0 ${large} 1 ${x2} ${y2} Z`;
    return {
      ...d,
      path,
      color: d.color ?? DEFAULT_COLORS[i % DEFAULT_COLORS.length],
      pct: (v / total) * 100,
    };
  });

  return (
    <div className={cn(
      "flex items-center gap-4",
      !showLegend && "flex-col justify-center gap-1",
      className,
    )}>
      <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`} className="shrink-0">
        {slices.map((s, i) => (
          <path
            key={i}
            d={s.path}
            fill={s.color}
            stroke="hsl(var(--card))"
            strokeWidth={1.5}
          >
            <title>
              {s.label}: {s.value} ({s.pct.toFixed(1)}%)
            </title>
          </path>
        ))}
        {donut && (
          <text
            x={cx}
            y={cy - 4}
            textAnchor="middle"
            className="fill-foreground"
            fontSize={13}
            fontWeight={600}
          >
            {formatTick(total)}
          </text>
        )}
        {donut && (
          <text
            x={cx}
            y={cy + 12}
            textAnchor="middle"
            className="fill-muted-foreground"
            fontSize={10}
          >
            合计
          </text>
        )}
      </svg>
      {showLegend && (
        <div className="flex-1 space-y-1">
          {slices.map((s, i) => (
            <div key={i} className="flex items-center justify-between gap-2 text-xs">
              <div className="flex min-w-0 items-center gap-1.5">
                <span
                  className="inline-block h-2.5 w-2.5 shrink-0 rounded-sm"
                  style={{ backgroundColor: s.color }}
                />
                <span className="truncate text-muted-foreground" title={s.label}>
                  {s.label}
                </span>
              </div>
              <span className="font-mono tabular-nums text-foreground">
                {formatTick(s.value)}{" "}
                <span className="text-muted-foreground">({s.pct.toFixed(1)}%)</span>
              </span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

/* ------------------------------ 热力图 ------------------------------ */

export interface HeatmapCell {
  /** 行标签。 */
  row: string;
  /** 列标签。 */
  col: string;
  value: number;
}

export interface HeatmapProps {
  /** 行标签集合(决定行顺序)。 */
  rows: string[];
  /** 列标签集合(决定列顺序)。 */
  cols: string[];
  cells: HeatmapCell[];
  /** 颜色域:[minColor, maxColor](任意 CSS 颜色)。 */
  colorDomain?: [string, string];
  /** 数值格式化。 */
  formatValue?: (v: number) => string;
  className?: string;
}

/** 在两个十六进制颜色之间插值。 */
function lerpColor(a: string, b: string, t: number): string {
  const pa = a.startsWith("#") ? hexToRgb(a) : parseHslToRgb(a);
  const pb = b.startsWith("#") ? hexToRgb(b) : parseHslToRgb(b);
  if (!pa || !pb) return b;
  const r = Math.round(pa[0] + (pb[0] - pa[0]) * t);
  const g = Math.round(pa[1] + (pb[1] - pa[1]) * t);
  const bl = Math.round(pa[2] + (pb[2] - pa[2]) * t);
  return `rgb(${r}, ${g}, ${bl})`;
}

function hexToRgb(hex: string): [number, number, number] | null {
  const m = /^#([0-9a-f]{6})$/i.exec(hex);
  if (!m) return null;
  const n = parseInt(m[1], 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

/** 简易 hsl(...) 解析为 rgb(忽略 alpha 与百分比单位)。 */
function parseHslToRgb(s: string): [number, number, number] | null {
  const m = /hsl\(\s*([-\d.]+)\s+([-\d.]+)%\s+([-\d.]+)%/.exec(s);
  if (!m) return [128, 128, 128];
  const h = parseFloat(m[1]) / 360;
  const sat = parseFloat(m[2]) / 100;
  const l = parseFloat(m[3]) / 100;
  const hue2rgb = (p: number, q: number, t: number) => {
    if (t < 0) t += 1;
    if (t > 1) t -= 1;
    if (t < 1 / 6) return p + (q - p) * 6 * t;
    if (t < 1 / 2) return q;
    if (t < 2 / 3) return p + (q - p) * (2 / 3 - t) * 6;
    return p;
  };
  let r: number;
  let g: number;
  let b: number;
  if (sat === 0) {
    r = g = b = l;
  } else {
    const q = l < 0.5 ? l * (1 + sat) : l + sat - l * sat;
    const p = 2 * l - q;
    r = hue2rgb(p, q, h + 1 / 3);
    g = hue2rgb(p, q, h);
    b = hue2rgb(p, q, h - 1 / 3);
  }
  return [Math.round(r * 255), Math.round(g * 255), Math.round(b * 255)];
}

export function Heatmap({
  rows,
  cols,
  cells,
  colorDomain = ["#1e3a8a", "#22c55e"],
  formatValue,
  className,
}: HeatmapProps) {
  const values = cells.map((c) => c.value);
  const max = Math.max(1, ...values);
  const min = Math.min(0, ...values);
  const range = max - min || 1;
  const cellMap = new Map<string, HeatmapCell>();
  cells.forEach((c) => cellMap.set(`${c.row}|${c.col}`, c));

  const rowH = 28;
  const colW = 56;
  const padL = 64;
  const padT = 28;
  const w = padL + cols.length * colW + 12;
  const h = padT + rows.length * rowH + 12;

  return (
    <div className={cn("w-full overflow-x-auto", className)}>
      <svg viewBox={`0 0 ${w} ${h}`} className="w-full" style={{ minWidth: w, height: h }}>
        {/* 列标签 */}
        {cols.map((c, i) => (
          <text
            key={c}
            x={padL + i * colW + colW / 2}
            y={padT - 8}
            textAnchor="middle"
            className="fill-muted-foreground"
            fontSize={10}
          >
            {c}
          </text>
        ))}
        {/* 行标签 + 单元格 */}
        {rows.map((r, ri) => (
          <g key={r}>
            <text
              x={padL - 6}
              y={padT + ri * rowH + rowH / 2}
              textAnchor="end"
              dominantBaseline="middle"
              className="fill-muted-foreground"
              fontSize={10}
            >
              {r}
            </text>
            {cols.map((c, ci) => {
              const cell = cellMap.get(`${r}|${c}`);
              const v = cell?.value ?? 0;
              const t = (v - min) / range;
              const color = lerpColor(colorDomain[0], colorDomain[1], t);
              return (
                <g key={`${r}-${c}`}>
                  <rect
                    x={padL + ci * colW + 1}
                    y={padT + ri * rowH + 1}
                    width={colW - 2}
                    height={rowH - 2}
                    fill={color}
                    rx={3}
                    opacity={cell ? 0.85 : 0.15}
                  >
                    {cell && (
                      <title>
                        {r} · {c}: {formatValue ? formatValue(v) : v}
                      </title>
                    )}
                  </rect>
                  {cell && (
                    <text
                      x={padL + ci * colW + colW / 2}
                      y={padT + ri * rowH + rowH / 2}
                      textAnchor="middle"
                      dominantBaseline="middle"
                      className="fill-foreground"
                      fontSize={9}
                      fontWeight={500}
                    >
                      {formatValue ? formatValue(v) : v.toFixed(1)}
                    </text>
                  )}
                </g>
              );
            })}
          </g>
        ))}
      </svg>
    </div>
  );
}

/* ------------------------------ 迷你曲线 ------------------------------ */

export interface SparklineProps {
  data: number[];
  /** 固定宽度(px);不传则 w-full 拉伸。 */
  width?: number;
  /** 高度。 */
  height?: number;
  /** 线条颜色。 */
  color?: string;
  /** 是否填充。 */
  fill?: boolean;
  /** 末点呼吸脉冲(实时数据语义)。 */
  pulse?: boolean;
  className?: string;
}

export function Sparkline({
  data,
  width,
  height = 36,
  color = "hsl(var(--primary))",
  fill = true,
  pulse = false,
  className,
}: SparklineProps) {
  const w = width ?? 120;
  const pad = 2;
  if (data.length === 0) {
    return <div className={cn("text-xs text-muted-foreground", className)}>—</div>;
  }
  const max = Math.max(...data);
  const min = Math.min(...data);
  const range = max - min || 1;
  const n = data.length;
  const x = (i: number) => pad + (n <= 1 ? (w - pad * 2) / 2 : (i / (n - 1)) * (w - pad * 2));
  const y = (v: number) => pad + (1 - (v - min) / range) * (height - pad * 2);
  const pts = data.map((v, i) => `${x(i)},${y(v)}`).join(" ");
  const areaPath = `M ${x(0)},${y(min)} L ${pts} L ${x(n - 1)},${y(min)} Z`;
  return (
    <svg
      viewBox={`0 0 ${w} ${height}`}
      className={cn(width ? "shrink-0" : "w-full", className)}
      preserveAspectRatio="none"
      style={width ? { width, height } : { height }}
    >
      {fill && <path d={areaPath} fill={color} opacity={0.15} />}
      <polyline
        fill="none"
        stroke={color}
        strokeWidth={1.5}
        strokeLinejoin="round"
        strokeLinecap="round"
        points={pts}
      />
      {pulse && (
        <circle
          cx={x(n - 1)}
          cy={y(data[n - 1])}
          r={2.5}
          fill={color}
          className="animate-pulse"
        />
      )}
    </svg>
  );
}
