"use client";

/**
 * API Key 管理页(/api-keys)— 设计系统 v2 "Mission Control" 重写版。
 *
 * 结构:PageShell → KpiStrip → (新建/编辑表单 Section)→ Tabs(交易所/模型/通知)。
 * 交易所 Key 按 provider 分组,每组一个 Section + DataTable(移动端次要列隐藏)。
 * 表单按 provider 动态渲染字段列表(getKeyConfig),敏感字段密码框 + 显隐切换。
 * 全部业务逻辑(列表/新建/编辑替换/删除/验证连接)保持不变。
 */

import { useEffect, useState, useCallback, useRef, useMemo } from "react";
import {
  Plus,
  Trash2,
  AlertCircle,
  Loader2,
  X,
  ExternalLink,
  Eye,
  EyeOff,
  CheckCircle2,
  XCircle,
  Pencil,
  RefreshCw,
  KeyRound,
} from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Badge } from "@/components/ui/badge";
import { Switch } from "@/components/ui/switch";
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
  EmptyState,
  type ColumnDef,
} from "@/components/terminal";
import {
  keysApi,
  getKeyConfig,
  verifyApiKey,
  type ApiKey,
  type KeyFieldConfig,
  type KeyVerifyResult,
} from "@/lib/api";
import { formatRelativeTime } from "@/lib/format";
import { useTranslations } from "next-intl";

/** next-intl 翻译函数类型(供子组件复用,避免重复 useTranslations)。 */
type TFunc = ReturnType<typeof useTranslations>;

/** Key 大类:交易所 / 模型供应商 / 通知渠道。 */
type Category = "exchange" | "model" | "notify";

/** 大类选项(value 列表,标签由 i18n 渲染)。 */
const CATEGORY_VALUES: Category[] = ["exchange", "model", "notify"];

/** 各大类下的供应方 value 列表(与后端 EXCHANGE_KEY_CONFIG / MODEL_KEY_CONFIG 对齐,标签由 i18n 渲染)。 */
const PROVIDER_VALUES: Record<Category, string[]> = {
  exchange: ["okx", "binance", "bybit", "gate", "bitget", "deribit"],
  model: ["deepseek", "openai", "claude", "qwen", "zhipu", "kimi", "gemini"],
  notify: ["telegram", "feishu_app"],
};

/** 字段名 → 中文标签。 */
const FIELD_LABELS: Record<string, string> = {
  key: "API Key",
  secret: "API Secret",
  passphrase: "Passphrase",
  api_key: "API Key",
  token: "Token",
  bot_token: "Bot Token",
  chat_id: "Chat ID",
  app_id: "App ID",
  app_secret: "App Secret",
  encrypt_key: "Encrypt Key",
  verification_token: "Verification Token",
};

/** 非敏感字段(明文显示,如 Chat ID / App ID)。 */
const PLAIN_FIELDS = new Set(["chat_id", "app_id"]);

function fieldLabel(field: string): string {
  return FIELD_LABELS[field] ?? field;
}

/** 权限 key → 本地化标签(通过 i18n 渲染)。 */
function permissionLabel(p: string, t: TFunc): string {
  return t(`permission.${p}` as never);
}

/** 根据后端返回的权限列表生成默认勾选:读取 / 现货默认开,提现默认关。 */
function defaultPermissions(
  perms: string[] | undefined,
): Record<string, boolean> {
  if (!perms?.length) return {};
  const result: Record<string, boolean> = {};
  for (const p of perms) {
    result[p] = p === "read" || p === "spot" || p === "spot_trading";
  }
  return result;
}

/** 把余额对象渲染成紧凑字符串。 */
function formatBalance(bal: KeyVerifyResult["balance"]): string {
  const total = bal?.total;
  if (!total) return "";
  const entries = Object.entries(total).filter(
    ([, v]) => typeof v === "number" && v > 0,
  );
  if (!entries.length) return "";
  return entries
    .slice(0, 8)
    .map(([asset, v]) => `${asset}: ${v}`)
    .join("  ");
}

