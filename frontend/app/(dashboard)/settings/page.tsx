"use client";

/**
 * 设置页(/settings)— 设计系统 v2 "Mission Control" 重写版。
 *
 * 结构:PageShell → Tabs(外观/模型/交易/策略/通知/插件)。
 * 分区容器统一为 Section(设计系统);可折叠分组 SettingsSection 改为
 * Section + 标题栏折叠按钮(localStorage 记忆),视觉与全站一致。
 * 全部业务逻辑(主题/语言切换、模型 Key、交易偏好、策略覆盖、
 * 通知绑定/订阅/测试发送、插件挂载点)保持不变。
 */

import * as React from "react";
import { useTranslations } from "next-intl";
import { useRouter } from "next/navigation";
import Link from "next/link";
import {
  Palette,
  Bell,
  Globe,
  Puzzle,
  Check,
  Cog,
  KeyRound,
  TrendingUp,
  SlidersHorizontal,
  Loader2,
  Save,
  ExternalLink,
  AlertCircle,
  ChevronDown,
  ArrowRight,
  type LucideIcon,
} from "lucide-react";

import { PluginSlot } from "@/components/plugin-slot";
import { Switch } from "@/components/ui/switch";
import { Label } from "@/components/ui/label";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
} from "@/components/ui/tabs";
import { ThemeSwitcher } from "@/components/settings/theme-switcher";
import { PageShell, Section, EmptyState } from "@/components/terminal";
import {
  pluginRegistry,
  type UIComponentPlugin,
  type MountPoint,
} from "@/lib/plugin-registry";
import {
  registerBuiltinThemes,
  builtinThemes,
  DEFAULT_THEME,
} from "@/lib/themes";
import {
  userConfigApi,
  feishuApi,
  telegramApi,
  notificationsApi,
  type UserConfig,
  type NotificationPreference,
  type NotificationChannelInfo,
  type TestSendResponse,
  type TestSendChannelResult,
} from "@/lib/api";
import { cn } from "@/lib/utils";
import { toast } from "@/components/ui/toast";
import {
  LOCALE_COOKIE_NAME,
  localeNames,
  type Locale,
} from "@/i18n/routing";

/* 挂载点标识 → i18n 键(settings.mountPoints.<key>);标签由 useTranslations 渲染,避免硬编码中文 */
const MOUNT_POINTS: MountPoint[] = [
  "sidebar_bottom",
  "settings_tab",
  "topbar_right",
  "dashboard_widget",
];

/* 系统支持的模型供应商(只读展示,与后端 admin/key_store.MODEL_KEY_CONFIG 对齐)。
   标签走 i18n(settings.providers.<value>),品牌名中英可分别本地化。 */
const MODEL_PROVIDERS: { value: string; applyUrl?: string }[] = [
  { value: "deepseek", applyUrl: "https://platform.deepseek.com/api_keys" },
  { value: "openai", applyUrl: "https://platform.openai.com/api-keys" },
  { value: "claude", applyUrl: "https://console.anthropic.com/settings/keys" },
  { value: "qwen", applyUrl: "https://dashscope.console.aliyun.com/apiKey" },
  { value: "zhipu", applyUrl: "https://open.bigmodel.cn/usercenter/apikeys" },
  { value: "kimi", applyUrl: "https://platform.moonshot.cn/console/api-keys" },
  { value: "gemini", applyUrl: "https://aistudio.google.com/app/apikey" },
];

/* 核心任务类型(默认模型选择);标签走 i18n(settings.coreTasks.<value>)。 */
const CORE_TASKS: { value: string }[] = [
  { value: "core_decision" },
  { value: "core_analysis" },
  { value: "core_evolution" },
];

/* 通知事件类型选项;ev.value 为后端事件类型(点分串如 trade.open,见 backend emit_event /
   notifications.templates.EVENT_TYPE_MAP;前端将其作为 event_types 数组与后端互传,DB 持久化)。
   i18n 键不能含 ".",故 ts() 查找时将点替换为下划线(trade.open → notifEvents.trade_open)。
   下划线风格键(take_profit/stop_loss/risk_circuit_break)与点分串(trade.open)在 ts() 中统一处理。 */
const NOTIFICATION_EVENTS: { value: string }[] = [
  { value: "trade.open" },
  { value: "trade.close" },
  { value: "trader.start" },
  { value: "trader.stop" },
  { value: "take_profit" },
  { value: "stop_loss" },
  { value: "risk_circuit_break" },
];

/* 通知渠道选项;标签走 i18n(settings.notifChannels.<value>)。 */
const NOTIFICATION_CHANNELS: { value: string }[] = [
  { value: "in_app" },
  { value: "feishu" },
  { value: "telegram" },
  { value: "email" },
];

/* 一个用于演示插件注册区域的示例组件。 */
function SamplePluginCard() {
  const t = useTranslations("settings.samplePlugins.card");
  return (
    <div className="rounded-md border border-border bg-muted/20 p-3 text-xs text-muted-foreground">
      <div className="font-medium text-foreground">{t("title")}</div>
      <p className="mt-1">{t("desc")}</p>
    </div>
  );
}

