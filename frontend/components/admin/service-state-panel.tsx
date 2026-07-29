"use client";

/**
 * 服务状态机面板(设计系统 v2 "Mission Control" 重写,solo-005 S-2 → G5 重构)
 *
 * 功能保留(与旧版逐项对齐):
 * - 10s 轮询 getServiceStates;首次加载骨架,之后静默刷新
 * - 汇总:运行中/已停止/异常·降级/总计(旧 6 项 → 新 4 项,语义不变)
 * - IM 通道(飞书/Telegram)置顶专区:连接状态 LiveBadge + 凭证状态 + 最近活动 + 启停开关
 * - controllable 服务支持 start/stop/restart;操作结果消息提示
 * - 其他服务按 7 个分类分组展示
 *
 * 新增(用户 G5 要求):
 * - IM 启停改为 Switch,乐观更新 + 失败回滚 + toast
 * - 全服务列表统一 DataTable(名称/状态/关键指标/最近心跳/操作)
 * - 轮询失败时页首状态降级为 OFFLINE 并显示错误,不清空旧数据
 */

import { useCallback, useEffect, useState } from "react";
import { useTranslations } from "next-intl";
import {
  Activity,
  AlertCircle,
  Loader2,
  MessageSquareText,
  RefreshCw,
  RotateCcw,
  Send,
} from "lucide-react";

import { adminApi } from "@/lib/api/admin";
import type {
  ServiceCategoryValue,
  ServiceStateInfo,
  ServiceStateListResponse,
  ServiceStateValue,
} from "@/lib/api/admin";
import {
  DataTable,
  EmptyState,
  KpiStrip,
  LiveBadge,
  PageShell,
  Section,
  type ColumnDef,
} from "@/components/terminal";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { toast } from "@/components/ui/toast";
import { formatRelativeTime } from "@/lib/format";
import { cn } from "@/lib/utils";

/* ---------------- 常量与映射 ---------------- */

const CATEGORY_ORDER: ServiceCategoryValue[] = [
  "trading",
  "position",
  "market_data",
  "ai",
  "notification",
  "maintenance",
  "plugin",
];

const STATE_BADGE: Record<
  ServiceStateValue,
  "success" | "muted" | "danger" | "warning" | "info"
> = {
  running: "success",
  stopped: "muted",
  error: "danger",
  degraded: "warning",
  starting: "info",
  unknown: "muted",
};

function liveStateOf(state: ServiceStateValue): "live" | "offline" | "connecting" {
  if (state === "running") return "live";
  if (state === "starting" || state === "degraded") return "connecting";
  return "offline";
}

/** 指标值渲染:布尔转 ✓/✗,空转 —。 */
function metricText(v: string | number | boolean | null | undefined): string {
  if (v === null || v === undefined || v === "") return "—";
  if (typeof v === "boolean") return v ? "✓" : "✗";
  return String(v);
}

function isAbortError(e: unknown): boolean {
  return e instanceof Error && e.name === "AbortError";
}

/* ---------------- 主面板 ---------------- */

