"use client";

/**
 * 插件市场页面(/plugins)— 设计系统 v2 "Mission Control" 重写版。
 *
 * 结构:PageShell → KpiStrip(市场/已安装/已启用)→ Tabs(市场/已安装)。
 * 市场 Tab:筛选 Section(搜索 + 类型)→ DataTable 插件列表。
 * 已安装 Tab:DataTable 已安装插件。行点击打开详情 Dialog。
 * 详情 Dialog、配置表单(PluginConfigForm)、插件自定义 UI 渲染器全部保留。
 *
 * 数据来自 pluginsApi.getRegistry() / listInstalled() /
 * install() / uninstall() / setEnabled() / updateConfig()。
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  RefreshCw,
  Loader2,
  AlertCircle,
  Search,
  Package,
  Check,
  Power,
  Trash2,
  Download,
  Settings2,
  ExternalLink,
  User,
  Tag,
  Calendar,
  FileText,
  Info,
  ShieldCheck,
} from "lucide-react";

import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
  DialogFooter,
} from "@/components/ui/dialog";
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
import {
  PageShell,
  Section,
  KpiStrip,
  DataTable,
  type ColumnDef,
} from "@/components/terminal";
import {
  pluginsApi,
  type PluginRegistryItem,
  type InstalledPlugin,
  type ConfigSchema,
  type ConfigSchemaProperty,
} from "@/lib/api";
import { formatRelativeTime } from "@/lib/format";
import { cn } from "@/lib/utils";
import { useTranslations } from "next-intl";
// solo-017(2026-07-26):插件自定义 UI 渲染器,按 ui_manifest 渲染表格/图表/指标/Markdown。
import { PluginUIRenderer } from "@/components/plugins/plugin-ui-renderer";

/** next-intl 翻译函数类型(供子组件复用,避免重复 useTranslations)。 */
type TFunc = ReturnType<typeof useTranslations>;

/** 12 类插件类型的 i18n key 列表(标签由 t('types.<key>') 渲染)。 */
const PLUGIN_TYPE_KEYS: string[] = [
  "connector",
  "strategy",
  "ai_engine",
  "risk",
  "notify",
  "data",
  "feed",
  "backtest",
  "optimizer",
  "decoder",
  "visual",
  "other",
];

/** 取插件类型的本地化标签。 */
function pluginTypeLabel(type: string, t: TFunc): string {
  return t(`types.${type}`);
}

/** 插件类型 → 主题色(用于表格徽章)。 */
const PLUGIN_TYPE_VARIANT: Record<
  string,
  "default" | "muted" | "success" | "warning" | "info" | "outline"
> = {
  connector: "info",
  strategy: "default",
  ai_engine: "success",
  risk: "warning",
  notify: "info",
  data: "muted",
  feed: "muted",
  backtest: "outline",
  optimizer: "outline",
  decoder: "muted",
  visual: "outline",
  other: "muted",
};

