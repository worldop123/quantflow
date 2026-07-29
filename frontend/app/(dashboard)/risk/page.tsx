"use client";

/**
 * 风控配置页(设计系统 v2 "Mission Control" 重写)。
 *
 * 功能(与旧版逐项对齐,无遗漏):
 *  - 熔断器状态展示 + 手动重置(GET/POST /circuit-breaker)
 *  - 风控三档预设一键应用(保守 / 平衡 / 激进,POST /profiles/{name}/apply)
 *  - 风控规则编辑与保存(GET/PUT /config,启用开关 + 5 条规则)
 *  - 审计日志表格 + 时间线视图(GET /audit-log)
 *
 * 结构:PageShell → 熔断状态 Section → 预设 Section → Tabs(规则 / 审计)。
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  ShieldCheck,
  RefreshCw,
  Loader2,
  AlertCircle,
  Save,
  RotateCcw,
  History,
  Zap,
  Sparkles,
  Check,
} from "lucide-react";

import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import {
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
} from "@/components/ui/tabs";
import {
  riskApi,
  type RiskConfig,
  type RiskAuditLog,
  type CircuitBreakerState,
  type RiskProfile,
} from "@/lib/api";
import { getCurrentUser } from "@/lib/auth";
import { formatRelativeTime, formatTime } from "@/lib/format";
import { cn } from "@/lib/utils";
import { useTranslations } from "next-intl";
import {
  PageShell,
  Section,
  DataTable,
  LiveBadge,
  type ColumnDef,
} from "@/components/terminal";

/** next-intl 翻译函数类型(供子组件复用,避免重复 useTranslations)。 */
type TFunc = ReturnType<typeof useTranslations>;

/** 风控规则项(单条)。 */
interface RiskRuleItem {
  /** 规则键名,如 max_exposure / max_single_loss / max_drawdown / max_leverage / symbol_whitelist。 */
  key: string;
  /** 展示名称。 */
  label: string;
  /** 描述。 */
  description: string;
  /** 当前值(数值或字符串数组)。 */
  value: number | string[];
  /** 单位/占位说明。 */
  unit?: string;
  /** 输入框占位符。 */
  placeholder?: string;
}

/** 默认规则模板(后端 config 为空时使用,同时作为新建规则的可选项;label/description/placeholder 由 i18n 渲染)。 */
const DEFAULT_RULES: RiskRuleItem[] = [
  {
    key: "max_exposure",
    label: "Max Exposure",
    description: "Account-wide total notional exposure cap (USD)",
    value: 100000,
    unit: "USD",
    placeholder: "e.g. 100000",
  },
  {
    key: "max_single_loss",
    label: "Single Position Loss Cap",
    description: "Max allowed loss per position (USD)",
    value: 5000,
    unit: "USD",
    placeholder: "e.g. 5000",
  },
  {
    key: "max_drawdown",
    label: "Max Drawdown",
    description: "Max drawdown percentage vs. net value",
    value: 20,
    unit: "%",
    placeholder: "e.g. 20",
  },
  {
    key: "max_leverage",
    label: "Max Leverage",
    description: "Max leverage multiple allowed per position",
    value: 10,
    unit: "x",
    placeholder: "e.g. 10",
  },
  {
    key: "symbol_whitelist",
    label: "Symbol Whitelist",
    description: "Allowed trading symbols (comma-separated)",
    value: [],
    placeholder: "e.g. BTC/USDT,ETH/USDT",
  },
];

/** 把后端 config 对象解析为可编辑规则列表。 */
function parseConfig(config: Record<string, unknown>): RiskRuleItem[] {
  return DEFAULT_RULES.map((tpl) => {
    const raw = config[tpl.key];
    if (tpl.key === "symbol_whitelist") {
      if (Array.isArray(raw)) {
        return { ...tpl, value: raw.map(String) };
      }
      if (typeof raw === "string" && raw.trim()) {
        return { ...tpl, value: raw.split(",").map((s) => s.trim()).filter(Boolean) };
      }
      return { ...tpl, value: [] };
    }
    const n = typeof raw === "string" ? parseFloat(raw) : typeof raw === "number" ? raw : NaN;
    return { ...tpl, value: Number.isFinite(n) ? n : (tpl.value as number) };
  });
}

