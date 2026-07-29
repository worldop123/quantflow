"use client";

/**
 * solo-017(2026-07-26):插件自定义 UI 渲染器。
 *
 * 设计动机:
 * - 旧版插件详情页仅渲染 `config_schema` 配置表单,插件无法展示自己的运行数据
 *   (信号列表 / 收益曲线 / 监控指标 / 文档说明),只能"配置参数"单一面板。
 * - 后端 PluginMetadata.ui_manifest 允许插件声明自定义 UI 视图(只描述元数据,
 *   不执行前端代码),前端用本组件按声明渲染对应视图类型(table/chart/metrics/
 *   markdown),插件不直接提供 JS bundle,避免 XSS 风险。
 *
 * 渲染类型支持:
 * - `table`:从 data_endpoint 拉数据,按 columns 定义渲染表格(支持 datetime/number/
 *   badge/link 类型化列);refresh_sec 控制自动刷新。
 * - `metrics`:从 data_endpoint 拉数据,按 metrics 定义渲染指标卡片(含单位/颜色)。
 * - `chart`:从 data_endpoint 拉数据,按 chart_type 渲染折线/柱状/饼图(用 recharts);
 *   数据格式约定:{series: [{name, data: [{x, y}]}]} 或 [{label, value}]。
 * - `markdown`:静态内容渲染(content 字段),用 react-markdown 简化版(避免依赖)。
 * - `iframe`:**默认不渲染**(白名单后续扩展),仅显示 src 链接按钮。
 * - `custom`:不渲染,显示"自定义 UI 暂未支持"占位。
 *
 * 安全说明:
 * - data_endpoint 调用走项目统一 api.ts(httpOnly cookie 鉴权),不直接 fetch。
 * - markdown 内容用 dangerouslySetInnerHTML 渲染前做基础转义(防 XSS),
 *   仅支持纯文本/标题/列表/代码块,不支持任意 HTML。
 * - iframe 类型默认不渲染(防钓鱼/数据外泄),仅显示外链按钮供用户手动打开。
 *
 * 文件位置:frontend/components/plugins/plugin-ui-renderer.tsx
 * 引用位置:frontend/app/(dashboard)/plugins/page.tsx PluginDetail Dialog
 */

import { useEffect, useRef, useState } from "react";
import {
  Activity,
  AlertCircle,
  BarChart3,
  FileText,
  LayoutGrid,
  RefreshCw,
  Table as TableIcon,
} from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { api } from "@/lib/api/_core";
import type { PluginUiManifestItem } from "@/lib/api/plugins";
import { cn } from "@/lib/utils";

/** 从 data_endpoint 拉取的数据结构(宽松,各视图自行解构)。 */
type FetchResult = unknown;

/** 单个 UI 视图运行时状态。 */
interface ViewRuntimeState {
  loading: boolean;
  error: string | null;
  data: FetchResult;
  lastUpdated: number | null;
}

/**
 * 按 ui_manifest 渲染插件自定义 UI 视图集合。
 *
 * 用法:
 * ```tsx
 * {plugin.ui_manifest?.length > 0 && plugin.installed && plugin.enabled && (
 *   <PluginUIRenderer pluginName={plugin.name} manifest={plugin.ui_manifest} />
 * )}
 * ```
 *
 * 仅在「已安装 + 已启用」时渲染(与 config_schema 表单一致),
 * 未安装/未启用时由调用方显示提示。
 */
export function PluginUIRenderer({
  pluginName,
  manifest,
}: {
  pluginName: string;
  manifest: PluginUiManifestItem[];
}) {
  if (!manifest?.length) return null;

  return (
    <section className="space-y-3 border-t border-border pt-3">
      <div className="flex items-center gap-1.5 text-xs font-medium text-foreground">
        <LayoutGrid className="h-3.5 w-3.5 text-primary" />
        插件自定义 UI
        <Badge variant="muted" className="text-[11px]">
          {manifest.length} 个视图
        </Badge>
      </div>
      <div className="space-y-3">
        {manifest.map((view) => (
          <PluginUIView key={view.name} pluginName={pluginName} view={view} />
        ))}
      </div>
    </section>
  );
}