export default function PluginsPage() {
  const t = useTranslations("pluginsPage");
  const tCommon = useTranslations("common");
  const [registry, setRegistry] = useState<PluginRegistryItem[]>([]);
  const [installed, setInstalled] = useState<InstalledPlugin[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);

  const [keyword, setKeyword] = useState("");
  const [typeFilter, setTypeFilter] = useState("all");
  const [detail, setDetail] = useState<PluginRegistryItem | null>(null);
  const [actioningId, setActioningId] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [regR, instR] = await Promise.allSettled([
        pluginsApi.getRegistry(),
        pluginsApi.listInstalled(),
      ]);
      const failures: string[] = [];
      if (regR.status === "rejected") failures.push(t("failures.registry"));
      if (instR.status === "rejected") failures.push(t("failures.installed"));
      const reg = regR.status === "fulfilled" ? regR.value : [];
      const inst = instR.status === "fulfilled" ? instR.value : [];
      setRegistry(Array.isArray(reg) ? reg : []);
      setInstalled(Array.isArray(inst) ? inst : []);
      if (failures.length) {
        setError(t("partialLoadFailed", { failures: failures.join("、") }));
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

  async function handleRefresh() {
    setRefreshing(true);
    await load();
    setRefreshing(false);
  }

  /** 同步某插件在 registry 中的 installed/enabled 状态。 */
  function syncRegistryState(pluginId: string, patch: Partial<PluginRegistryItem>) {
    setRegistry((prev) =>
      prev.map((p) => (p.id === pluginId ? { ...p, ...patch } : p)),
    );
  }

  async function handleInstall(p: PluginRegistryItem) {
    setActioningId(p.id);
    try {
      // ASO-4.1:install 签名改为 options 对象,传 config 保持原安装语义
      await pluginsApi.install(p.id, { config: p.default_config ?? {} });
      syncRegistryState(p.id, { installed: true, enabled: true });
      const inst = await pluginsApi.listInstalled();
      setInstalled(Array.isArray(inst) ? inst : []);
    } catch (err) {
      alert(err instanceof Error ? err.message : t("installFailed"));
    } finally {
      setActioningId(null);
    }
  }

  async function handleUninstall(p: PluginRegistryItem) {
    if (!confirm(t("confirmUninstall", { name: p.name }))) return;
    setActioningId(p.id);
    try {
      await pluginsApi.uninstall(p.id);
      syncRegistryState(p.id, { installed: false, enabled: false });
      const inst = await pluginsApi.listInstalled();
      setInstalled(Array.isArray(inst) ? inst : []);
      if (detail?.id === p.id) setDetail(null);
    } catch (err) {
      alert(err instanceof Error ? err.message : t("uninstallFailed"));
    } finally {
      setActioningId(null);
    }
  }

  async function handleToggleEnabled(p: PluginRegistryItem, enabled: boolean) {
    setActioningId(p.id);
    try {
      await pluginsApi.setEnabled(p.id, enabled);
      syncRegistryState(p.id, { enabled });
      const inst = await pluginsApi.listInstalled();
      setInstalled(Array.isArray(inst) ? inst : []);
    } catch (err) {
      alert(err instanceof Error ? err.message : t("toggleFailed"));
    } finally {
      setActioningId(null);
    }
  }

  /** 关键字 + 类型过滤。 */
  const filteredRegistry = useMemo(() => {
    const kw = keyword.trim().toLowerCase();
    return registry.filter((p) => {
      if (typeFilter !== "all" && p.plugin_type !== typeFilter) return false;
      if (!kw) return true;
      return (
        p.name.toLowerCase().includes(kw) ||
        (p.description ?? "").toLowerCase().includes(kw) ||
        (p.author ?? "").toLowerCase().includes(kw) ||
        (p.tags ?? []).some((tg) => tg.toLowerCase().includes(kw))
      );
    });
  }, [registry, keyword, typeFilter]);

  /** 可用类型(从 registry 与预置标签合并)。 */
  const typeOptions = useMemo(() => {
    const set = new Set<string>(PLUGIN_TYPE_KEYS);
    registry.forEach((p) => set.add(p.plugin_type));
    return Array.from(set).sort();
  }, [registry]);

  const installedCount = registry.filter((p) => p.installed).length;
  const enabledCount = registry.filter((p) => p.installed && p.enabled).length;

  /** 已安装 Tab 行数据:与 registry 合并,保留详情渲染所需的完整字段。 */
  const installedRows: PluginRegistryItem[] = useMemo(
    () =>
      installed.map((ip) => {
        const reg = registry.find((r) => r.id === ip.plugin_id);
        return {
          id: ip.plugin_id,
          name: ip.name,
          plugin_type: ip.plugin_type,
          description: reg?.description,
          version: reg?.version,
          author: reg?.author,
          homepage: reg?.homepage,
          tags: reg?.tags,
          installed: true,
          enabled: ip.enabled,
          config_schema: reg?.config_schema,
          default_config: reg?.default_config,
          // solo-017(2026-07-26):合并 ui_manifest + package_info,
          // 让已安装 Tab 的行点开详情也能渲染插件自定义 UI 视图。
          ui_manifest: reg?.ui_manifest,
          package_info: reg?.package_info,
        };
      }),
    [installed, registry],
  );

  /** 市场/已安装共用列定义。 */
  const columns: ColumnDef<PluginRegistryItem>[] = [
    {
      key: "plugin",
      header: t("col.plugin"),
      render: (p) => (
        <div className="min-w-0">
          <div className="flex items-center gap-1.5">
            <span className="truncate font-medium text-foreground">
              {p.name}
            </span>
            {p.version && (
              <Badge variant="outline" className="shrink-0 font-mono text-xs">
                v{p.version}
              </Badge>
            )}
          </div>
          <p className="mt-0.5 line-clamp-1 text-xs text-muted-foreground">
            {p.description || t("card.noDesc")}
          </p>
        </div>
      ),
    },
    {
      key: "type",
      header: t("detail.typeLabel"),
      render: (p) => (
        <Badge
          variant={PLUGIN_TYPE_VARIANT[p.plugin_type] ?? "muted"}
          className="text-xs"
        >
          {pluginTypeLabel(p.plugin_type, t)}
        </Badge>
      ),
    },
    {
      key: "author",
      header: t("detail.authorLabel"),
      hideOnMobile: true,
      render: (p) => (
        <div className="flex max-w-[200px] flex-wrap items-center gap-1 text-xs text-muted-foreground">
          {p.author && <span className="truncate">{p.author}</span>}
          {p.tags?.slice(0, 3).map((tg) => (
            <Badge key={tg} variant="muted" className="text-xs">
              {tg}
            </Badge>
          ))}
        </div>
      ),
    },
    {
      key: "status",
      header: tCommon("status"),
      render: (p) => (
        <div className="flex flex-wrap items-center gap-1">
          {p.installed ? (
            <Badge variant="success" className="text-xs">
              <Check className="h-3 w-3" />
              {t("card.installed")}
            </Badge>
          ) : (
            <Badge variant="muted" className="text-xs">
              {t("card.notInstalled")}
            </Badge>
          )}
          {p.installed && (
            <Badge
              variant={p.enabled ? "info" : "outline"}
              className="text-xs"
            >
              {p.enabled ? t("card.enabled") : t("card.disabled")}
            </Badge>
          )}
        </div>
      ),
    },
    {
      key: "actions",
      header: "",
      align: "right",
      render: (p) => {
        const actioning = actioningId === p.id;
        return (
          // 阻止行点击触发详情,操作区独立响应
          <div
            className="flex items-center justify-end gap-1.5"
            onClick={(e) => e.stopPropagation()}
          >
            <Button
              size="sm"
              variant="outline"
              onClick={() => setDetail(p)}
              aria-label={t("card.detail")}
            >
              <Settings2 className="h-3.5 w-3.5" />
              <span className="hidden sm:inline">{t("card.detail")}</span>
            </Button>
            {p.installed ? (
              <>
                <Switch
                  checked={p.enabled ?? false}
                  onCheckedChange={(en) => void handleToggleEnabled(p, en)}
                  disabled={actioning}
                  aria-label={p.enabled ? t("detail.disable") : t("detail.enable")}
                />
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => void handleUninstall(p)}
                  disabled={actioning}
                  aria-label={t("card.uninstallAria")}
                >
                  {actioning ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Trash2 className="h-3.5 w-3.5 text-danger" />
                  )}
                </Button>
              </>
            ) : (
              <Button
                size="sm"
                onClick={() => void handleInstall(p)}
                disabled={actioning}
              >
                {actioning ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Download className="h-3.5 w-3.5" />
                )}
                <span className="hidden sm:inline">{t("card.install")}</span>
              </Button>
            )}
          </div>
        );
      },
    },
  ];

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<Package className="h-5 w-5" />}
      actions={
        <Button
          variant="outline"
          size="sm"
          onClick={handleRefresh}
          disabled={refreshing || loading}
        >
          <RefreshCw className={cn("h-4 w-4", refreshing && "animate-spin")} />
          {t("refresh")}
        </Button>
      }
    >
      {error && (
        <div className="mb-4 flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger">
          <AlertCircle className="h-4 w-4 shrink-0" />
          {error}
        </div>
      )}

      {/* 总览指标带 */}
      <KpiStrip
        items={[
          { label: t("kpi.market"), value: registry.length },
          { label: t("kpi.installed"), value: installedCount },
          {
            label: t("kpi.enabled"),
            value: enabledCount,
            hint: t("filter.count", {
              shown: filteredRegistry.length,
              total: registry.length,
            }),
          },
        ]}
      />

      <Tabs defaultValue="market">
        <TabsList className="grid w-full grid-cols-2">
          <TabsTrigger value="market">
            <Package className="h-3.5 w-3.5" />
            {t("tabs.market", { count: registry.length })}
          </TabsTrigger>
          <TabsTrigger value="installed">
            <Check className="h-3.5 w-3.5" />
            {t("tabs.installed", { count: installedCount })}
          </TabsTrigger>
        </TabsList>

        {/* 市场插件 */}
        <TabsContent value="market">
          {/* 筛选条 */}
          <Section
            title={t("filter.title")}
            subtitle={t("filter.count", {
              shown: filteredRegistry.length,
              total: registry.length,
            })}
            icon={<Search className="h-4 w-4" />}
          >
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-[1fr_160px] sm:items-center">
              <div className="relative">
                <Search className="absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
                <Input
                  className="h-8 pl-8"
                  placeholder={t("filter.searchPlaceholder")}
                  value={keyword}
                  onChange={(e) => setKeyword(e.target.value)}
                />
              </div>
              <Select value={typeFilter} onValueChange={setTypeFilter}>
                <SelectTrigger className="h-8">
                  <SelectValue placeholder={t("filter.typePlaceholder")} />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="all">{t("filter.allTypes")}</SelectItem>
                  {typeOptions.map((tp) => (
                    <SelectItem key={tp} value={tp}>
                      {pluginTypeLabel(tp, t)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          </Section>

          <Section padded={false}>
            <DataTable
              columns={columns}
              rows={filteredRegistry}
              rowKey={(p) => p.id}
              loading={loading}
              skeletonRows={6}
              emptyTitle={t("filter.empty")}
              onRowClick={(p) => setDetail(p)}
              stickyActions
            />
          </Section>
        </TabsContent>

        {/* 已安装 */}
        <TabsContent value="installed">
          <Section padded={false}>
            <DataTable
              columns={columns}
              rows={installedRows}
              rowKey={(p) => p.id}
              loading={loading}
              skeletonRows={4}
              emptyTitle={t("filter.installedEmpty")}
              onRowClick={(p) => setDetail(p)}
              stickyActions
            />
          </Section>
        </TabsContent>
      </Tabs>

      {/* 详情弹窗 */}
      {detail && (
        <PluginDetail
          plugin={detail}
          actioning={actioningId === detail.id}
          onClose={() => setDetail(null)}
          onInstall={() => handleInstall(detail)}
          onUninstall={() => handleUninstall(detail)}
          onToggle={(en) => handleToggleEnabled(detail, en)}
          onSaved={load}
        />
      )}
    </PageShell>
  );
}

/* --------------------------- 插件详情(Dialog) ---------------------------- */

/**
 * 插件详情对话框(ASO-2.4 重构:从内联 Card 改为 Dialog 模态弹窗)。
 */
function PluginDetail({
  plugin,
  actioning,
  onClose,
  onInstall,
  onUninstall,
  onToggle,
  onSaved,
}: {
  plugin: PluginRegistryItem;
  actioning: boolean;
  onClose: () => void;
  onInstall: () => void;
  onUninstall: () => void;
  onToggle: (enabled: boolean) => void;
  onSaved: () => void;
}) {
  const t = useTranslations("pluginsPage");
  const typeLabel = pluginTypeLabel(plugin.plugin_type, t);
  const variant = PLUGIN_TYPE_VARIANT[plugin.plugin_type] ?? "muted";
  // 配置参数仅在「已安装 且 已启用」时显示(用户需求:仅在插件安装启用后才显示配置参数)
  const canShowConfig = !!(plugin.installed && plugin.enabled && plugin.config_schema?.properties);

  return (
    <Dialog open={true} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-h-[90vh] max-w-2xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle className="flex flex-wrap items-center gap-2 pr-8">
            <Package className="h-4 w-4 text-primary" />
            <span className="truncate">{plugin.name}</span>
            <Badge variant={variant} className="text-xs">
              {typeLabel}
            </Badge>
            {plugin.version && (
              <Badge variant="outline" className="font-mono text-xs">
                v{plugin.version}
              </Badge>
            )}
            {plugin.installed ? (
              <Badge variant={plugin.enabled ? "success" : "muted"} className="text-xs">
                {plugin.enabled ? t("card.enabled") : t("card.disabled")}
              </Badge>
            ) : (
              <Badge variant="muted" className="text-xs">
                {t("card.notInstalled")}
              </Badge>
            )}
          </DialogTitle>
          <DialogDescription className="sr-only">
            {t("detail.title", { name: plugin.name })}
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-4">
          {/* 完整描述 */}
          <section className="space-y-1.5">
            <div className="flex items-center gap-1.5 text-xs font-medium text-foreground">
              <FileText className="h-3.5 w-3.5 text-primary" />
              {t("detail.descriptionTitle")}
            </div>
            <p className="text-sm text-foreground/90">
              {plugin.description || t("detail.noDesc")}
            </p>
          </section>

          {/* 元信息网格 */}
          <section className="grid grid-cols-1 gap-x-4 gap-y-2 rounded-md border border-border bg-muted/20 p-3 text-xs lg:grid-cols-2">
            <div className="flex items-center gap-1.5">
              <Tag className="h-3 w-3 text-muted-foreground" />
              <span className="text-muted-foreground">{t("detail.typeLabel")}:</span>
              <span className="font-medium text-foreground">{typeLabel}</span>
            </div>
            {plugin.version && (
              <div className="flex items-center gap-1.5">
                <Info className="h-3 w-3 text-muted-foreground" />
                <span className="text-muted-foreground">{t("detail.versionLabel")}:</span>
                <span className="font-mono font-medium text-foreground">v{plugin.version}</span>
              </div>
            )}
            {plugin.author && (
              <div className="flex items-center gap-1.5">
                <User className="h-3 w-3 text-muted-foreground" />
                <span className="text-muted-foreground">{t("detail.authorLabel")}:</span>
                <span className="font-medium text-foreground">{plugin.author}</span>
              </div>
            )}
            {plugin.created_at && (
              <div className="flex items-center gap-1.5">
                <Calendar className="h-3 w-3 text-muted-foreground" />
                <span className="text-muted-foreground">{t("detail.publishedLabel")}:</span>
                <span className="font-medium text-foreground">
                  {formatRelativeTime(plugin.created_at)}
                </span>
              </div>
            )}
            {plugin.homepage && (
              <div className="col-span-2 flex items-center gap-1.5">
                <ExternalLink className="h-3 w-3 text-muted-foreground" />
                <span className="text-muted-foreground">{t("detail.homepageLabel")}:</span>
                <a
                  href={plugin.homepage}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="truncate font-medium text-primary hover:underline"
                >
                  {plugin.homepage}
                </a>
              </div>
            )}
            {plugin.tags && plugin.tags.length > 0 && (
              <div className="col-span-2 flex flex-wrap items-center gap-1.5">
                <Tag className="h-3 w-3 text-muted-foreground" />
                <span className="text-muted-foreground">{t("detail.tagsLabel")}:</span>
                {plugin.tags.map((tg) => (
                  <Badge key={tg} variant="muted" className="text-xs">
                    {tg}
                  </Badge>
                ))}
              </div>
            )}
          </section>

          {/* 配置参数(条件渲染:仅已安装 + 已启用) */}
          {canShowConfig ? (
            <section className="space-y-2 border-t border-border pt-3">
              <div className="flex items-center gap-1.5 text-xs font-medium text-foreground">
                <Settings2 className="h-3.5 w-3.5 text-primary" />
                {t("detail.configTitle")}
              </div>
              <PluginConfigForm plugin={plugin} onSaved={onSaved} />
            </section>
          ) : plugin.config_schema?.properties ? (
            <section className="space-y-1.5 border-t border-border pt-3">
              <div className="flex items-start gap-2 rounded-md border border-info/30 bg-info/10 px-3 py-2 text-xs text-info">
                <ShieldCheck className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                <div>
                  <p className="font-medium">{t("detail.configLockedTitle")}</p>
                  <p className="mt-0.5 text-info/80">
                    {plugin.installed
                      ? t("detail.configLockedEnable")
                      : t("detail.configLockedInstall")}
                  </p>
                </div>
              </div>
            </section>
          ) : null}

          {/* solo-017(2026-07-26):插件自定义 UI 视图(仅已安装 + 已启用 + 有 ui_manifest 时渲染) */}
          {canShowConfig && plugin.ui_manifest && plugin.ui_manifest.length > 0 && (
            <PluginUIRenderer pluginName={plugin.name} manifest={plugin.ui_manifest} />
          )}
        </div>

        {/* 操作按钮 */}
        <DialogFooter className="flex-row flex-wrap items-center justify-end gap-2 border-t border-border pt-3">
          {plugin.installed && (
            <Button
              size="sm"
              variant={plugin.enabled ? "outline" : "default"}
              onClick={() => onToggle(!plugin.enabled)}
              disabled={actioning}
            >
              <Power className="h-3.5 w-3.5" />
              {plugin.enabled ? t("detail.disable") : t("detail.enable")}
            </Button>
          )}
          {plugin.installed ? (
            <Button size="sm" variant="outline" onClick={onUninstall} disabled={actioning}>
              <Trash2 className="h-3.5 w-3.5 text-danger" />
              {t("detail.uninstall")}
            </Button>
          ) : (
            <Button size="sm" onClick={onInstall} disabled={actioning}>
              {actioning ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Download className="h-3.5 w-3.5" />
              )}
              {t("detail.install")}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/* --------------------------- 配置表单 ---------------------------- */

function PluginConfigForm({
  plugin,
  onSaved,
}: {
  plugin: PluginRegistryItem;
  onSaved: () => void;
}) {
  const t = useTranslations("pluginsPage");
  const schema = plugin.config_schema as ConfigSchema;
  const [draft, setDraft] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);

  // 初始化草稿(默认值)
  useEffect(() => {
    const init: Record<string, string> = {};
    for (const [key, prop] of Object.entries(schema.properties ?? {})) {
      const def = prop.default;
      init[key] = def == null ? "" : String(def);
    }
    setDraft(init);
  }, [schema.properties]);

  function setVal(key: string, val: string) {
    setDraft((prev) => ({ ...prev, [key]: val }));
    setSaved(false);
  }

  async function handleSave(e: React.FormEvent) {
    e.preventDefault();
    setSaving(true);
    try {
      const config: Record<string, unknown> = {};
      for (const [key, prop] of Object.entries(schema.properties ?? {})) {
        const raw = draft[key] ?? "";
        config[key] = coerceValue(raw, prop);
      }
      await pluginsApi.updateConfig(plugin.id, config);
      setSaved(true);
      onSaved();
    } catch (err) {
      alert(err instanceof Error ? err.message : t("saveConfigFailed"));
    } finally {
      setSaving(false);
    }
  }

  const entries = Object.entries(schema.properties ?? {});

  return (
    <form onSubmit={handleSave} className="space-y-3">
      <div className="flex items-center gap-2 text-xs font-medium text-foreground">
        <Settings2 className="h-3.5 w-3.5 text-primary" />
        {schema.title ?? t("detail.configTitle")}
      </div>
      {schema.description && (
        <p className="text-xs text-muted-foreground">{schema.description}</p>
      )}
      <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
        {entries.map(([key, prop]) => (
          <ConfigField
            key={key}
            propKey={key}
            prop={prop}
            required={schema.required?.includes(key) ?? false}
            value={draft[key] ?? ""}
            onChange={(v) => setVal(key, v)}
          />
        ))}
      </div>
      <div className="flex justify-end">
        <Button type="submit" size="sm" disabled={saving}>
          {saving ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
          ) : saved ? (
            <Check className="h-3.5 w-3.5" />
          ) : (
            <Settings2 className="h-3.5 w-3.5" />
          )}
          {saved ? t("detail.saved") : t("detail.saveConfig")}
        </Button>
      </div>
    </form>
  );
}

/** 按 schema 属性渲染单个配置字段。 */
function ConfigField({
  propKey,
  prop,
  required,
  value,
  onChange,
}: {
  propKey: string;
  prop: ConfigSchemaProperty;
  required: boolean;
  value: string;
  onChange: (v: string) => void;
}) {
  const t = useTranslations("pluginsPage");
  const label = prop.title ?? propKey;
  const id = `plugin-cfg-${propKey}`;
  return (
    <div className="space-y-1">
      <Label htmlFor={id} className="text-xs">
        {label}
        {required && <span className="ml-0.5 text-danger">*</span>}
      </Label>
      {prop.enum ? (
        <Select value={value} onValueChange={onChange}>
          <SelectTrigger id={id} className="h-8">
            <SelectValue placeholder={t("detail.selectPlaceholder")} />
          </SelectTrigger>
          <SelectContent>
            {prop.enum.map((opt) => (
              <SelectItem key={String(opt)} value={String(opt)}>
                {String(opt)}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      ) : prop.type === "boolean" ? (
        <Select value={value || "false"} onValueChange={onChange}>
          <SelectTrigger id={id} className="h-8">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="true">{t("detail.boolTrue")}</SelectItem>
            <SelectItem value="false">{t("detail.boolFalse")}</SelectItem>
          </SelectContent>
        </Select>
      ) : (
        <Input
          id={id}
          type={prop.type === "number" || prop.type === "integer" ? "number" : "text"}
          placeholder={prop.description ?? t("detail.enterField", { label })}
          value={value}
          onChange={(e) => onChange(e.target.value)}
          min={prop.minimum}
          max={prop.maximum}
          step={prop.multipleOf}
          className="h-8"
        />
      )}
      {prop.description && (
        <p className="text-xs text-muted-foreground">{prop.description}</p>
      )}
    </div>
  );
}

/** 把表单字符串按 schema 类型强转。 */
function coerceValue(raw: string, prop: ConfigSchemaProperty): unknown {
  if (prop.type === "number" || prop.type === "integer") {
    const n = parseFloat(raw);
    return Number.isFinite(n) ? n : 0;
  }
  if (prop.type === "boolean") {
    return raw === "true" || raw === "1";
  }
  return raw;
}
