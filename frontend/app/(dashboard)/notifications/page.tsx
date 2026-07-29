"use client";

/**
 * 通知中心页(/notifications)— 设计系统 v2 "Mission Control" 重写版。
 *
 * 结构:PageShell → KpiStrip → Tabs(渠道配置/投递历史/站内信/机器人绑定)。
 * 渠道配置:语言 Section + 事件类型 Section + 每渠道一个 Section(启用开关在标题行)。
 * 投递历史:筛选 Section + DataTable。站内信:控制 Section + 行式列表。
 * 机器人绑定:状态 Section + 绑定码 Section。
 * 全部业务逻辑(目录/配置/偏好/历史/站内信/绑定码/解绑/测试发送入口)保持不变。
 */

import * as React from "react";
import {
  Bell,
  RefreshCw,
  Loader2,
  AlertCircle,
  Check,
  Save,
  Inbox,
  CheckCheck,
  Mail,
  Bot,
  Copy,
  Link2,
  Unlink,
  KeyRound,
  MessageSquare,
  Send,
} from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Badge } from "@/components/ui/badge";
import { Switch } from "@/components/ui/switch";
import {
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
} from "@/components/ui/tabs";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  PageShell,
  Section,
  KpiStrip,
  DataTable,
  EmptyState,
  type ColumnDef,
} from "@/components/terminal";
import {
  notificationsApi,
  type BindingStatusResponse,
  type NotificationChannelInfo,
  type NotificationChannelsList,
  type NotificationDeliveryLog,
  type NotificationItem,
  type NotificationPreference,
} from "@/lib/api";
import { formatRelativeTime } from "@/lib/format";
import { useTranslations } from "next-intl";

/** 与后端 _SENSITIVE_KEYS 对齐:这些字段落库前加密,回传脱敏为 ***。 */
const SENSITIVE_FIELDS = new Set([
  "address",
  "secret",
  "app_token",
  "api_key",
  "api_secret",
  "device_key",
  "user_key",
  "access_token",
]);

type ChannelsConfig = Record<string, Record<string, unknown>>;

