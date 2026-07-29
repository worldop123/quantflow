"use client";

import { Plug } from "lucide-react";

import { pluginsApi, type ConnectorPlugin } from "@/lib/api";
import { useStaticRefresh } from "@/lib/use-static-refresh";
import { Badge } from "@/components/ui/badge";
import { DashboardCardShell } from "./dashboard-card-shell";

/**
 * 交易所连通状态面板(QF-P1-1):展示已接入的交易所连接器清单。
 *
 * 数据源:GET /api/v1/plugins/connectors(返回所有已注册交易所连接器)
 * 刷新:30s
 *
 * 注:当前展示连接器元数据(交易所名/交易类型/testnet 支持度),
 * 不做实时 ping 测试(避免每个交易所都触发网络请求导致面板变慢)。
 * 实时连通性测试在「交易所配置」页有专门的测试按钮。
 */
export function ExchangeStatusCard({ intervalSec = 30 }: { intervalSec?: number }) {
  const { data, loading, error, refresh, lastUpdated } = useStaticRefresh<
    ConnectorPlugin[]
  >(async () => await pluginsApi.listConnectors(), {
    intervalSec,
    immediate: true,
  });

  const connectors = data ?? [];

  return (
    <DashboardCardShell
      title="交易所连通状态"
      icon={Plug}
      source="GET /api/v1/plugins/connectors"
      lastUpdated={lastUpdated}
      loading={loading && connectors.length === 0}
      error={error}
      onRefresh={refresh}
      viewAllHref="/plugins"
      empty={connectors.length === 0}
      emptyText="暂无交易所连接器"
    >
      <div className="space-y-2">
        <div className="flex items-center justify-between text-xs">
          <span className="text-muted-foreground">已接入交易所</span>
          <Badge variant="default" className="font-mono">
            {connectors.length}
          </Badge>
        </div>
        <div className="grid max-h-40 grid-cols-1 gap-1.5 overflow-y-auto sm:grid-cols-2">
          {connectors.map((c) => (
            <div
              key={c.id}
              className="flex items-center justify-between rounded-md border border-border/60 bg-card/40 px-2 py-1.5 transition-all duration-150 hover:border-border hover:bg-accent/40"
            >
              <span className="truncate text-xs font-medium">{c.name}</span>
              <div className="flex items-center gap-0.5">
                {c.testnet_supported && (
                  <span
                    className="h-1.5 w-1.5 rounded-full bg-success"
                    title="支持模拟盘"
                  />
                )}
              </div>
            </div>
          ))}
        </div>
        <div className="text-[11px] text-muted-foreground/70">
          绿点 = 支持模拟盘 · 共 {connectors.length} 家交易所
        </div>
      </div>
    </DashboardCardShell>
  );
}
