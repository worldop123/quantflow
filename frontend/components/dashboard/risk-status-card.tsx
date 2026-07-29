"use client";

import { useEffect, useState } from "react";
import { ShieldAlert } from "lucide-react";

import {
  api,
  riskApi,
  type CircuitBreakerState,
  type RiskProfile,
  type User,
} from "@/lib/api";
import { useStaticRefresh } from "@/lib/use-static-refresh";
import { Badge } from "@/components/ui/badge";
import { DashboardCardShell } from "./dashboard-card-shell";

/**
 * 风控熔断状态面板(QF-P1-1):展示当前熔断状态 + 风控预设清单。
 *
 * 数据源:
 * - GET /api/v1/risk/circuit-breaker/{tenant_id}(熔断状态)
 * - GET /api/v1/risk/profiles(三档预设,系统级共享,无需 tenant_id)
 * 刷新:30s
 *
 * 注:熔断状态需要 tenant_id,先调 /api/auth/me 获取当前用户租户。
 * 若获取失败则仅展示预设(降级不阻塞)。
 */
export function RiskStatusCard({ intervalSec = 30 }: { intervalSec?: number }) {
  const [tenantId, setTenantId] = useState<string | null>(null);

  // 先获取当前用户 tenant_id(只获取一次)
  useEffect(() => {
    let mounted = true;
    api
      .get<User>("/api/auth/me")
      .then((u) => {
        if (mounted) setTenantId(u.tenant_id);
      })
      .catch(() => {
        // 降级:无 tenant_id 则只展示预设
      });
    return () => {
      mounted = false;
    };
  }, []);

  const { data, loading, error, refresh, lastUpdated } = useStaticRefresh<
    { breaker: CircuitBreakerState | null; profiles: RiskProfile[] }
  >(
    async () => {
      const [breakerR, profilesR] = await Promise.allSettled([
        tenantId ? riskApi.getCircuitBreaker(tenantId) : Promise.reject(),
        riskApi.getProfiles(),
      ]);
      return {
        breaker:
          breakerR.status === "fulfilled" ? breakerR.value : null,
        profiles:
          profilesR.status === "fulfilled" ? profilesR.value : [],
      };
    },
    { intervalSec, immediate: true },
  );

  const breaker = data?.breaker ?? null;
  const profiles = data?.profiles ?? [];
  const isTripped = breaker?.state === "tripped" || breaker?.state === "open";

  return (
    <DashboardCardShell
      title="风控熔断状态"
      icon={ShieldAlert}
      source="GET /api/v1/risk/circuit-breaker + /profiles"
      lastUpdated={lastUpdated}
      loading={loading && !data}
      error={error}
      onRefresh={refresh}
      viewAllHref="/risk"
      empty={!breaker && profiles.length === 0}
      emptyText="暂无风控配置"
    >
      <div className="space-y-3">
        {/* 熔断状态 */}
        <div
          className={`flex items-center justify-between rounded-md border p-2.5 text-xs ${
            isTripped
              ? "border-danger/40 bg-danger/5"
              : "border-success/40 bg-success/5"
          }`}
        >
          <div className="flex items-center gap-2">
            <span
              className={`h-2 w-2 rounded-full ${
                isTripped ? "bg-danger" : "bg-success"
              } ${isTripped ? "animate-pulse" : ""}`}
            />
            <span className="font-medium">
              {isTripped ? "已熔断" : "正常运行"}
            </span>
          </div>
          <span className="text-muted-foreground">
            {breaker?.state ?? "unknown"}
          </span>
        </div>

        {/* 熔断详情(已熔断时展示) */}
        {isTripped && breaker?.reason && (
          <div className="rounded-md bg-muted/50 p-2 text-[11px] text-muted-foreground">
            原因:{breaker.reason}
            {breaker.tripped_at && (
              <span className="ml-2">
                触发:
                {new Date(breaker.tripped_at * 1000).toLocaleString("zh-CN", {
                  hour12: false,
                })}
              </span>
            )}
            {breaker.cooldown_sec && (
              <span className="ml-2">冷却:{breaker.cooldown_sec}s</span>
            )}
          </div>
        )}

        {/* 风控预设清单 */}
        {profiles.length > 0 && (
          <div>
            <div className="mb-1 text-[11px] text-muted-foreground">
              可用预设(系统级)
            </div>
            <div className="flex flex-wrap gap-1">
              {profiles.map((p) => (
                <Badge
                  key={p.name}
                  variant="outline"
                  className="text-[11px] font-normal"
                >
                  {p.name}
                </Badge>
              ))}
            </div>
          </div>
        )}
      </div>
    </DashboardCardShell>
  );
}