/** 单个视图渲染器。 */
function PluginUIView({
  pluginName,
  view,
}: {
  pluginName: string;
  view: PluginUiManifestItem;
}) {
  const [state, setState] = useState<ViewRuntimeState>({
    loading: false,
    error: null,
    data: null,
    lastUpdated: null,
  });
  // 用于手动刷新触发 fetch(改变 key 即重新拉取)
  const [refreshKey, setRefreshKey] = useState(0);
  const abortRef = useRef<AbortController | null>(null);

  // 数据拉取(仅当 data_endpoint 存在时)
  useEffect(() => {
    if (!view.data_endpoint) return;
    // 替换 URL 中的 {name} 占位符为插件名
    const endpoint = view.data_endpoint.replace(/\{name\}/g, encodeURIComponent(pluginName));
    // 取消上次请求
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setState((s) => ({ ...s, loading: true, error: null }));
    api
      .get<unknown>(endpoint, { signal: controller.signal })
      .then((data) => {
        setState({ loading: false, error: null, data, lastUpdated: Date.now() });
      })
      .catch((err: unknown) => {
        if (err instanceof DOMException && err.name === "AbortError") return;
        const msg = err instanceof Error ? err.message : String(err);
        setState((s) => ({ ...s, loading: false, error: msg, lastUpdated: Date.now() }));
      });
    return () => controller.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [view.data_endpoint, pluginName, refreshKey]);

  // 自动刷新(refresh_sec > 0)
  useEffect(() => {
    if (!view.data_endpoint || !view.refresh_sec || view.refresh_sec <= 0) return;
    const timer = setInterval(() => setRefreshKey((k) => k + 1), view.refresh_sec * 1000);
    return () => clearInterval(timer);
  }, [view.data_endpoint, view.refresh_sec]);

  return (
    <Card className="overflow-hidden">
      <CardHeader className="shrink-0 p-3 pb-2">
        <div className="flex items-center justify-between gap-2">
          <CardTitle className="flex items-center gap-1.5 text-xs font-medium">
            {renderViewIcon(view.type)}
            <span className="truncate">{view.title || view.name}</span>
            {view.refresh_sec && view.refresh_sec > 0 && (
              <Badge variant="muted" className="text-[11px]">
                <RefreshCw className="mr-1 h-2.5 w-2.5" />
                {view.refresh_sec}s
              </Badge>
            )}
          </CardTitle>
          {view.data_endpoint && (
            <Button
              variant="ghost"
              size="sm"
              className="h-6 w-6 p-0"
              onClick={() => setRefreshKey((k) => k + 1)}
              disabled={state.loading}
              aria-label="手动刷新"
              title="手动刷新"
            >
              <RefreshCw className={cn("h-3 w-3", state.loading && "animate-spin")} />
            </Button>
          )}
        </div>
      </CardHeader>
      <CardContent className="p-3 pt-0">
        {state.error ? (
          <div className="flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-xs text-danger">
            <AlertCircle className="h-3.5 w-3.5 shrink-0" />
            <span className="break-all">{state.error}</span>
          </div>
        ) : (
          renderViewContent(view, state)
        )}
        {state.lastUpdated && (
          <div className="mt-2 text-right text-[11px] text-muted-foreground">
            更新于 {new Date(state.lastUpdated).toLocaleTimeString()}
          </div>
        )}
      </CardContent>
    </Card>
  );
}

/** 按视图 type 渲染图标。 */
function renderViewIcon(type: PluginUiManifestItem["type"]) {
  switch (type) {
    case "table":
      return <TableIcon className="h-3.5 w-3.5 text-primary" />;
    case "chart":
      return <BarChart3 className="h-3.5 w-3.5 text-primary" />;
    case "metrics":
      return <Activity className="h-3.5 w-3.5 text-primary" />;
    case "markdown":
      return <FileText className="h-3.5 w-3.5 text-primary" />;
    default:
      return <LayoutGrid className="h-3.5 w-3.5 text-primary" />;
  }
}

/** 按 type 渲染具体内容。 */
function renderViewContent(view: PluginUiManifestItem, state: ViewRuntimeState) {
  if (state.loading && state.data === null) {
    return (
      <div className="space-y-2">
        <div className="h-4 w-1/3 animate-pulse rounded bg-muted" />
        <div className="h-4 w-1/2 animate-pulse rounded bg-muted" />
        <div className="h-4 w-1/4 animate-pulse rounded bg-muted" />
      </div>
    );
  }

  switch (view.type) {
    case "table":
      return <TableView view={view} data={state.data} />;
    case "metrics":
      return <MetricsView view={view} data={state.data} />;
    case "chart":
      return <ChartView view={view} data={state.data} />;
    case "markdown":
      return <MarkdownView content={view.content} />;
    case "iframe":
      return <IframeView src={view.src} title={view.title || view.name} />;
    case "custom":
      return (
        <div className="rounded-md border border-info/30 bg-info/10 px-3 py-2 text-xs text-info">
          自定义 UI 视图(type=custom)暂未支持,后续可扩展白名单机制加载插件自带 React bundle。
        </div>
      );
    default:
      return (
        <div className="rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-xs text-danger">
          未知视图类型:{view.type}
        </div>
      );
  }
}

/** 表格视图:按 columns 定义渲染。data 约定为 list[dict]。 */
function TableView({
  view,
  data,
}: {
  view: PluginUiManifestItem;
  data: FetchResult;
}) {
  const columns = view.columns ?? [];
  if (columns.length === 0) {
    return (
      <div className="rounded-md border border-info/30 bg-info/10 px-3 py-2 text-xs text-info">
        表格视图未定义 columns,无法渲染。
      </div>
    );
  }
  const rows = normalizeRows(data);
  if (rows.length === 0) {
    return <EmptyState />;
  }
  return (
    <div className="overflow-x-auto rounded-md border border-border">
      <Table>
        <TableHeader>
          <TableRow>
            {columns.map((col) => (
              <TableHead key={col.key} style={col.width ? { width: col.width } : undefined}>
                {col.label || col.key}
              </TableHead>
            ))}
          </TableRow>
        </TableHeader>
        <TableBody>
          {rows.map((row, i) => (
            <TableRow key={i}>
              {columns.map((col) => (
                <TableCell key={col.key} className="text-xs">
                  {renderCell(row[col.key], col.type, col.format)}
                </TableCell>
              ))}
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}

/** 指标视图:按 metrics 定义渲染卡片。data 约定为 dict 或 list[dict]。 */
function MetricsView({
  view,
  data,
}: {
  view: PluginUiManifestItem;
  data: FetchResult;
}) {
  const metrics = view.metrics ?? [];
  if (metrics.length === 0) {
    return (
      <div className="rounded-md border border-info/30 bg-info/10 px-3 py-2 text-xs text-info">
        指标视图未定义 metrics,无法渲染。
      </div>
    );
  }
  const dict = normalizeDict(data);
  if (Object.keys(dict).length === 0) {
    return <EmptyState />;
  }
  return (
    <div className="grid grid-cols-1 gap-2 lg:grid-cols-2 lg:grid-cols-3">
      {metrics.map((m) => {
        const val = dict[m.key];
        const colorClass = m.color ? `text-${m.color}` : "";
        return (
          <div
            key={m.key}
            className="rounded-md border border-border bg-muted/30 p-2"
          >
            <div className="text-[11px] text-muted-foreground">
              {m.label || m.key}
            </div>
            <div className={cn("mt-1 font-mono text-base font-semibold tabular-nums", colorClass)}>
              {formatMetricValue(val, m.unit)}
            </div>
          </div>
        );
      })}
    </div>
  );
}

/** 图表视图:简化版,用 SVG 折线图渲染(避免引入 recharts 等重依赖)。
 *
 * 支持 4 种 chart_type:
 * - line:折线图(默认)
 * - area:面积图(line + 半透明填充)
 * - bar:柱状图
 * - pie:饼图(取首个数值字段为值,首个字段为标签)
 */
function ChartView({
  view,
  data,
}: {
  view: PluginUiManifestItem;
  data: FetchResult;
}) {
  const chartType = view.chart_type ?? "line";
  const rows = normalizeRows(data);
  if (rows.length === 0) {
    return <EmptyState />;
  }
  // 提取数值对:取 rows 第一个数值字段为 y,首个字段为 x(简化处理)
  const firstRow = rows[0] || {};
  const keys = Object.keys(firstRow);
  const xKey = keys[0];
  const yKey = keys.find((k) => typeof firstRow[k] === "number") ?? keys[1] ?? keys[0];
  const points = rows
    .map((r) => {
      const x = r[xKey];
      const y = typeof r[yKey] === "number" ? (r[yKey] as number) : Number(r[yKey]);
      return { x: String(x ?? ""), y: Number.isFinite(y) ? y : 0 };
    })
    .filter((p) => Number.isFinite(p.y));
  if (points.length === 0) {
    return (
      <div className="rounded-md border border-info/30 bg-info/10 px-3 py-2 text-xs text-info">
        图表视图数据无可绘制数值字段(yKey={yKey})。
      </div>
    );
  }

  // 饼图:单独渲染(无 x 轴,只有值+标签)
  if (chartType === "pie") {
    return <PieChart points={points} />;
  }

  const maxY = Math.max(...points.map((p) => p.y));
  const minY = Math.min(...points.map((p) => p.y), 0);
  const rangeY = maxY - minY || 1;
  const W = 600;
  const H = 200;
  const PAD = 20;
  const stepX = points.length > 1 ? (W - 2 * PAD) / (points.length - 1) : 0;
  const primaryColor = "hsl(var(--primary, 217 91% 60%))";

  if (chartType === "bar") {
    const barW = points.length > 1 ? Math.max(2, (W - 2 * PAD) / points.length - 2) : 20;
    return (
      <div className="overflow-x-auto">
        <svg viewBox={`0 0 ${W} ${H}`} className="h-44 w-full min-w-[400px]" role="img" aria-label="柱状图">
          {points.map((p, i) => {
            const x = PAD + i * stepX - barW / 2;
            const h = ((p.y - minY) / rangeY) * (H - 2 * PAD);
            const y = H - PAD - h;
            return (
              <rect
                key={i}
                x={x}
                y={y}
                width={barW}
                height={Math.max(1, h)}
                fill={primaryColor}
                opacity={0.8}
              >
                <title>{`${p.x}: ${p.y}`}</title>
              </rect>
            );
          })}
        </svg>
      </div>
    );
  }

  // line / area
  const linePath = points
    .map((p, i) => {
      const x = PAD + i * stepX;
      const y = H - PAD - ((p.y - minY) / rangeY) * (H - 2 * PAD);
      return `${i === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .join(" ");

  // area:在 line 基础上闭合到底部并填充半透明色
  const areaPath =
    chartType === "area" && points.length > 0
      ? `${linePath} L${(PAD + (points.length - 1) * stepX).toFixed(1)},${H - PAD} L${PAD},${H - PAD} Z`
      : null;

  return (
    <div className="overflow-x-auto">
      <svg viewBox={`0 0 ${W} ${H}`} className="h-44 w-full min-w-[400px]" role="img" aria-label={chartType === "area" ? "面积图" : "折线图"}>
        {areaPath && <path d={areaPath} fill={primaryColor} opacity={0.18} />}
        <polyline
          fill="none"
          stroke={primaryColor}
          strokeWidth={2}
          points={points
            .map((p, i) => {
              const x = PAD + i * stepX;
              const y = H - PAD - ((p.y - minY) / rangeY) * (H - 2 * PAD);
              return `${x.toFixed(1)},${y.toFixed(1)}`;
            })
            .join(" ")}
        />
        {points.map((p, i) => {
          const x = PAD + i * stepX;
          const y = H - PAD - ((p.y - minY) / rangeY) * (H - 2 * PAD);
          return (
            <circle key={i} cx={x} cy={y} r={3} fill={primaryColor}>
              <title>{`${p.x}: ${p.y}`}</title>
            </circle>
          );
        })}
      </svg>
    </div>
  );
}

/** 饼图:用 SVG conic-gradient 模拟(避免引 d3-shape 等依赖)。
 *  每个 slice 独立 path,用极坐标计算起点终点。
 */
function PieChart({
  points,
}: {
  points: Array<{ x: string; y: number }>;
}) {
  const W = 240;
  const H = 240;
  const R = 100;
  const cx = W / 2;
  const cy = H / 2;
  const total = points.reduce((s, p) => s + Math.max(0, p.y), 0);
  if (total <= 0) {
    return (
      <div className="rounded-md border border-info/30 bg-info/10 px-3 py-2 text-xs text-info">
        饼图数据总和为 0,无法绘制。
      </div>
    );
  }

  // 调色板:多色循环(HSL 等距取色)
  const palette = points.map((_, i) => `hsl(${(i * 360) / Math.max(points.length, 1)}, 70%, 55%)`);

  // 累计角度计算每个 slice 的 path
  let accAngle = -Math.PI / 2; // 从 12 点钟方向开始
  const slices = points.map((p, i) => {
    const angle = (Math.max(0, p.y) / total) * 2 * Math.PI;
    const x1 = cx + R * Math.cos(accAngle);
    const y1 = cy + R * Math.sin(accAngle);
    const endAngle = accAngle + angle;
    const x2 = cx + R * Math.cos(endAngle);
    const y2 = cy + R * Math.sin(endAngle);
    const largeArc = angle > Math.PI ? 1 : 0;
    const path = `M${cx},${cy} L${x1.toFixed(2)},${y1.toFixed(2)} A${R},${R} 0 ${largeArc} 1 ${x2.toFixed(2)},${y2.toFixed(2)} Z`;
    const midAngle = accAngle + angle / 2;
    const labelX = cx + R * 0.6 * Math.cos(midAngle);
    const labelY = cy + R * 0.6 * Math.sin(midAngle);
    accAngle = endAngle;
    return { path, color: palette[i], label: p.x, value: p.y, labelX, labelY };
  });

  return (
    <div className="flex flex-col items-center gap-3 sm:flex-row sm:items-start">
      <svg viewBox={`0 0 ${W} ${H}`} className="h-48 w-48 shrink-0" role="img" aria-label="饼图">
        {slices.map((s, i) => (
          <path key={i} d={s.path} fill={s.color} stroke="hsl(var(--background, 0 0% 100%))" strokeWidth={1}>
            <title>{`${s.label}: ${s.value} (${((s.value / total) * 100).toFixed(1)}%)`}</title>
          </path>
        ))}
      </svg>
      {/* 图例 */}
      <ul className="flex flex-wrap gap-x-3 gap-y-1 text-[11px]">
        {slices.map((s, i) => (
          <li key={i} className="flex items-center gap-1">
            <span className="h-2.5 w-2.5 rounded-sm" style={{ background: s.color }} />
            <span className="font-medium text-foreground">{s.label}</span>
            <span className="font-mono text-muted-foreground">
              {((s.value / total) * 100).toFixed(1)}%
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** Markdown 视图:简化版,仅支持纯文本/标题/列表/代码块(转义 HTML 防 XSS)。 */
function MarkdownView({ content }: { content?: string }) {
  if (!content) {
    return (
      <div className="rounded-md border border-info/30 bg-info/10 px-3 py-2 text-xs text-info">
        Markdown 视图未提供 content。
      </div>
    );
  }
  // 基础转义防 XSS(本项目暂不引入完整 markdown 解析器,后续可换 react-markdown)
  const escaped = escapeHtml(content);
  // 简单解析:标题(# / ## / ###)、列表(- / *)、代码块(```...```)
  const html = renderSimpleMarkdown(escaped);
  return (
    <div
      className="prose prose-sm max-w-none text-xs text-foreground/90"
      // 内容来自后端插件 ui_manifest.content,已转义;仅渲染受支持的子集
      dangerouslySetInnerHTML={{ __html: html }}
    />
  );
}

/** Iframe 视图:默认不渲染 iframe,仅显示外链按钮(防钓鱼)。 */
function IframeView({ src, title }: { src?: string; title: string }) {
  if (!src) {
    return (
      <div className="rounded-md border border-info/30 bg-info/10 px-3 py-2 text-xs text-info">
        iframe 视图未提供 src。
      </div>
    );
  }
  return (
    <div className="flex items-center gap-2 rounded-md border border-info/30 bg-info/10 px-3 py-2 text-xs text-info">
      <AlertCircle className="h-3.5 w-3.5 shrink-0" />
      <span>
        出于安全考虑,iframe 视图默认不内嵌渲染。
      </span>
      <a
        href={src}
        target="_blank"
        rel="noopener noreferrer"
        className="font-medium text-primary hover:underline"
      >
        在新标签页打开「{title}」→
      </a>
    </div>
  );
}

/** 空状态占位。 */
function EmptyState() {
  return (
    <div className="rounded-md border border-dashed border-border px-3 py-4 text-center text-xs text-muted-foreground">
      暂无数据
    </div>
  );
}

// ============ 工具函数 ============

/** 把任意 data 归一化为 list[dict](供 table / chart 用)。 */
function normalizeRows(data: FetchResult): Array<Record<string, unknown>> {
  if (data == null) return [];
  if (Array.isArray(data)) {
    return data.filter((r) => r && typeof r === "object") as Array<Record<string, unknown>>;
  }
  // 后端常见 {items: [...]} / {data: [...]} / {results: [...]}
  if (typeof data === "object") {
    const obj = data as Record<string, unknown>;
    const listKey = ["items", "data", "results", "rows"].find((k) => Array.isArray(obj[k]));
    if (listKey) {
      const arr = obj[listKey] as unknown[];
      return arr.filter(
        (r) => r && typeof r === "object",
      ) as Array<Record<string, unknown>>;
    }
    // 单 dict → 一行
    return [obj];
  }
  return [];
}

/** 把任意 data 归一化为 dict(供 metrics 用)。 */
function normalizeDict(data: FetchResult): Record<string, unknown> {
  if (data == null) return {};
  if (typeof data === "object" && !Array.isArray(data)) {
    return data as Record<string, unknown>;
  }
  if (Array.isArray(data)) {
    // 取数组第一项
    const first = data[0];
    if (first && typeof first === "object") {
      return first as Record<string, unknown>;
    }
  }
  return {};
}

/** 按列类型渲染单元格。 */
function renderCell(
  value: unknown,
  type?: string,
  format?: string,
): React.ReactNode {
  if (value == null) return <span className="text-muted-foreground">—</span>;
  switch (type) {
    case "datetime":
      try {
        const d = new Date(value as string | number);
        if (!Number.isNaN(d.getTime())) {
          return <span className="font-mono tabular-nums">{d.toLocaleString()}</span>;
        }
      } catch {
        // 落到默认
      }
      return String(value);
    case "number": {
      const n = typeof value === "number" ? value : Number(value);
      if (!Number.isFinite(n)) return String(value);
      const digits = format ? Number(format) : 2;
      return <span className="font-mono tabular-nums">{n.toFixed(digits)}</span>;
    }
    case "badge":
      return (
        <Badge variant="muted" className="text-[11px]">
          {String(value)}
        </Badge>
      );
    case "link": {
      const href = String(value);
      return (
        <a
          href={href}
          target="_blank"
          rel="noopener noreferrer"
          className="text-primary hover:underline"
        >
          {href}
        </a>
      );
    }
    case "text":
    default:
      return String(value);
  }
}

/** 格式化指标值(支持 number / string,附单位)。 */
function formatMetricValue(val: unknown, unit?: string): string {
  if (val == null) return "—";
  if (typeof val === "number") {
    const formatted = Number.isFinite(val)
      ? Math.abs(val) >= 1000
        ? val.toLocaleString("en-US", { maximumFractionDigits: 2 })
        : val.toFixed(2)
      : String(val);
    return unit ? `${formatted} ${unit}` : formatted;
  }
  return unit ? `${String(val)} ${unit}` : String(val);
}

/** HTML 转义(防 XSS)。 */
function escapeHtml(s: string): string {
  return s
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#039;");
}

/** 简易 Markdown 解析(仅支持标题/列表/代码块/段落,防 XSS)。 */
function renderSimpleMarkdown(escaped: string): string {
  // 代码块(```...```)
  let html = escaped.replace(
    /```([\s\S]*?)```/g,
    (_, code) => `<pre class="overflow-x-auto rounded bg-muted p-2 font-mono text-[11px]">${code}</pre>`,
  );
  // 标题
  html = html.replace(/^### (.+)$/gm, "<h4 class=\"text-xs font-semibold mt-2 mb-1\">$1</h4>");
  html = html.replace(/^## (.+)$/gm, "<h3 class=\"text-sm font-semibold mt-2 mb-1\">$1</h3>");
  html = html.replace(/^# (.+)$/gm, "<h2 class=\"text-base font-semibold mt-3 mb-1\">$1</h2>");
  // 列表项(- / *)
  html = html.replace(/^[\-\*] (.+)$/gm, "<li class=\"ml-4 list-disc\">$1</li>");
  // 段落(空行分段)
  html = html
    .split(/\n\n+/)
    .map((p) =>
      p.startsWith("<h") || p.startsWith("<li") || p.startsWith("<pre")
        ? p
        : `<p class="mb-1">${p.replace(/\n/g, "<br/>")}</p>`,
    )
    .join("");
  return html;
}
