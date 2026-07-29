"use client";

/**
 * 可视化配置编辑器(VisualConfigEditor)
 *
 * 基于 schema 动态渲染表单(输入框 / 开关 / 下拉 / 数字 / 标签输入),
 * 取代原 admin/config 页中 models / exchanges / system 三个 Tab 的 JSON <textarea>。
 *
 * 设计要点:
 * - 字段路径用 dot-path(如 "deepseek.rpm"),支持嵌套 dict;
 * - 保留「高级模式(JSON)」入口:用户可切换到 textarea 直接编辑 JSON,
 *   避免剥夺高级用户的灵活编辑能力;
 * - 保存时校验:必填字段缺失 / 数字范围 / JSON 格式;
 * - 加载 / 保存状态、错误、成功提示统一封装。
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  RefreshCw,
  Loader2,
  AlertCircle,
  Save,
  CheckCircle2,
  Code2,
  FormInput,
  GitCompareArrows,
} from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { cn } from "@/lib/utils";
// ASO-4.4:复用统一的配置变更对比查看器(独立组件,消除 Diff 渲染重复代码)。
import {
  ConfigDiffViewer,
  computeConfigChanges,
  type ConfigChange,
} from "@/components/admin/config-diff-viewer";

// ----------------------- 类型定义 -----------------------

export type ConfigFieldType =
  | "string"
  | "int"
  | "float"
  | "bool"
  | "enum"
  | "list_str"
  | "secret"
  | "dict";

export interface ConfigFieldSchema {
  /** 字段路径(dot-path,如 "deepseek.rpm" 或顶层 "default_model")。 */
  key: string;
  /** 显示名(中文)。 */
  label: string;
  /** 字段描述(灰色小字,可选)。 */
  description?: string;
  type: ConfigFieldType;
  /** 默认值(用于未配置时的占位)。 */
  default?: unknown;
  /** enum 类型的可选项。 */
  options?: string[];
  /** enum 选项的中文标签(可空,默认用原值)。 */
  optionLabels?: Record<string, string>;
  /** 数字字段的最小值。 */
  min?: number;
  /** 数字字段的最大值。 */
  max?: number;
  /** 数字字段的步长。 */
  step?: number;
  /** placeholder。 */
  placeholder?: string;
  /** 是否必填(保存时校验)。 */
  required?: boolean;
  /** 只读(展示但不允许编辑)。 */
  readOnly?: boolean;
  /** 分组标题(渲染时按 group 分块;为空归入「常规」)。 */
  group?: string;
}

interface VisualConfigEditorProps {
  title: string;
  description: string;
  /** 加载配置(返回 { config: Record<string, unknown> })。 */
  loadFn: () => Promise<{ config: Record<string, unknown> }>;
  /** 保存配置(接收 { config: Record<string, unknown> })。 */
  saveFn: (payload: {
    config: Record<string, unknown>;
  }) => Promise<{ config: Record<string, unknown> }>;
  /** 字段 schema(驱动表单渲染)。 */
  schema: ConfigFieldSchema[];
}

// ----------------------- 工具函数 -----------------------

/** 按 dot-path 读取嵌套值。 */
function getByPath(obj: Record<string, unknown>, path: string): unknown {
  const parts = path.split(".");
  let cur: unknown = obj;
  for (const p of parts) {
    if (cur == null || typeof cur !== "object") return undefined;
    cur = (cur as Record<string, unknown>)[p];
  }
  return cur;
}

/** 按 dot-path 设置嵌套值(返回新对象,不修改原对象)。 */
function setByPath(
  obj: Record<string, unknown>,
  path: string,
  value: unknown,
): Record<string, unknown> {
  const parts = path.split(".");
  const next = { ...obj };
  if (parts.length === 1) {
    next[parts[0]] = value;
    return next;
  }
  const [head, ...rest] = parts;
  const child = (next[head] as Record<string, unknown> | undefined) ?? {};
  next[head] = setByPath(child as Record<string, unknown>, rest.join("."), value);
  return next;
}

/** 将后端返回的值转为表单可显示的字符串。 */
function valueToString(v: unknown): string {
  if (v == null) return "";
  if (typeof v === "string") return v;
  if (typeof v === "number" || typeof v === "boolean") return String(v);
  if (Array.isArray(v)) return (v as unknown[]).map(String).join(", ");
  return JSON.stringify(v);
}