/** 敏感字段输入:密码框 + 显示 / 隐藏切换。 */
function SensitiveField({
  id,
  label,
  value,
  onChange,
  required,
  autoFocus,
}: {
  id: string;
  label: string;
  value: string;
  onChange: (v: string) => void;
  required?: boolean;
  autoFocus?: boolean;
}) {
  const t = useTranslations("apiKey");
  const [shown, setShown] = useState(false);
  const sensitive = !PLAIN_FIELDS.has(id);
  return (
    <div className="space-y-1.5">
      <Label htmlFor={id}>
        {label}
        {required && <span className="ml-0.5 text-danger">*</span>}
      </Label>
      <div className="relative">
        <Input
          id={id}
          type={sensitive && !shown ? "password" : "text"}
          autoComplete="off"
          placeholder={t("enterPlaceholder", { label })}
          value={value}
          autoFocus={autoFocus}
          onChange={(e) => onChange(e.target.value)}
          className={sensitive ? "pr-9" : undefined}
        />
        {sensitive && (
          <button
            type="button"
            onClick={() => setShown((v) => !v)}
            className="absolute inset-y-0 right-0 flex w-9 items-center justify-center text-muted-foreground hover:text-foreground"
            aria-label={shown ? t("hide") : t("show")}
            tabIndex={-1}
          >
            {shown ? (
              <EyeOff className="h-4 w-4" />
            ) : (
              <Eye className="h-4 w-4" />
            )}
          </button>
        )}
      </div>
    </div>
  );
}

