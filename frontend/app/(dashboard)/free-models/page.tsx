"use client";

/**
 * 免费模型目录页(/free-models)— 设计系统 v2 "Mission Control" 重写版。
 *
 * 结构:PageShell → KpiStrip(网关/已启用/已配置额度/延迟)→
 * 网关状态 + 预算 Section(两列)→ 目录 DataTable(测试/启停行内操作)。
 * 数据来自 GET /api/v1/free-models(catalog + gateway + budget)。
 */

import { useCallback, useEffect, useState } from "react";
import { useTranslations } from "next-intl";
import {
  RefreshCw,
  Loader2,
  AlertCircle,
  Sparkles,
  Server,
  KeyRound,
  ExternalLink,
  Zap,
} from "lucide-react";

import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Switch } from "@/components/ui/switch";
import {
  PageShell,
  Section,
  KpiStrip,
  DataTable,
  type ColumnDef,
} from "@/components/terminal";
import {
  freeModelsApi,
  type FreeModelsResponse,
  type FreeModelItem,
  type GatewayStatus,
} from "@/lib/api";
import { formatCompact } from "@/lib/format";
import { cn } from "@/lib/utils";

/** ToS 徽章 variant 映射。 */
function tosBadgeVariant(
  tos: string,
): "success" | "warning" | "info" | "muted" {
  switch (tos) {
    case "self_hosted":
      return "success";
    case "personal_commercial":
      return "success";
    case "proxy_caution":
      return "warning";
    case "keyless":
      return "info";
    default:
      return "muted";
  }
}

/** 类别徽章 variant 映射。 */
function categoryBadgeVariant(
  category: string,
): "default" | "info" | "danger" | "muted" {
  switch (category) {
    case "aggregator":
      return "info";
    case "global_model":
      return "default";
    case "cn_model":
      return "danger";
    default:
      return "muted";
  }
}