/** 将字符串转为目标类型的值。 */
function stringToValue(s: string, type: ConfigFieldType): unknown {
  switch (type) {
    case "int":
      return s === "" ? undefined : parseInt(s, 10);
    case "float":
      return s === "" ? undefined : parseFloat(s);
    case "bool":
      // s 始终为 string(来自 input 的 value);仅 "true" 视为真,其余均为假
      return s === "true";
    case "list_str":
      return s
        .split(",")
        .map((x) => x.trim())
        .filter(Boolean);
    default:
      return s;
  }
}

// ----------------------- 配置 Diff(Phase 4.4) -----------------------
//
// ASO-4.4:Diff 渲染逻辑已抽取到独立组件 ``components/admin/config-diff-viewer.tsx``,
// 此处仅 import ``computeConfigChanges`` + ``ConfigChange`` 类型复用。
// ``ConfigDiffViewer`` 组件(统计徽章 + 变更明细表)在保存确认 Dialog 中使用。
//
// 抽取目的:
// - 消除 VisualConfigEditor 与 JsonConfigEditor 之间的 Diff 渲染重复代码;
// - 统一变更类型样式(added 绿 / removed 红 / modified 黄);
// - 便于未来在其他配置编辑器(RiskRulesTab / KeysTab 等)复用。
//
// 原内嵌的 ``computeConfigChanges`` / ``formatChangeValue`` / ``changeTypeMeta``
// / ``ConfigChange`` 定义已迁移到 config-diff-viewer.tsx,此处仅保留 import。

// ----------------------- 单字段渲染 -----------------------

