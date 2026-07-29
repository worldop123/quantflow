"use client";

/**
 * 插件依赖检查结果展示(Phase 4.3)。
 *
 * 复用于:
 * - 管理员「上传」Tab 与开发者上传页:上传成功后展示实时依赖检查结果;
 * - 管理员「审核」Tab:每条提交记录展示依赖检查,辅助审核决策。
 *
 * 后端契约(plugins/upload.py._check_dependencies):
 *   missing[] / self_dependency / has_cycle / cycle_path[] /
 *   available[{name,version}] / registered_count / blocking
 *
 * 容错:后端较旧版本未返回 dependency_check 字段时,展示一条 muted 提示
 * 「依赖检查未启用」,不阻断任何流程。
 */

import {
  AlertTriangle,
  CheckCircle2,
  AlertCircle,
  Info,
  GitBranch,
  Package,
} from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { cn } from "@/lib/utils";
import type { PluginDependencyCheck } from "@/lib/api";

interface DependencyCheckAlertProps {
  /** 依赖检查结果;undefined / null 时展示「未启用」提示。 */
  check?: PluginDependencyCheck | null;
  /** 紧凑模式(列表行内),减少纵向间距。 */
  compact?: boolean;
  className?: string;
}

/** 渲染单个依赖检查结果块。 */
export function DependencyCheckAlert({
  check,
  compact = false,
  className,
}: DependencyCheckAlertProps) {
  // 后端较旧版本未返回此字段 → 容错提示
  if (!check) {
    return (
      <div
        className={cn(
          "flex items-center gap-1.5 text-[11px] text-muted-foreground/70",
          className,
        )}
        title="后端较旧版本未返回 dependency_check 字段,重启后端后生效"
      >
        <Info className="h-3 w-3" />
        依赖检查未启用(后端版本较旧)
      </div>
    );
  }

  const pad = compact ? "px-2 py-1.5" : "px-3 py-2";

  // 1. 阻断性问题:自依赖 / 循环依赖
  if (check.blocking) {
    const reasons: string[] = [];
    if (check.self_dependency) {
      reasons.push("自依赖(声明了自身作为依赖)");
    }
    if (check.has_cycle) {
      const path = check.cycle_path.join(" → ");
      reasons.push(`循环依赖:${path}`);
    }
    return (
      <div
        className={cn(
          "flex items-start gap-2 rounded-md border border-danger/40 bg-danger/10 text-xs text-danger",
          pad,
          className,
        )}
      >
        <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
        <div className="space-y-0.5">
          <div className="font-medium">依赖检查未通过(将阻断发布)</div>
          {reasons.map((r, i) => (
            <div key={i} className="text-[11px]">{r}</div>
          ))}
          <div className="text-[11px] text-danger/80">
            请修正 metadata.dependencies 后重新上传。
          </div>
        </div>
      </div>
    );
  }

  // 2. 缺失依赖(预警,不阻断)
  if (check.missing.length > 0) {
    return (
      <div
        className={cn(
          "flex items-start gap-2 rounded-md border border-warning/40 bg-warning/10 text-xs text-warning",
          pad,
          className,
        )}
      >
        <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
        <div className="space-y-0.5">
          <div className="font-medium">
            缺失依赖({check.missing.length} 项,仅预警不阻断)
          </div>
          <div className="flex flex-wrap gap-1">
            {check.missing.map((d) => (
              <Badge key={d} variant="outline" className="text-[11px]">
                {d}
              </Badge>
            ))}
          </div>
          <div className="text-[11px] text-warning/80">
            这些依赖可能也处于待审核状态,发布前请确认依赖已就绪。
          </div>
        </div>
      </div>
    );
  }

  // 3. 健康:所有依赖已注册且无环
  const availableText =
    check.available.length > 0
      ? check.available.map((a) => `${a.name}@${a.version}`).join(" · ")
      : "无外部依赖";

  return (
    <div
      className={cn(
        "flex items-start gap-2 rounded-md border border-success/40 bg-success/10 text-xs text-success",
        pad,
        className,
      )}
    >
      <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0" />
      <div className="space-y-0.5">
        <div className="font-medium">依赖检查通过</div>
        <div className="flex flex-wrap items-center gap-2 text-[11px] text-success/80">
          <span className="inline-flex items-center gap-1">
            <GitBranch className="h-3 w-3" />
            {availableText}
          </span>
          <span className="inline-flex items-center gap-1">
            <Package className="h-3 w-3" />
            已注册插件 {check.registered_count} 个
          </span>
        </div>
      </div>
    </div>
  );
}