/** 把规则列表序列化为后端 config 对象。 */
function serializeRules(rules: RiskRuleItem[]): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  rules.forEach((r) => {
    out[r.key] = r.value;
  });
  return out;
}

/** 熔断状态展示元信息(label 由 i18n 渲染)。 */
function breakerMeta(state: string, t: TFunc): {
  label: string;
  variant: "success" | "danger" | "warning" | "muted";
  dot: string;
} {
  switch (state) {
    case "closed":
      return { label: t("breakerState.closed"), variant: "success", dot: "bg-success" };
    case "open":
      return { label: t("breakerState.open"), variant: "danger", dot: "bg-danger" };
    case "half_open":
      return { label: t("breakerState.halfOpen"), variant: "warning", dot: "bg-warning" };
    default:
      return { label: state || t("breakerState.unknown"), variant: "muted", dot: "bg-muted-foreground" };
  }
}

export default function RiskPage() {
  const t = useTranslations("riskPage");
  const [tenantId, setTenantId] = useState<string | null>(null);
  const [config, setConfig] = useState<RiskConfig | null>(null);
  const [rules, setRules] = useState<RiskRuleItem[]>(DEFAULT_RULES);
  const [auditLog, setAuditLog] = useState<RiskAuditLog[]>([]);
  const [breaker, setBreaker] = useState<CircuitBreakerState | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [resetting, setResetting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);
  // 风控三档预设(保守 / 平衡 / 激进),系统级模板,所有租户共享
  const [profiles, setProfiles] = useState<RiskProfile[]>([]);
  // 当前正在应用的预设名(null 表示未在应用)
  const [applyingProfile, setApplyingProfile] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const user = await getCurrentUser();
      const tid = user?.tenant_id ?? "";
      if (tid) setTenantId(tid);
      // 并行加载配置 / 审计日志 / 熔断状态 / 三档预设(配置缺失时使用默认)
      // 任一接口失败用默认值兜底,失败项收集到 failures 提示,避免整页空白。
      const [cfgR, logsR, brR, profsR] = await Promise.allSettled([
        tid ? riskApi.getConfig(tid) : Promise.resolve(null),
        riskApi.getAuditLog({ page: 1, page_size: 50 }),
        tid ? riskApi.getCircuitBreaker(tid) : Promise.resolve(null),
        riskApi.getProfiles(),
      ]);
      const failures: string[] = [];
      if (cfgR.status === "rejected") failures.push(t("failures.config"));
      if (logsR.status === "rejected") failures.push(t("failures.auditLog"));
      if (brR.status === "rejected") failures.push(t("failures.breaker"));
      if (profsR.status === "rejected") failures.push(t("failures.profiles"));
      const cfg = cfgR.status === "fulfilled" ? cfgR.value : null;
      const logs = logsR.status === "fulfilled" ? logsR.value : [];
      const br = brR.status === "fulfilled" ? brR.value : null;
      const profs = profsR.status === "fulfilled" ? profsR.value : [];
      if (cfg) {
        setConfig(cfg);
        setRules(parseConfig(cfg.config ?? {}));
      }
      setAuditLog(Array.isArray(logs) ? logs : []);
      if (br) setBreaker(br);
      if (Array.isArray(profs)) setProfiles(profs);
      if (failures.length) {
        setError(t("partialFail", { endpoints: failures.join("、") }));
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : t("loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    load();
  }, [load]);

  /** 修改单条规则值(数值字段)。 */
  function updateNumRule(key: string, value: number) {
    setRules((prev) => prev.map((r) => (r.key === key ? { ...r, value } : r)));
  }
  /** 修改币种白名单(逗号分隔字符串)。 */
  function updateWhitelist(text: string) {
    const arr = text.split(",").map((s) => s.trim()).filter(Boolean);
    setRules((prev) =>
      prev.map((r) => (r.key === "symbol_whitelist" ? { ...r, value: arr } : r)),
    );
  }

  /** 保存风控配置。 */
  async function handleSave() {
    if (!tenantId) {
      setError(t("noTenant"));
      return;
    }
    setSaving(true);
    setError(null);
    setSuccess(null);
    try {
      const updated = await riskApi.updateConfig(tenantId, {
        config: serializeRules(rules),
        is_active: config?.is_active ?? true,
      });
      setConfig(updated);
      setSuccess(t("saveSuccess"));
    } catch (err) {
      setError(err instanceof Error ? err.message : t("saveFailed"));
    } finally {
      setSaving(false);
    }
  }

  /** 手动重置熔断。 */
  async function handleResetBreaker() {
    if (!tenantId) return;
    if (!window.confirm(t("resetConfirm"))) return;
    setResetting(true);
    setError(null);
    try {
      const next = await riskApi.resetCircuitBreaker(tenantId);
      setBreaker(next);
      setSuccess(t("resetSuccess"));
    } catch (err) {
      setError(err instanceof Error ? err.message : t("resetFailed"));
    } finally {
      setResetting(false);
    }
  }

  /** 一键应用风控预设(保守 / 平衡 / 激进)到当前租户。
   * 应用后写入 RiskConfig 表,后续可在"风控规则"标签页微调单项参数。 */
  async function handleApplyProfile(profileName: string, profileLabel: string) {
    if (!tenantId) {
      setError(t("noTenant"));
      return;
    }
    if (
      !window.confirm(
        t("applyConfirm", { label: profileLabel }),
      )
    ) {
      return;
    }
    setApplyingProfile(profileName);
    setError(null);
    setSuccess(null);
    try {
      const updated = await riskApi.applyProfile(tenantId, profileName);
      setConfig(updated);
      setRules(parseConfig(updated.config ?? {}));
      setSuccess(t("applySuccess", { label: profileLabel }));
    } catch (err) {
      setError(err instanceof Error ? err.message : t("applyFailed"));
    } finally {
      setApplyingProfile(null);
    }
  }

  /** 从预设 config 提取关键阈值用于摘要展示(敞口 / 回撤 / 杠杆)。 */
  function profileSummary(cfg: Record<string, unknown>): string {
    const exposure = cfg.max_exposure_usd ?? cfg.max_exposure;
    const drawdown = cfg.max_drawdown_pct ?? cfg.max_drawdown;
    const leverage = cfg.leverage_limit ?? cfg.max_leverage;
    const parts: string[] = [];
    if (typeof exposure === "number") {
      parts.push(t("summaryExposure", { value: exposure.toLocaleString() }));
    }
    if (typeof drawdown === "number") {
      parts.push(t("summaryDrawdown", { value: drawdown }));
    }
    if (typeof leverage === "number") {
      parts.push(t("summaryLeverage", { value: leverage }));
    }
    return parts.join(" · ");
  }

  /** 判断当前已加载配置是否与某预设一致(用于展示"当前生效"标记)。 */
  function isActiveProfile(profileCfg: Record<string, unknown>): boolean {
    if (!config?.config) return false;
    const keys = ["max_exposure_usd", "max_drawdown_pct", "leverage_limit"];
    return keys.every((k) => {
      const cur = config.config[k];
      const prof = profileCfg[k];
      // 数值比较允许微小浮点差异
      if (typeof cur === "number" && typeof prof === "number") {
        return Math.abs(cur - prof) < 1e-6;
      }
      return cur === prof;
    });
  }

  const isActive = config?.is_active ?? true;

  const breakerInfo = breaker
    ? breakerMeta(breaker.state, t)
    : breakerMeta("closed", t);

  /** 审计日志时间线分组(按日期)。 */
  const groupedLogs = useMemo(() => {
    const m = new Map<string, RiskAuditLog[]>();
    auditLog.forEach((l) => {
      const day = (l.created_at ?? "").slice(0, 10) || t("unknownDate");
      const arr = m.get(day) ?? [];
      arr.push(l);
      m.set(day, arr);
    });
    return Array.from(m.entries());
  }, [auditLog, t]);

  /** 审计日志表格列定义。 */
  const auditColumns: ColumnDef<RiskAuditLog>[] = [
    {
      key: "time",
      header: t("auditTable.time"),
      render: (l) => (
        <span className="whitespace-nowrap font-mono text-xs text-muted-foreground">
          {formatTime(l.created_at)}
          <span className="block text-[11px]">
            {(l.created_at ?? "").slice(0, 10)}
          </span>
        </span>
      ),
    },
    {
      key: "action",
      header: t("auditTable.action"),
      render: (l) => (
        <Badge
          variant={
            l.action.includes("reset")
              ? "warning"
              : l.action.includes("trip") || l.action.includes("violation")
                ? "danger"
                : "info"
          }
          className="font-normal"
        >
          {l.action}
        </Badge>
      ),
    },
    {
      key: "resourceType",
      header: t("auditTable.resourceType"),
      hideOnMobile: true,
      render: (l) => (
        <span className="font-mono text-xs text-muted-foreground">
          {l.resource_type ?? "—"}
        </span>
      ),
    },
    {
      key: "detail",
      header: t("auditTable.detail"),
      render: (l) => (
        <span className="block max-w-[400px] truncate font-mono text-xs text-muted-foreground">
          {Object.keys(l.detail ?? {}).length > 0
            ? JSON.stringify(l.detail)
            : "—"}
        </span>
      ),
    },
    {
      key: "ip",
      header: t("auditTable.ip"),
      hideOnMobile: true,
      render: (l) => (
        <span className="font-mono text-xs text-muted-foreground">
          {l.ip ?? "—"}
        </span>
      ),
    },
  ];

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<ShieldCheck className="h-5 w-5" />}
      status={
        <LiveBadge
          state={breakerInfo.variant === "danger" ? "offline" : "live"}
          label={breakerInfo.label}
        />
      }
      actions={
        <>
          <Button
            variant="outline"
            size="sm"
            onClick={load}
            disabled={loading}
          >
            <RefreshCw className={cn("h-4 w-4", loading && "animate-spin")} />
            {t("refresh")}
          </Button>
          <Button
            size="sm"
            onClick={handleSave}
            disabled={saving || !tenantId}
          >
            {saving ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <Save className="h-4 w-4" />
            )}
            {t("saveConfig")}
          </Button>
        </>
      }
    >
      {error && (
        <div className="mb-4 flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger">
          <AlertCircle className="h-4 w-4 shrink-0" />
          {error}
        </div>
      )}
      {success && (
        <div className="mb-4 flex items-center gap-2 rounded-md border border-success/30 bg-success/10 px-3 py-2 text-sm text-success">
          <ShieldCheck className="h-4 w-4 shrink-0" />
          {success}
        </div>
      )}

      {/* 熔断器状态 */}
      <Section
        title={t("breakerTitle")}
        icon={<Zap className="h-4 w-4" />}
        actions={
          <Button
            variant="outline"
            size="sm"
            onClick={handleResetBreaker}
            disabled={resetting || !tenantId || breaker?.state === "closed"}
          >
            {resetting ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <RotateCcw className="h-4 w-4" />
            )}
            {t("manualReset")}
          </Button>
        }
      >
        <div className="flex items-center gap-3">
          <Badge variant={breakerInfo.variant} className="gap-1.5">
            <span className={cn("status-dot", breakerInfo.dot)} />
            {breakerInfo.label}
          </Badge>
          <p className="text-xs text-muted-foreground">
            {breaker?.reason
              ? t("breakerReason", { reason: breaker.reason })
              : t("breakerNormal")}
            {breaker?.tripped_at
              ? t("breakerTrippedAt", {
                  time: formatRelativeTime(breaker.tripped_at * 1000),
                })
              : ""}
            {breaker?.cooldown_sec
              ? t("breakerCooldown", { seconds: breaker.cooldown_sec })
              : ""}
          </p>
        </div>
      </Section>

      {/* 风控三档预设(SD-2):一键应用保守 / 平衡 / 激进,应用后可在下方微调 */}
      <Section
        title={t("presetsTitle")}
        subtitle={t("presetsDesc")}
        icon={<Sparkles className="h-4 w-4" />}
      >
        {profiles.length === 0 ? (
          <div className="flex h-16 items-center justify-center text-muted-foreground">
            {loading ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <span className="text-xs">{t("presetsLoadFailed")}</span>
            )}
          </div>
        ) : (
          <div className="grid grid-cols-1 gap-3 lg:grid-cols-3">
            {profiles.map((p) => {
              const label = p.meta?.name_zh ?? p.name;
              const desc = p.meta?.desc_zh ?? "";
              const nameEn = p.meta?.name_en ?? p.name;
              const summary = profileSummary(p.config ?? {});
              const active = isActiveProfile(p.config ?? {});
              const isApplying = applyingProfile === p.name;
              // 预设主题色:保守=success / 平衡=primary / 激进=danger
              const accent =
                p.name === "conservative"
                  ? "success"
                  : p.name === "aggressive"
                    ? "danger"
                    : "primary";
              return (
                <div
                  key={p.name}
                  className={cn(
                    "flex flex-col gap-2 rounded-lg border p-3 transition-colors",
                    active
                      ? "border-primary bg-primary/5"
                      : "border-border bg-background/40 hover:border-primary/40",
                  )}
                >
                  <div className="flex items-center justify-between">
                    <div className="flex items-center gap-2">
                      <span
                        className={cn(
                          "flex h-7 w-7 items-center justify-center rounded-md text-xs font-bold",
                          accent === "success" && "bg-success/10 text-success",
                          accent === "danger" && "bg-danger/10 text-danger",
                          accent === "primary" && "bg-primary/10 text-primary",
                        )}
                      >
                        {label.charAt(0)}
                      </span>
                      <div>
                        <div className="text-sm font-medium text-foreground">
                          {label}
                        </div>
                        <div className="font-mono text-[11px] text-muted-foreground">
                          {nameEn}
                        </div>
                      </div>
                    </div>
                    {active && (
                      <Badge variant="success" className="gap-1">
                        <Check className="h-3 w-3" />
                        {t("currentActive")}
                      </Badge>
                    )}
                  </div>
                  <p className="text-[11px] text-muted-foreground">{desc}</p>
                  {summary && (
                    <p className="font-mono text-[11px] text-foreground/70">
                      {summary}
                    </p>
                  )}
                  <Button
                    size="sm"
                    variant={active ? "outline" : "default"}
                    className="mt-auto w-full"
                    disabled={isApplying || !tenantId || active}
                    onClick={() => handleApplyProfile(p.name, label)}
                  >
                    {isApplying ? (
                      <Loader2 className="h-4 w-4 animate-spin" />
                    ) : active ? (
                      <Check className="h-4 w-4" />
                    ) : null}
                    {active ? t("applied") : t("applyThis")}
                  </Button>
                </div>
              );
            })}
          </div>
        )}
      </Section>

      <Tabs defaultValue="rules">
        <TabsList className="grid w-full grid-cols-2">
          <TabsTrigger value="rules">{t("tabRules")}</TabsTrigger>
          <TabsTrigger value="audit">{t("tabAudit")}</TabsTrigger>
        </TabsList>

        {/* 风控规则 */}
        <TabsContent value="rules" className="mt-4">
          {/* 启用开关 */}
          <Section
            title={t("rulesEnableLabel")}
            subtitle={t("rulesEnableHint")}
            actions={
              <Switch
                checked={isActive}
                onCheckedChange={(checked) =>
                  setConfig((prev) =>
                    prev ? { ...prev, is_active: checked } : prev,
                  )
                }
              />
            }
          >
            <></>
          </Section>

          {/* 规则列表 */}
          <Section
            title={t("rulesTitle", { count: rules.length })}
            subtitle={t("rulesDesc")}
            icon={<ShieldCheck className="h-4 w-4" />}
            actions={
              <Button
                size="sm"
                onClick={handleSave}
                disabled={saving || !tenantId}
              >
                {saving ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <Save className="h-4 w-4" />
                )}
                {t("saveAllRules")}
              </Button>
            }
          >
            {loading ? (
              <div className="space-y-3">
                {Array.from({ length: 5 }).map((_, i) => (
                  <div
                    key={i}
                    className="skeleton-shimmer h-16 rounded-md"
                  />
                ))}
              </div>
            ) : (
              <div className="space-y-3">
                {rules.map((r) => (
                  <div
                    key={r.key}
                    className="grid grid-cols-1 gap-2 rounded-md border border-border bg-background/40 p-3 lg:grid-cols-[1fr_auto] lg:items-center"
                  >
                    <div className="space-y-0.5">
                      <div className="flex items-center gap-2">
                        <span className="text-sm font-medium text-foreground">
                          {t(`rules.${r.key}.label` as never)}
                        </span>
                        <Badge variant="muted" className="font-mono text-[11px]">
                          {r.key}
                        </Badge>
                      </div>
                      <p className="text-[11px] text-muted-foreground">
                        {t(`rules.${r.key}.description` as never)}
                      </p>
                    </div>
                    <div className="flex items-center gap-2">
                      {r.key === "symbol_whitelist" ? (
                        <Input
                          className="sm:w-64"
                          placeholder={t(`rules.${r.key}.placeholder` as never)}
                          value={(r.value as string[]).join(",")}
                          onChange={(e) => updateWhitelist(e.target.value)}
                        />
                      ) : (
                        <>
                          <Input
                            type="number"
                            className="w-32 text-right font-mono"
                            placeholder={t(`rules.${r.key}.placeholder` as never)}
                            value={String(r.value as number)}
                            onChange={(e) =>
                              updateNumRule(r.key, parseFloat(e.target.value) || 0)
                            }
                          />
                          {r.unit && (
                            <span className="text-xs text-muted-foreground">
                              {r.unit}
                            </span>
                          )}
                        </>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </Section>
        </TabsContent>

        {/* 审计日志 */}
        <TabsContent value="audit" className="mt-4">
          <Section
            title={t("auditTitle")}
            subtitle={t("auditDesc")}
            icon={<History className="h-4 w-4" />}
            padded={false}
          >
            <DataTable
              columns={auditColumns}
              rows={auditLog}
              rowKey={(l) => l.id}
              loading={loading}
              emptyTitle={t("auditEmpty")}
            />
          </Section>

          {/* 时间线视图 */}
          {auditLog.length > 0 && (
            <Section title={t("timelineTitle")}>
              <div className="space-y-4">
                {groupedLogs.map(([day, items]) => (
                  <div key={day} className="space-y-2">
                    <div className="text-xs font-medium text-muted-foreground">
                      {day}
                    </div>
                    <div className="relative space-y-2 border-l border-border pl-4">
                      {items.map((l) => (
                        <div key={l.id} className="relative">
                          <span
                            className={cn(
                              "absolute -left-[21px] top-1 h-2 w-2 rounded-full",
                              l.action.includes("reset")
                                ? "bg-warning"
                                : l.action.includes("trip") ||
                                    l.action.includes("violation")
                                  ? "bg-danger"
                                  : "bg-primary",
                            )}
                          />
                          <div className="text-xs text-muted-foreground">
                            <span className="font-mono">
                              {formatTime(l.created_at)}
                            </span>{" "}
                            · <span className="text-foreground">{l.action}</span>
                            {l.resource_type && (
                              <> · {l.resource_type}</>
                            )}
                          </div>
                          {Object.keys(l.detail ?? {}).length > 0 && (
                            <div className="mt-0.5 truncate font-mono text-[11px] text-muted-foreground">
                              {JSON.stringify(l.detail)}
                            </div>
                          )}
                        </div>
                      ))}
                    </div>
                  </div>
                ))}
              </div>
            </Section>
          )}
        </TabsContent>
      </Tabs>
    </PageShell>
  );
}
