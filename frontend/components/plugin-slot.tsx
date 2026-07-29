"use client";

/**
 * PluginSlot —— 前端 UI 扩展点插槽(SD-4)。
 *
 * 在页面指定位置渲染所有注册到该挂载点的 UI 组件插件。
 * 无组件注册时不渲染任何内容(避免空占位污染布局)。
 *
 * 用法:
 *   <PluginSlot mountPoint="dashboard_widget" context={{ traderId: "x" }} />
 *
 * 注册组件(在客户端模块中):
 *   pluginRegistry.registerComponent({
 *     name: "my-widget",
 *     label: "我的小组件",
 *     mountPoint: "dashboard_widget",
 *     component: MyWidget,
 *   });
 *
 * 设计要点:
 * - 客户端组件("use client"),SSR 安全(useEffect 内访问注册表);
 * - 一次性读取注册表(组件在布局初始化后注册,页面渲染时已就绪);
 * - 组件按注册顺序纵向堆叠,外层 className 可自定义布局;
 * - context 透传给每个挂载组件(作为 props 展开)。
 *
 * 来源依据:.trae/knowledge-base/系统默认内容研究与补充规划.md 第三节 SD-4(Q6 已审批)。
 */

import { useEffect, useState } from "react";

import {
  pluginRegistry,
  type MountPoint,
  type UIComponentPlugin,
} from "@/lib/plugin-registry";

export interface PluginSlotProps {
  /** 挂载点标识(与 UIComponentPlugin.mountPoint 对齐)。 */
  mountPoint: MountPoint;
  /** 透传给每个挂载组件的上下文(作为 props 展开)。 */
  context?: Record<string, unknown>;
  /** 自定义容器 className;默认纵向间距 space-y-3。 */
  className?: string;
}

/**
 * 渲染指定挂载点的全部 UI 组件插件。
 *
 * 无组件时返回 null(不渲染空占位),确保未注册插件的页面布局不受影响。
 */
export function PluginSlot({
  mountPoint,
  context,
  className,
}: PluginSlotProps) {
  const [components, setComponents] = useState<UIComponentPlugin[]>([]);

  useEffect(() => {
    // 从前端插件注册表获取该挂载点的全部已注册组件
    setComponents(pluginRegistry.getComponents(mountPoint));
  }, [mountPoint]);

  if (components.length === 0) {
    return null;
  }

  return (
    <div className={className ?? "space-y-3"}>
      {components.map((comp) => {
        const Component = comp.component;
        return <Component key={comp.name} {...context} />;
      })}
    </div>
  );
}