/** 解析后端 config_fields 字符串(如 "secret(加签密钥,可选)")为字段元信息。 */
function parseField(spec: string): {
  key: string;
  help: string;
  required: boolean;
} {
  const m = spec.match(/^([^(]+)\((.*)\)$/);
  if (!m) return { key: spec.trim(), help: "", required: true };
  const help = m[2].trim();
  return { key: m[1].trim(), help, required: !help.includes("可选") && !/optional/i.test(help) };
}

function getEntry(config: ChannelsConfig, channel: string): Record<string, unknown> {
  return (config[channel] as Record<string, unknown>) ?? { enabled: false };
}

function getFieldEnabled(config: ChannelsConfig, channel: string): boolean {
  return Boolean(getEntry(config, channel).enabled);
}

function getFieldValue(
  config: ChannelsConfig,
  channel: string,
  key: string,
): string {
  const v = getEntry(config, channel)[key];
  return typeof v === "string" ? v : "";
}

/**
 * 通知事件类型目录:按分组展示,用户可勾选订阅。键名与后端 emit_event 事件类型一致。
 * label 走 i18n(notificationsPage.events.<key>,点分串转下划线)。
 */
const EVENT_TYPE_CATALOG: {
  groupKey: string;
  items: { key: string; labelKey: string }[];
}[] = [
  {
    groupKey: "groupTrade",
    items: [
      { key: "trade.open", labelKey: "trade_open" },
      { key: "trade.close", labelKey: "trade_close" },
      { key: "trade.tp", labelKey: "trade_tp" },
      { key: "trade.sl", labelKey: "trade_sl" },
      { key: "trade.error", labelKey: "trade_error" },
    ],
  },
  {
    groupKey: "groupTrader",
    items: [
      { key: "trader.start", labelKey: "trader_start" },
      { key: "trader.stop", labelKey: "trader_stop" },
      { key: "trader.pause", labelKey: "trader_pause" },
      { key: "trader.error", labelKey: "trader_error" },
    ],
  },
  {
    groupKey: "groupAi",
    items: [{ key: "ai.decision", labelKey: "ai_decision" }],
  },
];

/** 目录中全部事件类型键,用于"全选/全不选"切换。 */
const ALL_EVENT_KEYS = EVENT_TYPE_CATALOG.flatMap((g) => g.items.map((i) => i.key));

const STATUS_VARIANT: Record<string, "success" | "danger" | "warning" | "muted"> = {
  success: "success",
  failed: "danger",
  retry: "warning",
  pending: "muted",
};

export default function NotificationsPage() {
  const t = useTranslations("notificationsPage");
  const [tab, setTab] = React.useState("channels");
  const [catalog, setCatalog] = React.useState<NotificationChannelInfo[]>([]);

  const loadCatalog = React.useCallback(async () => {
    try {
      const r = await notificationsApi.getChannels();
      setCatalog(r.channels);
    } catch {
      setCatalog([]);
    }
  }, []);

  React.useEffect(() => {
    void loadCatalog();
  }, [loadCatalog]);

  const enabledCount = catalog.filter((c) => getFieldEnabled({}, c.channel)).length;

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<Bell className="h-5 w-5" />}
    >
      <KpiStrip
        items={[
          { label: t("kpi.available"), value: catalog.length },
          { label: t("kpi.enabled"), value: enabledCount },
          { label: t("kpi.events"), value: ALL_EVENT_KEYS.length },
          { label: t("kpi.bots"), value: 2, hint: t("kpi.botsHint") },
        ]}
      />

      {/* 4-tab 1×4 紧凑菜单(移动端图标在上文字在下) */}
      <Tabs value={tab} onValueChange={setTab}>
        <TabsList className="grid w-full grid-cols-4">
          <TabsTrigger
            value="channels"
            className="flex-col gap-0.5 px-0.5 py-1 text-[10px] sm:flex-row sm:gap-1 sm:px-3 sm:text-xs"
          >
            <Bell className="h-3 w-3 shrink-0" />
            <span className="truncate">{t("tabs.channels")}</span>
          </TabsTrigger>
          <TabsTrigger
            value="history"
            className="flex-col gap-0.5 px-0.5 py-1 text-[10px] sm:flex-row sm:gap-1 sm:px-3 sm:text-xs"
          >
            <RefreshCw className="h-3 w-3 shrink-0" />
            <span className="truncate">{t("tabs.history")}</span>
          </TabsTrigger>
          <TabsTrigger
            value="in-app"
            className="flex-col gap-0.5 px-0.5 py-1 text-[10px] sm:flex-row sm:gap-1 sm:px-3 sm:text-xs"
          >
            <Inbox className="h-3 w-3 shrink-0" />
            <span className="truncate">{t("tabs.inApp")}</span>
          </TabsTrigger>
          <TabsTrigger
            value="binding"
            className="flex-col gap-0.5 px-0.5 py-1 text-[10px] sm:flex-row sm:gap-1 sm:px-3 sm:text-xs"
          >
            <Bot className="h-3 w-3 shrink-0" />
            <span className="truncate">{t("tabs.binding")}</span>
          </TabsTrigger>
        </TabsList>
        <TabsContent value="channels">
          <ChannelsTab />
        </TabsContent>
        <TabsContent value="history">
          <HistoryTab />
        </TabsContent>
        <TabsContent value="in-app">
          <InAppTab />
        </TabsContent>
        <TabsContent value="binding">
          <BindingTab />
        </TabsContent>
      </Tabs>
    </PageShell>
  );
}

/* ----------------------------- 渠道配置 ----------------------------- */