export default function FreeModelsPage() {
  const t = useTranslations("freeModels");
  const tCommon = useTranslations("common");

  const [data, setData] = useState<FreeModelsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  // 正在测试的 provider(显示 spinner)
  const [testingProvider, setTestingProvider] = useState<string | null>(null);
  // 测试结果(provider -> {success, latency_ms, error})
  const [testResults, setTestResults] = useState<
    Record<string, { success: boolean; latency_ms: number; error: string | null }>
  >({});
  // 正在切换启用的 provider
  const [togglingProvider, setTogglingProvider] = useState<string | null>(null);

  const loadData = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const resp = await freeModelsApi.list();
      setData(resp);
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  /** 测试某 provider 连通性。 */
  const handleTest = useCallback(async (provider: string) => {
    setTestingProvider(provider);
    try {
      const result = await freeModelsApi.test(provider);
      setTestResults((prev) => ({
        ...prev,
        [provider]: {
          success: result.success,
          latency_ms: result.latency_ms,
          error: result.error,
        },
      }));
    } catch (exc) {
      setTestResults((prev) => ({
        ...prev,
        [provider]: {
          success: false,
          latency_ms: 0,
          error: exc instanceof Error ? exc.message : String(exc),
        },
      }));
    } finally {
      setTestingProvider(null);
    }
  }, []);

  /** 切换 provider 启用状态。 */
  const handleToggleEnabled = useCallback(
    async (provider: string, enabled: boolean) => {
      setTogglingProvider(provider);
      try {
        await freeModelsApi.setEnabled(provider, enabled);
        // 更新本地状态(避免全量刷新)
        setData((prev) => {
          if (!prev) return prev;
          const newCatalog = prev.catalog.map((item) =>
            item.provider === provider ? { ...item, enabled } : item,
          );
          const newEnabledCount = newCatalog.filter((c) => c.enabled).length;
          return {
            ...prev,
            catalog: newCatalog,
            enabled_count: newEnabledCount,
          };
        });
      } catch (exc) {
        setError(exc instanceof Error ? exc.message : String(exc));
      } finally {
        setTogglingProvider(null);
      }
    },
    [],
  );

  const gateway: GatewayStatus | null = data?.gateway ?? null;
  const catalog: FreeModelItem[] = data?.catalog ?? [];
  const budget = data?.budget;
  const omnirouteItem = catalog.find((c) => c.provider === "omniroute");

  // 预算进度条比例
  const budgetRatio =
    budget && budget.total_tokens_per_month > 0
      ? Math.min(
          100,
          (budget.configured_tokens_per_month / budget.total_tokens_per_month) *
            100,
        )
      : 0;

  const columns: ColumnDef<FreeModelItem>[] = [
    {
      key: "provider",
      header: t("catalog.provider"),
      render: (item) => (
        <div className="min-w-0">
          <div className="flex items-center gap-1.5">
            {item.featured && (
              <Sparkles className="h-3.5 w-3.5 shrink-0 text-primary" />
            )}
            <span className="truncate font-medium text-foreground">
              {item.label}
            </span>
          </div>
          <div className="mt-0.5 line-clamp-1 text-xs text-muted-foreground">
            {item.free_tier_desc}
          </div>
        </div>
      ),
    },
    {
      key: "category",
      header: t("catalog.category"),
      hideOnMobile: true,
      render: (item) => (
        <Badge
          variant={categoryBadgeVariant(item.category)}
          className="text-xs"
        >
          {t(`categoryLabel.${item.category}` as never)}
        </Badge>
      ),
    },
    {
      key: "defaultModel",
      header: t("catalog.defaultModel"),
      hideOnMobile: true,
      render: (item) => (
        <code className="block max-w-[180px] truncate font-mono text-xs">
          {item.default_model}
        </code>
      ),
    },
    {
      key: "tokens",
      header: t("budget.tokens"),
      align: "right",
      render: (item) => (
        <span className="tabular-nums">
          {item.free_tokens_per_month
            ? formatCompact(item.free_tokens_per_month)
            : "—"}
          <span className="ml-0.5 text-xs text-muted-foreground">
            {t("budget.perMonth")}
          </span>
        </span>
      ),
    },
    {
      key: "tos",
      header: t("catalog.tos"),
      hideOnMobile: true,
      render: (item) => (
        <div className="flex flex-wrap gap-1">
          <Badge variant={tosBadgeVariant(item.tos)} className="text-xs">
            {t(`tosBadge.${item.tos}` as never)}
          </Badge>
          {item.keyless && (
            <Badge variant="outline" className="text-xs">
              {t("catalog.keyless")}
            </Badge>
          )}
        </div>
      ),
    },
    {
      key: "tasks",
      header: t("catalog.taskAffinity"),
      hideOnMobile: true,
      render: (item) => (
        <div className="flex max-w-[220px] flex-wrap gap-1">
          {item.task_affinity.length > 0 ? (
            item.task_affinity.map((task) => (
              <Badge key={task} variant="secondary" className="text-xs">
                {t(`taskLabel.${task}` as never)}
              </Badge>
            ))
          ) : (
            <span className="text-xs text-muted-foreground">—</span>
          )}
        </div>
      ),
    },
    {
      key: "key",
      header: "Key",
      hideOnMobile: true,
      render: (item) => (
        <div className="flex items-center gap-1.5 text-xs">
          {item.keyless ? (
            <span className="text-info">{t("catalog.keyless")}</span>
          ) : item.masked_key ? (
            <code className="font-mono text-success">{item.masked_key}</code>
          ) : (
            <span className="text-warning">
              {t("catalog.keyNotConfigured")}
            </span>
          )}
          {item.apply_url && !item.masked_key && !item.keyless && (
            <a
              href={item.apply_url}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-0.5 text-primary hover:underline"
            >
              {t("actions.applyKey")}
              <ExternalLink className="h-3 w-3" />
            </a>
          )}
        </div>
      ),
    },
    {
      key: "testResult",
      header: t("actions.test"),
      hideOnMobile: true,
      render: (item) => {
        const tr = testResults[item.provider];
        if (!tr) return <span className="text-xs text-muted-foreground">—</span>;
        return (
          <span
            className={cn(
              "text-xs",
              tr.success ? "text-success" : "text-danger",
            )}
          >
            {tr.success
              ? `${t("testResult.success")} · ${t("testResult.latency", {
                  ms: tr.latency_ms,
                })}`
              : `${t("testResult.failed")}`}
          </span>
        );
      },
    },
    {
      key: "actions",
      header: "",
      align: "right",
      render: (item) => {
        const canToggle = item.keyless || Boolean(item.masked_key);
        const testing = testingProvider === item.provider;
        const toggling = togglingProvider === item.provider;
        return (
          <div className="flex items-center justify-end gap-2">
            <Switch
              checked={item.enabled}
              onCheckedChange={(enabled) =>
                void handleToggleEnabled(item.provider, enabled)
              }
              disabled={toggling || !canToggle}
              aria-label={
                item.enabled ? t("actions.disable") : t("actions.enable")
              }
            />
            <Button
              variant="outline"
              size="sm"
              onClick={() => void handleTest(item.provider)}
              disabled={testing || !canToggle}
            >
              {testing ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Server className="h-3.5 w-3.5" />
              )}
              <span className="ml-1 text-xs">
                {testing ? t("actions.testing") : t("actions.test")}
              </span>
            </Button>
          </div>
        );
      },
    },
  ];

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<Sparkles className="h-5 w-5" />}
      status={
        gateway ? (
          <Badge variant={gateway.reachable ? "success" : "danger"}>
            <span
              className={cn(
                "status-dot status-dot-pulse mr-1",
                gateway.reachable ? "bg-success" : "bg-danger",
              )}
            />
            {gateway.reachable
              ? t("gateway.reachable")
              : t("gateway.unreachable")}
          </Badge>
        ) : undefined
      }
      actions={
        <Button
          variant="outline"
          size="sm"
          onClick={() => void loadData()}
          disabled={loading}
        >
          {loading ? (
            <Loader2 className="h-4 w-4 animate-spin" />
          ) : (
            <RefreshCw className="h-4 w-4" />
          )}
          <span className="ml-1">{tCommon("refresh")}</span>
        </Button>
      }
    >
      {error && (
        <div className="mb-4 flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger">
          <AlertCircle className="h-4 w-4 shrink-0" />
          <span className="flex-1">{error}</span>
          <Button
            variant="ghost"
            size="sm"
            onClick={() => {
              setError(null);
              void loadData();
            }}
          >
            {tCommon("retry")}
          </Button>
        </div>
      )}

      {/* 总览指标带 */}
      <KpiStrip
        items={[
          {
            label: t("gateway.title"),
            value: gateway?.models_count ?? 0,
            hint: gateway?.reachable
              ? t("gateway.reachable")
              : t("gateway.unreachable"),
            tone: gateway?.reachable ? "up" : "down",
          },
          {
            label: t("enabledCount", { count: data?.enabled_count ?? 0 }),
            value: data?.enabled_count ?? 0,
          },
          {
            label: t("budget.configured"),
            value: formatCompact(budget?.configured_tokens_per_month ?? 0),
            hint: `/ ${formatCompact(budget?.total_tokens_per_month ?? 0)} ${t("budget.perMonth")}`,
          },
          {
            label: t("gateway.latency"),
            value: `${formatCompact(gateway?.latency_ms ?? 0)} ms`,
            tone: (gateway?.latency_ms ?? 0) > 500 ? "down" : "neutral",
          },
        ]}
      />

      {/* 网关状态 + 预算 */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <Section
          title={t("gateway.title")}
          icon={<Sparkles className="h-4 w-4" />}
          actions={
            gateway ? (
              <Badge variant={gateway.reachable ? "success" : "danger"}>
                {gateway.reachable
                  ? t("gateway.reachable")
                  : t("gateway.unreachable")}
              </Badge>
            ) : undefined
          }
        >
          {loading && !data ? (
            <div className="space-y-2">
              <div className="skeleton-shimmer h-4 w-3/4 rounded" />
              <div className="skeleton-shimmer h-4 w-1/2 rounded" />
              <div className="skeleton-shimmer h-4 w-2/3 rounded" />
            </div>
          ) : gateway ? (
            <div className="space-y-2 text-sm">
              <div className="flex items-center justify-between gap-2">
                <span className="shrink-0 text-muted-foreground">
                  {t("gateway.baseUrl")}
                </span>
                <code className="min-w-0 truncate text-right font-mono text-xs">
                  {gateway.base_url}
                </code>
              </div>
              {gateway.reachable && (
                <>
                  <div className="flex justify-between">
                    <span className="text-muted-foreground">
                      {t("gateway.models")}
                    </span>
                    <span className="font-medium tabular-nums">
                      {gateway.models_count}
                    </span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-muted-foreground">
                      {t("gateway.latency")}
                    </span>
                    <span className="font-medium tabular-nums">
                      {gateway.latency_ms}ms
                    </span>
                  </div>
                </>
              )}
              {!gateway.reachable && gateway.error && (
                <p className="text-xs text-muted-foreground">{gateway.error}</p>
              )}
              {/* Master key 脱敏状态 */}
              <div className="flex items-center justify-between border-t border-border pt-2">
                <span className="flex items-center gap-1 text-muted-foreground">
                  <KeyRound className="h-3.5 w-3.5" />
                  {t("gateway.masterKey")}
                </span>
                {omnirouteItem?.masked_key ? (
                  <code className="font-mono text-xs">
                    {omnirouteItem.masked_key}
                  </code>
                ) : (
                  <span className="text-xs text-warning">
                    {t("gateway.notConfigured")}
                  </span>
                )}
              </div>
            </div>
          ) : (
            <span className="text-sm text-muted-foreground">
              {tCommon("noData")}
            </span>
          )}
        </Section>

        <Section
          title={t("budget.title")}
          subtitle={t("enabledCount", { count: data?.enabled_count ?? 0 })}
          icon={<Zap className="h-4 w-4" />}
        >
          {loading && !data ? (
            <div className="space-y-2">
              <div className="skeleton-shimmer h-8 w-1/3 rounded" />
              <div className="skeleton-shimmer h-2 w-full rounded-full" />
            </div>
          ) : budget ? (
            <div className="space-y-3">
              <div className="flex items-end justify-between">
                <div>
                  <p className="font-mono text-2xl font-bold tabular-nums">
                    {formatCompact(budget.configured_tokens_per_month)}
                  </p>
                  <p className="text-xs text-muted-foreground">
                    {t("budget.configured")} {t("budget.perMonth")}
                  </p>
                </div>
                <div className="text-right">
                  <p className="text-sm tabular-nums text-muted-foreground">
                    / {formatCompact(budget.total_tokens_per_month)}
                  </p>
                  <p className="text-xs text-muted-foreground">
                    {t("budget.total")} {t("budget.perMonth")}
                  </p>
                </div>
              </div>
              {/* 进度条 */}
              <div className="h-2 w-full overflow-hidden rounded-full bg-muted">
                <div
                  className={cn(
                    "h-full rounded-full transition-all",
                    budgetRatio >= 90
                      ? "bg-danger"
                      : budgetRatio >= 70
                        ? "bg-warning"
                        : "bg-primary",
                  )}
                  style={{ width: `${budgetRatio}%` }}
                />
              </div>
              <p className="text-right font-mono text-xs tabular-nums text-muted-foreground">
                {budgetRatio.toFixed(1)}%
              </p>
            </div>
          ) : (
            <span className="text-sm text-muted-foreground">
              {tCommon("noData")}
            </span>
          )}
        </Section>
      </div>

      {/* 免费模型目录(表格化) */}
      <Section
        title={t("catalog.title")}
        subtitle={t("enabledCount", { count: data?.enabled_count ?? 0 })}
        icon={<Sparkles className="h-4 w-4" />}
        padded={false}
      >
        <DataTable
          columns={columns}
          rows={catalog}
          rowKey={(item) => item.provider}
          loading={loading && !data}
          skeletonRows={6}
          emptyTitle={t("empty")}
          stickyActions
        />
      </Section>
    </PageShell>
  );
}
