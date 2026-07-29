"use client";

/**
 * 内置 UI 扩展组件:扩展状态卡片(SD-4 示例)。
 *
 * 演示 PluginSlot 扩展点机制:此组件注册到 ``settings_tab`` 挂载点,
 * 由 ``<PluginSlot mountPoint="settings_tab" />`` 自动渲染。
 *
 * 功能:展示当前已注册的前端 UI 组件插件清单(名称 / 挂载点 / 描述),
 * 让用户感知"系统扩展点已激活"及哪些扩展正在生效。
 *
 * 设计要点:
 * - 纯客户端读取 pluginRegistry(无 API 依赖);
 * - 无扩展时显示空状态提示(而非隐藏),让用户知道扩展点存在;
 * - 卡片样式与 settings 页面现有 Card 一致。
 */

import { useEffect, useState } from "react";
import { Puzzle, CheckCircle2 } from "lucide-react";

import {
  pluginRegistry,
  type UIComponentPlugin,
} from "@/lib/plugin-registry";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";

export function BuiltinExtensionsWidget() {
  const [components, setComponents] = useState<UIComponentPlugin[]>([]);

  useEffect(() => {
    setComponents(pluginRegistry.getComponents());
  }, []);

  return (
    <Card>
      <CardHeader className="p-4 pb-3">
        <CardTitle className="flex items-center gap-2 text-sm">
          <Puzzle className="h-4 w-4 text-primary" />
          UI 扩展点状态
        </CardTitle>
        <CardDescription className="text-xs">
          系统支持在前端页面注入第三方 UI 组件(PluginSlot 扩展点机制)
        </CardDescription>
      </CardHeader>
      <CardContent className="p-4 pt-0">
        {components.length === 0 ? (
          <div className="flex items-center gap-2 rounded-md border border-dashed border-border p-3 text-xs text-muted-foreground">
            <CheckCircle2 className="h-3.5 w-3.5 text-success" />
            扩展点已就绪,暂无第三方 UI 组件注册
          </div>
        ) : (
          <div className="space-y-2">
            {components.map((comp) => (
              <div
                key={comp.name}
                className="flex items-center justify-between gap-2 rounded-md border border-border bg-muted/20 px-3 py-2"
              >
                <div className="min-w-0">
                  <div className="truncate text-xs font-medium text-foreground">
                    {comp.label || comp.name}
                  </div>
                  {comp.description && (
                    <div className="truncate text-[11px] text-muted-foreground">
                      {comp.description}
                    </div>
                  )}
                </div>
                <Badge variant="muted" className="shrink-0 font-mono text-[11px]">
                  {comp.mountPoint}
                </Badge>
              </div>
            ))}
          </div>
        )}
      </CardContent>
    </Card>
  );
}