function ChannelsTab() {
  const t = useTranslations("notificationsPage");
  const [catalog, setCatalog] = React.useState<NotificationChannelInfo[]>([]);
  const [language, setLanguage] = React.useState<string>("zh");
  const [config, setConfig] = React.useState<ChannelsConfig>({});
  const [serverConfig, setServerConfig] = React.useState<ChannelsConfig>({});
  /** 通知事件类型开关:键为事件类型(如 trade.open),值为是否订阅。 */
  const [eventTypes, setEventTypes] = React.useState<Record<string, boolean>>({});
  const [serverEventTypes, setServerEventTypes] = React.useState<Record<string, boolean>>({});
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [saving, setSaving] = React.useState(false);
  const [savingLang, setSavingLang] = React.useState(false);
  const [savingEvents, setSavingEvents] = React.useState(false);
  const [toast, setToast] = React.useState<string | null>(null);

  const load = React.useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [channelsR, cfgR, prefR] = await Promise.allSettled([
        notificationsApi.getChannels(),
        notificationsApi.getConfig(),
        notificationsApi.getPreferences(),
      ]);
      const failures: string[] = [];
      if (channelsR.status === "rejected") failures.push(t("failures.catalog"));
      if (cfgR.status === "rejected") failures.push(t("failures.config"));
      if (prefR.status === "rejected") failures.push(t("failures.preferences"));
      const channelsResp = channelsR.status === "fulfilled"
        ? channelsR.value
        : ({ channels: [], total: 0 } as NotificationChannelsList);
      const cfg = cfgR.status === "fulfilled"
        ? cfgR.value
        : ({ language: "", channels_config: {} } as NotificationPreference);
      const pref = prefR.status === "fulfilled"
        ? prefR.value
        : ({ language: "", channels_config: {} } as NotificationPreference);
      setCatalog(channelsResp.channels);
      setLanguage(cfg.language || pref.language || "zh");
      const cc = (cfg.channels_config ?? {}) as ChannelsConfig;
      setConfig(cc);
      setServerConfig(cc);
      const et = pref.event_types ?? {};
      setEventTypes(et);
      setServerEventTypes(et);
      if (failures.length) {
        setError(t("partialLoadFailed", { failures: failures.join("、") }));
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : t("loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [t]);

  React.useEffect(() => {
    load();
  }, [load]);

  const dirty = React.useMemo(
    () => JSON.stringify(config) !== JSON.stringify(serverConfig),
    [config, serverConfig],
  );

  /** 事件类型是否有未保存变更。 */
  const eventsDirty = React.useMemo(
    () => JSON.stringify(eventTypes) !== JSON.stringify(serverEventTypes),
    [eventTypes, serverEventTypes],
  );

  function flash(msg: string) {
    setToast(msg);
    window.setTimeout(() => setToast(null), 2500);
  }

  async function handleSave() {
    setSaving(true);
    setError(null);
    try {
      const updated = await notificationsApi.updateConfig({
        channels_config: config,
      });
      const cc = (updated.channels_config ?? {}) as ChannelsConfig;
      setConfig(cc);
      setServerConfig(cc);
      flash(t("inApp.savedChannels"));
    } catch (err) {
      setError(err instanceof Error ? err.message : t("saveFailed"));
    } finally {
      setSaving(false);
    }
  }

  /** 切换单个事件类型订阅。 */
  function toggleEvent(key: string, value: boolean) {
    setEventTypes((prev) => ({ ...prev, [key]: value }));
  }

  /** 全选/全不选事件类型。 */
  function toggleAllEvents(value: boolean) {
    const next: Record<string, boolean> = {};
    for (const k of ALL_EVENT_KEYS) next[k] = value;
    setEventTypes(next);
  }

  /** 保存事件类型偏好,调用 PUT /api/v1/notifications/preferences。 */
  async function handleSaveEventTypes() {
    setSavingEvents(true);
    setError(null);
    try {
      const updated = await notificationsApi.updatePreferences({ event_types: eventTypes });
      const et = updated.event_types ?? eventTypes;
      setEventTypes(et);
      setServerEventTypes(et);
      flash(t("inApp.savedEvents"));
    } catch (err) {
      setError(err instanceof Error ? err.message : t("saveEventsFailed"));
    } finally {
      setSavingEvents(false);
    }
  }

  async function handleLanguageChange(lang: string) {
    setLanguage(lang);
    setSavingLang(true);
    try {
      await notificationsApi.updatePreferences({
        language: lang as "zh" | "en",
      });
      flash(lang === "zh" ? t("inApp.langSwitchedZh") : t("inApp.langSwitchedEn"));
    } catch (err) {
      setError(err instanceof Error ? err.message : t("langSwitchFailed"));
    } finally {
      setSavingLang(false);
    }
  }

  function setEnabled(channel: string, enabled: boolean) {
    setConfig((prev) => ({
      ...prev,
      [channel]: { ...getEntry(prev, channel), enabled },
    }));
  }

  function setField(channel: string, key: string, value: string) {
    setConfig((prev) => ({
      ...prev,
      [channel]: { ...getEntry(prev, channel), [key]: value },
    }));
  }

  if (loading) {
    return (
      <Section title={t("tabs.channels")} icon={<Bell className="h-4 w-4" />}>
        <div className="space-y-2">
          {Array.from({ length: 4 }).map((_, i) => (
            <div key={i} className="skeleton-shimmer h-9 rounded" />
          ))}
        </div>
      </Section>
    );
  }

  return (
    <div className="space-y-4">
      {error && (
        <div className="flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger">
          <AlertCircle className="h-4 w-4 shrink-0" />
          {error}
        </div>
      )}
      {toast && (
        <div className="flex items-center gap-2 rounded-md border border-success/30 bg-success/10 px-3 py-2 text-sm text-success">
          <Check className="h-4 w-4 shrink-0" />
          {toast}
        </div>
      )}

      {/* 语言偏好 + 渠道配置保存 */}
      <Section
        title={t("channels.languageLabel")}
        icon={<Bell className="h-4 w-4" />}
        actions={
          <Button size="sm" onClick={handleSave} disabled={!dirty || saving}>
            {saving ? (
              <>
                <Loader2 className="h-4 w-4 animate-spin" />
                {t("channels.saving")}
              </>
            ) : (
              <>
                <Save className="h-4 w-4" />
                {t("channels.saveChannels")}
              </>
            )}
          </Button>
        }
      >
        <div className="flex items-center gap-3 min-w-0 flex-wrap">
          <Label className="text-sm shrink-0">{t("channels.languageLabel")}</Label>
          <Select value={language} onValueChange={handleLanguageChange}>
            <SelectTrigger className="w-full sm:w-40">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="zh">{t("channels.langZh")}</SelectItem>
              <SelectItem value="en">{t("channels.langEn")}</SelectItem>
            </SelectContent>
          </Select>
          {savingLang && (
            <Loader2 className="h-3.5 w-3.5 animate-spin text-muted-foreground" />
          )}
        </div>
      </Section>

      {/* 通知类型勾选 */}
      <Section
        title={t("channels.eventTypesTitle")}
        subtitle={t("channels.eventTypesDesc")}
        icon={<MessageSquare className="h-4 w-4" />}
        actions={
          <Button
            size="sm"
            onClick={handleSaveEventTypes}
            disabled={!eventsDirty || savingEvents}
          >
            {savingEvents ? (
              <>
                <Loader2 className="h-4 w-4 animate-spin" />
                {t("channels.saving")}
              </>
            ) : (
              <>
                <Save className="h-4 w-4" />
                {t("channels.saveTypePrefs")}
              </>
            )}
          </Button>
        }
      >
        <div className="space-y-4">
          <div className="flex items-center justify-between border-b border-border pb-2">
            <span className="text-xs text-muted-foreground">
              {t("channels.subscribedCount", {
                subscribed: ALL_EVENT_KEYS.filter((k) => eventTypes[k]).length,
                total: ALL_EVENT_KEYS.length,
              })}
            </span>
            <div className="flex items-center gap-3">
              <button
                type="button"
                onClick={() => toggleAllEvents(true)}
                className="text-xs text-primary hover:underline"
              >
                {t("channels.selectAll")}
              </button>
              <button
                type="button"
                onClick={() => toggleAllEvents(false)}
                className="text-xs text-muted-foreground hover:underline"
              >
                {t("channels.selectNone")}
              </button>
            </div>
          </div>
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
            {EVENT_TYPE_CATALOG.map((grp) => (
              <div key={grp.groupKey} className="space-y-2">
                <h4 className="text-xs font-medium text-foreground">{t(`events.${grp.groupKey}`)}</h4>
                <div className="space-y-1.5">
                  {grp.items.map((it) => {
                    const checked = Boolean(eventTypes[it.key]);
                    return (
                      <label
                        key={it.key}
                        className="flex cursor-pointer items-center gap-2 rounded-md px-1.5 py-1 text-xs hover:bg-muted/40"
                      >
                        <input
                          type="checkbox"
                          className="h-3.5 w-3.5 rounded border-input accent-primary"
                          checked={checked}
                          onChange={(e) => toggleEvent(it.key, e.target.checked)}
                        />
                        <span className="text-foreground">{t(`events.${it.labelKey}`)}</span>
                        <span className="ml-auto font-mono text-xs text-muted-foreground">
                          {it.key}
                        </span>
                      </label>
                    );
                  })}
                </div>
              </div>
            ))}
          </div>
        </div>
      </Section>

      {/* 渠道列表:每渠道一个 Section,启用开关在标题行 */}
      {catalog.map((ch) => {
        const enabled = getFieldEnabled(config, ch.channel);
        const fields = ch.config_fields.map(parseField);
        return (
          <Section
            key={ch.channel}
            title={ch.name_zh}
            subtitle={ch.description}
            icon={<Send className="h-4 w-4" />}
            actions={
              <div className="flex items-center gap-2">
                <Badge variant="outline" className="font-mono text-xs">
                  {ch.channel}
                </Badge>
                <Switch
                  checked={enabled}
                  onCheckedChange={(v) => setEnabled(ch.channel, v)}
                  aria-label={t("channels.enableAria", { name: ch.name_zh })}
                />
              </div>
            }
          >
            {fields.length > 0 && (
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                {fields.map((f) => {
                  const value = getFieldValue(config, ch.channel, f.key);
                  const sensitive = SENSITIVE_FIELDS.has(f.key);
                  const configured = sensitive && value === "***";
                  return (
                    <div key={f.key} className="space-y-1">
                      <Label className="flex items-center gap-1.5 text-xs">
                        {f.key}
                        {f.required ? (
                          <span className="text-danger">*</span>
                        ) : (
                          <span className="text-muted-foreground">{t("channels.optional")}</span>
                        )}
                        {configured && (
                          <Badge variant="muted" className="text-xs">
                            {t("channels.configured")}
                          </Badge>
                        )}
                      </Label>
                      <Input
                        type={sensitive ? "password" : "text"}
                        value={value}
                        placeholder={
                          configured
                            ? t("channels.keepUnchanged")
                            : f.help || t("channels.enterField", { key: f.key })
                        }
                        onChange={(e) =>
                          setField(ch.channel, f.key, e.target.value)
                        }
                        className="h-8 text-xs"
                      />
                      {sensitive && !configured && (
                        <p className="text-xs text-muted-foreground">
                          {f.help || t("channels.sensitiveHint")}
                        </p>
                      )}
                    </div>
                  );
                })}
                {ch.needs_global_config && (
                  <p className="flex items-center gap-1 rounded-md bg-warning/10 px-2 py-1 text-xs text-warning sm:col-span-2">
                    <AlertCircle className="h-3 w-3" />
                    {t("channels.needsGlobalConfig")}
                  </p>
                )}
              </div>
            )}
          </Section>
        );
      })}
    </div>
  );
}

/* ----------------------------- 投递历史 ----------------------------- */

function HistoryTab() {
  const t = useTranslations("notificationsPage");
  const [items, setItems] = React.useState<NotificationDeliveryLog[]>([]);
  const [total, setTotal] = React.useState(0);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [channel, setChannel] = React.useState<string>("all");
  const [status, setStatus] = React.useState<string>("all");

  const load = React.useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await notificationsApi.getHistory({
        channel: channel === "all" ? undefined : channel,
        status: status === "all" ? undefined : status,
        limit: 100,
      });
      setItems(data.items ?? []);
      setTotal(data.total ?? 0);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("loadHistoryFailed"));
    } finally {
      setLoading(false);
    }
  }, [channel, status, t]);

  React.useEffect(() => {
    load();
  }, [load]);

  const columns: ColumnDef<NotificationDeliveryLog>[] = [
    {
      key: "time",
      header: t("history.col.time"),
      render: (it) => (
        <span className="whitespace-nowrap text-xs text-muted-foreground">
          {formatRelativeTime(it.created_at)}
        </span>
      ),
    },
    {
      key: "event",
      header: t("history.col.event"),
      render: (it) => <span className="font-mono text-xs">{it.event_type}</span>,
    },
    {
      key: "channel",
      header: t("history.col.channel"),
      hideOnMobile: true,
      render: (it) => (
        <Badge variant="outline" className="font-mono text-xs">
          {it.channel}
        </Badge>
      ),
    },
    {
      key: "status",
      header: t("history.col.status"),
      render: (it) => (
        <Badge variant={STATUS_VARIANT[it.status] ?? "muted"} className="gap-1.5">
          <span
            className={`status-dot status-dot-pulse ${
              it.status === "success"
                ? "bg-success"
                : it.status === "failed"
                  ? "bg-danger"
                  : "bg-warning"
            }`}
          />
          {t(`status.${it.status}`)}
        </Badge>
      ),
    },
    {
      key: "attempts",
      header: t("history.col.attempts"),
      align: "right",
      hideOnMobile: true,
      render: (it) => <span className="text-xs">{it.attempts}</span>,
    },
    {
      key: "error",
      header: t("history.col.error"),
      hideOnMobile: true,
      render: (it) => (
        <span className="block max-w-xs truncate text-xs text-muted-foreground">
          {it.error || "—"}
        </span>
      ),
    },
  ];

  return (
    <div className="space-y-4">
      {error && (
        <div className="flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger">
          <AlertCircle className="h-4 w-4 shrink-0" />
          {error}
        </div>
      )}

      <Section
        title={t("tabs.history")}
        subtitle={t("history.total", { count: total })}
        icon={<RefreshCw className="h-4 w-4" />}
        padded={false}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <ChannelSelect value={channel} onChange={setChannel} />
            <Select value={status} onValueChange={setStatus}>
              <SelectTrigger className="h-8 w-full sm:w-32">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">{t("history.allStatus")}</SelectItem>
                <SelectItem value="success">{t("status.success")}</SelectItem>
                <SelectItem value="failed">{t("status.failed")}</SelectItem>
                <SelectItem value="retry">{t("status.retry")}</SelectItem>
              </SelectContent>
            </Select>
            <Button size="sm" variant="outline" onClick={load} disabled={loading}>
              {loading ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <RefreshCw className="h-4 w-4" />
              )}
              {t("history.refresh")}
            </Button>
          </div>
        }
      >
        <DataTable
          columns={columns}
          rows={items}
          rowKey={(it) => it.id}
          loading={loading}
          emptyTitle={t("history.empty")}
        />
      </Section>
    </div>
  );
}