export function ServiceStatePanel() {
  const t = useTranslations("serviceStatePage");
  const tc = useTranslations("common");

  const [data, setData] = useState<ServiceStateListResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [lastUpdated, setLastUpdated] = useState<Date | null>(null);
  /** 进行中的操作:serviceId → action */
  const [pending, setPending] = useState<Record<string, "start" | "stop" | "restart">>({});
  /** 乐观状态覆盖:serviceId → 目标状态(刷新成功后清空) */
  const [optimistic, setOptimistic] = useState<Record<string, ServiceStateValue>>({});

  const refresh = useCallback(async () => {
    try {
      const res = await adminApi.getServiceStates();
      setData(res);
      setError(null);
      setLastUpdated(new Date());
      // 真值已就位,清空乐观覆盖
      setOptimistic({});
    } catch (e) {
      if (isAbortError(e)) return; // AbortError 静默
      setError(e instanceof Error ? e.message : "加载服务状态失败");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
    const timer = window.setInterval(() => void refresh(), 10000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  /** 通用服务操作(启/停/重启),IM 开关与其他可控服务共用。 */
  const runAction = useCallback(
    async (
      svc: ServiceStateInfo,
      action: "start" | "stop" | "restart",
      optimisticState: ServiceStateValue,
    ) => {
      const id = svc.service_id;
      setPending((m) => ({ ...m, [id]: action }));
      setOptimistic((m) => ({ ...m, [id]: optimisticState }));
      try {
        const res =
          action === "start"
            ? await adminApi.startService(id)
            : action === "stop"
              ? await adminApi.stopService(id)
              : await adminApi.restartService(id);
        if (!res.supported) throw new Error(res.message || t("actionFailed"));
        toast.success(res.message);
        await refresh(); // 成功:刷新真值并清空乐观覆盖
      } catch (e) {
        // 失败:回滚乐观状态
        setOptimistic((m) => {
          const n = { ...m };
          delete n[id];
          return n;
        });
        const msg = e instanceof Error ? e.message : t("actionFailed");
        toast.error(`${t("actionFailed")}: ${msg}`);
      } finally {
        setPending((m) => {
          const n = { ...m };
          delete n[id];
          return n;
        });
      }
    },
    [refresh, t],
  );

  /** IM 开关:乐观切换,失败回滚。 */
  const handleImToggle = useCallback(
    (svc: ServiceStateInfo, targetOn: boolean) => {
      const effective = optimistic[svc.service_id] ?? svc.state;
      // 目标与当前一致(如重复点击)则跳过
      const isOn =
        effective === "running" || effective === "degraded" || effective === "starting";
      if (targetOn === isOn) return;
      void runAction(svc, targetOn ? "start" : "stop", targetOn ? "starting" : "stopped");
    },
    [optimistic, runAction],
  );

  /* ---------- 派生 ---------- */
  const imServices = (data?.by_category.im ?? []) as ServiceStateInfo[];
  const summary = data?.summary;
  const attention = (summary?.error ?? 0) + (summary?.degraded ?? 0);

  const effectiveStateOf = useCallback(
    (svc: ServiceStateInfo): ServiceStateValue => optimistic[svc.service_id] ?? svc.state,
    [optimistic],
  );

  /* ---------- 表格列 ---------- */
  const columns: ColumnDef<ServiceStateInfo>[] = [
    {
      key: "service",
      header: t("table.service"),
      render: (svc) => (
        <div className="min-w-0">
          <div className="truncate text-sm font-medium text-foreground" title={svc.module}>
            {svc.name}
          </div>
          {svc.detail ? (
            <div className="mt-0.5 truncate text-xs text-muted-foreground" title={svc.detail}>
              {svc.detail}
            </div>
          ) : null}
        </div>
      ),
      className: "max-w-[280px]",
    },
    {
      key: "state",
      header: tc("status"),
      render: (svc) => {
        const st = effectiveStateOf(svc);
        return (
          <Badge variant={STATE_BADGE[st]} className="whitespace-nowrap">
            {t(`summary.${st}`)}
          </Badge>
        );
      },
    },
    {
      key: "metrics",
      header: t("table.metrics"),
      hideOnMobile: true,
      render: (svc) => {
        const entries = Object.entries(svc.metrics ?? {}).slice(0, 2);
        if (entries.length === 0)
          return <span className="text-xs text-muted-foreground">—</span>;
        return (
          <div className="flex flex-col gap-0.5">
            {entries.map(([k, v]) => (
              <span key={k} className="truncate font-mono text-xs text-muted-foreground">
                {k}: <span className="text-foreground/90">{metricText(v)}</span>
              </span>
            ))}
          </div>
        );
      },
    },
    {
      key: "heartbeat",
      header: t("table.heartbeat"),
      render: (svc) => (
        <span className="whitespace-nowrap text-xs text-muted-foreground">
          {formatRelativeTime(svc.last_updated)}
        </span>
      ),
    },
    {
      key: "actions",
      header: tc("actions"),
      align: "right",
      render: (svc) => {
        if (!svc.controllable) {
          return (
            <Badge variant="muted" className="whitespace-nowrap">
              {t("readonly")}
            </Badge>
          );
        }
        const id = svc.service_id;
        const busy = pending[id] !== undefined;
        const st = effectiveStateOf(svc);
        const isOn = st === "running" || st === "degraded" || st === "starting";
        return (
          <div className="flex items-center justify-end gap-1.5">
            <Button
              variant={isOn ? "outline" : "success"}
              size="sm"
              className="h-7 px-2 text-xs"
              disabled={busy}
              onClick={() => void runAction(svc, isOn ? "stop" : "start", isOn ? "stopped" : "starting")}
            >
              {busy && pending[id] !== "restart" ? (
                <Loader2 className="h-3 w-3 animate-spin" />
              ) : null}
              {isOn ? t("actions.stop") : t("actions.start")}
            </Button>
            <Button
              variant="outline"
              size="sm"
              className="h-7 w-7 px-0"
              disabled={busy}
              title={t("actions.restart")}
              onClick={() => void runAction(svc, "restart", "starting")}
            >
              {busy && pending[id] === "restart" ? (
                <Loader2 className="h-3 w-3 animate-spin" />
              ) : (
                <RotateCcw className="h-3 w-3" />
              )}
            </Button>
          </div>
        );
      },
    },
  ];

  /* ---------- 渲染 ---------- */
  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<Activity className="h-5 w-5" />}
      status={
        <LiveBadge
          state={error ? "offline" : "live"}
          label={error ? "OFFLINE" : undefined}
        />
      }
      actions={
        <Button
          variant="outline"
          size="sm"
          onClick={() => void refresh()}
          disabled={loading && !data}
          className="h-8 px-2 sm:px-3"
        >
          <RefreshCw
            className={cn("h-3.5 w-3.5 sm:h-4 sm:w-4", loading && !data && "animate-spin")}
          />
          <span className="ml-1 hidden sm:inline">{tc("refresh")}</span>
        </Button>
      }
    >
      {/* 状态条:最后更新 / 轮询错误(保留旧数据) */}
      <div className="mb-4 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground sm:mb-6">
        <span>
          {t("lastUpdated")}:
          {lastUpdated
            ? ` ${lastUpdated.toLocaleTimeString("zh-CN", { hour12: false })}`
            : " —"}
        </span>
        {error ? (
          <span className="inline-flex items-center gap-1 text-danger">
            <AlertCircle className="h-3 w-3" />
            {error}
          </span>
        ) : null}
      </div>

      {loading && !data ? (
        /* 首次加载骨架(仅首次,轮询静默) */
        <Section title={tc("loading")} icon={<Loader2 className="h-4 w-4 animate-spin" />}>
          <div className="space-y-2.5 py-1" aria-busy="true">
            {[0, 1, 2].map((i) => (
              <div
                key={i}
                className="skeleton-shimmer h-12 rounded-md"
                style={{ animationDelay: `${i * 120}ms` }}
              />
            ))}
          </div>
        </Section>
      ) : error && !data ? (
        <Section>
          <EmptyState
            icon={<AlertCircle className="h-5 w-5" />}
            title={t("loadFailed")}
            description={error}
            action={
              <Button variant="outline" size="sm" onClick={() => void refresh()}>
                <RefreshCw className="h-4 w-4" />
                {tc("retry")}
              </Button>
            }
          />
        </Section>
      ) : data ? (
        <>
          {/* ① IM 双向机器人专区(置顶,用户核心诉求) */}
          <Section
            title={t("imSection")}
            subtitle={t("imSectionDesc")}
            icon={<MessageSquareText className="h-4 w-4" />}
          >
            {imServices.length === 0 ? (
              <EmptyState title={tc("noData")} compact />
            ) : (
              <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
                {imServices.map((svc) => (
                  <ImBotPanel
                    key={svc.service_id}
                    svc={svc}
                    effectiveState={effectiveStateOf(svc)}
                    pendingAction={pending[svc.service_id] ?? null}
                    onToggle={(on) => handleImToggle(svc, on)}
                    onRestart={() => void runAction(svc, "restart", "starting")}
                  />
                ))}
              </div>
            )}
          </Section>

          {/* ② 汇总指标带 */}
          <KpiStrip
            items={[
              {
                label: t("summary.running"),
                value: summary?.running ?? 0,
                tone: "up",
              },
              {
                label: t("summary.stopped"),
                value: summary?.stopped ?? 0,
                tone: "neutral",
              },
              {
                label: t("attention"),
                value: attention,
                tone: attention > 0 ? "down" : "neutral",
              },
              {
                label: t("totalServices"),
                value: data.total,
                tone: "neutral",
              },
            ]}
          />

          {/* ③ 全服务状态表(按分类分组) */}
          {CATEGORY_ORDER.map((cat) => {
            const services = (data.by_category[cat] ?? []) as ServiceStateInfo[];
            if (services.length === 0) return null;
            return (
              <Section
                key={cat}
                title={t(`category.${cat}`)}
                subtitle={t("total", { count: services.length })}
                padded={false}
              >
                <DataTable
                  columns={columns}
                  rows={services}
                  rowKey={(svc) => svc.service_id}
                  emptyTitle={tc("noData")}
                />
              </Section>
            );
          })}
        </>
      ) : null}
    </PageShell>
  );
}

/* ---------------- IM 机器人面板 ---------------- */

interface ImBotPanelProps {
  svc: ServiceStateInfo;
  effectiveState: ServiceStateValue;
  pendingAction: "start" | "stop" | "restart" | null;
  onToggle: (on: boolean) => void;
  onRestart: () => void;
}

/** 凭证行:标签 + 布尔徽章。 */
function CredRow({
  label,
  ok,
  okText,
  noText,
}: {
  label: string;
  ok: boolean;
  okText: string;
  noText: string;
}) {
  return (
    <div className="flex items-center justify-between gap-2">
      <dt className="text-muted-foreground">{label}</dt>
      <dd>
        <Badge variant={ok ? "success" : "muted"} className="whitespace-nowrap">
          {ok ? okText : noText}
        </Badge>
      </dd>
    </div>
  );
}

function ImBotPanel({
  svc,
  effectiveState,
  pendingAction,
  onToggle,
  onRestart,
}: ImBotPanelProps) {
  const t = useTranslations("serviceStatePage");
  const busy = pendingAction !== null;
  const isOn =
    effectiveState === "running" ||
    effectiveState === "degraded" ||
    effectiveState === "starting";
  const m = svc.metrics ?? {};

  /** 按 bot 类型渲染凭证/连接明细(后端 metrics 键对齐 admin/service_state.py)。 */
  const credentialRows =
    svc.service_id === "feishu_bot" ? (
      <>
        <CredRow
          label={t("im.webhook")}
          ok={m.webhook_configured === true}
          okText={t("im.configured")}
          noText={t("im.notConfigured")}
        />
        <CredRow
          label={t("im.app")}
          ok={m.app_configured === true}
          okText={t("im.configured")}
          noText={t("im.notConfigured")}
        />
        <CredRow
          label={t("im.longlink")}
          ok={m.longlink_enabled === true}
          okText={t("im.on")}
          noText={t("im.off")}
        />
      </>
    ) : svc.service_id === "telegram_bot" ? (
      <>
        <CredRow
          label={t("im.masterSwitch")}
          ok={m.enabled === true}
          okText={t("im.on")}
          noText={t("im.off")}
        />
        <CredRow
          label={t("im.token")}
          ok={m.available === true}
          okText={t("im.valid")}
          noText={t("im.invalid")}
        />
        <div className="flex items-center justify-between gap-2">
          <dt className="text-muted-foreground">{t("im.mode")}</dt>
          <dd>
            <Badge variant="info" className="whitespace-nowrap">
              {m.poll_mode === true ? t("im.poll") : "Webhook"}
            </Badge>
          </dd>
        </div>
      </>
    ) : (
      <>
        {Object.entries(m).slice(0, 3).map(([k, v]) => (
          <div key={k} className="flex items-center justify-between gap-2">
            <dt className="text-muted-foreground">{k}</dt>
            <dd className="font-mono text-foreground/90">{metricText(v)}</dd>
          </div>
        ))}
      </>
    );

  return (
    <div
      className={cn(
        "rounded-lg border bg-surface-3 p-4 transition-colors",
        isOn ? "border-success/30" : "border-border",
      )}
    >
      {/* 标题行:图标 + 名称 + 连接状态 */}
      <div className="flex items-start justify-between gap-3">
        <div className="flex min-w-0 items-center gap-2">
          <span className={cn("shrink-0", isOn ? "text-success" : "text-muted-foreground")}>
            <Send className="h-4 w-4" />
          </span>
          <h3 className="truncate text-sm font-semibold text-foreground">{svc.name}</h3>
        </div>
        <LiveBadge
          state={liveStateOf(effectiveState)}
          label={t(`summary.${effectiveState}`)}
        />
      </div>

      {/* 模式/详情说明 */}
      {svc.detail ? (
        <p className="mt-1.5 text-xs leading-relaxed text-muted-foreground">{svc.detail}</p>
      ) : null}

      {/* 凭证状态 + 最近活动 */}
      <dl className="mt-3 space-y-1.5 text-xs">
        {credentialRows}
        <div className="flex items-center justify-between gap-2">
          <dt className="text-muted-foreground">{t("im.lastActivity")}</dt>
          <dd className="whitespace-nowrap text-foreground/90">
            {formatRelativeTime(svc.last_updated)}
          </dd>
        </div>
      </dl>

      {/* 启停开关 + 重启 */}
      <div className="mt-3 flex items-center justify-between gap-2 border-t border-border/60 pt-3">
        <div className="flex items-center gap-2">
          <Switch
            checked={isOn}
            disabled={busy}
            onCheckedChange={onToggle}
            aria-label={`${svc.name} ${isOn ? t("actions.stop") : t("actions.start")}`}
          />
          <span className={cn("text-xs font-medium", isOn ? "text-success" : "text-muted-foreground")}>
            {busy
              ? pendingAction === "stop"
                ? t("actions.stopping")
                : t("actions.starting")
              : isOn
                ? t("im.on")
                : t("im.off")}
          </span>
          {busy ? <Loader2 className="h-3 w-3 animate-spin text-muted-foreground" /> : null}
        </div>
        <Button
          variant="outline"
          size="sm"
          className="h-7 px-2 text-xs"
          disabled={busy}
          onClick={onRestart}
        >
          {busy && pendingAction === "restart" ? (
            <Loader2 className="h-3 w-3 animate-spin" />
          ) : (
            <RotateCcw className="h-3 w-3" />
          )}
          {t("actions.restart")}
        </Button>
      </div>
    </div>
  );
}