export default function SettingsPage() {
  const t = useTranslations("settings");
  const tCommon = useTranslations("common");
  const router = useRouter();
  const [current, setCurrent] = React.useState<string>(DEFAULT_THEME);
  const [language, setLanguage] = React.useState<Locale>(() => {
    // 优先读 NEXT_LOCALE cookie,避免与服务端 locale 不一致导致"设不了中文"
    if (typeof document === "undefined") return "zh";
    const m = document.cookie.match(/(?:^|;\s*)NEXT_LOCALE=([^;]+)/);
    return m?.[1] === "en" ? "en" : "zh";
  });
  const [plugins, setPlugins] = React.useState<UIComponentPlugin[]>([]);
  const [config, setConfig] = React.useState<UserConfig | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [langError, setLangError] = React.useState<string | null>(null);

  React.useEffect(() => {
    registerBuiltinThemes();
    const stored = pluginRegistry.getStoredTheme();
    setCurrent(stored && pluginRegistry.getTheme(stored) ? stored : DEFAULT_THEME);

    // 注册示例 UI 插件,用于演示插件管理区域(实际项目可由各功能模块各自注册)
    pluginRegistry.registerComponent({
      name: "market-brief",
      label: t("samplePlugins.marketBrief.label"),
      description: t("samplePlugins.marketBrief.desc"),
      mountPoint: "sidebar_bottom",
      component: SamplePluginCard,
    });
    pluginRegistry.registerComponent({
      name: "quick-trade",
      label: t("samplePlugins.quickTrade.label"),
      description: t("samplePlugins.quickTrade.desc"),
      mountPoint: "topbar_right",
      component: SamplePluginCard,
    });
    pluginRegistry.registerComponent({
      name: "settings-about",
      label: t("samplePlugins.about.label"),
      description: t("samplePlugins.about.desc"),
      mountPoint: "settings_tab",
      component: SamplePluginCard,
    });
    setPlugins(pluginRegistry.getComponents());

    // 加载用户自定义配置
    userConfigApi
      .get()
      .then((cfg) => {
        setConfig(cfg);
        // 后端主题为跨设备权威值:与本地不一致时以后端为准(换设备/清缓存场景)
        if (cfg.theme && pluginRegistry.getTheme(cfg.theme)) {
          const localTheme = pluginRegistry.getStoredTheme();
          if (cfg.theme !== localTheme) {
            pluginRegistry.applyTheme(cfg.theme);
            setCurrent(cfg.theme);
          }
        }
        // cookie 是实际渲染语言的真实来源,此处不覆盖由 cookie 初始化的 state,
        // 仅在后端偏好与 cookie 不一致时静默修正后端(避免 Select 与页面语言错位)。
        const cookieLang =
          typeof document !== "undefined"
            ? (document.cookie.match(/(?:^|;\s*)NEXT_LOCALE=([^;]+)/)?.[1] as Locale | undefined)
            : undefined;
        const effective = (cookieLang === "en" ? "en" : "zh") as Locale;
        if (cfg.language && cfg.language !== effective) {
          // 静默修正后端偏好(失败仅 console.warn 留痕,不打扰用户)
          userConfigApi
            .update({ language: effective })
            .catch((e) => {
              // eslint-disable-next-line no-console
              console.warn("后端语言偏好静默修正失败:", e);
            });
        }
      })
      .catch((e) => {
        // 401 由 api.ts 自动跳转登录;其他错误显式提示用户加载失败
        const status = (e as { status?: number })?.status;
        if (status !== 401) {
          const msg = e instanceof Error ? e.message : String(e);
          toast.error(`${tCommon("loadFailed")}: ${msg}`);
        }
      })
      .finally(() => setLoading(false));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  function selectTheme(name: string) {
    if (pluginRegistry.applyTheme(name)) {
      setCurrent(name);
      // 主题持久化到后端(跨设备同步);fire-and-forget,失败仅留痕不影响本地切换
      void userConfigApi.update({ theme: name }).catch((e) => {
        // eslint-disable-next-line no-console
        console.warn("主题偏好后端持久化失败(不影响本地切换):", e);
      });
    }
  }

  // 切换语言:NEXT_LOCALE cookie 是渲染语言的唯一真实来源(next-intl 非路由模式
  // 由 request.ts 读 cookie 决定加载哪份 messages)。因此切换必须:
  //   1. 立即写 cookie → 立即触发服务端 RSC 重新读取 cookie 加载新 messages;
  //   2. 后端 UserConfig.language 持久化改为 fire-and-forget(失败仅日志,不回滚 cookie、
  //      不阻断切换)。后端 language 字段仅作通知语言偏好等次要用途,不是渲染依据,
  //      故 cookie 与后端短暂不一致可接受,绝不能因此让用户"切不回中文"。
  // 这修复了原实现"后端保存失败回滚 cookie 导致切换无效"的设计缺陷。
  //
  // QF-P1-9 优化(2026-07-25):
  // - 原 `window.location.reload()` 整页重载(含静态资源 JS/CSS/字体),dev 模式 2-5s 才响应;
  // - 改用 `router.refresh()`:仅触发 RSC payload 重新拉取,服务端重新执行
  //   `getRequestConfig` 读取新 cookie 加载对应 messages,客户端 useTranslations 自动更新;
  // - 不重载静态资源,响应时间从秒级降到 100-300ms,且保留当前页面状态(滚动位置/Tab 选中)。
  function saveLanguage(lang: Locale) {
    setLanguage(lang);
    setLangError(null);
    const maxAge = 60 * 60 * 24 * 365;
    // 1. 立即写 cookie(path=/ 确保全站生效;samesite=lax 兼容刷新跳转)
    document.cookie = `${LOCALE_COOKIE_NAME}=${lang}; path=/; max-age=${maxAge}; samesite=lax`;
    // 2. 后端偏好持久化:fire-and-forget,不阻塞、不回滚
    //    (catch 仅 console.warn,确保永不影响 UI 语言切换)
    void userConfigApi
      .update({ language: lang })
      .then((cfg) => setConfig(cfg))
      .catch((e) => {
        // 后端持久化失败不阻断切换:仅控制台告警,UI 语言仍按 cookie 生效
        // eslint-disable-next-line no-console
        console.warn("语言偏好后端持久化失败(不影响 UI 切换):", e);
      });
    // 3. toast 提示 + router.refresh() 触发 RSC 重新读取 cookie 加载新 messages
    toast.info(tCommon("switchingLanguage"));
    // 微延迟确保 cookie 写入完成后再触发 RSC(浏览器 cookie 写入是同步的,但保险起见)
    router.refresh();
  }

  // 按挂载点分组
  const grouped = plugins.reduce<Record<string, UIComponentPlugin[]>>(
    (acc, p) => {
      (acc[p.mountPoint] ??= []).push(p);
      return acc;
    },
    {},
  );

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<Cog className="h-5 w-5" />}
      actions={
        <>
          <ThemeSwitcher />
          <Select value={language} onValueChange={(v) => saveLanguage(v as Locale)}>
            <SelectTrigger className="w-32" aria-label={t("language")}>
              <Globe className="mr-1.5 h-3.5 w-3.5 text-muted-foreground" />
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {(Object.keys(localeNames) as Locale[]).map((lc) => (
                <SelectItem key={lc} value={lc}>
                  {localeNames[lc]}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </>
      }
    >
      {langError && (
        <div className="mb-4 flex items-center gap-2 rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive">
          <AlertCircle className="h-3.5 w-3.5" />
          {langError}
        </div>
      )}

      <Tabs defaultValue="appearance" className="w-full">
        <TabsList className="grid w-full grid-cols-3 sm:grid-cols-6">
          <TabsTrigger value="appearance" className="shrink-0 gap-1.5">
            <Palette className="mr-1.5 h-3.5 w-3.5" />
            {t("tabs.appearance")}
          </TabsTrigger>
          <TabsTrigger value="model" className="shrink-0 gap-1.5">
            <KeyRound className="mr-1.5 h-3.5 w-3.5" />
            {t("tabs.model")}
          </TabsTrigger>
          <TabsTrigger value="trading" className="shrink-0 gap-1.5">
            <TrendingUp className="mr-1.5 h-3.5 w-3.5" />
            {t("tabs.trading")}
          </TabsTrigger>
          <TabsTrigger value="strategy" className="shrink-0 gap-1.5">
            <SlidersHorizontal className="mr-1.5 h-3.5 w-3.5" />
            {t("tabs.strategy")}
          </TabsTrigger>
          <TabsTrigger value="notification" className="shrink-0 gap-1.5">
            <Bell className="mr-1.5 h-3.5 w-3.5" />
            {t("tabs.notification")}
          </TabsTrigger>
          <TabsTrigger value="plugins" className="shrink-0 gap-1.5">
            <Puzzle className="mr-1.5 h-3.5 w-3.5" />
            {t("tabs.plugins")}
          </TabsTrigger>
        </TabsList>

        {/* 外观 */}
        <TabsContent value="appearance">
          <SettingsSection
            id="appearance-theme"
            icon={Palette}
            title={t("appearance.title")}
            desc={t("appearance.desc")}
          >
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
              {builtinThemes.map((theme) => {
                const active = theme.name === current;
                const preview = theme.preview;
                return (
                  <button
                    key={theme.name}
                    type="button"
                    onClick={() => selectTheme(theme.name)}
                    className={cn(
                      "group relative overflow-hidden rounded-lg border p-3 text-left transition-colors",
                      active
                        ? "border-primary ring-1 ring-primary/40"
                        : "border-border hover:border-primary/50 hover:bg-accent/30",
                    )}
                  >
                    <div
                      className="mb-3 flex h-16 overflow-hidden rounded-md border border-border/60"
                      style={{ backgroundColor: preview?.background }}
                    >
                      <div
                        className="flex-1"
                        style={{ backgroundColor: preview?.background }}
                      />
                      <div
                        className="w-1/3"
                        style={{ backgroundColor: preview?.accent }}
                      />
                      <div
                        className="flex w-10 items-center justify-center"
                        style={{ backgroundColor: preview?.primary }}
                      >
                        <span className="h-2 w-2 rounded-full bg-white/80" />
                      </div>
                    </div>
                    <div className="flex items-center justify-between">
                      <div>
                        <div className="text-sm font-medium text-foreground">
                          {tCommon(`themes.${theme.name}.label`)}
                        </div>
                        <div className="mt-0.5 text-[11px] text-muted-foreground">
                          {tCommon(`themes.${theme.name}.desc`)}
                        </div>
                      </div>
                      {active && (
                        <span className="flex h-5 w-5 items-center justify-center rounded-full bg-primary text-primary-foreground">
                          <Check className="h-3 w-3" />
                        </span>
                      )}
                    </div>
                  </button>
                );
              })}
            </div>
          </SettingsSection>
        </TabsContent>

        {/* 模型配置 */}
        <TabsContent value="model">
          <ModelConfigTab config={config} loading={loading} onUpdated={setConfig} />
        </TabsContent>

        {/* 交易偏好 */}
        <TabsContent value="trading">
          <TradingPreferencesTab config={config} loading={loading} onUpdated={setConfig} />
        </TabsContent>

        {/* 策略参数 */}
        <TabsContent value="strategy">
          <StrategyOverridesTab config={config} loading={loading} onUpdated={setConfig} />
        </TabsContent>

        {/* 通知偏好 */}
        <TabsContent value="notification">
          <NotificationPreferencesTab
            config={config}
            loading={loading}
            onUpdated={setConfig}
          />
        </TabsContent>

        {/* 插件管理 */}
        <TabsContent value="plugins">
          <Section
            title={t("plugins.title")}
            subtitle={t("plugins.descWithCount", { count: plugins.length })}
            icon={<Puzzle className="h-4 w-4" />}
          >
            {plugins.length === 0 ? (
              <EmptyState title={t("plugins.empty")} compact />
            ) : (
              <div className="space-y-4">
                {MOUNT_POINTS.map((mp) => {
                  const list = grouped[mp] ?? [];
                  if (list.length === 0) return null;
                  return (
                    <div key={mp} className="space-y-2">
                      <div className="flex items-center gap-2 text-xs font-medium text-muted-foreground">
                        {t(`mountPoints.${mp}`)}
                        <Badge variant="muted" className="text-[11px]">
                          {list.length}
                        </Badge>
                      </div>
                      <div className="grid grid-cols-1 gap-2 lg:grid-cols-2">
                        {list.map((p) => {
                          const Comp = p.component;
                          return (
                            <div
                              key={p.name}
                              className="space-y-2 rounded-md border border-border bg-muted/20 p-3"
                            >
                              <div className="flex items-center justify-between">
                                <span className="text-sm font-medium text-foreground">
                                  {p.label}
                                </span>
                                <Badge variant="outline" className="font-mono text-[11px]">
                                  {p.name}
                                </Badge>
                              </div>
                              {p.description && (
                                <p className="text-[11px] text-muted-foreground">
                                  {p.description}
                                </p>
                              )}
                              <Comp />
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </Section>

          {/* SD-4:设置页扩展点(第三方 UI 组件挂载位;无组件时不渲染) */}
          <PluginSlot mountPoint="settings_tab" />
        </TabsContent>
      </Tabs>
    </PageShell>
  );
}

/* ---------------- 通用:保存状态提示 ---------------- */

function StatusLine({ state }: { state: { type: "idle" | "saving" | "ok" | "err"; msg?: string } }) {
  if (state.type === "idle") return null;
  return (
    <p
      className={cn(
        "text-[11px]",
        state.type === "saving" && "text-muted-foreground",
        state.type === "ok" && "text-success",
        state.type === "err" && "text-destructive",
      )}
    >
      {state.type === "saving" && (
        <Loader2 className="mr-1 inline h-3 w-3 animate-spin" />
      )}
      {state.msg}
    </p>
  );
}

/* ---------------- 统一设置组件(solo-003 S-4) ----------------
 *
 * 人性化重构三件套(设计系统 v2 适配):
 * 1. SettingsSection — 可折叠分组(基于设计系统 Section),折叠状态写
 *    localStorage 跨会话记忆;核心组默认展开,高级/低频组默认收起;
 * 2. SettingRow — 统一字段行规范(label + 控件 + 可选 help 说明),
 *    消除各 Tab 各写各的布局;
 * 3. SettingsLoading — 统一加载骨架(设计系统 Section 内嵌 shimmer)。
 */

/**
 * 可折叠设置分组。
 * 折叠按钮在分区标题栏右侧(actions 之前);``actions``(如保存按钮)不触发折叠。
 * 折叠状态持久化 ``localStorage["settings:section:{id}"]``,隐私模式不可写时静默降级。
 */
function SettingsSection({
  id,
  icon: Icon,
  title,
  desc,
  defaultOpen = true,
  actions,
  children,
}: {
  id: string;
  icon: LucideIcon;
  title: string;
  desc?: string;
  defaultOpen?: boolean;
  actions?: React.ReactNode;
  children: React.ReactNode;
}) {
  const t = useTranslations("settings.section");
  const [open, setOpen] = React.useState(defaultOpen);

  React.useEffect(() => {
    try {
      const stored = window.localStorage.getItem(`settings:section:${id}`);
      if (stored === "0") setOpen(false);
      else if (stored === "1") setOpen(true);
    } catch {
      /* localStorage 不可用时保持 defaultOpen */
    }
  }, [id]);

  function toggle() {
    setOpen((prev) => {
      const next = !prev;
      try {
        window.localStorage.setItem(`settings:section:${id}`, next ? "1" : "0");
      } catch {
        /* 静默降级 */
      }
      return next;
    });
  }

  return (
    <Section
      title={title}
      subtitle={desc}
      icon={<Icon className="h-4 w-4" />}
      padded={open}
      contentClassName={open ? "space-y-4" : undefined}
      actions={
        <>
          {actions}
          <button
            type="button"
            onClick={toggle}
            aria-expanded={open}
            aria-label={`${title} · ${open ? t("collapse") : t("expand")}`}
            className="flex h-6 w-6 items-center justify-center rounded text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
          >
            <ChevronDown
              className={cn(
                "h-4 w-4 transition-transform duration-200",
                open && "rotate-180",
              )}
            />
          </button>
        </>
      }
    >
      {open ? children : null}
    </Section>
  );
}

/** 统一字段行:label + 控件 + 可选 help 说明文本。 */
function SettingRow({
  label,
  help,
  children,
}: {
  label: string;
  help?: string;
  children: React.ReactNode;
}) {
  return (
    <div className="grid gap-1.5">
      <Label className="text-xs">{label}</Label>
      {children}
      {help && (
        <p className="text-[11px] leading-relaxed text-muted-foreground">{help}</p>
      )}
    </div>
  );
}

/** 统一加载骨架(设计系统 Section 内嵌 shimmer,仅首次加载显示)。 */
function SettingsLoading(_: { rows?: number }) {
  return (
    <Section title=" " padded>
      <div className="space-y-3">
        <div className="skeleton-shimmer h-8 w-full rounded" />
        <div className="skeleton-shimmer h-8 w-4/5 rounded" />
        <div className="skeleton-shimmer h-8 w-3/5 rounded" />
      </div>
    </Section>
  );
}

/* ---------------- 模型配置标签 ---------------- */

function ModelConfigTab({
  config,
  loading,
  onUpdated,
}: {
  config: UserConfig | null;
  loading: boolean;
  onUpdated: (cfg: UserConfig) => void;
}) {
  const tm = useTranslations("settings.model");
  const tc = useTranslations("common");
  const ts = useTranslations("settings");
  const [provider, setProvider] = React.useState("deepseek");
  const [apiKey, setApiKey] = React.useState("");
  const [state, setState] = React.useState<{ type: "idle" | "saving" | "ok" | "err"; msg?: string }>({ type: "idle" });

  const [defaultModels, setDefaultModels] = React.useState<Record<string, string>>({});
  const [dmState, setDmState] = React.useState<{ type: "idle" | "saving" | "ok" | "err"; msg?: string }>({ type: "idle" });

  React.useEffect(() => {
    if (config?.model_config?.default_models) {
      setDefaultModels(config.model_config.default_models);
    }
  }, [config]);

  const maskedKeys = config?.model_config?.model_keys ?? {};

  async function saveKey() {
    if (!apiKey.trim()) {
      setState({ type: "err", msg: tm("enterKey") });
      return;
    }
    setState({ type: "saving", msg: tc("saving") });
    try {
      const cfg = await userConfigApi.setModelKey(provider, apiKey.trim());
      onUpdated(cfg);
      setApiKey("");
      setState({ type: "ok", msg: tm("savedEncrypted") });
    } catch (e) {
      setState({ type: "err", msg: e instanceof Error ? e.message : tm("saveFailed") });
    }
  }

  async function saveDefaultModels() {
    setState({ type: "idle" });
    setDmState({ type: "saving", msg: tc("saving") });
    try {
      const cfg = await userConfigApi.update({
        model_config: { default_models: defaultModels },
      });
      onUpdated(cfg);
      setDmState({ type: "ok", msg: tm("defaultSaved") });
    } catch (e) {
      setDmState({ type: "err", msg: e instanceof Error ? e.message : tm("saveFailed") });
    }
  }

  if (loading) {
    return <SettingsLoading rows={3} />;
  }

  return (
    <div className="space-y-4">
      {/* 用户自定义模型 Key(核心组,默认展开) */}
      <SettingsSection
        id="model-my-keys"
        icon={KeyRound}
        title={tm("myKeyTitle")}
        desc={tm("myKeyDesc")}
      >
        <div className="grid grid-cols-1 gap-3 lg:grid-cols-[180px_1fr_auto] lg:items-end">
          <SettingRow label={tm("provider")}>
            <Select value={provider} onValueChange={setProvider}>
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {MODEL_PROVIDERS.map((p) => (
                  <SelectItem key={p.value} value={p.value}>
                    {ts(`providers.${p.value}`)}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </SettingRow>
          <SettingRow label={tm("apiKey")}>
            <Input
              type="password"
              placeholder="sk-..."
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
            />
          </SettingRow>
          <Button onClick={saveKey} disabled={state.type === "saving"}>
            {state.type === "saving" ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <Save className="h-4 w-4" />
            )}
            {tc("save")}
          </Button>
        </div>
        <StatusLine state={state} />

        {/* 已设置的 Key 列表(脱敏) */}
        <div className="space-y-2">
          <div className="text-xs font-medium text-muted-foreground">
            {tm("savedKeys")}
          </div>
          {Object.keys(maskedKeys).length === 0 ? (
            <p className="text-[11px] text-muted-foreground">{tm("noKeys")}</p>
          ) : (
            <div className="flex flex-wrap gap-2">
              {Object.entries(maskedKeys).map(([k, v]) => (
                <Badge key={k} variant="outline" className="gap-1.5 font-mono text-[11px]">
                  <span className="text-muted-foreground">{k}</span>
                  <span>{v}</span>
                </Badge>
              ))}
            </div>
          )}
        </div>
      </SettingsSection>

      {/* 默认模型选择(核心组,默认展开) */}
      <SettingsSection
        id="model-defaults"
        icon={SlidersHorizontal}
        title={tm("defaultModelTitle")}
        desc={tm("defaultModelDesc")}
      >
        <div className="grid grid-cols-1 gap-3 lg:grid-cols-3">
          {CORE_TASKS.map((task) => (
            <SettingRow key={task.value} label={ts(`coreTasks.${task.value}`)}>
              <Input
                placeholder={tm("defaultModelPlaceholder")}
                value={defaultModels[task.value] ?? ""}
                onChange={(e) =>
                  setDefaultModels((prev) => ({ ...prev, [task.value]: e.target.value }))
                }
              />
            </SettingRow>
          ))}
        </div>
        <div className="flex items-center gap-3">
          <Button onClick={saveDefaultModels} disabled={dmState.type === "saving"}>
            {dmState.type === "saving" ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <Save className="h-4 w-4" />
            )}
            {tm("saveDefault")}
          </Button>
          <StatusLine state={dmState} />
        </div>
      </SettingsSection>

      {/* 系统级 Key 状态(只读信息,默认收起减少干扰) */}
      <SettingsSection
        id="model-system-keys"
        icon={Cog}
        title={tm("systemKeyTitle")}
        desc={tm("systemKeyDesc")}
        defaultOpen={false}
      >
        <div className="grid grid-cols-1 gap-2 lg:grid-cols-3">
          {MODEL_PROVIDERS.map((p) => (
            <div
              key={p.value}
              className="flex items-center justify-between rounded-md border border-border bg-muted/20 px-3 py-2"
            >
              <div>
                <div className="text-sm font-medium text-foreground">{ts(`providers.${p.value}`)}</div>
                <div className="font-mono text-[11px] text-muted-foreground">{p.value}</div>
              </div>
              {p.applyUrl && (
                <a
                  href={p.applyUrl}
                  target="_blank"
                  rel="noreferrer"
                  className="text-muted-foreground hover:text-primary"
                >
                  <ExternalLink className="h-3.5 w-3.5" />
                </a>
              )}
            </div>
          ))}
        </div>
      </SettingsSection>
    </div>
  );
}

/* ---------------- 交易偏好标签 ---------------- */

function TradingPreferencesTab({
  config,
  loading,
  onUpdated,
}: {
  config: UserConfig | null;
  loading: boolean;
  onUpdated: (cfg: UserConfig) => void;
}) {
  const tt = useTranslations("settings.trading");
  const tc = useTranslations("common");
  const [prefs, setPrefs] = React.useState({
    default_leverage: 1,
    default_stop_loss_pct: 0.05,
    default_take_profit_pct: 0.10,
    default_position_size_usd: 100,
  });
  const [state, setState] = React.useState<{ type: "idle" | "saving" | "ok" | "err"; msg?: string }>({ type: "idle" });

  React.useEffect(() => {
    const tp = config?.trading_preferences;
    if (tp) {
      setPrefs({
        default_leverage: Number(tp.default_leverage ?? 1),
        default_stop_loss_pct: Number(tp.default_stop_loss_pct ?? 0.05),
        default_take_profit_pct: Number(tp.default_take_profit_pct ?? 0.10),
        default_position_size_usd: Number(tp.default_position_size_usd ?? 100),
      });
    }
  }, [config]);

  async function save() {
    setState({ type: "saving", msg: tc("saving") });
    try {
      const cfg = await userConfigApi.update({ trading_preferences: prefs });
      onUpdated(cfg);
      setState({ type: "ok", msg: tt("saved") });
    } catch (e) {
      setState({ type: "err", msg: e instanceof Error ? e.message : tt("saveFailed") });
    }
  }

  if (loading) {
    return <SettingsLoading rows={2} />;
  }

  return (
    <SettingsSection
      id="trading-prefs"
      icon={TrendingUp}
      title={tt("title")}
      desc={tt("desc")}
    >
      <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
        {/* solo-017(S-7,2026-07-26):常用交易参数改 Select,避免用户手敲错误值。
            杠杆预设 1/2/3/5/10/20/50/100,匹配主流交易所档位;
            仓位预设 100/500/1000/5000/10000 USD;
            止损/止盈预设 1%/2%/5%/10%/15%/20%(显示百分比,实际存小数)。 */}
        <SettingRow label={tt("defaultLeverage")}>
          <Select
            value={String(prefs.default_leverage)}
            onValueChange={(v) => setPrefs((p) => ({ ...p, default_leverage: Number(v) }))}
          >
            <SelectTrigger>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {[1, 2, 3, 5, 10, 20, 50, 75, 100].map((lev) => (
                <SelectItem key={lev} value={String(lev)}>
                  {lev}x
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </SettingRow>
        <SettingRow label={tt("defaultPositionSize")}>
          <Select
            value={String(prefs.default_position_size_usd)}
            onValueChange={(v) => setPrefs((p) => ({ ...p, default_position_size_usd: Number(v) }))}
          >
            <SelectTrigger>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {[100, 500, 1000, 2000, 5000, 10000, 50000].map((amt) => (
                <SelectItem key={amt} value={String(amt)}>
                  ${amt.toLocaleString()}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </SettingRow>
        <SettingRow label={tt("defaultStopLoss")}>
          <Select
            value={String(prefs.default_stop_loss_pct)}
            onValueChange={(v) => setPrefs((p) => ({ ...p, default_stop_loss_pct: Number(v) }))}
          >
            <SelectTrigger>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {[0.01, 0.02, 0.03, 0.05, 0.08, 0.10, 0.15, 0.20].map((pct) => (
                <SelectItem key={pct} value={String(pct)}>
                  {(pct * 100).toFixed(0)}%
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </SettingRow>
        <SettingRow label={tt("defaultTakeProfit")}>
          <Select
            value={String(prefs.default_take_profit_pct)}
            onValueChange={(v) => setPrefs((p) => ({ ...p, default_take_profit_pct: Number(v) }))}
          >
            <SelectTrigger>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {[0.02, 0.05, 0.10, 0.15, 0.20, 0.30, 0.50, 1.00].map((pct) => (
                <SelectItem key={pct} value={String(pct)}>
                  {(pct * 100).toFixed(0)}%
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </SettingRow>
      </div>
      <div className="flex items-center gap-3">
        <Button onClick={save} disabled={state.type === "saving"}>
          {state.type === "saving" ? (
            <Loader2 className="h-4 w-4 animate-spin" />
          ) : (
            <Save className="h-4 w-4" />
          )}
          {tc("save")}
        </Button>
        <StatusLine state={state} />
      </div>
    </SettingsSection>
  );
}

/* ---------------- 策略参数覆盖标签 ---------------- */

function StrategyOverridesTab({
  config,
  loading,
  onUpdated,
}: {
  config: UserConfig | null;
  loading: boolean;
  onUpdated: (cfg: UserConfig) => void;
}) {
  const ts = useTranslations("settings.strategy");
  const tc = useTranslations("common");
  const [pairs, setPairs] = React.useState<{ key: string; value: string }[]>([]);
  const [state, setState] = React.useState<{ type: "idle" | "saving" | "ok" | "err"; msg?: string }>({ type: "idle" });

  React.useEffect(() => {
    const overrides = config?.strategy_overrides ?? {};
    const arr = Object.entries(overrides).map(([k, v]) => ({
      key: k,
      value: typeof v === "string" ? v : JSON.stringify(v),
    }));
    setPairs(arr.length > 0 ? arr : [{ key: "", value: "" }]);
  }, [config]);

  function updateRow(idx: number, field: "key" | "value", val: string) {
    setPairs((prev) => prev.map((p, i) => (i === idx ? { ...p, [field]: val } : p)));
  }
  function addRow() {
    setPairs((prev) => [...prev, { key: "", value: "" }]);
  }
  function removeRow(idx: number) {
    setPairs((prev) => prev.filter((_, i) => i !== idx));
  }

  async function save() {
    const obj: Record<string, unknown> = {};
    for (const p of pairs) {
      const k = p.key.trim();
      if (!k) continue;
      // 尝试解析为数字 / 布尔 / JSON,失败则保留字符串
      const raw = p.value.trim();
      if (raw === "true") obj[k] = true;
      else if (raw === "false") obj[k] = false;
      else if (/^-?\d+(\.\d+)?$/.test(raw)) obj[k] = Number(raw);
      else {
        try {
          obj[k] = JSON.parse(raw);
        } catch {
          obj[k] = raw;
        }
      }
    }
    setState({ type: "saving", msg: tc("saving") });
    try {
      const cfg = await userConfigApi.update({ strategy_overrides: obj });
      onUpdated(cfg);
      setState({ type: "ok", msg: ts("saved") });
    } catch (e) {
      setState({ type: "err", msg: e instanceof Error ? e.message : ts("saveFailed") });
    }
  }

  if (loading) {
    return <SettingsLoading rows={2} />;
  }

  return (
    <SettingsSection
      id="strategy-overrides"
      icon={SlidersHorizontal}
      title={ts("title")}
      desc={ts("desc")}
      actions={
        <Button onClick={save} disabled={state.type === "saving"} size="sm">
          {state.type === "saving" ? (
            <Loader2 className="h-4 w-4 animate-spin" />
          ) : (
            <Save className="h-4 w-4" />
          )}
          {tc("save")}
        </Button>
      }
    >
      <div className="space-y-2">
        {pairs.map((p, idx) => (
          <div key={idx} className="grid grid-cols-1 gap-2 lg:grid-cols-[1fr_1fr_auto]">
            <Input
              placeholder={ts("paramName")}
              value={p.key}
              onChange={(e) => updateRow(idx, "key", e.target.value)}
            />
            <Input
              placeholder={ts("paramValue")}
              value={p.value}
              onChange={(e) => updateRow(idx, "value", e.target.value)}
            />
            <Button
              variant="outline"
              size="icon"
              onClick={() => removeRow(idx)}
              aria-label={tc("delete")}
            >
              ×
            </Button>
          </div>
        ))}
        <Button variant="outline" size="sm" onClick={addRow}>
          {ts("addParam")}
        </Button>
      </div>
      <StatusLine state={state} />
    </SettingsSection>
  );
}

/* ---------------- 通知偏好标签 ---------------- */
//
// solo-003 S-2(2026-07-27):重构通知偏好标签。
//
// 设计目标(用户原话):
//   "飞书或者telegram让用户填写自己相关的群聊或者把官方我创建的机器人
//    拉进去就可以获取自己账号的通知了绑定自己的账号id或者通知那些"
//
// 实现:
//   1. 官方机器人绑定卡片:用户填飞书 open_id / Telegram chat_id,前端调
//      feishuApi.bind + notificationsApi.updateConfig 双写(绑定表用于 bot
//      指令鉴权,channels_config 用于通知路由),绑完点「测试发送」即可验证。
//   2. 事件订阅矩阵:沿用 userConfigApi.update 持久化 event_types 数组。
//   3. 通知渠道启用:沿用 userConfigApi.update 持久化 channels 数组,
//      顶部新增「测试所有已启用渠道」按钮一键验证。
//   4. 测试发送结果:列出每渠道 success/error/address_masked。
//   5. 可用渠道目录:展示后端 15 渠道元信息,标记「官方配置」(needs_global_config)
//      与「自建」(needs_address 但不需全局配置),引导用户区分哪些只需填地址。

function NotificationPreferencesTab({
  config,
  loading,
  onUpdated,
}: {
  config: UserConfig | null;
  loading: boolean;
  onUpdated: (cfg: UserConfig) => void;
}) {
  const tn = useTranslations("settings.notification");
  const tc = useTranslations("common");
  const ts = useTranslations("settings");

  // 事件类型 + 启用渠道(沿用 userConfig.notification_preferences)
  const [eventTypes, setEventTypes] = React.useState<string[]>([]);
  const [channels, setChannels] = React.useState<string[]>([]);
  const [saveState, setSaveState] = React.useState<{ type: "idle" | "saving" | "ok" | "err"; msg?: string }>({ type: "idle" });

  // 通知渠道配置(从 notificationsApi.getConfig 加载,含脱敏 address)
  const [notifConfig, setNotifConfig] = React.useState<NotificationPreference | null>(null);
  const [channelCatalog, setChannelCatalog] = React.useState<NotificationChannelInfo[]>([]);
  const [loadingConfig, setLoadingConfig] = React.useState(true);

  // 绑定输入框
  const [feishuInput, setFeishuInput] = React.useState("");
  const [telegramInput, setTelegramInput] = React.useState("");
  const [bindingFeishu, setBindingFeishu] = React.useState(false);
  const [bindingTelegram, setBindingTelegram] = React.useState(false);
  const [unbindingFeishu, setUnbindingFeishu] = React.useState(false);
  const [unbindingTelegram, setUnbindingTelegram] = React.useState(false);

  // 测试发送
  const [testResult, setTestResult] = React.useState<TestSendResponse | null>(null);
  const [testingAll, setTestingAll] = React.useState(false);
  const [testingChannel, setTestingChannel] = React.useState<string | null>(null);

  // 从 userConfig 同步事件类型 / 启用渠道
  React.useEffect(() => {
    const np = config?.notification_preferences;
    if (np) {
      setEventTypes(np.event_types ?? []);
      setChannels(np.channels ?? []);
    }
  }, [config]);

  // 加载通知渠道配置 + 渠道目录
  const loadNotifConfig = React.useCallback(async () => {
    setLoadingConfig(true);
    try {
      const [cfg, catalog] = await Promise.all([
        notificationsApi.getConfig(),
        notificationsApi.getChannels(),
      ]);
      setNotifConfig(cfg);
      setChannelCatalog(catalog.channels);
    } catch (e) {
      // 401 由 api.ts 自动跳转登录;其他错误显式提示
      const status = (e as { status?: number })?.status;
      if (status !== 401) {
        const msg = e instanceof Error ? e.message : String(e);
        toast.error(`${tc("loadFailed")}: ${msg}`);
      }
    } finally {
      setLoadingConfig(false);
    }
  }, [tc]);

  React.useEffect(() => {
    void loadNotifConfig();
  }, [loadNotifConfig]);

  // 从 notifConfig 提取某渠道脱敏地址(用于展示「已绑定 ou_x***xxx」)
  function getMaskedAddress(channel: string): string {
    const entry = notifConfig?.channels_config?.[channel];
    if (!entry) return "";
    const addr = entry.address;
    if (typeof addr === "string" && addr) return addr;
    return "";
  }

  function isChannelBound(channel: string): boolean {
    return Boolean(getMaskedAddress(channel));
  }

  function toggleEvent(v: string) {
    setEventTypes((prev) => (prev.includes(v) ? prev.filter((x) => x !== v) : [...prev, v]));
  }
  function toggleChannel(v: string) {
    setChannels((prev) => (prev.includes(v) ? prev.filter((x) => x !== v) : [...prev, v]));
  }

  // 绑定飞书 open_id:双写 FeishuBinding 表 + NotificationPreference.channels_config
  async function bindFeishu() {
    const openId = feishuInput.trim();
    if (!openId) {
      toast.error(tn("feishuOpenIdPlaceholder"));
      return;
    }
    setBindingFeishu(true);
    try {
      // 1. 写 FeishuBinding 表(用于 bot 指令鉴权,open_id ↔ user_id 映射)
      await feishuApi.bind({ open_id: openId });
      // 2. 写 NotificationPreference.channels_config.feishu(用于通知路由)
      const updated = await notificationsApi.updateConfig({
        channels_config: { feishu: { enabled: true, address: openId } },
      });
      setNotifConfig(updated);
      setFeishuInput("");
      toast.success(tn("bound"));
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e);
      toast.error(`${tn("saveFailed")}: ${msg}`);
    } finally {
      setBindingFeishu(false);
    }
  }

  // 解绑飞书:需用户重新输入 open_id(后端 unbind 接口要求 open_id 参数,
  // 因 channels_config 中存的是加密值,前端无法直接拿到明文)
  async function unbindFeishu() {
    const openId = feishuInput.trim();
    if (!openId) {
      toast.error(tn("feishuOpenIdPlaceholder"));
      return;
    }
    setUnbindingFeishu(true);
    try {
      await feishuApi.unbind({ open_id: openId });
      const updated = await notificationsApi.updateConfig({
        channels_config: { feishu: { enabled: false, address: "" } },
      });
      setNotifConfig(updated);
      setFeishuInput("");
      toast.success(tn("unbind"));
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e);
      toast.error(`${tn("saveFailed")}: ${msg}`);
    } finally {
      setUnbindingFeishu(false);
    }
  }

  // 绑定 Telegram chat_id(对等飞书逻辑)
  async function bindTelegram() {
    const chatId = telegramInput.trim();
    if (!chatId) {
      toast.error(tn("telegramChatIdPlaceholder"));
      return;
    }
    setBindingTelegram(true);
    try {
      await telegramApi.bind({ chat_id: chatId });
      const updated = await notificationsApi.updateConfig({
        channels_config: { telegram: { enabled: true, address: chatId } },
      });
      setNotifConfig(updated);
      setTelegramInput("");
      toast.success(tn("bound"));
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e);
      toast.error(`${tn("saveFailed")}: ${msg}`);
    } finally {
      setBindingTelegram(false);
    }
  }

  async function unbindTelegram() {
    const chatId = telegramInput.trim();
    if (!chatId) {
      toast.error(tn("telegramChatIdPlaceholder"));
      return;
    }
    setUnbindingTelegram(true);
    try {
      await telegramApi.unbind({ chat_id: chatId });
      const updated = await notificationsApi.updateConfig({
        channels_config: { telegram: { enabled: false, address: "" } },
      });
      setNotifConfig(updated);
      setTelegramInput("");
      toast.success(tn("unbind"));
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e);
      toast.error(`${tn("saveFailed")}: ${msg}`);
    } finally {
      setUnbindingTelegram(false);
    }
  }

  // 测试发送:channel 为空则测试所有已启用渠道
  async function handleTestSend(channel?: string) {
    if (channel) setTestingChannel(channel);
    else setTestingAll(true);
    setTestResult(null);
    try {
      const result = await notificationsApi.testSend(channel ? { channel } : {});
      setTestResult(result);
      if (result.success_count > 0 && result.fail_count === 0) {
        toast.success(tn("testSuccess"));
      } else if (result.fail_count > 0 && result.success_count === 0) {
        toast.error(tn("testFailed"));
      } else {
        toast.info(`${tn("testSuccess")}: ${result.success_count} / ${tn("testFailed")}: ${result.fail_count}`);
      }
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e);
      toast.error(`${tn("testFailed")}: ${msg}`);
    } finally {
      if (channel) setTestingChannel(null);
      else setTestingAll(false);
    }
  }

  // 保存事件类型 + 启用渠道
  async function save() {
    setSaveState({ type: "saving", msg: tc("saving") });
    try {
      const cfg = await userConfigApi.update({
        notification_preferences: { event_types: eventTypes, channels },
      });
      onUpdated(cfg);
      setSaveState({ type: "ok", msg: tn("saved") });
    } catch (e) {
      setSaveState({ type: "err", msg: e instanceof Error ? e.message : tn("saveFailed") });
    }
  }

  if (loading || loadingConfig) {
    return <SettingsLoading rows={4} />;
  }

  return (
    <div className="space-y-4">
      {/* 快速绑定(推荐,solo-003 S-4):引导用户去通知中心用 6 位绑定码完成绑定,
          此处只读展示当前绑定状态,避免设置页与通知中心功能重复 */}
      <SettingsSection
        id="notif-quick-bind"
        icon={KeyRound}
        title={tn("quickBindTitle")}
        desc={tn("quickBindDesc")}
        actions={
          <Button asChild size="sm">
            <Link href="/notifications">
              {tn("gotoCenter")}
              <ArrowRight className="h-4 w-4" />
            </Link>
          </Button>
        }
      >
        <div className="flex flex-wrap items-center gap-2">
          {(["feishu", "telegram"] as const).map((ch) => (
            <div
              key={ch}
              className="flex items-center gap-2 rounded-md border border-border bg-muted/20 px-3 py-2"
            >
              <span className="text-sm text-foreground">{tn(ch)}</span>
              {isChannelBound(ch) ? (
                <>
                  <Badge variant="success" className="text-[10px]">
                    {tn("bound")}
                  </Badge>
                  <span className="font-mono text-[10px] text-muted-foreground">
                    {getMaskedAddress(ch)}
                  </span>
                </>
              ) : (
                <Badge variant="muted" className="text-[10px]">
                  {tn("notBound")}
                </Badge>
              )}
            </div>
          ))}
        </div>
      </SettingsSection>

      {/* 手动绑定(高级):直接填 open_id / chat_id;双渠道都已绑定时默认收起减少干扰 */}
      <SettingsSection
        id="notif-manual-bind"
        icon={Cog}
        title={tn("manualBindTitle")}
        desc={tn("manualBindDesc")}
        defaultOpen={!isChannelBound("feishu") || !isChannelBound("telegram")}
      >
          <div className="grid gap-4 lg:grid-cols-2">
            {/* 飞书绑定 */}
            <div className="space-y-3 rounded-md border border-border bg-muted/20 p-3">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span className="text-sm font-medium text-foreground">{tn("feishu")}</span>
                  {isChannelBound("feishu") ? (
                    <Badge variant="success" className="text-[10px]">
                      {tn("bound")}
                    </Badge>
                  ) : (
                    <Badge variant="muted" className="text-[10px]">
                      {tn("notBound")}
                    </Badge>
                  )}
                </div>
                {isChannelBound("feishu") && (
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => handleTestSend("feishu")}
                    disabled={testingChannel === "feishu"}
                  >
                    {testingChannel === "feishu" ? (
                      <Loader2 className="mr-1 h-3 w-3 animate-spin" />
                    ) : null}
                    {tn("testSend")}
                  </Button>
                )}
              </div>
              {isChannelBound("feishu") && (
                <div className="rounded-md bg-background/60 px-2.5 py-1.5 text-[11px] text-muted-foreground">
                  <span className="font-mono">{tn("boundAt")}:</span>{" "}
                  <span className="font-mono text-foreground">{getMaskedAddress("feishu")}</span>
                </div>
              )}
              <div className="space-y-1.5">
                <Label className="text-xs">{tn("feishuOpenId")}</Label>
                <Input
                  placeholder={tn("feishuOpenIdPlaceholder")}
                  value={feishuInput}
                  onChange={(e) => setFeishuInput(e.target.value)}
                />
              </div>
              <p className="text-[11px] leading-relaxed text-muted-foreground">{tn("bindingHint")}</p>
              <div className="flex items-center gap-2">
                <Button
                  size="sm"
                  onClick={bindFeishu}
                  disabled={bindingFeishu || !feishuInput.trim()}
                >
                  {bindingFeishu ? (
                    <Loader2 className="mr-1 h-3 w-3 animate-spin" />
                  ) : (
                    <Save className="mr-1 h-3 w-3" />
                  )}
                  {isChannelBound("feishu") ? tn("update") : tn("bind")}
                </Button>
                {isChannelBound("feishu") && (
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={unbindFeishu}
                    disabled={unbindingFeishu || !feishuInput.trim()}
                  >
                    {unbindingFeishu ? (
                      <Loader2 className="mr-1 h-3 w-3 animate-spin" />
                    ) : null}
                    {tn("unbind")}
                  </Button>
                )}
              </div>
            </div>

            {/* Telegram 绑定 */}
            <div className="space-y-3 rounded-md border border-border bg-muted/20 p-3">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span className="text-sm font-medium text-foreground">{tn("telegram")}</span>
                  {isChannelBound("telegram") ? (
                    <Badge variant="success" className="text-[10px]">
                      {tn("bound")}
                    </Badge>
                  ) : (
                    <Badge variant="muted" className="text-[10px]">
                      {tn("notBound")}
                    </Badge>
                  )}
                </div>
                {isChannelBound("telegram") && (
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => handleTestSend("telegram")}
                    disabled={testingChannel === "telegram"}
                  >
                    {testingChannel === "telegram" ? (
                      <Loader2 className="mr-1 h-3 w-3 animate-spin" />
                    ) : null}
                    {tn("testSend")}
                  </Button>
                )}
              </div>
              {isChannelBound("telegram") && (
                <div className="rounded-md bg-background/60 px-2.5 py-1.5 text-[11px] text-muted-foreground">
                  <span className="font-mono">{tn("boundAt")}:</span>{" "}
                  <span className="font-mono text-foreground">{getMaskedAddress("telegram")}</span>
                </div>
              )}
              <div className="space-y-1.5">
                <Label className="text-xs">{tn("telegramChatId")}</Label>
                <Input
                  placeholder={tn("telegramChatIdPlaceholder")}
                  value={telegramInput}
                  onChange={(e) => setTelegramInput(e.target.value)}
                />
              </div>
              <p className="text-[11px] leading-relaxed text-muted-foreground">{tn("tgBindingHint")}</p>
              <div className="flex items-center gap-2">
                <Button
                  size="sm"
                  onClick={bindTelegram}
                  disabled={bindingTelegram || !telegramInput.trim()}
                >
                  {bindingTelegram ? (
                    <Loader2 className="mr-1 h-3 w-3 animate-spin" />
                  ) : (
                    <Save className="mr-1 h-3 w-3" />
                  )}
                  {isChannelBound("telegram") ? tn("update") : tn("bind")}
                </Button>
                {isChannelBound("telegram") && (
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={unbindTelegram}
                    disabled={unbindingTelegram || !telegramInput.trim()}
                  >
                    {unbindingTelegram ? (
                      <Loader2 className="mr-1 h-3 w-3 animate-spin" />
                    ) : null}
                    {tn("unbind")}
                  </Button>
                )}
              </div>
            </div>
          </div>
      </SettingsSection>

      {/* 订阅与渠道:事件类型 + 启用渠道(持久化到 userConfig.notification_preferences) */}
      <SettingsSection
        id="notif-subscribe"
        icon={Bell}
        title={tn("subscribeTitle")}
        desc={tn("subscribeDesc")}
        actions={
          <Button onClick={save} disabled={saveState.type === "saving"} size="sm">
            {saveState.type === "saving" ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <Save className="h-4 w-4" />
            )}
            {tc("save")}
          </Button>
        }
      >
          <div className="space-y-2">
            <div className="text-xs font-medium text-muted-foreground">{tn("eventTypes")}</div>
            <div className="grid grid-cols-1 gap-2 lg:grid-cols-2">
              {NOTIFICATION_EVENTS.map((ev) => (
                <label
                  key={ev.value}
                  className="flex items-center justify-between rounded-md border border-input bg-background/40 px-3 py-2.5"
                >
                  <span className="text-sm">{ts(`notifEvents.${ev.value.replace(/\./g, "_")}`)}</span>
                  <Switch
                    checked={eventTypes.includes(ev.value)}
                    onCheckedChange={() => toggleEvent(ev.value)}
                  />
                </label>
              ))}
            </div>
          </div>
          <div className="space-y-2">
            <div className="text-xs font-medium text-muted-foreground">{tn("channels")}</div>
            <div className="grid grid-cols-1 gap-2 lg:grid-cols-4">
              {NOTIFICATION_CHANNELS.map((ch) => (
                <label
                  key={ch.value}
                  className="flex items-center justify-between rounded-md border border-input bg-background/40 px-3 py-2.5"
                >
                  <span className="text-sm">{ts(`notifChannels.${ch.value}`)}</span>
                  <Switch
                    checked={channels.includes(ch.value)}
                    onCheckedChange={() => toggleChannel(ch.value)}
                  />
                </label>
              ))}
            </div>
          </div>
          <StatusLine state={saveState} />
      </SettingsSection>

      {/* 测试工具(默认收起):一键测试所有已启用渠道,展示每渠道投递结果 */}
      <SettingsSection
        id="notif-test-tools"
        icon={Check}
        title={tn("testToolsTitle")}
        defaultOpen={false}
        actions={
          <Button
            size="sm"
            variant="outline"
            onClick={() => handleTestSend()}
            disabled={testingAll || channels.length === 0}
          >
            {testingAll ? <Loader2 className="mr-1 h-3 w-3 animate-spin" /> : null}
            {tn("testSendAll")}
          </Button>
        }
      >
        {testResult ? (
          <div className="space-y-3">
            <div className="flex items-center gap-2 text-xs font-medium text-muted-foreground">
              {tn("testResultTitle")}
              <Badge variant="muted" className="text-[10px]">
                {testResult.success_count}/{testResult.total}
              </Badge>
            </div>
            {testResult.sent.length === 0 ? (
              <p className="text-xs text-muted-foreground">{tn("testNoConfig")}</p>
            ) : (
              <div className="space-y-2">
                {testResult.sent.map((r: TestSendChannelResult) => (
                  <div
                    key={r.channel}
                    className={cn(
                      "flex items-start justify-between gap-3 rounded-md border px-3 py-2 text-xs",
                      r.success
                        ? "border-success/30 bg-success/5"
                        : "border-danger/30 bg-danger/5",
                    )}
                  >
                    <div className="space-y-0.5">
                      <div className="flex items-center gap-2">
                        <span className="font-mono font-medium text-foreground">{r.channel}</span>
                        {r.success ? (
                          <Badge variant="success" className="text-[10px]">
                            {tn("testSuccess")}
                          </Badge>
                        ) : (
                          <Badge variant="danger" className="text-[10px]">
                            {tn("testFailed")}
                          </Badge>
                        )}
                      </div>
                      {r.address_masked && (
                        <div className="font-mono text-[10px] text-muted-foreground">
                          → {r.address_masked}
                        </div>
                      )}
                      {r.error && (
                        <div className="text-[10px] text-danger">{r.error}</div>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        ) : (
          <p className="text-[11px] text-muted-foreground">{tn("testHint")}</p>
        )}
      </SettingsSection>

      {/* 可用渠道目录(只读参考信息,默认收起) */}
      <SettingsSection
        id="notif-catalog"
        icon={Globe}
        title={tn("channelCatalogTitle")}
        desc={tn("channelCatalogDesc")}
        defaultOpen={false}
      >
          <div className="grid grid-cols-1 gap-2 lg:grid-cols-3">
            {channelCatalog.map((ch) => (
              <div
                key={ch.channel}
                className="space-y-1 rounded-md border border-border bg-muted/20 px-3 py-2"
              >
                <div className="flex items-center justify-between">
                  <span className="text-sm font-medium text-foreground">
                    {ch.name_zh}
                    <span className="ml-1 text-[10px] text-muted-foreground">/ {ch.name_en}</span>
                  </span>
                  {ch.needs_global_config ? (
                    <Badge variant="info" className="text-[10px]">{tn("officialConfig")}</Badge>
                  ) : (
                    <Badge variant="outline" className="text-[10px]">{tn("selfHosted")}</Badge>
                  )}
                </div>
                <div className="font-mono text-[10px] text-muted-foreground">{ch.channel}</div>
                <p className="text-[11px] leading-relaxed text-muted-foreground">{ch.description}</p>
                {ch.config_fields.length > 0 && (
                  <div className="text-[10px] text-muted-foreground">
                    {tn("fieldsLabel")}: {ch.config_fields.join(", ")}
                  </div>
                )}
              </div>
            ))}
          </div>
      </SettingsSection>
    </div>
  );
}