function ChannelSelect({
  value,
  onChange,
}: {
  value: string;
  onChange: (v: string) => void;
}) {
  const t = useTranslations("notificationsPage");
  const [channels, setChannels] = React.useState<NotificationChannelInfo[]>([]);
  React.useEffect(() => {
    notificationsApi
      .getChannels()
      .then((r) => setChannels(r.channels))
      .catch(() => setChannels([]));
  }, []);
  return (
    <Select value={value} onValueChange={onChange}>
      <SelectTrigger className="h-8 w-full sm:w-40">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value="all">{t("history.allChannels")}</SelectItem>
        {channels.map((ch) => (
          <SelectItem key={ch.channel} value={ch.channel}>
            {ch.name_zh}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

/* ----------------------------- 站内信 ----------------------------- */

function InAppTab() {
  const t = useTranslations("notificationsPage");
  const [items, setItems] = React.useState<NotificationItem[]>([]);
  const [unread, setUnread] = React.useState(0);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [onlyUnread, setOnlyUnread] = React.useState(false);
  const [markingId, setMarkingId] = React.useState<string | null>(null);

  const load = React.useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await notificationsApi.listInApp({
        only_unread: onlyUnread || undefined,
        limit: 50,
      });
      setItems(data.items ?? []);
      setUnread(data.unread ?? 0);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("loadInAppFailed"));
    } finally {
      setLoading(false);
    }
  }, [onlyUnread, t]);

  React.useEffect(() => {
    load();
  }, [load]);

  async function handleMarkRead(id: string) {
    setMarkingId(id);
    try {
      await notificationsApi.markRead(id);
      setItems((prev) =>
        prev.map((n) => (n.id === id ? { ...n, is_read: true } : n)),
      );
      setUnread((u) => Math.max(0, u - 1));
    } catch (err) {
      setError(err instanceof Error ? err.message : t("markReadFailed"));
    } finally {
      setMarkingId(null);
    }
  }

  async function handleMarkAllRead() {
    const unreadItems = items.filter((n) => !n.is_read);
    for (const n of unreadItems) {
      await handleMarkRead(n.id);
    }
  }

  return (
    <div className="space-y-4">
      {error && (
        <div className="flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger">
          <AlertCircle className="h-4 w-4 shrink-0" />
          {error}
        </div>
      )}

      <Section
        title={t("tabs.inApp")}
        subtitle={t("inApp.unreadCount", { count: unread })}
        icon={<Inbox className="h-4 w-4" />}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <div className="flex items-center gap-2 rounded-md border border-input bg-background px-3 py-1.5">
              <Switch
                checked={onlyUnread}
                onCheckedChange={setOnlyUnread}
                aria-label={t("inApp.onlyUnreadAria")}
              />
              <Label className="text-xs">{t("inApp.onlyUnread")}</Label>
            </div>
            {unread > 0 && (
              <Button
                size="sm"
                variant="outline"
                onClick={handleMarkAllRead}
                disabled={loading}
              >
                <CheckCheck className="h-4 w-4" />
                {t("inApp.markAllRead")}
              </Button>
            )}
            <Button size="sm" variant="outline" onClick={load} disabled={loading}>
              {loading ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <RefreshCw className="h-4 w-4" />
              )}
              {t("inApp.refresh")}
            </Button>
          </div>
        }
        padded={false}
      >
        {loading ? (
          <div className="space-y-2 p-3.5 sm:p-4">
            {Array.from({ length: 4 }).map((_, i) => (
              <div key={i} className="skeleton-shimmer h-14 rounded" />
            ))}
          </div>
        ) : items.length === 0 ? (
          <EmptyState
            icon={<Mail className="h-5 w-5" />}
            title={t("inApp.empty")}
          />
        ) : (
          <div className="divide-y divide-border/60">
            {items.map((n) => (
              <div
                key={n.id}
                className={`px-3.5 py-3 sm:px-4 ${n.is_read ? "opacity-70" : ""}`}
              >
                <div className="flex items-start justify-between gap-3">
                  <div className="min-w-0 space-y-1">
                    <div className="flex items-center gap-2">
                      {!n.is_read && (
                        <span className="status-dot status-dot-pulse bg-primary" />
                      )}
                      <span className="text-sm font-medium text-foreground">
                        {n.title}
                      </span>
                      <Badge variant="outline" className="font-mono text-xs">
                        {n.type}
                      </Badge>
                    </div>
                    <p className="break-words whitespace-pre-wrap text-xs text-muted-foreground">
                      {n.content}
                    </p>
                    <p className="text-xs text-muted-foreground">
                      {formatRelativeTime(n.created_at)}
                    </p>
                  </div>
                  {!n.is_read && (
                    <Button
                      size="sm"
                      variant="ghost"
                      disabled={markingId === n.id}
                      onClick={() => handleMarkRead(n.id)}
                    >
                      {markingId === n.id ? (
                        <Loader2 className="h-4 w-4 animate-spin" />
                      ) : (
                        <Check className="h-4 w-4" />
                      )}
                      {t("inApp.markRead")}
                    </Button>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </Section>
    </div>
  );
}

/* ----------------------------- 机器人绑定 ----------------------------- */

/**
 * IM 机器人绑定 Tab(solo-003 S-2)。
 *
 * 流程:Web 端生成 6 位绑定码(10 分钟 TTL,一次性)→ 用户在飞书 / Telegram
 * 向官方机器人发送「绑定 123456」→ webhook 消费绑定码完成绑定 →
 * 通知渠道配置自动同步开通(后端 sync_binding_channel)。
 */
function BindingTab() {
  const t = useTranslations("notificationsPage");
  const [bindings, setBindings] = React.useState<BindingStatusResponse | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [toast, setToast] = React.useState<string | null>(null);
  const [code, setCode] = React.useState<string | null>(null);
  const [codeExpiry, setCodeExpiry] = React.useState(0);
  const [generating, setGenerating] = React.useState(false);
  const [unbinding, setUnbinding] = React.useState<"feishu" | "telegram" | null>(null);
  const [copied, setCopied] = React.useState(false);

  function flash(msg: string) {
    setToast(msg);
    window.setTimeout(() => setToast(null), 2500);
  }

  const load = React.useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await notificationsApi.getBindings();
      setBindings(data);
    } catch {
      setError(t("binding.loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [t]);

  React.useEffect(() => {
    load();
  }, [load]);

  /* 绑定码倒计时:每秒递减,归零清除绑定码(与后端 Redis TTL 对齐)。 */
  React.useEffect(() => {
    if (codeExpiry <= 0) return;
    const timer = window.setInterval(() => {
      setCodeExpiry((prev) => {
        if (prev <= 1) {
          window.clearInterval(timer);
          setCode(null);
          return 0;
        }
        return prev - 1;
      });
    }, 1000);
    return () => window.clearInterval(timer);
  }, [codeExpiry > 0]); // eslint-disable-line react-hooks/exhaustive-deps

  async function handleGenerateCode() {
    setGenerating(true);
    setError(null);
    setCopied(false);
    try {
      const res = await notificationsApi.createBindCode();
      setCode(res.code);
      setCodeExpiry(res.ttl_sec);
    } catch {
      setError(t("binding.actionFailed"));
    } finally {
      setGenerating(false);
    }
  }

  async function handleUnbind(channel: "feishu" | "telegram") {
    if (!window.confirm(t("binding.unbindConfirm", { channel: t(`binding.${channel}`) }))) {
      return;
    }
    setUnbinding(channel);
    setError(null);
    try {
      await notificationsApi.deleteBinding(channel);
      await load();
      flash(t("binding.unbound"));
    } catch {
      setError(t("binding.actionFailed"));
    } finally {
      setUnbinding(null);
    }
  }

  async function handleCopy() {
    if (!code) return;
    try {
      await navigator.clipboard.writeText(code);
      setCopied(true);
      flash(t("binding.copied"));
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      /* 剪贴板不可用(非安全上下文)时静默忽略,用户可手动抄录 */
    }
  }

  if (loading) {
    return (
      <Section title={t("binding.title")} icon={<Bot className="h-4 w-4" />}>
        <div className="space-y-2">
          {Array.from({ length: 3 }).map((_, i) => (
            <div key={i} className="skeleton-shimmer h-9 rounded" />
          ))}
        </div>
      </Section>
    );
  }

  const channels: { key: "feishu" | "telegram"; icon: typeof Link2 }[] = [
    { key: "feishu", icon: Link2 },
    { key: "telegram", icon: Bot },
  ];

  return (
    <div className="space-y-4">
      {error && (
        <div className="flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger">
          <AlertCircle className="h-4 w-4 shrink-0" />
          {error}
        </div>
      )}
      {toast && (
        <div className="flex items-center gap-2 rounded-md border border-success/30 bg-success/10 px-3 py-2 text-sm text-success">
          <Check className="h-4 w-4 shrink-0" />
          {toast}
        </div>
      )}

      {/* 绑定状态:飞书 + Telegram(同一面板内分行) */}
      <Section
        title={t("binding.title")}
        subtitle={t("binding.desc")}
        icon={<Bot className="h-4 w-4" />}
        padded={false}
      >
        <div className="divide-y divide-border/60">
          {channels.map(({ key, icon: Icon }) => {
            const item = bindings?.[key];
            const bound = Boolean(item?.bound);
            return (
              <div key={key} className="px-3.5 py-3 sm:px-4">
                <div className="flex items-start justify-between gap-3">
                  <div className="flex min-w-0 items-start gap-3">
                    <span className="mt-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-md border border-primary/30 bg-primary/10">
                      <Icon className="h-4 w-4 text-primary" />
                    </span>
                    <div className="min-w-0 space-y-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-sm font-medium text-foreground">
                          {t(`binding.${key}`)}
                        </span>
                        <Badge variant={bound ? "success" : "muted"}>
                          {bound ? t("binding.bound") : t("binding.notBound")}
                        </Badge>
                      </div>
                      {bound && item ? (
                        <div className="space-y-0.5 text-xs text-muted-foreground">
                          <p className="font-mono">{item.target_masked}</p>
                          {item.bound_at && (
                            <p>
                              {t("binding.boundAt")}: {formatRelativeTime(item.bound_at)}
                            </p>
                          )}
                        </div>
                      ) : null}
                    </div>
                  </div>
                  {bound && (
                    <Button
                      size="sm"
                      variant="ghost"
                      className="shrink-0 text-danger hover:text-danger"
                      disabled={unbinding === key}
                      onClick={() => handleUnbind(key)}
                    >
                      {unbinding === key ? (
                        <Loader2 className="h-4 w-4 animate-spin" />
                      ) : (
                        <Unlink className="h-4 w-4" />
                      )}
                      {t("binding.unbind")}
                    </Button>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      </Section>

      {/* 绑定码生成 */}
      <Section
        title={t("binding.generateCode")}
        icon={<KeyRound className="h-4 w-4" />}
        actions={
          <Button size="sm" onClick={handleGenerateCode} disabled={generating}>
            {generating ? (
              <>
                <Loader2 className="h-4 w-4 animate-spin" />
                {t("binding.generating")}
              </>
            ) : (
              <>
                <KeyRound className="h-4 w-4" />
                {t("binding.generateCode")}
              </>
            )}
          </Button>
        }
      >
        {code ? (
          <div className="flex flex-col items-center gap-3 py-4">
            <p className="text-xs text-muted-foreground">{t("binding.codeTitle")}</p>
            <div className="flex items-center gap-2">
              <span className="font-mono text-4xl font-bold tracking-[0.5em] text-primary">
                {code}
              </span>
              <Button size="sm" variant="outline" onClick={handleCopy}>
                {copied ? <Check className="h-4 w-4" /> : <Copy className="h-4 w-4" />}
                {copied ? t("binding.copied") : t("binding.copy")}
              </Button>
            </div>
            <p className="text-xs text-muted-foreground">
              {t("binding.codeHint", { code })}
            </p>
            <Badge variant="warning" className="font-mono">
              {t("binding.codeExpiry", { seconds: codeExpiry })}
            </Badge>
          </div>
        ) : (
          <div className="space-y-2 py-2">
            <p className="text-xs font-medium text-foreground">{t("binding.howTitle")}</p>
            <p className="whitespace-pre-wrap break-words text-xs leading-relaxed text-muted-foreground">
              {t("binding.howSteps")}
            </p>
          </div>
        )}
      </Section>
    </div>
  );
}