export default function ApiKeysPage() {
  const t = useTranslations("apiKey");
  const [keys, setKeys] = useState<ApiKey[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);

  const [showForm, setShowForm] = useState(false);
  const [creating, setCreating] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);

  // 表单状态
  const [category, setCategory] = useState<Category>("exchange");
  const [provider, setProvider] = useState("okx");
  const [label, setLabel] = useState("");
  const [isTestnet, setIsTestnet] = useState(false);
  const [fieldValues, setFieldValues] = useState<Record<string, string>>({});
  const [permissions, setPermissions] = useState<Record<string, boolean>>({});
  const [config, setConfig] = useState<KeyFieldConfig | null>(null);

  // 验证状态
  const [verifying, setVerifying] = useState(false);
  const [verifyState, setVerifyState] = useState<"idle" | "success" | "fail">(
    "idle",
  );
  const [verifyResult, setVerifyResult] = useState<KeyVerifyResult | null>(
    null,
  );

  // 编辑模式(edit=替换保存,verify=重新验证)
  const [editingId, setEditingId] = useState<string | null>(null);
  const editingIdRef = useRef<string | null>(null);
  const [verifyMode, setVerifyMode] = useState(false);

  function setEditing(id: string | null) {
    editingIdRef.current = id;
    setEditingId(id);
  }

  const loadKeys = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await keysApi.list();
      setKeys(Array.isArray(data) ? data : []);
    } catch (err) {
      setError(err instanceof Error ? err.message : t("loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    loadKeys();
  }, [loadKeys]);

  // 按 category / provider 拉取字段配置并重置表单字段
  useEffect(() => {
    let cancelled = false;
    const apiCategory: "exchange" | "model" =
      category === "exchange" ? "exchange" : "model";
    setConfig(null);
    getKeyConfig(apiCategory, provider)
      .then((cfg) => {
        if (cancelled) return;
        setConfig(cfg);
        const fv: Record<string, string> = {};
        (cfg.fields || []).forEach((f) => {
          fv[f] = "";
        });
        setFieldValues(fv);
        setVerifyState("idle");
        setVerifyResult(null);
        // 编辑模式下保留行回填的权限,不覆盖
        if (!editingIdRef.current) {
          setPermissions(defaultPermissions(cfg.permissions));
        }
      })
      .catch((err) => {
        if (cancelled) return;
        setConfig(null);
        setFormError(
          err instanceof Error ? err.message : t("loadFieldsFailed"),
        );
      });
    return () => {
      cancelled = true;
    };
  }, [category, provider, t]);

  function setField(field: string, value: string) {
    setFieldValues((prev) => ({ ...prev, [field]: value }));
  }

  function togglePermission(name: string, checked: boolean) {
    setPermissions((prev) => ({ ...prev, [name]: checked }));
  }

  function openNew() {
    setEditing(null);
    setCategory("exchange");
    setProvider("okx");
    setLabel("");
    setIsTestnet(false);
    setVerifyMode(false);
    setVerifyState("idle");
    setVerifyResult(null);
    setFormError(null);
    setFieldValues({});
    setPermissions(defaultPermissions(config?.permissions));
    setShowForm(true);
  }

  function openEdit(k: ApiKey, mode: "edit" | "verify") {
    setEditing(k.id);
    setCategory("exchange");
    setProvider(k.exchange);
    setLabel(k.label);
    setIsTestnet(k.is_testnet);
    setPermissions({ ...k.permissions });
    setVerifyMode(mode === "verify");
    setVerifyState("idle");
    setVerifyResult(null);
    setFormError(null);
    setFieldValues({});
    setShowForm(true);
  }

  function closeForm() {
    setShowForm(false);
  }

  function onCategoryChange(cat: Category) {
    setCategory(cat);
    setProvider(PROVIDER_VALUES[cat][0]);
    setEditing(null);
    setLabel("");
    setIsTestnet(false);
    setVerifyMode(false);
    setVerifyState("idle");
    setVerifyResult(null);
    setFormError(null);
    setFieldValues({});
  }

  function onProviderChange(p: string) {
    setProvider(p);
    setVerifyState("idle");
    setVerifyResult(null);
    setFormError(null);
    setFieldValues({});
  }

  async function handleVerify() {
    if (category !== "exchange") return;
    setFormError(null);
    const key = fieldValues["key"]?.trim() || "";
    const secret = fieldValues["secret"]?.trim() || "";
    if (!key || !secret) {
      setFormError(t("needKeyAndSecret"));
      return;
    }
    setVerifying(true);
    setVerifyState("idle");
    setVerifyResult(null);
    try {
      const res = await verifyApiKey({
        exchange: provider,
        key,
        secret,
        passphrase: fieldValues["passphrase"]?.trim() || undefined,
        is_testnet: isTestnet,
      });
      setVerifyResult(res);
      setVerifyState(res.valid ? "success" : "fail");
    } catch (err) {
      setVerifyResult({
        valid: false,
        error: err instanceof Error ? err.message : t("verifyRequestFailed"),
      });
      setVerifyState("fail");
    } finally {
      setVerifying(false);
    }
  }

  async function handleSave(e: React.FormEvent) {
    e.preventDefault();
    setFormError(null);
    if (category !== "exchange") {
      setFormError(t("modelNotifyConfigHint"));
      return;
    }
    if (!label.trim()) {
      setFormError(t("needLabel"));
      return;
    }
    const required = config?.required || ["key", "secret"];
    for (const f of required) {
      if (!fieldValues[f]?.trim()) {
        setFormError(t("needField", { label: fieldLabel(f) }));
        return;
      }
    }
    setCreating(true);
    try {
      await keysApi.create({
        exchange: provider,
        label: label.trim(),
        key: fieldValues["key"]?.trim() || "",
        secret: fieldValues["secret"]?.trim() || "",
        passphrase: fieldValues["passphrase"]?.trim() || undefined,
        permissions: { ...permissions },
        is_testnet: isTestnet,
      });
      // 编辑模式:用新 Key 替换旧 Key(create 成功后再删除旧 Key)
      if (editingId) {
        try {
          await keysApi.remove(editingId);
        } catch {
          // 旧 Key 删除失败不阻塞,列表中会出现两条,用户可手动清理
        }
      }
      setShowForm(false);
      setEditing(null);
      await loadKeys();
    } catch (err) {
      setFormError(err instanceof Error ? err.message : t("saveFailed"));
    } finally {
      setCreating(false);
    }
  }

  async function handleDelete(id: string) {
    setDeletingId(id);
    try {
      await keysApi.remove(id);
      setKeys((prev) => prev.filter((k) => k.id !== id));
    } catch (err) {
      setError(err instanceof Error ? err.message : t("deleteFailed"));
    } finally {
      setDeletingId(null);
    }
  }

  const isExchange = category === "exchange";
  const applyUrl = config?.apply_url || "";
  const fields = config?.fields || [];
  const perms = config?.permissions || [];

  // 按 provider 分组交易所 Key
  const groupedExchangeKeys = useMemo(() => {
    const groups = new Map<string, ApiKey[]>();
    for (const k of keys) {
      const list = groups.get(k.exchange) ?? [];
      list.push(k);
      groups.set(k.exchange, list);
    }
    return Array.from(groups.entries()).sort((a, b) => a[0].localeCompare(b[0]));
  }, [keys]);

  // 表格列定义(依赖 t / deletingId,随渲染重建)
  const columns: ColumnDef<ApiKey>[] = [
    {
      key: "label",
      header: t("table.label"),
      render: (k) => (
        <span className="block max-w-[160px] truncate font-medium text-foreground">
          {k.label}
        </span>
      ),
    },
    {
      key: "network",
      header: t("table.network"),
      hideOnMobile: true,
      render: (k) => (
        <Badge variant={k.is_testnet ? "muted" : "success"} className="gap-1.5">
          <span
            className={
              k.is_testnet
                ? "status-dot bg-muted-foreground"
                : "status-dot status-dot-pulse bg-success"
            }
          />
          {k.is_testnet ? t("testnet") : t("live")}
        </Badge>
      ),
    },
    {
      key: "key",
      header: t("table.key"),
      render: (k) => (
        <code className="text-xs text-muted-foreground">{k.masked_key}</code>
      ),
    },
    {
      key: "permissions",
      header: t("table.permissions"),
      hideOnMobile: true,
      render: (k) => {
        const active = Object.entries(k.permissions || {}).filter(([, v]) => v);
        if (!active.length) {
          return <span className="text-xs text-muted-foreground">—</span>;
        }
        return (
          <div className="flex flex-wrap gap-1">
            {active.map(([p]) => (
              <Badge key={p} variant="muted" className="font-normal">
                {permissionLabel(p, t)}
              </Badge>
            ))}
          </div>
        );
      },
    },
    {
      key: "status",
      header: t("table.status"),
      hideOnMobile: true,
      render: () => (
        <Badge variant="muted" className="font-normal">
          {t("unverified")}
        </Badge>
      ),
    },
    {
      key: "createdAt",
      header: t("table.createdAt"),
      hideOnMobile: true,
      render: (k) => (
        <span className="text-xs text-muted-foreground">
          {formatRelativeTime(k.created_at)}
        </span>
      ),
    },
    {
      key: "actions",
      header: t("table.actions"),
      align: "right",
      render: (k) => (
        <RowActions
          k={k}
          deletingId={deletingId}
          onEdit={(row) => openEdit(row, "edit")}
          onVerify={(row) => openEdit(row, "verify")}
          onDelete={handleDelete}
        />
      ),
    },
  ];

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<KeyRound className="h-5 w-5" />}
      actions={
        <Button
          size="sm"
          onClick={() => (showForm ? closeForm() : openNew())}
          variant={showForm ? "outline" : "default"}
        >
          {showForm ? (
            <>
              <X className="h-4 w-4" />
              {t("cancel")}
            </>
          ) : (
            <>
              <Plus className="h-4 w-4" />
              {t("newKey")}
            </>
          )}
        </Button>
      }
    >
      <KpiStrip
        items={[
          { label: t("kpi.total"), value: keys.length },
          { label: t("kpi.live"), value: keys.filter((k) => !k.is_testnet).length },
          {
            label: t("kpi.testnet"),
            value: keys.filter((k) => k.is_testnet).length,
          },
          { label: t("kpi.providers"), value: groupedExchangeKeys.length },
        ]}
      />

      {/* 新建 / 编辑表单 */}
      {showForm && (
        <Section
          title={
            editingId
              ? verifyMode
                ? t("reverifyTitle")
                : t("editTitle")
              : t("newTitle")
          }
          icon={<KeyRound className="h-4 w-4" />}
        >
          <form
            onSubmit={handleSave}
            className="grid grid-cols-1 gap-3 lg:grid-cols-2"
          >
            {/* 申请 API Key 按钮 */}
            {applyUrl && (
              <div className="lg:col-span-2">
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => window.open(applyUrl, "_blank")}
                >
                  <ExternalLink className="h-4 w-4" />
                  {t("applyWithUrl")}
                </Button>
              </div>
            )}

            {/* 编辑 / 验证模式提示 */}
            {editingId && (
              <p className="lg:col-span-2 rounded-md border border-warning/30 bg-warning/10 px-3 py-2 text-xs text-warning">
                {verifyMode ? t("reverifyHint") : t("editHint")}
              </p>
            )}

            {/* 标签 */}
            <div className="space-y-1.5">
              <Label htmlFor="label">
                {t("labelField")}
                <span className="ml-0.5 text-danger">*</span>
              </Label>
              <Input
                id="label"
                placeholder={t("labelPlaceholder")}
                value={label}
                onChange={(e) => setLabel(e.target.value)}
              />
            </div>

            {/* 类别 */}
            <div className="space-y-1.5">
              <Label>{t("categoryField")}</Label>
              <Select
                value={category}
                onValueChange={(v) => onCategoryChange(v as Category)}
              >
                <SelectTrigger>
                  <SelectValue placeholder={t("selectCategory")} />
                </SelectTrigger>
                <SelectContent>
                  {CATEGORY_VALUES.map((c) => (
                    <SelectItem key={c} value={c}>
                      {t(`category.${c}` as never)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>

            {/* 供应方 */}
            <div className="space-y-1.5">
              <Label>
                {isExchange
                  ? t("providerExchange")
                  : category === "model"
                    ? t("providerModel")
                    : t("providerNotify")}
              </Label>
              <Select value={provider} onValueChange={onProviderChange}>
                <SelectTrigger>
                  <SelectValue placeholder={t("selectProvider")} />
                </SelectTrigger>
                <SelectContent>
                  {PROVIDER_VALUES[category].map((p) => (
                    <SelectItem key={p} value={p}>
                      {t(`provider.${p}` as never)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>

            {/* 模拟盘 / 实盘开关(仅交易所) */}
            {isExchange && (
              <div className="space-y-1.5">
                <Label>{t("networkType")}</Label>
                <div className="flex h-9 items-center gap-2">
                  <Switch
                    checked={isTestnet}
                    onCheckedChange={setIsTestnet}
                    aria-label={t("testnetSwitchAria")}
                  />
                  <span className="text-xs text-muted-foreground">
                    {isTestnet ? t("testnet") : t("live")}
                  </span>
                  <span className="ml-auto text-xs text-muted-foreground">
                    {t("testnetHint")}
                  </span>
                </div>
              </div>
            )}

            {/* 动态字段(按 provider 配置列表式渲染) */}
            {fields.map((f, idx) => (
              <SensitiveField
                key={f}
                id={f}
                label={fieldLabel(f)}
                value={fieldValues[f] ?? ""}
                onChange={(v) => setField(f, v)}
                required={(config?.required || []).includes(f)}
                autoFocus={idx === 0}
              />
            ))}

            {/* 权限勾选(仅交易所且 permissions 非空) */}
            {isExchange && perms.length > 0 && (
              <div className="space-y-1.5 lg:col-span-2">
                <Label>{t("permissionsField")}</Label>
                <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-4">
                  {perms.map((p) => (
                    <label
                      key={p}
                      className="flex h-9 items-center gap-2 rounded-md border border-input bg-background px-3 text-sm"
                    >
                      <Switch
                        checked={!!permissions[p]}
                        onCheckedChange={(v) => togglePermission(p, v)}
                        aria-label={permissionLabel(p, t)}
                      />
                      <span>{permissionLabel(p, t)}</span>
                    </label>
                  ))}
                </div>
              </div>
            )}

            {/* 模型 / 通知类提示 */}
            {!isExchange && (
              <p className="lg:col-span-2 rounded-md border border-info/30 bg-info/10 px-3 py-2 text-xs text-primary">
                {t("modelNotifyHint")}
              </p>
            )}

            {/* 表单错误 */}
            {formError && (
              <p className="lg:col-span-2 flex items-center gap-1.5 text-xs text-danger">
                <AlertCircle className="h-3.5 w-3.5" />
                {formError}
              </p>
            )}

            {/* 验证结果 */}
            {verifyState !== "idle" && verifyResult && (
              <div
                className={`lg:col-span-2 rounded-md border px-3 py-2 text-xs ${
                  verifyState === "success"
                    ? "border-success/30 bg-success/10 text-success"
                    : "border-danger/30 bg-danger/10 text-danger"
                }`}
              >
                {verifyState === "success" ? (
                  <div className="space-y-1">
                    <div className="flex items-center gap-1.5 font-medium">
                      <CheckCircle2 className="h-3.5 w-3.5" />
                      {t("keyValid")}
                    </div>
                    {verifyResult.permissions?.length ? (
                      <div>
                        {t("permissionsLabel")}
                        {verifyResult.permissions.map((p) => (
                          <Badge key={p} variant="success" className="ml-1">
                            {permissionLabel(p, t)}
                          </Badge>
                        ))}
                      </div>
                    ) : null}
                    {formatBalance(verifyResult.balance) && (
                      <div className="text-muted-foreground">
                        {t("balanceLabel", {
                          balance: formatBalance(verifyResult.balance),
                        })}
                      </div>
                    )}
                  </div>
                ) : (
                  <div className="flex items-start gap-1.5 font-medium">
                    <XCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                    <span>
                      {t("keyInvalid")}
                      {verifyResult.error || t("unknownError")}
                    </span>
                  </div>
                )}
              </div>
            )}

            {/* 操作按钮 */}
            <div className="lg:col-span-2 flex flex-wrap justify-end gap-2">
              <Button type="button" variant="outline" size="sm" onClick={closeForm}>
                {t("cancel")}
              </Button>
              {isExchange && (
                <Button
                  type="button"
                  variant="secondary"
                  size="sm"
                  onClick={handleVerify}
                  disabled={verifying}
                >
                  {verifying ? (
                    <>
                      <Loader2 className="h-4 w-4 animate-spin" />
                      {t("verifying")}
                    </>
                  ) : (
                    t("verify")
                  )}
                </Button>
              )}
              {isExchange && (
                <Button type="submit" size="sm" disabled={creating}>
                  {creating ? (
                    <>
                      <Loader2 className="h-4 w-4 animate-spin" />
                      {t("saving")}
                    </>
                  ) : editingId && !verifyMode ? (
                    t("saveReplace")
                  ) : (
                    t("save")
                  )}
                </Button>
              )}
            </div>

            {/* 未验证警告 */}
            {isExchange && verifyState !== "success" && (
              <p className="lg:col-span-2 -mt-2 text-right text-xs text-muted-foreground">
                {t("verifyFirstHint")}
              </p>
            )}
          </form>
        </Section>
      )}

      {/* 错误提示 */}
      {error && (
        <div className="mb-4 flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger">
          <AlertCircle className="h-4 w-4 shrink-0" />
          {error}
        </div>
      )}

      {/* Key 列表(按类别 Tab) */}
      <Tabs defaultValue="exchange">
        <TabsList className="grid w-full grid-cols-3">
          <TabsTrigger value="exchange">{t("tabExchange")}</TabsTrigger>
          <TabsTrigger value="model">{t("tabModel")}</TabsTrigger>
          <TabsTrigger value="notify">{t("tabNotify")}</TabsTrigger>
        </TabsList>

        {/* 交易所 Key — 按 provider 分组 */}
        <TabsContent value="exchange" className="space-y-4">
          <div className="flex items-center justify-between gap-2 rounded-md border border-info/30 bg-info/10 px-3 py-2 text-xs text-primary">
            <span>{t("exchangeBanner")}</span>
            <Badge variant="default" className="shrink-0 text-xs">
              {t("exchangeBannerBadge")}
            </Badge>
          </div>

          {!loading && groupedExchangeKeys.length === 0 ? (
            <Section padded={false}>
              <EmptyState
                icon={<KeyRound className="h-5 w-5" />}
                title={t("emptyExchange")}
                action={
                  <Button size="sm" onClick={openNew}>
                    <Plus className="h-4 w-4" />
                    {t("newKey")}
                  </Button>
                }
              />
            </Section>
          ) : (
            groupedExchangeKeys.map(([prov, groupKeys]) => (
              <Section
                key={prov}
                title={t(`provider.${prov}` as never)}
                subtitle={t("groupSubtitle", { count: groupKeys.length })}
                icon={<KeyRound className="h-4 w-4" />}
                padded={false}
              >
                <DataTable
                  columns={columns}
                  rows={groupKeys}
                  rowKey={(k) => k.id}
                  loading={loading}
                  emptyTitle={t("emptyExchange")}
                  stickyActions
                />
              </Section>
            ))
          )}
          {loading && groupedExchangeKeys.length === 0 && (
            <Section
              title={t("configuredExchangeKeys")}
              icon={<KeyRound className="h-4 w-4" />}
              padded={false}
            >
              <DataTable
                columns={columns}
                rows={[]}
                rowKey={(k) => k.id}
                loading
                emptyTitle={t("emptyExchange")}
              />
            </Section>
          )}
        </TabsContent>

        {/* 模型 Key(user_override:admin 默认 + 用户可覆盖;后端 /api/keys 暂不托管) */}
        <TabsContent value="model">
          <Section
            title={t("tabModel")}
            subtitle={t("modelTabSubtitle")}
            icon={<KeyRound className="h-4 w-4" />}
            actions={
              <Badge variant="warning" className="text-xs">
                {t("modelTabBadge")}
              </Badge>
            }
          >
            <p className="text-sm text-muted-foreground">{t("emptyModel")}</p>
          </Section>
        </TabsContent>

        {/* 通知 Key(system_default:管理员官方机器人 + 用户绑定 chat_id;见通知设置页) */}
        <TabsContent value="notify">
          <Section
            title={t("tabNotify")}
            subtitle={t("notifyTabSubtitle")}
            icon={<KeyRound className="h-4 w-4" />}
            actions={
              <Badge variant="info" className="text-xs">
                {t("notifyTabBadge")}
              </Badge>
            }
          >
            <p className="text-sm text-muted-foreground">{t("emptyNotify")}</p>
          </Section>
        </TabsContent>
      </Tabs>
    </PageShell>
  );
}

/** 行操作:编辑 / 重新验证 / 删除。 */
function RowActions({
  k,
  deletingId,
  onEdit,
  onVerify,
  onDelete,
}: {
  k: ApiKey;
  deletingId: string | null;
  onEdit: (k: ApiKey) => void;
  onVerify: (k: ApiKey) => void;
  onDelete: (id: string) => void;
}) {
  const t = useTranslations("apiKey");
  return (
    <div className="flex items-center justify-end gap-1">
      <Button
        variant="ghost"
        size="icon-sm"
        className="text-muted-foreground"
        onClick={() => onEdit(k)}
        aria-label={t("edit")}
        title={t("edit")}
      >
        <Pencil className="h-4 w-4" />
      </Button>
      <Button
        variant="ghost"
        size="icon-sm"
        className="text-muted-foreground"
        onClick={() => onVerify(k)}
        aria-label={t("reverify")}
        title={t("reverify")}
      >
        <RefreshCw className="h-4 w-4" />
      </Button>
      <Button
        variant="ghost"
        size="icon-sm"
        className="text-muted-foreground hover:text-danger"
        disabled={deletingId === k.id}
        onClick={() => onDelete(k.id)}
        aria-label={t("delete")}
        title={t("delete")}
      >
        {deletingId === k.id ? (
          <Loader2 className="h-4 w-4 animate-spin" />
        ) : (
          <Trash2 className="h-4 w-4" />
        )}
      </Button>
    </div>
  );
}
