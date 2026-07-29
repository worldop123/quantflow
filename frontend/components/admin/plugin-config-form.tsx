"use client";

/**
 * 插件配置表单(ASO-2.4)。
 *
 * 基于 PluginMetadata.config_schema(JSON Schema)动态渲染配置表单,
 * 复用 VisualConfigEditor(schema 驱动表单 + 高级 JSON 模式)。
 *
 * 数据流:
 *   GET  /api/v1/plugins/{name}/config  → { config_schema, config, installed, enabled }
 *   PUT  /api/v1/plugins/{name}/config  → 保存新配置(后端触发 reload 应用)
 *
 * JSON Schema → ConfigFieldSchema 转换规则:
 *   type=string + enum → enum(下拉选择)
 *   type=string        → string(文本输入)
 *   type=integer        → int(整数输入)
 *   type=number         → float(浮点输入)
 *   type=boolean        → bool(开关)
 *   type=array          → list_str(标签输入,逗号分隔)
 *   required 字段       → required=true(保存时校验)
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import { Loader2, AlertCircle, Settings2 } from "lucide-react";

import {
  VisualConfigEditor,
  type ConfigFieldSchema,
  type ConfigFieldType,
} from "@/components/admin/visual-config-editor";
import { Card, CardContent } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { pluginsApi, type PluginConfigRead } from "@/lib/api";

interface PluginConfigFormProps {
  /** 插件名(metadata.name,技术 id)。 */
  pluginName: string;
}

/**
 * 将 JSON Schema(PluginMetadata.config_schema)转换为 VisualConfigEditor 的 ConfigFieldSchema[]。
 *
 * JSON Schema 标准结构:
 *   {
 *     "type": "object",
 *     "properties": {
 *       "rsi_period": {
 *         "type": "integer",
 *         "title": "RSI 周期",
 *         "description": "RSI 计算周期",
 *         "default": 14,
 *         "minimum": 2,
 *         "maximum": 50
 *       },
 *       "mode": {
 *         "type": "string",
 *         "enum": ["fast", "slow"],
 *         "default": "fast"
 *       }
 *     },
 *     "required": ["rsi_period"]
 *   }
 */
function jsonSchemaToFieldSchemas(
  schema: Record<string, unknown> | undefined | null,
): ConfigFieldSchema[] {
  if (!schema || typeof schema !== "object") return [];
  const properties = (schema as { properties?: Record<string, unknown> }).properties;
  if (!properties || typeof properties !== "object") return [];
  const requiredList = ((schema as { required?: unknown[] }).required ?? []) as string[];
  const requiredSet = new Set(requiredList);

  const fields: ConfigFieldSchema[] = [];
  for (const [key, rawSpec] of Object.entries(properties)) {
    if (!rawSpec || typeof rawSpec !== "object") continue;
    const spec = rawSpec as {
      type?: string;
      title?: string;
      description?: string;
      default?: unknown;
      enum?: unknown[];
      minimum?: number;
      maximum?: number;
      multipleOf?: number;
      placeholder?: string;
    };

    // 类型映射:JSON Schema type → ConfigFieldType
    let fieldType: ConfigFieldType;
    const hasEnum = Array.isArray(spec.enum) && spec.enum.length > 0;
    if (hasEnum) {
      fieldType = "enum";
    } else if (spec.type === "integer") {
      fieldType = "int";
    } else if (spec.type === "number") {
      fieldType = "float";
    } else if (spec.type === "boolean") {
      fieldType = "bool";
    } else if (spec.type === "array") {
      fieldType = "list_str";
    } else {
      // 默认 string(含未声明 type 的情况)
      fieldType = "string";
    }

    // enum 选项转换(全部转 string)
    const options = hasEnum
      ? (spec.enum as unknown[]).map((v) => String(v))
      : undefined;

    fields.push({
      key,
      label: spec.title ?? key,
      description: spec.description,
      type: fieldType,
      default: spec.default,
      options,
      min: typeof spec.minimum === "number" ? spec.minimum : undefined,
      max: typeof spec.maximum === "number" ? spec.maximum : undefined,
      step: typeof spec.multipleOf === "number" ? spec.multipleOf : undefined,
      placeholder: spec.placeholder,
      required: requiredSet.has(key),
    });
  }
  return fields;
}

export function PluginConfigForm({ pluginName }: PluginConfigFormProps) {
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [configData, setConfigData] = useState<PluginConfigRead | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await pluginsApi.getConfig(pluginName);
      setConfigData(data);
    } catch (e) {
      setError(e instanceof Error ? e.message : "加载插件配置失败");
    } finally {
      setLoading(false);
    }
  }, [pluginName]);

  useEffect(() => {
    load();
  }, [load]);

  // JSON Schema → ConfigFieldSchema[](useMemo 避免每次渲染重算)
  const schemaFields = useMemo<ConfigFieldSchema[]>(
    () => jsonSchemaToFieldSchemas(configData?.config_schema),
    [configData?.config_schema],
  );

  if (loading) {
    return (
      <div className="flex items-center justify-center py-10">
        <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
      </div>
    );
  }

  if (error) {
    return (
      <div className="flex items-center gap-2 rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive">
        <AlertCircle className="h-3.5 w-3.5" />
        {error}
      </div>
    );
  }

  if (!configData) {
    return (
      <p className="py-10 text-center text-sm text-muted-foreground">
        未找到插件配置
      </p>
    );
  }

  // 无 config_schema 的插件(如纯连接器)显示提示
  if (schemaFields.length === 0) {
    return (
      <Card>
        <CardContent className="py-10 text-center">
          <Settings2 className="mx-auto mb-2 h-8 w-8 text-muted-foreground/50" />
          <p className="text-sm font-medium text-muted-foreground">
            该插件无可配置参数
          </p>
          <p className="mt-1 text-xs text-muted-foreground">
            {pluginName} 未声明 config_schema,或 schema 中无 properties 字段。
          </p>
          <div className="mt-3 flex items-center justify-center gap-2 text-xs">
            <Badge variant="outline">installed: {String(configData.installed)}</Badge>
            <Badge variant="outline">enabled: {String(configData.enabled)}</Badge>
          </div>
        </CardContent>
      </Card>
    );
  }

  return (
    <VisualConfigEditor
      title={`${pluginName} 配置`}
      description={`插件参数(共 ${schemaFields.length} 项),保存后后端自动重新加载以应用新配置`}
      loadFn={async () => ({ config: configData.config ?? {} })}
      saveFn={async (payload) => {
        const updated = await pluginsApi.updateConfig(pluginName, payload.config);
        // 更新本地缓存的 config,避免 loadFn 返回旧值
        setConfigData((prev) =>
          prev ? { ...prev, config: payload.config } : prev,
        );
        return { config: (updated as { config?: Record<string, unknown> }).config ?? payload.config };
      }}
      schema={schemaFields}
    />
  );
}