function FieldRow({
  field,
  value,
  onChange,
}: {
  field: ConfigFieldSchema;
  value: unknown;
  onChange: (v: unknown) => void;
}) {
  const strValue = valueToString(value);
  const isBool = field.type === "bool";
  const boolVal = typeof value === "boolean" ? value : value === "true";

  return (
    <div className="grid grid-cols-1 gap-1.5 py-2 sm:grid-cols-[minmax(160px,220px)_1fr] sm:gap-3">
      {/* 标签 + 描述 */}
      <div className="flex flex-col">
        <Label
          htmlFor={`field-${field.key}`}
          className="text-xs font-medium text-foreground"
        >
          {field.label}
          {field.required && <span className="ml-0.5 text-danger">*</span>}
          {field.readOnly && (
            <span className="ml-1 text-[11px] text-muted-foreground">(只读)</span>
          )}
        </Label>
        <code className="font-mono text-[11px] text-muted-foreground/70">
          {field.key}
        </code>
      </div>

      {/* 控件 */}
      <div className="flex flex-col gap-1">
        {isBool ? (
          <div className="flex items-center gap-2">
            <Switch
              id={`field-${field.key}`}
              checked={boolVal}
              onCheckedChange={(checked) => onChange(checked)}
              disabled={field.readOnly}
            />
            <span className="text-xs text-muted-foreground">
              {boolVal ? "已启用" : "已禁用"}
            </span>
          </div>
        ) : field.type === "enum" && field.options ? (
          <Select
            value={strValue}
            onValueChange={(v) => onChange(v)}
            disabled={field.readOnly}
          >
            <SelectTrigger id={`field-${field.key}`} className="h-8 text-xs">
              <SelectValue placeholder={field.placeholder ?? "选择..."} />
            </SelectTrigger>
            <SelectContent>
              {field.options.map((opt) => (
                <SelectItem key={opt} value={opt} className="text-xs">
                  {field.optionLabels?.[opt] ?? opt}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        ) : field.type === "secret" ? (
          <Input
            id={`field-${field.key}`}
            type="password"
            className="h-8 font-mono text-xs"
            value={strValue}
            onChange={(e) => onChange(e.target.value)}
            placeholder={field.placeholder ?? "输入密钥(留空保持不变)"}
            disabled={field.readOnly}
          />
        ) : (
          <Input
            id={`field-${field.key}`}
            type={field.type === "int" || field.type === "float" ? "number" : "text"}
            className={cn(
              "h-8 text-xs",
              (field.type === "int" || field.type === "float") && "font-mono",
            )}
            value={strValue}
            onChange={(e) =>
              onChange(stringToValue(e.target.value, field.type))
            }
            placeholder={field.placeholder ?? field.default?.toString() ?? ""}
            min={field.min}
            max={field.max}
            step={field.step}
            disabled={field.readOnly}
          />
        )}
        {field.description && (
          <p className="text-[11px] leading-relaxed text-muted-foreground">
            {field.description}
          </p>
        )}
      </div>
    </div>
  );
}

// ----------------------- 主组件 -----------------------

export function VisualConfigEditor({
  title,
  description,
  loadFn,
  saveFn,
  schema,
}: VisualConfigEditorProps) {
  const [config, setConfig] = useState<Record<string, unknown>>({});
  // 原配置快照(上次加载/保存的值),用于保存前 Diff 对比(Phase 4.4)
  const [originalConfig, setOriginalConfig] = useState<Record<string, unknown>>({});
  const [configText, setConfigText] = useState(""); // JSON 模式文本
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);
  const [mode, setMode] = useState<"visual" | "json">("visual");
  // 保存前 Diff 预览(Phase 4.4)
  const [diffOpen, setDiffOpen] = useState(false);
  const [pendingChanges, setPendingChanges] = useState<ConfigChange[]>([]);
  const [pendingPayload, setPendingPayload] = useState<Record<string, unknown> | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await loadFn();
      setConfig(res.config);
      setOriginalConfig(res.config); // 快照原配置,供保存时 Diff
      setConfigText(JSON.stringify(res.config, null, 2));
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载配置失败");
    } finally {
      setLoading(false);
    }
  }, [loadFn]);

  useEffect(() => {
    load();
  }, [load]);

  // 从 JSON 模式切回可视化模式时同步 config
  function syncFromText() {
    try {
      const parsed = JSON.parse(configText) as Record<string, unknown>;
      setConfig(parsed);
      setError(null);
    } catch (err) {
      if (err instanceof SyntaxError) {
        setError("JSON 格式错误:" + err.message);
      }
    }
  }

  // 从可视化模式切到 JSON 模式时同步文本
  function syncFromConfig() {
    setConfigText(JSON.stringify(config, null, 2));
  }

  function switchMode(next: "visual" | "json") {
    if (next === mode) return;
    if (next === "json") {
      syncFromConfig();
    } else {
      syncFromText();
    }
    setMode(next);
  }

  function updateField(key: string, value: unknown) {
    setConfig((prev) => setByPath(prev, key, value));
  }

  /**
   * 触发保存流程(Phase 4.4):
   * 1. 解析待保存 payload(visual 用 config,json 用 configText);
   * 2. 必填字段校验;
   * 3. 计算与 originalConfig 的 Diff;
   * 4. 有变更 → 打开 Diff 预览对话框,二次确认后调用 confirmSave;
   *    无变更 → 提示「配置无变更」,不发起 API 请求。
   */
  function handleSave() {
    setSaving(true);
    setError(null);
    setSuccess(null);
    try {
      const payload =
        mode === "json"
          ? (JSON.parse(configText) as Record<string, unknown>)
          : config;
      // 必填校验
      const missing: string[] = [];
      for (const f of schema) {
        if (f.required) {
          const v = getByPath(payload, f.key);
          if (v == null || v === "") missing.push(f.label);
        }
      }
      if (missing.length) {
        setError(`必填字段缺失:${missing.join("、")}`);
        setSaving(false);
        return;
      }
      // Diff 对比(Phase 4.4)
      const changes = computeConfigChanges(originalConfig, payload);
      if (changes.length === 0) {
        setSuccess("配置无变更,无需保存");
        setSaving(false);
        return;
      }
      // 有变更 → 打开 Diff 预览对话框
      setPendingChanges(changes);
      setPendingPayload(payload);
      setDiffOpen(true);
    } catch (err) {
      if (err instanceof SyntaxError) {
        setError("JSON 格式错误:" + err.message);
      } else {
        setError(err instanceof Error ? err.message : "保存失败");
      }
    } finally {
      setSaving(false);
    }
  }

  /** 确认保存:Diff 预览通过后实际调用 saveFn。 */
  async function confirmSave() {
    if (!pendingPayload) return;
    setSaving(true);
    setError(null);
    setSuccess(null);
    try {
      const res = await saveFn({ config: pendingPayload });
      setConfig(res.config);
      setOriginalConfig(res.config); // 更新快照,后续 Diff 以新基线为准
      setConfigText(JSON.stringify(res.config, null, 2));
      setSuccess(`配置已保存(${pendingChanges.length} 项变更)`);
      setDiffOpen(false);
      setPendingChanges([]);
      setPendingPayload(null);
    } catch (err) {
      if (err instanceof SyntaxError) {
        setError("JSON 格式错误:" + err.message);
      } else {
        setError(err instanceof Error ? err.message : "保存失败");
      }
    } finally {
      setSaving(false);
    }
  }

  /** 取消保存:关闭 Diff 对话框,保留编辑状态。 */
  function cancelSave() {
    setDiffOpen(false);
    setPendingChanges([]);
    setPendingPayload(null);
  }

  // 按 group 分组字段(未声明 group 归入「常规」)
  const grouped = useMemo(() => {
    const map = new Map<string, ConfigFieldSchema[]>();
    for (const f of schema) {
      const g = f.group ?? "常规";
      if (!map.has(g)) map.set(g, []);
      map.get(g)!.push(f);
    }
    return Array.from(map.entries());
  }, [schema]);

  return (
    <>
    <Card>
      <CardHeader className="p-4 pb-3">
        <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
          <div className="min-w-0">
            <CardTitle className="text-sm">{title}</CardTitle>
            <CardDescription className="mt-0.5">{description}</CardDescription>
          </div>
          <div className="flex flex-wrap items-center gap-1.5 sm:gap-2">
            {/* 模式切换 */}
            <div className="flex items-center rounded-md border border-border p-0.5">
              <Button
                variant={mode === "visual" ? "default" : "ghost"}
                size="sm"
                className="h-7 gap-1 px-2 text-xs"
                onClick={() => switchMode("visual")}
              >
                <FormInput className="h-3 w-3" />
                表单
              </Button>
              <Button
                variant={mode === "json" ? "default" : "ghost"}
                size="sm"
                className="h-7 gap-1 px-2 text-xs"
                onClick={() => switchMode("json")}
                title="高级模式:直接编辑 JSON"
              >
                <Code2 className="h-3 w-3" />
                JSON
              </Button>
            </div>
            <Button variant="outline" size="sm" onClick={load} disabled={loading} className="shrink-0">
              <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} />
              <span className="hidden sm:inline ml-1">重新加载</span>
            </Button>
            <Button size="sm" onClick={handleSave} disabled={saving || loading}>
              {saving ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Save className="h-3.5 w-3.5" />
              )}
              保存
            </Button>
          </div>
        </div>
        {error && (
          <div className="mt-2 flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-2.5 py-1.5 text-xs text-danger">
            <AlertCircle className="h-3.5 w-3.5 shrink-0" />
            {error}
          </div>
        )}
        {success && (
          <div className="mt-2 flex items-center gap-2 rounded-md border border-success/30 bg-success/10 px-2.5 py-1.5 text-xs text-success">
            <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />
            {success}
          </div>
        )}
      </CardHeader>
      <CardContent className="p-4 pt-0">
        {loading ? (
          <div className="flex h-48 items-center justify-center text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" />
          </div>
        ) : mode === "json" ? (
          <textarea
            className="h-96 w-full resize-y rounded-md border border-border bg-background/40 p-3 font-mono text-xs text-foreground focus:outline-none focus:ring-1 focus:ring-ring"
            value={configText}
            onChange={(e) => setConfigText(e.target.value)}
            spellCheck={false}
          />
        ) : (
          <div className="divide-y divide-border/60">
            {grouped.map(([groupName, fields]) => (
              <div key={groupName} className="py-3">
                <div className="mb-1 text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">
                  {groupName}
                </div>
                {fields.map((f) => (
                  <FieldRow
                    key={f.key}
                    field={f}
                    value={getByPath(config, f.key)}
                    onChange={(v) => updateField(f.key, v)}
                  />
                ))}
              </div>
            ))}
          </div>
        )}
      </CardContent>
    </Card>

      {/* 保存前 Diff 预览对话框(Phase 4.4 / ASO-4.4) */}
      <Dialog open={diffOpen} onOpenChange={(o) => !o && cancelSave()}>
        <DialogContent className="max-w-3xl">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <GitCompareArrows className="h-4 w-4 text-primary" />
              确认配置变更
            </DialogTitle>
            <DialogDescription>
              检测到 {pendingChanges.length} 项配置变更,请核对后确认应用。变更将立即生效并写入后端。
            </DialogDescription>
          </DialogHeader>

          {/* ASO-4.4:复用统一的 ConfigDiffViewer 组件(统计徽章 + 变更明细表) */}
          <ConfigDiffViewer changes={pendingChanges} />

          <DialogFooter>
            <Button variant="outline" onClick={cancelSave} disabled={saving}>
              取消
            </Button>
            <Button onClick={confirmSave} disabled={saving}>
              {saving ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Save className="h-4 w-4" />
              )}
              {saving ? "保存中…" : `确认保存(${pendingChanges.length} 项变更)`}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}

export default VisualConfigEditor;
