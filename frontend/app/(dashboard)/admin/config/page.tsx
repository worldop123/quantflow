"use client";

import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useRouter, useSearchParams, usePathname } from "next/navigation";
import {
  SlidersHorizontal,
  Brain,
  Building,
  ShieldCheck,
  Bell,
  Settings,
  RefreshCw,
  Loader2,
  AlertCircle,
  Save,
  CheckCircle2,
  Send,
  Key,
  ChevronDown,
  ChevronRight,
  Pencil,
  Zap,
  Trash2,
  X,
  Activity,
  Download,
  FileText,
  ScanLine,
  AlertTriangle,
  MessageSquare,
  Upload,
  FileJson,
  GitCompareArrows,
  Plus,
  Minus,
  Edit3,
} from "lucide-react";

import { useTranslations } from "next-intl";

import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
} from "@/components/ui/tabs";
import {
  ConfirmDialog,
} from "@/components/ui/alert-dialog";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { PageShell } from "@/components/terminal/page-shell";
import { Section } from "@/components/terminal/section";
import {
  adminApi,
  telegramApi,
  type AdminRiskRule,
  type AdminRiskRuleUpdate,
  type AdminNotificationTemplate,
  type AdminNotificationTemplateUpdate,
  type AdminConfigResponse,
  type KeyCategory,
  type KeyEntry,
  type KeyScope,
  type KeyStoreResponse,
  type KeyTestResult,
  type KeyCategorySummary,
  type KeyHealthReport,
  type TelegramPollStatus,
  type ConfigExportBundle,
  type ConfigDiffResult,
  type ConfigDiffEntry,
  type ConfigImportResult,
} from "@/lib/api";
import { toast } from "@/components/ui/toast";
import { cn } from "@/lib/utils";
import {
  VisualConfigEditor,
  type ConfigFieldSchema,
} from "@/components/admin/visual-config-editor";

/* ----------------------- 配置 Schema 定义 -----------------------
 * 驱动 VisualConfigEditor 表单渲染,字段路径(dot-path)与后端
 * _default_models_config / _default_exchanges_config / _default_system_config 对齐。
 */

const MODELS_SCHEMA: ConfigFieldSchema[] = [
  {
    key: "default_model",
    label: "默认模型",
    description: "AI 决策的默认 LLM 模型 ID(V4 显式 ID;高频交易用 flash,高精度推理用 pro)",
    type: "enum",
    options: [
      "deepseek-v4-flash",
      "deepseek-v4-pro",
      "deepseek-chat",
      "deepseek-reasoner",
    ],
    optionLabels: {
      "deepseek-v4-flash": "DeepSeek V4 Flash(高频交易推荐)",
      "deepseek-v4-pro": "DeepSeek V4 Pro(高精度推理推荐)",
      "deepseek-chat": "DeepSeek Chat(legacy 别名,不推荐)",
      "deepseek-reasoner": "DeepSeek Reasoner(legacy 别名,不推荐)",
    },
    default: "deepseek-v4-flash",
    required: true,
    group: "基础",
  },
  {
    key: "temperature",
    label: "温度",
    description: "LLM 采样温度,0=确定,1=高随机;交易决策建议 0.1-0.3",
    type: "float",
    min: 0,
    max: 2,
    step: 0.1,
    default: 0.1,
    group: "基础",
  },
  {
    key: "agent_debate_rounds",
    label: "智能体辩论轮数",
    description: "多智能体辩论的轮数,0=禁用,越大决策越充分但 token 消耗越高",
    type: "int",
    min: 0,
    max: 10,
    default: 1,
    group: "基础",
  },
  // ---- DeepSeek 主模型 ----
  {
    key: "deepseek.api_key_configured",
    label: "API Key 已配置",
    description: "DeepSeek API Key 是否已配置(只读,在 API Key Tab 编辑)",
    type: "bool",
    readOnly: true,
    group: "DeepSeek 主模型",
  },
  {
    key: "deepseek.rpm",
    label: "RPM 限额",
    description: "每分钟最大请求数",
    type: "int",
    min: 1,
    default: 60,
    group: "DeepSeek 主模型",
  },
  {
    key: "deepseek.tpm",
    label: "TPM 限额",
    description: "每分钟最大 token 数",
    type: "int",
    min: 1,
    default: 100000,
    group: "DeepSeek 主模型",
  },
  {
    key: "deepseek.cache_enabled",
    label: "启用缓存",
    description: "启用 DeepSeek 上下文缓存(降低 token 消耗)",
    type: "bool",
    default: true,
    group: "DeepSeek 主模型",
  },
  // ---- 免费模型 ----
  {
    key: "free_models.agnes.enabled",
    label: "Agnes",
    description: "Agnes 免费模型",
    type: "bool",
    group: "免费模型路由",
  },
  {
    key: "free_models.agnes.model",
    label: "Agnes 模型 ID",
    type: "enum",
    options: ["agnes-chat", "agnes-chat-v2", "agnes-lite"],
    optionLabels: {
      "agnes-chat": "Agnes Chat(标准)",
      "agnes-chat-v2": "Agnes Chat V2(增强)",
      "agnes-lite": "Agnes Lite(轻量)",
    },
    default: "agnes-chat",
    group: "免费模型路由",
  },
  {
    key: "free_models.agnes.rpm",
    label: "Agnes RPM",
    type: "int",
    min: 1,
    default: 30,
    group: "免费模型路由",
  },
  {
    key: "free_models.mimo.enabled",
    label: "MiMo",
    description: "小米 MiMo 免费模型",
    type: "bool",
    group: "免费模型路由",
  },
  {
    key: "free_models.mimo.model",
    label: "MiMo 模型 ID",
    type: "enum",
    options: ["mimo-v2.5", "mimo-v2.5-lite", "mimo-coder"],
    optionLabels: {
      "mimo-v2.5": "MiMo v2.5(标准)",
      "mimo-v2.5-lite": "MiMo v2.5 Lite(轻量)",
      "mimo-coder": "MiMo Coder(代码场景)",
    },
    default: "mimo-v2.5",
    group: "免费模型路由",
  },
  {
    key: "free_models.mimo.rpm",
    label: "MiMo RPM",
    type: "int",
    min: 1,
    default: 30,
    group: "免费模型路由",
  },
  {
    key: "free_models.siliconflow.enabled",
    label: "SiliconFlow",
    description: "SiliconFlow 免费模型",
    type: "bool",
    group: "免费模型路由",
  },
  {
    key: "free_models.siliconflow.model",
    label: "SiliconFlow 模型 ID",
    type: "enum",
    options: [
      "Qwen/Qwen2.5-7B-Instruct",
      "Qwen/Qwen2.5-14B-Instruct",
      "Qwen/Qwen2.5-Coder-7B-Instruct",
      "THUDM/glm-4-9b-chat",
      "01-ai/Yi-1.5-9B-Chat-16K",
    ],
    optionLabels: {
      "Qwen/Qwen2.5-7B-Instruct": "Qwen2.5 7B(通用推荐)",
      "Qwen/Qwen2.5-14B-Instruct": "Qwen2.5 14B(更强推理)",
      "Qwen/Qwen2.5-Coder-7B-Instruct": "Qwen2.5 Coder 7B(代码场景)",
      "THUDM/glm-4-9b-chat": "GLM-4 9B Chat",
      "01-ai/Yi-1.5-9B-Chat-16K": "Yi-1.5 9B Chat 16K(长上下文)",
    },
    default: "Qwen/Qwen2.5-7B-Instruct",
    group: "免费模型路由",
  },
  {
    key: "free_models.siliconflow.rpm",
    label: "SiliconFlow RPM",
    type: "int",
    min: 1,
    default: 30,
    group: "免费模型路由",
  },
  {
    key: "free_models.kimi.enabled",
    label: "Kimi",
    description: "Moonshot Kimi 免费模型",
    type: "bool",
    group: "免费模型路由",
  },
  {
    key: "free_models.kimi.model",
    label: "Kimi 模型 ID",
    type: "enum",
    options: ["moonshot-v1-8k", "moonshot-v1-32k", "moonshot-v1-128k"],
    optionLabels: {
      "moonshot-v1-8k": "Moonshot v1 8K(短上下文,快)",
      "moonshot-v1-32k": "Moonshot v1 32K(中等上下文)",
      "moonshot-v1-128k": "Moonshot v1 128K(长上下文)",
    },
    default: "moonshot-v1-8k",
    group: "免费模型路由",
  },
  {
    key: "free_models.kimi.rpm",
    label: "Kimi RPM",
    type: "int",
    min: 1,
    default: 30,
    group: "免费模型路由",
  },
  // ---- 语义缓存 ----
  {
    key: "semantic_cache.enabled",
    label: "启用语义缓存",
    description: "对相似请求复用历史响应,降低 LLM 调用",
    type: "bool",
    default: true,
    group: "语义缓存",
  },
  {
    key: "semantic_cache.ttl_sec",
    label: "缓存 TTL(秒)",
    description: "缓存条目存活时长",
    type: "int",
    min: 1,
    default: 3600,
    group: "语义缓存",
  },
];

const EXCHANGES_SCHEMA: ConfigFieldSchema[] = [
  {
    key: "supported",
    label: "支持的交易所",
    description: "逗号分隔的交易所 ID 列表",
    type: "list_str",
    placeholder: "binance, okx, bybit, gate, bitget, deribit",
    group: "通用",
  },
  {
    key: "testnet_supported",
    label: "支持测试网的交易所",
    description: "逗号分隔;这些交易所可使用 testnet 模式",
    type: "list_str",
    placeholder: "binance, okx, bybit, gate",
    group: "通用",
  },
  {
    key: "default_exchange",
    label: "默认交易所",
    description: "新建交易员时的默认交易所",
    type: "enum",
    options: ["binance", "okx", "bybit", "gate", "bitget", "deribit"],
    default: "binance",
    group: "通用",
  },
  {
    key: "connection_timeout_sec",
    label: "连接超时(秒)",
    description: "交易所 API 连接超时",
    type: "int",
    min: 1,
    max: 120,
    default: 10,
    group: "通用",
  },
  {
    key: "rate_limit_enabled",
    label: "启用限流",
    description: "对交易所 API 请求启用限流(防止触发交易所封禁)",
    type: "bool",
    default: true,
    group: "通用",
  },
];

const SYSTEM_SCHEMA: ConfigFieldSchema[] = [
  {
    key: "app_env",
    label: "运行环境",
    description: "development / staging / production",
    type: "enum",
    options: ["development", "staging", "production"],
    group: "应用",
  },
  {
    key: "app_debug",
    label: "调试模式",
    description: "开启后输出详细日志(生产环境建议关闭)",
    type: "bool",
    default: false,
    group: "应用",
  },
  {
    key: "rate_limit_max_requests",
    label: "限流最大请求数",
    description: "限流窗口内允许的最大请求数",
    type: "int",
    min: 1,
    default: 1000,
    group: "限流",
  },
  {
    key: "rate_limit_window_seconds",
    label: "限流窗口(秒)",
    description: "限流统计的时间窗口",
    type: "int",
    min: 1,
    default: 60,
    group: "限流",
  },
  {
    key: "market_data_bus",
    label: "行情总线类型",
    description: "行情数据总线实现(in_memory / redis / kafka)",
    type: "enum",
    options: ["in_memory", "redis", "kafka"],
    group: "行情",
  },
  {
    key: "market_data_stale_threshold_sec",
    label: "行情过期阈值(秒)",
    description: "超过此阈值的行情数据视为过期",
    type: "int",
    min: 1,
    default: 30,
    group: "行情",
  },
  {
    key: "access_token_expire_minutes",
    label: "Token 过期(分钟)",
    description: "Access Token 的有效时长",
    type: "int",
    min: 1,
    default: 1440,
    group: "认证",
  },
  // QF-P2-5b(solo-018):登录/注册验证码开关
  {
    key: "login_captcha_enabled",
    label: "登录图形验证码",
    description: "启用后登录页需要图形/算术验证码(防暴力破解)",
    type: "bool",
    default: true,
    group: "认证",
  },
  {
    key: "captcha_type",
    label: "验证码类型",
    description: "arithmetic=算术题(推荐),image=字符图形",
    type: "enum",
    options: ["arithmetic", "image"],
    default: "arithmetic",
    group: "认证",
  },
  {
    key: "captcha_ttl_seconds",
    label: "验证码有效期(秒)",
    description: "图形验证码过期时间(默认 300 秒)",
    type: "int",
    min: 30,
    default: 300,
    group: "认证",
  },
  {
    key: "register_email_verification_enabled",
    label: "注册邮箱验证",
    description: "启用后注册需填写邮箱验证码(防垃圾注册)",
    type: "bool",
    default: true,
    group: "认证",
  },
];

/* ----------------------- 风控规则编辑器 ----------------------- */

function RiskRulesTab() {
  const [rules, setRules] = useState<AdminRiskRule[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);
  const [savingId, setSavingId] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await adminApi.getRiskRules();
      setRules(res.items);
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载风控规则失败");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  /** 更新单条规则。 */
  async function handleSaveRule(rule: AdminRiskRule) {
    setSavingId(rule.id);
    setError(null);
    setSuccess(null);
    try {
      const payload: AdminRiskRuleUpdate = {
        label: rule.label,
        description: rule.description,
        value: rule.value,
        unit: rule.unit,
        is_active: rule.is_active,
      };
      await adminApi.updateRiskRule(rule.id, payload);
      setSuccess(`规则「${rule.label}」已保存`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存失败");
    } finally {
      setSavingId(null);
    }
  }

  /** 修改规则字段。 */
  function updateRule(id: string, field: keyof AdminRiskRule, value: unknown) {
    setRules((prev) =>
      prev.map((r) => (r.id === id ? { ...r, [field]: value } : r)),
    );
  }

  return (
    <Section
      title={`全局风控规则(${rules.length})`}
      subtitle="全局默认风控规则,各租户可在此基础上覆盖"
      icon={<ShieldCheck className="h-4 w-4" />}
      padded={false}
      actions={
        <Button variant="outline" size="sm" onClick={load} disabled={loading} className="shrink-0">
          <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} />
          刷新
        </Button>
      }
    >
      {error || success ? (
        <div className="space-y-2 px-3.5 pt-3 sm:px-4">
          {error && (
            <div className="flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-2.5 py-1.5 text-xs text-danger">
              <AlertCircle className="h-3.5 w-3.5 shrink-0" />
              {error}
            </div>
          )}
          {success && (
            <div className="flex items-center gap-2 rounded-md border border-success/30 bg-success/10 px-2.5 py-1.5 text-xs text-success">
              <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />
              {success}
            </div>
          )}
        </div>
      ) : null}
      <div>
        {/* 移动端:卡片堆叠布局(每条规则一张卡片,触控友好) */}
        <div className="space-y-2 p-3 sm:hidden">
          {loading ? (
            <div className="flex h-24 items-center justify-center text-muted-foreground">
              <Loader2 className="h-4 w-4 animate-spin" />
            </div>
          ) : rules.length === 0 ? (
            <div className="flex h-24 items-center justify-center text-sm text-muted-foreground">
              暂无风控规则
            </div>
          ) : (
            rules.map((r) => (
              <div
                key={r.id}
                className="space-y-2 rounded-md border border-border bg-background/40 p-3"
              >
                <div className="flex items-center justify-between gap-2">
                  <code className="truncate font-mono text-[11px] text-muted-foreground">
                    {r.key}
                  </code>
                  <Switch
                    checked={r.is_active}
                    onCheckedChange={(checked) =>
                      updateRule(r.id, "is_active", checked)
                    }
                    aria-label="启用"
                  />
                </div>
                <Input
                  className="h-8 text-xs"
                  value={r.label}
                  onChange={(e) => updateRule(r.id, "label", e.target.value)}
                  placeholder="规则名"
                />
                <Input
                  className="h-8 text-xs"
                  value={r.description}
                  onChange={(e) =>
                    updateRule(r.id, "description", e.target.value)
                  }
                  placeholder="描述"
                />
                <div className="grid grid-cols-[1fr_80px] gap-2">
                  <Input
                    className="h-8 font-mono text-xs"
                    value={String(r.value)}
                    onChange={(e) =>
                      updateRule(r.id, "value", e.target.value)
                    }
                    placeholder="值"
                  />
                  <Input
                    className="h-8 text-xs"
                    value={r.unit}
                    onChange={(e) => updateRule(r.id, "unit", e.target.value)}
                    placeholder="单位"
                  />
                </div>
                <Button
                  size="sm"
                  variant="outline"
                  className="h-7 w-full gap-1"
                  onClick={() => handleSaveRule(r)}
                  disabled={savingId === r.id}
                >
                  {savingId === r.id ? (
                    <Loader2 className="h-3 w-3 animate-spin" />
                  ) : (
                    <Save className="h-3 w-3" />
                  )}
                  保存
                </Button>
              </div>
            ))
          )}
        </div>

        {/* 桌面端:表格布局(sm 及以上) */}
        <div className="hidden sm:block">
          <Table>
            <TableHeader>
              <TableRow className="hover:bg-transparent">
                <TableHead className="w-32">规则</TableHead>
                <TableHead>描述</TableHead>
                <TableHead className="w-32">值</TableHead>
                <TableHead className="w-16">单位</TableHead>
                <TableHead className="w-16">启用</TableHead>
                <TableHead className="w-20" />
              </TableRow>
            </TableHeader>
            <TableBody>
              {loading ? (
                <TableRow>
                  <TableCell colSpan={6} className="h-24 text-center text-muted-foreground">
                    <Loader2 className="mx-auto h-4 w-4 animate-spin" />
                  </TableCell>
                </TableRow>
              ) : rules.length === 0 ? (
                <TableRow>
                  <TableCell colSpan={6} className="h-24 text-center text-muted-foreground">
                    暂无风控规则
                  </TableCell>
                </TableRow>
              ) : (
                rules.map((r) => (
                  <TableRow key={r.id}>
                    <TableCell>
                      <Input
                        className="h-8 text-xs"
                        value={r.label}
                        onChange={(e) => updateRule(r.id, "label", e.target.value)}
                      />
                      <div className="mt-0.5 font-mono text-[11px] text-muted-foreground">
                        {r.key}
                      </div>
                    </TableCell>
                    <TableCell>
                      <Input
                        className="h-8 text-xs"
                        value={r.description}
                        onChange={(e) =>
                          updateRule(r.id, "description", e.target.value)
                        }
                      />
                    </TableCell>
                    <TableCell>
                      <Input
                        className="h-8 font-mono text-xs"
                        value={String(r.value)}
                        onChange={(e) =>
                          updateRule(r.id, "value", e.target.value)
                        }
                      />
                    </TableCell>
                    <TableCell>
                      <Input
                        className="h-8 text-xs"
                        value={r.unit}
                        onChange={(e) => updateRule(r.id, "unit", e.target.value)}
                      />
                    </TableCell>
                    <TableCell>
                      <Switch
                        checked={r.is_active}
                        onCheckedChange={(checked) =>
                          updateRule(r.id, "is_active", checked)
                        }
                      />
                    </TableCell>
                    <TableCell>
                      <Button
                        size="sm"
                        variant="outline"
                        className="h-7"
                        onClick={() => handleSaveRule(r)}
                        disabled={savingId === r.id}
                      >
                        {savingId === r.id ? (
                          <Loader2 className="h-3 w-3 animate-spin" />
                        ) : (
                          <Save className="h-3 w-3" />
                        )}
                      </Button>
                    </TableCell>
                  </TableRow>
                ))
              )}
            </TableBody>
          </Table>
        </div>
      </div>
    </Section>
  );
}

/* ----------------------- 通知模板编辑器 ----------------------- */

function NotificationTemplatesTab() {
  const [templates, setTemplates] = useState<AdminNotificationTemplate[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);
  const [savingId, setSavingId] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await adminApi.getNotificationTemplates();
      setTemplates(res.items);
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载通知模板失败");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  async function handleSaveTemplate(tpl: AdminNotificationTemplate) {
    setSavingId(tpl.id);
    setError(null);
    setSuccess(null);
    try {
      const payload: AdminNotificationTemplateUpdate = {
        title_zh: tpl.title_zh,
        body_zh: tpl.body_zh,
        title_en: tpl.title_en,
        body_en: tpl.body_en,
      };
      await adminApi.updateNotificationTemplate(tpl.id, payload);
      setSuccess(`模板「${tpl.event_type}」已保存`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存失败");
    } finally {
      setSavingId(null);
    }
  }

  function updateTemplate(
    id: string,
    field: keyof AdminNotificationTemplate,
    value: string,
  ) {
    setTemplates((prev) =>
      prev.map((t) => (t.id === id ? { ...t, [field]: value } : t)),
    );
  }

  return (
    <Section
      title={`通知模板(${templates.length})`}
      subtitle="中英文双语通知模板编辑(交易 / 风控 / 幽灵持仓 / 异常 / 系统)"
      icon={<Bell className="h-4 w-4" />}
      actions={
        <Button variant="outline" size="sm" onClick={load} disabled={loading} className="shrink-0">
          <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} />
          刷新
        </Button>
      }
    >
      {error && (
        <div className="mb-3 flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-2.5 py-1.5 text-xs text-danger">
          <AlertCircle className="h-3.5 w-3.5 shrink-0" />
          {error}
        </div>
      )}
      {success && (
        <div className="mb-3 flex items-center gap-2 rounded-md border border-success/30 bg-success/10 px-2.5 py-1.5 text-xs text-success">
          <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />
          {success}
        </div>
      )}
      <div className="space-y-3">
        {loading ? (
          <div className="flex h-24 items-center justify-center text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" />
          </div>
        ) : templates.length === 0 ? (
          <div className="flex h-24 items-center justify-center text-sm text-muted-foreground">
            暂无通知模板
          </div>
        ) : (
          templates.map((tpl) => (
            <div
              key={tpl.id}
              className="rounded-md border border-border bg-background/40 p-3"
            >
              <div className="mb-2 flex items-center justify-between">
                <Badge variant="info" className="font-mono text-[11px]">
                  {tpl.event_type}
                </Badge>
                <Button
                  size="sm"
                  variant="outline"
                  className="h-7"
                  onClick={() => handleSaveTemplate(tpl)}
                  disabled={savingId === tpl.id}
                >
                  {savingId === tpl.id ? (
                    <Loader2 className="h-3 w-3 animate-spin" />
                  ) : (
                    <Save className="h-3 w-3" />
                  )}
                  保存
                </Button>
              </div>
              <div className="grid grid-cols-1 gap-2 lg:grid-cols-2">
                <div className="space-y-1">
                  <Label className="text-[11px] text-muted-foreground">
                    中文标题
                  </Label>
                  <Input
                    className="h-8 text-xs"
                    value={tpl.title_zh}
                    onChange={(e) =>
                      updateTemplate(tpl.id, "title_zh", e.target.value)
                    }
                  />
                </div>
                <div className="space-y-1">
                  <Label className="text-[11px] text-muted-foreground">
                    英文标题
                  </Label>
                  <Input
                    className="h-8 text-xs"
                    value={tpl.title_en}
                    onChange={(e) =>
                      updateTemplate(tpl.id, "title_en", e.target.value)
                    }
                  />
                </div>
                <div className="space-y-1">
                  <Label className="text-[11px] text-muted-foreground">
                    中文正文
                  </Label>
                  <textarea
                    className="h-20 w-full resize-y rounded-md border border-border bg-background/40 p-2 font-mono text-[11px] text-foreground focus:outline-none focus:ring-1 focus:ring-ring"
                    value={tpl.body_zh}
                    onChange={(e) =>
                      updateTemplate(tpl.id, "body_zh", e.target.value)
                    }
                  />
                </div>
                <div className="space-y-1">
                  <Label className="text-[11px] text-muted-foreground">
                    英文正文
                  </Label>
                  <textarea
                    className="h-20 w-full resize-y rounded-md border border-border bg-background/40 p-2 font-mono text-[11px] text-foreground focus:outline-none focus:ring-1 focus:ring-ring"
                    value={tpl.body_en}
                    onChange={(e) =>
                      updateTemplate(tpl.id, "body_en", e.target.value)
                    }
                  />
                </div>
              </div>
            </div>
          ))
        )}
      </div>
    </Section>
  );
}

/* ----------------------- Key 管理 ----------------------- */

/** Key 大类展示元数据(标签 / 图标 / 描述)。 */
const KEY_CATEGORY_META: Record<
  KeyCategory,
  { label: string; description: string }
> = {
  exchange: {
    label: "交易所凭证",
    description: "OKX / Binance / Bybit 等,租户级,模拟盘与实盘分离",
  },
  cn_model: {
    label: "中国版模型",
    description: "DeepSeek / Qwen / 智谱 / 腾讯 / 百度 / Kimi / MiniMax / SiliconFlow / Agnes / Mimo",
  },
  global_model: {
    label: "国际版模型",
    description: "OpenAI / Claude / Gemini / Cohere / Together AI / NVIDIA NIM",
  },
  aggregator: {
    label: "聚合器",
    description: "OpenRouter / SiliconFlow 国际版等 LLM 聚合端点",
  },
  local_model: {
    label: "本地模型",
    description: "Ollama / vLLM 等本地部署模型",
  },
  crypto_data: {
    label: "加密数据源",
    description: "CoinGecko / CMC / Coinglass / Etherscan / Solscan / OKLink / Dune",
  },
  stock_data: {
    label: "股票/宏观数据源",
    description: "Alpha Vantage / Finnhub / Polygon / Twelve Data / FRED / Alpaca",
  },
  notifier: {
    label: "通知渠道",
    description: "SMTP / 飞书 Webhook / 飞书自建应用 / Telegram Bot",
  },
  oauth: {
    label: "第三方登录",
    description: "Google / GitHub / 微信 / QQ / Apple / 飞书 / 钉钉 OAuth 凭证(管理员可配置)",
  },
};

/** Key 分类显示顺序(与 KeyCategory 枚举一致)。 */
const KEY_CATEGORY_ORDER: KeyCategory[] = [
  "exchange",
  "cn_model",
  "global_model",
  "aggregator",
  "local_model",
  "crypto_data",
  "stock_data",
  "notifier",
  "oauth",
];

/**
 * Key 配置层级元数据(solo-003 S-1)。
 *
 * scope 由后端 KeyStore 按 KeyCategory 自动推断(backend/admin/key_store.py:_scope_for_category),
 * 前端只读展示,不可在 UI 编辑(改 scope 等于改业务模型,需后端配合)。
 *
 * 展示规则:
 * - system_default:admin 配置一次全局共享,用户无需配置(公共数据/免费模型/OAuth/SMTP/官方机器人)
 * - user_override:admin 配默认,用户可自配覆盖(模型 Key,quota 限制需用户自己扩展)
 * - user_only:用户必须自配(交易所签名 Key,每个用户用自己的交易账户)
 */
const KEY_SCOPE_META: Record<
  KeyScope,
  { label: string; description: string; variant: "info" | "warning" | "default" }
> = {
  system_default: {
    label: "系统默认",
    description: "管理员配置一次,所有用户共享。用户端不显示此 Key,无需自行配置。",
    variant: "info",
  },
  user_override: {
    label: "可覆盖",
    description:
      "管理员配置默认值,用户可在「我的 API Key」页自配覆盖(用自己的 quota 或专属 Key)。",
    variant: "warning",
  },
  user_only: {
    label: "用户必填",
    description: "用户必须自行配置(每个用户用自己的交易账户 / 私人凭证)。",
    variant: "default",
  },
};

/** Key 配置层级徽章(solo-003 S-1)。从 entry.scope 渲染,无 scope 时回退按 category 推断。 */
function ScopeBadge({ entry }: { entry: KeyEntry }) {
  const scope: KeyScope = entry.scope ?? scopeFromCategory(entry.category);
  const meta = KEY_SCOPE_META[scope];
  return (
    <Badge
      variant={meta.variant}
      className="shrink-0 text-[11px]"
      title={meta.description}
    >
      {meta.label}
    </Badge>
  );
}

/**
 * 按 KeyCategory 推断 scope(与后端 _scope_for_category 镜像)。
 *
 * 后端未返回 scope 字段时的兜底;正常情况下后端 KeyStore.__post_init__ 已写入。
 */
function scopeFromCategory(category: KeyCategory): KeyScope {
  if (category === "exchange") return "user_only";
  if (category === "cn_model" || category === "global_model") return "user_override";
  return "system_default";
}

/** 健康度统计小条(红/黄/绿三色)。 */
function HealthBadge({ summary }: { summary: KeyCategorySummary }) {
  const ok = summary.ok;
  const fail = summary.fail + summary.missing;
  const pending = summary.untested;
  if (ok > 0 && fail === 0) {
    return (
      <Badge variant="success" className="gap-1 text-[11px]">
        <CheckCircle2 className="h-3 w-3" />
        健康({ok})
      </Badge>
    );
  }
  if (fail > 0) {
    return (
      <Badge variant="danger" className="gap-1 text-[11px]">
        <AlertCircle className="h-3 w-3" />
        异常({fail})
      </Badge>
    );
  }
  return (
    <Badge variant="muted" className="gap-1 text-[11px]">
      <Activity className="h-3 w-3" />
      待测({pending})
    </Badge>
  );
}

/** Provider 中文标签映射(显示用)。 */
const PROVIDER_LABEL: Record<string, string> = {
  // 交易所
  okx_demo: "OKX 模拟盘",
  okx_live: "OKX 实盘",
  binance_testnet: "币安测试网",
  binance_live: "币安实盘",
  bybit_testnet: "Bybit 测试网",
  bybit_live: "Bybit 实盘",
  okx: "OKX", binance: "币安", bybit: "Bybit", gate: "Gate", bitget: "Bitget", deribit: "Deribit",
  // 中国版模型
  deepseek: "DeepSeek", qwen: "通义千问 (阿里云百炼)", zhipu: "智谱 GLM",
  tencent_hunyuan: "腾讯混元", baidu_qianfan: "百度千帆", kimi: "Kimi (月之暗面)",
  minimax: "MiniMax", siliconflow: "SiliconFlow", agnes: "Agnes", mimo: "小米 MiMo",
  // 国际版模型
  openai: "OpenAI", claude: "Anthropic Claude", gemini: "Google Gemini",
  cohere: "Cohere", together_ai: "Together AI", nvidia_nim: "NVIDIA NIM",
  groq: "Groq", cerebras: "Cerebras", sambanova: "SambaNova",
  mistral: "Mistral", llm7: "LLM7", cloudflare_ai: "Cloudflare AI",
  custom_llm: "自定义模型端点",
  // 聚合器
  omniroute: "OmniRoute 聚合网关",
  // 本地模型
  ollama: "Ollama 本地模型",
  // 加密数据源
  coingecko: "CoinGecko", coinmarketcap: "CoinMarketCap", coinglass: "Coinglass",
  etherscan: "Etherscan", solscan: "Solscan", oklink: "OKLink", dune: "Dune Analytics",
  // 股票/宏观数据源
  alpha_vantage: "Alpha Vantage", finnhub: "Finnhub", polygon: "Polygon.io",
  twelve_data: "Twelve Data", fred: "FRED (美联储)", alpaca: "Alpaca (模拟)",
  // 通知渠道
  smtp: "SMTP 邮件", feishu_webhook: "飞书 Webhook 机器人",
  feishu_app: "飞书自建应用", telegram: "Telegram Bot",
  // OAuth 第三方登录
  google_oauth: "Google 登录", github_oauth: "GitHub 登录",
  wechat_oauth: "微信登录", qq_oauth: "QQ 登录", apple_oauth: "Apple 登录",
  // QF-P2-5c(solo-018 S-4):飞书 + 钉钉(国内 provider)
  feishu_oauth: "飞书登录", dingtalk_oauth: "钉钉登录",
};

/** Field 中文标签映射(显示用)。 */
const FIELD_LABEL: Record<string, string> = {
  api_key: "API Key",
  api_secret: "API Secret",
  secret: "Secret",
  secret_id: "Secret ID",
  secret_key: "Secret Key",
  passphrase: "Passphrase",
  key: "API Key",
  base_url: "接口地址 (Base URL)",
  app_id: "App ID",
  app_secret: "App Secret",
  // QF-P2-5c(solo-018 S-4):钉钉用 app_key/app_secret 命名(开发者后台术语)
  app_key: "App Key",
  encrypt_key: "Encrypt Key (加密密钥)",
  verification_token: "Verification Token (验证令牌)",
  webhook_url: "Webhook URL",
  bot_token: "Bot Token",
  user_id: "User ID (用户 ID)",
  group_id: "Group ID (群组 ID)",
  host: "SMTP 服务器",
  port: "端口",
  user: "邮箱账号",
  password: "密码 / 授权码",
  from_name: "发信昵称",
  use_ssl: "启用 SSL",
  project_id: "项目 ID (Project ID)",
  default_model: "默认模型",
  model: "模型 ID",
  name: "名称",
  interface: "接口类型",
  client_id: "Client ID",
  client_secret: "Client Secret",
  redirect_uri: "回调地址 (Redirect URI)",
  key_id: "Key ID",
  team_id: "Team ID",
};

/** 获取 provider 中文标签(兜底用原 provider 名)。 */
function getProviderLabel(provider: string): string {
  return PROVIDER_LABEL[provider] ?? provider;
}

/** 获取 field 中文标签(兜底用原 field 名)。 */
function getFieldLabel(field: string): string {
  return FIELD_LABEL[field] ?? field;
}

/** 判断字段是否为敏感字段(用于决定显示密码框还是普通输入框)。 */
function isSensitiveField(field: string): boolean {
  return [
    "api_key", "api_secret", "secret", "secret_key", "passphrase",
    "app_secret", "encrypt_key", "verification_token", "bot_token",
    "password", "client_secret", "key_id",
  ].includes(field);
}

/** 判断字段是否为布尔类型(如 use_ssl)。 */
function isBoolField(field: string): boolean {
  return ["use_ssl"].includes(field);
}

/** 按字段名优先级排序(主 key 在前,辅助字段在后)。 */
const FIELD_PRIORITY = [
  "api_key", "key", "app_id", "bot_token", "webhook_url",
  "api_secret", "secret", "secret_id", "app_secret", "passphrase",
  "base_url", "host", "port", "user", "password",
  "default_model", "model", "name", "interface",
  "project_id", "group_id", "user_id",
  "from_name", "use_ssl", "encrypt_key", "verification_token",
  "client_id", "client_secret", "redirect_uri", "key_id", "team_id",
];
function fieldSortIndex(field: string): number {
  const idx = FIELD_PRIORITY.indexOf(field);
  return idx === -1 ? 100 : idx;
}

/** Provider 卡片:把同一 provider 的所有字段聚合为一张卡片,所有字段一起显示与编辑。 */
function ProviderCard({
  provider,
  entries,
  onTest,
  onToggle,
  onEdit,
  onDelete,
  testResults,
  testingKeys,
  editingProvider,
  setEditingProvider,
}: {
  provider: string;
  entries: KeyEntry[];
  onTest: (entry: KeyEntry) => void;
  onToggle: (entry: KeyEntry, enabled: boolean) => void;
  onEdit: (entry: KeyEntry, value: string) => void;
  onDelete: (entry: KeyEntry) => void;
  testResults: Record<string, KeyTestResult>;
  testingKeys: Set<string>;
  editingProvider: string | null;
  setEditingProvider: (p: string | null) => void;
}) {
  // 按字段优先级排序
  const sortedEntries = [...entries].sort(
    (a, b) => fieldSortIndex(a.field_name) - fieldSortIndex(b.field_name),
  );

  // 每个 field 的本地编辑状态(进入编辑模式时初始化)
  const [editValues, setEditValues] = useState<Record<string, string>>({});
  const [savingField, setSavingField] = useState<string | null>(null);
  const providerLabel = getProviderLabel(provider);
  const isEditing = editingProvider === provider;

  // 所有字段都启用 → provider 整体启用;只要有一个 enabled 即视为该 provider 已启用
  const anyEnabled = sortedEntries.some((e) => e.enabled);
  const allConfigured = sortedEntries.every(
    (e) => e.masked_value && e.masked_value !== "(未配置)",
  );
  const anyMissing = sortedEntries.some((e) => e.test_status === "missing");

  // 进入编辑模式时,用占位值初始化所有字段
  useEffect(() => {
    if (isEditing) {
      const init: Record<string, string> = {};
      for (const e of sortedEntries) {
        init[e.field_name] = "";
      }
      setEditValues(init);
    }
  }, [isEditing, provider]);

  // 保存单个字段
  async function handleSaveField(entry: KeyEntry) {
    const newVal = editValues[entry.field_name] ?? "";
    if (!newVal || newVal === "***") {
      // 未改动,跳过
      return;
    }
    setSavingField(entry.field_name);
    try {
      await onEdit(entry, newVal);
      // 保存成功后清空该字段编辑值
      setEditValues((prev) => ({ ...prev, [entry.field_name]: "" }));
    } finally {
      setSavingField(null);
    }
  }

  // 保存所有已修改的字段
  async function handleSaveAll() {
    setSavingField("__all__");
    try {
      for (const entry of sortedEntries) {
        const newVal = editValues[entry.field_name] ?? "";
        if (newVal && newVal !== "***") {
          await onEdit(entry, newVal);
        }
      }
      setEditingProvider(null);
    } finally {
      setSavingField(null);
    }
  }

  // 批量切换启用状态
  async function handleToggleAll(enabled: boolean) {
    for (const entry of sortedEntries) {
      if (entry.enabled !== enabled) {
        await onToggle(entry, enabled);
      }
    }
  }

  // 整组测试连接:遍历该 provider 所有已启用字段并行测试
  // S-3 UX 修复:从"每行一个测试按钮"改为"整组一个测试连接按钮"
  function handleTestProvider() {
    for (const entry of sortedEntries) {
      if (entry.enabled) {
        onTest(entry);
      }
    }
  }

  // 整组测试状态:任一字段在测 → testing;全部完成 → 基于 testResults 汇总
  const providerTesting = sortedEntries.some((e) =>
    testingKeys.has(`${e.category}/${e.provider}/${e.field_name}`),
  );
  const providerTestResults = sortedEntries.map((e) => {
    const id = `${e.category}/${e.provider}/${e.field_name}`;
    return testResults[id];
  });
  const testedCount = providerTestResults.filter(Boolean).length;
  const successCount = providerTestResults.filter((r) => r?.success).length;
  const failCount = providerTestResults.filter(
    (r) => r && !r.success,
  ).length;

  return (
    <div
      className={cn(
        "rounded-md border bg-card/40 transition-colors",
        anyEnabled
          ? "border-primary/30 hover:border-primary/50"
          : "border-border hover:border-border/80",
      )}
    >
      {/* 头部:Provider 名称 + 状态 + 操作按钮 */}
      <div className="flex flex-col gap-2 border-b border-border/60 p-3 sm:flex-row sm:items-center sm:justify-between">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <span className="text-sm font-semibold text-foreground">
            {providerLabel}
          </span>
          <code className="hidden font-mono text-[11px] text-muted-foreground sm:inline">
            ({provider})
          </code>
          {/* solo-003 S-1:scope 徽章(同一 provider 所有字段 scope 相同,取首条) */}
          {sortedEntries[0] && <ScopeBadge entry={sortedEntries[0]} />}
          {allConfigured ? (
            <Badge variant="success" className="shrink-0 gap-1 text-[11px]">
              <CheckCircle2 className="h-3 w-3" />
              已配置
            </Badge>
          ) : anyMissing ? (
            <Badge variant="danger" className="shrink-0 text-[11px]">
              缺失
            </Badge>
          ) : (
            <Badge variant="muted" className="shrink-0 text-[11px]">
              未配置
            </Badge>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          {/* 启用开关 */}
          <div className="flex shrink-0 items-center gap-1">
            <span className="text-[11px] text-muted-foreground">启用</span>
            <Switch
              checked={anyEnabled}
              onCheckedChange={handleToggleAll}
              aria-label="启用/禁用该 Provider"
            />
          </div>

          {/* 整组测试连接按钮(S-3 UX 修复:替代每行测试按钮)*/}
          <Button
            size="sm"
            variant="outline"
            className="h-7 gap-1"
            onClick={handleTestProvider}
            disabled={providerTesting || !anyEnabled}
            title="测试该 Provider 所有已启用字段的连通性"
          >
            {providerTesting ? (
              <Loader2 className="h-3 w-3 animate-spin" />
            ) : (
              <Zap className="h-3 w-3" />
            )}
            测试连接
            {testedCount > 0 && !providerTesting && (
              <Badge
                variant={failCount > 0 ? "danger" : "success"}
                className="ml-1 h-4 px-1 text-[11px]"
              >
                {successCount}/{testedCount}
              </Badge>
            )}
          </Button>

          {/* 编辑 / 保存 / 取消 */}
          {isEditing ? (
            <>
              <Button
                size="sm"
                className="h-7 gap-1"
                onClick={handleSaveAll}
                disabled={savingField === "__all__"}
                title="保存所有字段"
              >
                {savingField === "__all__" ? (
                  <Loader2 className="h-3 w-3 animate-spin" />
                ) : (
                  <Save className="h-3 w-3" />
                )}
                保存全部
              </Button>
              <Button
                size="sm"
                variant="ghost"
                className="h-7"
                onClick={() => setEditingProvider(null)}
                title="取消编辑"
              >
                <X className="h-3 w-3" />
              </Button>
            </>
          ) : (
            <Button
              size="sm"
              variant="outline"
              className="h-7 gap-1"
              onClick={() => setEditingProvider(provider)}
              title="编辑该 Provider 的所有字段"
            >
              <Pencil className="h-3 w-3" />
              编辑
            </Button>
          )}
        </div>
      </div>

      {/* 字段列表:每个字段一行(标签 + 输入框 + 状态) */}
      <div className="divide-y divide-border/40">
        {sortedEntries.map((entry) => {
          const keyId = `${entry.category}/${entry.provider}/${entry.field_name}`;
          const fieldLabel = getFieldLabel(entry.field_name);
          const sensitive = isSensitiveField(entry.field_name);
          const boolField = isBoolField(entry.field_name);
          const isInterfaceSelect =
            entry.provider === "custom_llm" && entry.field_name === "interface";
          const tr = testResults[keyId];
          const saving = savingField === entry.field_name;
          const editVal = editValues[entry.field_name] ?? "";
          const hasEdit = editVal && editVal !== "***";

          return (
            <div
              key={keyId}
              className="flex flex-col gap-1.5 p-3 sm:flex-row sm:items-start sm:gap-3"
            >
              {/* 字段标签 */}
              <div className="flex min-w-0 flex-1 flex-col gap-1">
                <div className="flex items-center gap-2">
                  <Label className="text-xs font-medium text-foreground">
                    {fieldLabel}
                  </Label>
                  <code className="font-mono text-[11px] text-muted-foreground/70">
                    {entry.field_name}
                  </code>
                </div>

                {/* 字段值 / 编辑器 */}
                {isEditing ? (
                  isInterfaceSelect ? (
                    <Select
                      value={editVal || "openai"}
                      onValueChange={(v) =>
                        setEditValues((prev) => ({ ...prev, interface: v }))
                      }
                    >
                      <SelectTrigger className="h-8 text-xs">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="openai">openai (OpenAI 兼容)</SelectItem>
                        <SelectItem value="claude">claude (Anthropic)</SelectItem>
                      </SelectContent>
                    </Select>
                  ) : boolField ? (
                    <Select
                      value={editVal || (entry.masked_value === "true" ? "true" : "false")}
                      onValueChange={(v) =>
                        setEditValues((prev) => ({ ...prev, [entry.field_name]: v }))
                      }
                    >
                      <SelectTrigger className="h-8 text-xs">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="true">启用 SSL</SelectItem>
                        <SelectItem value="false">不启用 SSL</SelectItem>
                      </SelectContent>
                    </Select>
                  ) : (
                    <Input
                      type={sensitive ? "password" : "text"}
                      className="h-8 font-mono text-xs"
                      value={editVal}
                      onChange={(e) =>
                        setEditValues((prev) => ({
                          ...prev,
                          [entry.field_name]: e.target.value,
                        }))
                      }
                      placeholder={
                        entry.masked_value && entry.masked_value !== "(未配置)"
                          ? `当前: ${entry.masked_value}(留空保持不变)`
                          : "输入新值"
                      }
                    />
                  )
                ) : (
                  <span
                    className={cn(
                      "block truncate font-mono text-xs",
                      entry.masked_value && entry.masked_value !== "(未配置)"
                        ? "text-foreground"
                        : "text-muted-foreground italic",
                    )}
                  >
                    {entry.masked_value || "(未配置)"}
                  </span>
                )}

                {/* 测试结果 */}
                {tr && (
                  <div className="flex items-start gap-1.5 text-[11px]">
                    {tr.success ? (
                      <>
                        <CheckCircle2 className="mt-0.5 h-3 w-3 shrink-0 text-success" />
                        <span className="text-success">
                          连通成功(延迟 {tr.latency_ms}ms)
                        </span>
                      </>
                    ) : (
                      <>
                        <AlertCircle className="mt-0.5 h-3 w-3 shrink-0 text-danger" />
                        <span className="break-all text-danger">
                          失败({tr.latency_ms}ms):{tr.error}
                        </span>
                      </>
                    )}
                  </div>
                )}
              </div>

              {/* 右侧操作:单字段保存 / 删除(S-3:测试按钮已移至头部整组测试)*/}
              <div className="flex shrink-0 items-center gap-1 sm:flex-col sm:items-end sm:gap-1">
                {isEditing && hasEdit && (
                  <Button
                    size="sm"
                    className="h-7"
                    onClick={() => handleSaveField(entry)}
                    disabled={saving}
                    title="保存此字段"
                  >
                    {saving ? (
                      <Loader2 className="h-3 w-3 animate-spin" />
                    ) : (
                      <Save className="h-3 w-3" />
                    )}
                  </Button>
                )}

                <Button
                  size="sm"
                  variant="ghost"
                  className="h-7 text-danger hover:bg-danger/10 hover:text-danger"
                  onClick={() => onDelete(entry)}
                  title="删除此字段"
                >
                  <Trash2 className="h-3 w-3" />
                </Button>
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

/** 单个分类折叠面板(展示该分类下全部 Provider 卡片)。 */
function KeyCategoryPanel({
  category,
  entries,
  summary,
  expanded,
  onToggleExpand,
  onTest,
  onToggle,
  onEdit,
  onDelete,
  testResults,
  testingKeys,
  editingProvider,
  setEditingProvider,
}: {
  category: KeyCategory;
  entries: KeyEntry[];
  summary: KeyCategorySummary;
  expanded: boolean;
  onToggleExpand: () => void;
  onTest: (entry: KeyEntry) => void;
  onToggle: (entry: KeyEntry, enabled: boolean) => void;
  onEdit: (entry: KeyEntry, value: string) => void;
  onDelete: (entry: KeyEntry) => void;
  testResults: Record<string, KeyTestResult>;
  testingKeys: Set<string>;
  editingProvider: string | null;
  setEditingProvider: (p: string | null) => void;
}) {
  const meta = KEY_CATEGORY_META[category];
  // solo-003 S-1:分类级 scope(取首条 entry.scope,空则按 category 推断)
  const categoryScope: KeyScope = entries[0]?.scope ?? scopeFromCategory(category);
  const scopeMeta = KEY_SCOPE_META[categoryScope];

  // 按 provider 分组
  const providerGroups = useMemo(() => {
    const map = new Map<string, KeyEntry[]>();
    for (const entry of entries) {
      if (!map.has(entry.provider)) map.set(entry.provider, []);
      map.get(entry.provider)!.push(entry);
    }
    return Array.from(map.entries());
  }, [entries]);

  return (
    <div className="rounded-md border border-border">
      {/* 折叠头部 */}
      <button
        type="button"
        onClick={onToggleExpand}
        className="flex w-full flex-col gap-2 p-3 text-left hover:bg-accent/40 sm:flex-row sm:items-center sm:justify-between"
      >
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          {expanded ? (
            <ChevronDown className="h-4 w-4 shrink-0 text-muted-foreground" />
          ) : (
            <ChevronRight className="h-4 w-4 shrink-0 text-muted-foreground" />
          )}
          <span className="text-sm font-medium text-foreground">
            {meta.label}
          </span>
          {/* solo-003 S-1:分类级 scope 徽章 + tooltip */}
          <Badge
            variant={scopeMeta.variant}
            className="shrink-0 text-[11px]"
            title={scopeMeta.description}
          >
            {scopeMeta.label}
          </Badge>
          <Badge variant="muted" className="shrink-0 text-[11px]">
            {providerGroups.length} 个服务
          </Badge>
          <HealthBadge summary={summary} />
        </div>
        <span className="hidden truncate text-[11px] text-muted-foreground sm:block sm:max-w-[40%] sm:text-right">
          {meta.description}
        </span>
      </button>

      {/* 展开内容:Provider 卡片网格 */}
      {expanded && (
        <div className="border-t border-border bg-background/40 p-3">
          {providerGroups.length === 0 ? (
            <div className="py-6 text-center text-xs text-muted-foreground">
              该分类暂无 Key
            </div>
          ) : (
            <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
              {providerGroups.map(([provider, providerEntries]) => (
                <ProviderCard
                  key={provider}
                  provider={provider}
                  entries={providerEntries}
                  onTest={onTest}
                  onToggle={onToggle}
                  onEdit={onEdit}
                  onDelete={onDelete}
                  testResults={testResults}
                  testingKeys={testingKeys}
                  editingProvider={editingProvider}
                  setEditingProvider={setEditingProvider}
                />
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

/** Key 管理主 Tab:8 大类折叠面板 + 顶部健康度汇总。 */
function KeysTab() {
  const [data, setData] = useState<KeyStoreResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);
  const [expandedCats, setExpandedCats] = useState<Set<string>>(
    new Set(["exchange"]),
  );
  const [editingProvider, setEditingProvider] = useState<string | null>(null);
  const [testingKeys, setTestingKeys] = useState<Set<string>>(new Set());
  const [testResults, setTestResults] = useState<
    Record<string, KeyTestResult>
  >({});
  const [deleteTarget, setDeleteTarget] = useState<KeyEntry | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [scanning, setScanning] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [showGaps, setShowGaps] = useState(true);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await adminApi.getKeys();
      setData(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载 Key 列表失败");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  /** 拼接 Key 唯一标识。 */
  function keyId(entry: KeyEntry) {
    return `${entry.category}/${entry.provider}/${entry.field_name}`;
  }

  /** 局部刷新单条 Key(更新 data 中的对应项)。 */
  function upsertEntry(updated: KeyEntry) {
    if (!data) return;
    const cats = { ...data.categories };
    const list = cats[updated.category] ? [...cats[updated.category]] : [];
    const idx = list.findIndex(
      (e) =>
        e.provider === updated.provider && e.field_name === updated.field_name,
    );
    if (idx >= 0) {
      list[idx] = updated;
    } else {
      list.push(updated);
    }
    cats[updated.category] = list;
    setData({ ...data, categories: cats });
  }

  /** 切换分类展开 / 折叠。 */
  function toggleExpand(cat: string) {
    setExpandedCats((prev) => {
      const next = new Set(prev);
      if (next.has(cat)) {
        next.delete(cat);
      } else {
        next.add(cat);
      }
      return next;
    });
  }

  /** 测试单条 Key 连通性。 */
  async function handleTest(entry: KeyEntry) {
    const id = keyId(entry);
    setTestingKeys((prev) => new Set(prev).add(id));
    setError(null);
    setSuccess(null);
    try {
      const result = await adminApi.testKey(
        entry.category,
        entry.provider,
        entry.field_name,
      );
      setTestResults((prev) => ({ ...prev, [id]: result }));
      // 刷新该条目的 last_tested / test_status(从后端响应回读)
      upsertEntry({
        ...entry,
        last_tested: result.last_tested,
        test_status: result.success ? "ok" : "fail",
      });
    } catch (err) {
      const msg = err instanceof Error ? err.message : "测试失败";
      setTestResults((prev) => ({
        ...prev,
        [id]: {
          success: false,
          latency_ms: 0,
          error: msg,
          last_tested: null,
        },
      }));
    } finally {
      setTestingKeys((prev) => {
        const next = new Set(prev);
        next.delete(id);
        return next;
      });
    }
  }

  /** 启用 / 禁用 Key。 */
  async function handleToggle(entry: KeyEntry, enabled: boolean) {
    setError(null);
    setSuccess(null);
    try {
      if (enabled) {
        await adminApi.enableKey(entry.category, entry.provider, entry.field_name);
      } else {
        await adminApi.disableKey(entry.category, entry.provider, entry.field_name);
      }
      upsertEntry({ ...entry, enabled });
      setSuccess(
        `Key「${entry.provider}/${entry.field_name}」已${enabled ? "启用" : "禁用"}`,
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "操作失败");
    }
  }

  /** 进入 / 退出编辑模式(value="***" 进入,value="" 取消)。 */
  function handleEditStart(entry: KeyEntry, value: string) {
    if (value === "") {
      // 取消编辑
      setEditingProvider(null);
    } else {
      setEditingProvider(entry.provider);
    }
  }

  /** 保存编辑(提交新值给后端,合并更新)。 */
  async function handleEditSave(entry: KeyEntry, value: string) {
    setError(null);
    setSuccess(null);
    try {
      const updated = await adminApi.updateKey(
        entry.category,
        entry.provider,
        entry.field_name,
        { value },
      );
      upsertEntry(updated);
      setEditingProvider(null);
      setSuccess(`Key「${entry.provider}/${entry.field_name}」已保存`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存失败");
    }
  }

  /** 确认删除 Key。 */
  async function handleDeleteConfirm() {
    if (!deleteTarget) return;
    setDeleting(true);
    setError(null);
    try {
      await adminApi.deleteKey(
        deleteTarget.category,
        deleteTarget.provider,
        deleteTarget.field_name,
      );
      // 从 data 中移除
      if (data) {
        const cats = { ...data.categories };
        const list = (cats[deleteTarget.category] || []).filter(
          (e) =>
            !(
              e.provider === deleteTarget.provider &&
              e.field_name === deleteTarget.field_name
            ),
        );
        cats[deleteTarget.category] = list;
        setData({ ...data, categories: cats });
      }
      setSuccess(`Key「${deleteTarget.provider}/${deleteTarget.field_name}」已删除`);
      setDeleteTarget(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "删除失败");
    } finally {
      setDeleting(false);
    }
  }

  /** 手动触发 Key 健康度扫描并告警(红色缺口推送管理员)。 */
  async function handleScan() {
    setScanning(true);
    setError(null);
    setSuccess(null);
    try {
      const result = await adminApi.scanKeyHealth();
      // 刷新全量数据(含 health_summary)
      await load();
      if (result.red > 0) {
        setSuccess(
          `扫描完成:红色 ${result.red} / 黄色 ${result.yellow} / 绿色 ${result.green},已通知 ${result.alerted_admins} 位管理员`,
        );
      } else {
        setSuccess(
          `扫描完成:无红色缺口(黄 ${result.yellow} / 绿 ${result.green})`,
        );
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "扫描失败");
    } finally {
      setScanning(false);
    }
  }

  /** 导出 Key 缺口报告并触发浏览器下载。 */
  async function handleExport(format: "markdown" | "json") {
    setExporting(true);
    setError(null);
    try {
      const res = await adminApi.exportKeyHealthReport(format);
      const now = new Date();
      const stamp = now.toISOString().slice(0, 10);
      if (format === "markdown") {
        const text = typeof res === "string" ? res : String(res);
        const blob = new Blob([text], {
          type: "text/markdown;charset=utf-8",
        });
        triggerDownload(blob, `key-health-report-${stamp}.md`);
      } else {
        // json:res 可能是对象或字符串
        const text =
          typeof res === "string" ? res : JSON.stringify(res, null, 2);
        const blob = new Blob([text], {
          type: "application/json;charset=utf-8",
        });
        triggerDownload(blob, `key-health-report-${stamp}.json`);
      }
      setSuccess(`已导出 ${format.toUpperCase()} 报告`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "导出失败");
    } finally {
      setExporting(false);
    }
  }

  /** 触发浏览器下载(blob -> 临时 a 标签点击)。 */
  function triggerDownload(blob: Blob, filename: string) {
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
  }

  /** 顶部汇总数据(从 data.summary 派生)。 */
  const summary = data?.summary;
  const totalKeys = summary?.total ?? 0;
  const totalOk = summary?.ok ?? 0;
  const totalFail = (summary?.fail ?? 0) + (summary?.missing ?? 0);
  const totalUntested = summary?.untested ?? 0;

  /** Key 健康度数据(红 / 黄 / 绿 + 缺口列表)。 */
  const health = data?.health_summary;
  const redCount = health?.red ?? 0;
  const yellowCount = health?.yellow ?? 0;
  const greenCount = health?.green ?? 0;
  const healthReports: KeyHealthReport[] = health?.reports ?? [];
  const redGaps = healthReports.filter((r) => r.status === "red");
  const yellowGaps = healthReports.filter((r) => r.status === "yellow");

  return (
    <Section
      title={`API Key 管理(${totalKeys})`}
      subtitle="8 大类 38 项 API Key 全量管理:KMS 加密存储 / 脱敏显示 / 编辑合并更新 / 真实 API 测试连通性 / 启停 / 删除"
      icon={<Key className="h-4 w-4" />}
      actions={
        <>
          <Button
            variant="outline"
            size="sm"
            onClick={() => handleExport("markdown")}
            disabled={exporting || loading}
            title="导出 Markdown 缺口报告"
            className="gap-1"
          >
            <FileText className="h-3.5 w-3.5" />
            <span className="hidden sm:inline">导出 MD</span>
            <span className="sm:hidden">MD</span>
          </Button>
          <Button
            variant="outline"
            size="sm"
            onClick={() => handleExport("json")}
            disabled={exporting || loading}
            title="导出 JSON 缺口报告"
            className="gap-1"
          >
            <Download className="h-3.5 w-3.5" />
            <span className="hidden sm:inline">导出 JSON</span>
            <span className="sm:hidden">JSON</span>
          </Button>
          <Button
            variant="outline"
            size="sm"
            onClick={handleScan}
            disabled={scanning || loading}
            title="手动扫描 Key 缺口并推送红色缺口告警"
            className="gap-1"
          >
            <ScanLine className={cn("h-3.5 w-3.5", scanning && "animate-spin")} />
            {scanning ? "扫描中" : "扫描"}
          </Button>
          <Button variant="outline" size="sm" onClick={load} disabled={loading} className="gap-1">
            <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} />
            刷新
          </Button>
        </>
      }
    >
      <div className="space-y-2">
        {/* 顶部健康度汇总(红/黄/绿 + 测试状态) */}
        {summary && (
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <Badge variant="danger" className="gap-1">
              <AlertCircle className="h-3 w-3" />
              红色缺口 {redCount}
            </Badge>
            <Badge variant="warning" className="gap-1">
              <AlertTriangle className="h-3 w-3" />
              黄色缺口 {yellowCount}
            </Badge>
            <Badge variant="success" className="gap-1">
              <CheckCircle2 className="h-3 w-3" />
              绿色(完整) {greenCount}
            </Badge>
            <span className="text-muted-foreground">|</span>
            <Badge variant="success" className="gap-1">
              <Activity className="h-3 w-3" />
              测试通过 {totalOk}
            </Badge>
            <Badge variant="danger" className="gap-1">
              <AlertCircle className="h-3 w-3" />
              测试异常 {totalFail}
            </Badge>
            <Badge variant="muted" className="gap-1">
              <Activity className="h-3 w-3" />
              待测 {totalUntested}
            </Badge>
          </div>
        )}

        {/* 缺口列表(红色 + 黄色,可折叠) */}
        {!loading && data && (redGaps.length > 0 || yellowGaps.length > 0) && (
          <div className="mt-2 rounded-md border border-border bg-muted/30">
            <button
              type="button"
              onClick={() => setShowGaps((v) => !v)}
              className="flex w-full items-center justify-between px-2.5 py-1.5 text-left text-xs font-medium"
            >
              <span className="flex items-center gap-1.5">
                {showGaps ? (
                  <ChevronDown className="h-3.5 w-3.5" />
                ) : (
                  <ChevronRight className="h-3.5 w-3.5" />
                )}
                Key 缺口清单(红 {redGaps.length} / 黄 {yellowGaps.length})
              </span>
              <span className="text-muted-foreground">
                点击{showGaps ? "折叠" : "展开"}
              </span>
            </button>
            {showGaps && (
              <div className="space-y-1.5 border-t border-border px-2.5 py-2">
                {redGaps.map((g) => (
                  <div
                    key={`red-${g.category}-${g.provider}-${g.field}`}
                    className="rounded border border-danger/30 bg-danger/5 px-2 py-1.5 text-xs"
                  >
                    <div className="flex items-center gap-1.5 font-medium text-danger">
                      <AlertCircle className="h-3 w-3 shrink-0" />
                      <span>
                        {g.category} / {g.provider} /{" "}
                        <code className="rounded bg-danger/10 px-1">
                          {g.field}
                        </code>
                      </span>
                    </div>
                    <div className="mt-0.5 text-muted-foreground">
                      {g.reason}
                    </div>
                    {g.suggestion && (
                      <div className="mt-0.5 text-muted-foreground">
                        <span className="font-medium">建议:</span>
                        {g.suggestion}
                      </div>
                    )}
                  </div>
                ))}
                {yellowGaps.map((g) => (
                  <div
                    key={`yellow-${g.category}-${g.provider}-${g.field}`}
                    className="rounded border border-warning/30 bg-warning/5 px-2 py-1.5 text-xs"
                  >
                    <div className="flex items-center gap-1.5 font-medium text-warning">
                      <AlertTriangle className="h-3 w-3 shrink-0" />
                      <span>
                        {g.category} / {g.provider} /{" "}
                        <code className="rounded bg-warning/10 px-1">
                          {g.field}
                        </code>
                      </span>
                    </div>
                    <div className="mt-0.5 text-muted-foreground">
                      {g.reason}
                    </div>
                    {g.suggestion && (
                      <div className="mt-0.5 text-muted-foreground">
                        <span className="font-medium">建议:</span>
                        {g.suggestion}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        {error && (
          <div className="flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-2.5 py-1.5 text-xs text-danger">
            <AlertCircle className="h-3.5 w-3.5 shrink-0" />
            {error}
          </div>
        )}
        {success && (
          <div className="flex items-center gap-2 rounded-md border border-success/30 bg-success/10 px-2.5 py-1.5 text-xs text-success">
            <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />
            {success}
          </div>
        )}

        {loading ? (
          <div className="flex h-32 items-center justify-center text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" />
          </div>
        ) : !data ? (
          <div className="flex h-32 items-center justify-center text-sm text-muted-foreground">
            暂无数据
          </div>
        ) : (
          KEY_CATEGORY_ORDER.map((cat) => {
            const entries = data.categories[cat] || [];
            const catSummary =
              data.summary.by_category[cat] || {
                total: 0,
                enabled: 0,
                disabled: 0,
                missing: 0,
                ok: 0,
                fail: 0,
                untested: 0,
              };
            return (
              <KeyCategoryPanel
                key={cat}
                category={cat}
                entries={entries}
                summary={catSummary}
                expanded={expandedCats.has(cat)}
                onToggleExpand={() => toggleExpand(cat)}
                onTest={handleTest}
                onToggle={handleToggle}
                onEdit={(entry, value) =>
                  value === "***"
                    ? handleEditStart(entry, value)
                    : handleEditSave(entry, value)
                }
                onDelete={(entry) => setDeleteTarget(entry)}
                testResults={testResults}
                testingKeys={testingKeys}
                editingProvider={editingProvider}
                setEditingProvider={setEditingProvider}
              />
            );
          })
        )}
      </div>

      {/* 删除确认弹窗 */}
      <ConfirmDialog
        open={deleteTarget !== null}
        onOpenChange={(open) => {
          if (!open) setDeleteTarget(null);
        }}
        title="确认删除 Key?"
        description={
          deleteTarget
            ? `即将删除 ${deleteTarget.category}/${deleteTarget.provider}/${deleteTarget.field_name},此操作不可撤销。`
            : ""
        }
        confirmText="删除"
        cancelText="取消"
        onConfirm={handleDeleteConfirm}
        loading={deleting}
      />
    </Section>
  );
}

/* ----------------------- Telegram 机器人配置 ----------------------- */

/** Telegram 配置表单字段。 */
interface TelegramConfigState {
  enabled: boolean;
  bot_token_configured: boolean;
  bot_token_masked: string;
  chat_id: string;
  group_id: string;
  webhook_url: string;
  secret_token_configured: boolean;
  poll_mode: boolean;
}

/* ----------------------- SMTP 邮件配置 Tab -----------------------
 * QF-SOLO-018 S-3(2026-07-26):管理员后台直接配置 SMTP,无需改 .env 重启。
 * - 加载:adminApi.getKeysByCategory("notifier") → 过滤 provider="smtp" 的 6 个字段
 * - 保存:adminApi.updateKey("notifier","smtp",field,{value,enabled:true}) 逐字段更新
 * - 测试:adminApi.testKey("notifier","smtp","host") 触发后端 _test_notifier 实发测试邮件
 * - 启用/禁用:adminApi.enableKey/disableKey 切换字段启用状态
 * 字段:host / port / user / password / from_name / use_ssl
 */
function SMTPConfigTab() {
  const [entries, setEntries] = useState<KeyEntry[]>([]);
  const [loading, setLoading] = useState(true);
  const [savingField, setSavingField] = useState<string | null>(null);
  const [testing, setTesting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);
  const [testResult, setTestResult] = useState<KeyTestResult | null>(null);
  // 编辑中的字段值:fieldName → 新值(空串表示不修改/保留原值)
  const [editValues, setEditValues] = useState<Record<string, string>>({});

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await adminApi.getKeysByCategory("notifier");
      const smtpEntries = (res.items || []).filter((e) => e.provider === "smtp");
      setEntries(smtpEntries);
      setEditValues({});
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载 SMTP 配置失败");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  /** 取某字段的当前脱敏值(用于 placeholder)。 */
  function maskedValue(field: string): string {
    const e = entries.find((it) => it.field_name === field);
    return e?.masked_value || "";
  }

  /** 取某字段的启用状态。 */
  function fieldEnabled(field: string): boolean {
    const e = entries.find((it) => it.field_name === field);
    return !!e?.enabled;
  }

  /** 保存单字段。 */
  async function handleSaveField(field: string) {
    const newVal = editValues[field];
    if (newVal === undefined || newVal === "") {
      setError(`${field} 未输入新值,无法保存`);
      return;
    }
    setSavingField(field);
    setError(null);
    setSuccess(null);
    try {
      await adminApi.updateKey("notifier", "smtp", field, {
        value: newVal,
        enabled: true,
      });
      setSuccess(`${field} 已保存`);
      setEditValues((prev) => {
        const next = { ...prev };
        delete next[field];
        return next;
      });
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : `保存 ${field} 失败`);
    } finally {
      setSavingField(null);
    }
  }

  /** 测试 SMTP(触发后端实发测试邮件到配置的 user 邮箱)。 */
  async function handleTest() {
    setTesting(true);
    setError(null);
    setSuccess(null);
    setTestResult(null);
    try {
      // 测试任一字段都会触发后端 _test_notifier 的 provider 级测试
      const result = await adminApi.testKey("notifier", "smtp", "host");
      setTestResult(result);
      if (result.success) {
        setSuccess("SMTP 测试成功,测试邮件已发送到配置的发件人邮箱(自发自收)");
      } else {
        setError(`SMTP 测试失败:${result.error || "未知错误"}`);
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : "SMTP 测试异常";
      setError(msg);
      setTestResult({
        success: false,
        latency_ms: 0,
        error: msg,
        last_tested: null,
      });
    } finally {
      setTesting(false);
    }
  }

  if (loading) {
    return (
      <Section>
        <div className="flex h-48 items-center justify-center">
          <Loader2 className="h-4 w-4 animate-spin text-muted-foreground" />
        </div>
      </Section>
    );
  }

  // 字段标签映射(中文化)
  const fieldLabels: Record<string, string> = {
    host: "SMTP 服务器",
    port: "端口",
    user: "发件人邮箱",
    password: "SMTP 授权码",
    from_name: "发件人名称",
    use_ssl: "使用 SSL",
  };
  const fieldOrder = ["host", "port", "use_ssl", "user", "password", "from_name"];

  return (
    <Section
      title="SMTP 邮件配置"
      subtitle="配置发件邮箱服务器。用于忘记密码验证码、系统告警、交易通知等邮件投递。修改后无需重启后端,立即生效。"
      icon={<Bell className="h-4 w-4" />}
      actions={
        <>
          <Button
            variant="outline"
            size="sm"
            onClick={handleTest}
            disabled={testing}
            className="gap-1.5"
          >
            {testing ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Send className="h-3.5 w-3.5" />
            )}
            发送测试邮件
          </Button>
          <Button variant="outline" size="sm" onClick={load} className="gap-1.5">
            <RefreshCw className="h-3.5 w-3.5" />
            刷新
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        {error && (
          <div className="flex items-start gap-2 rounded-md border border-danger/30 bg-danger/10 px-2.5 py-1.5 text-xs text-danger">
            <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            <span className="break-all">{error}</span>
          </div>
        )}
        {success && (
          <div className="flex items-start gap-2 rounded-md border border-success/30 bg-success/10 px-2.5 py-1.5 text-xs text-success">
            <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            <span className="break-all">{success}</span>
          </div>
        )}
        {testResult && (
          <div
            className={cn(
              "flex items-start gap-2 rounded-md border px-2.5 py-1.5 text-xs",
              testResult.success
                ? "border-success/30 bg-success/10 text-success"
                : "border-warning/30 bg-warning/10 text-warning",
            )}
          >
            <Activity className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            <div className="space-y-0.5">
              <div>
                <strong>测试结果:</strong>
                {testResult.success ? "✅ 通过" : "❌ 失败"}
              </div>
              {testResult.latency_ms > 0 && (
                <div>耗时:{testResult.latency_ms} ms</div>
              )}
              {testResult.error && (
                <div className="break-all">错误:{testResult.error}</div>
              )}
              {testResult.last_tested && (
                <div>测试时间:{testResult.last_tested}</div>
              )}
            </div>
          </div>
        )}

        <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
          {fieldOrder.map((field) => {
            const isSsl = field === "use_ssl";
            const isPassword = field === "password";
            const isPort = field === "port";
            const enabled = fieldEnabled(field);
            const saving = savingField === field;
            const hasEdit = editValues[field] !== undefined && editValues[field] !== "";
            return (
              <div key={field} className="space-y-1.5">
                <div className="flex items-center justify-between">
                  <Label htmlFor={`smtp-${field}`} className="text-xs font-medium">
                    {fieldLabels[field] || field}
                    {!enabled && (
                      <Badge variant="outline" className="ml-1.5 text-[11px]">
                        未启用
                      </Badge>
                    )}
                  </Label>
                  <span className="text-[11px] text-muted-foreground">
                    当前:
                    {maskedValue(field) ? ` ${maskedValue(field)}` : " 未配置"}
                  </span>
                </div>
                {isSsl ? (
                  <Select
                    value={editValues[field] ?? (fieldEnabled(field) ? "true" : "false")}
                    onValueChange={(v) =>
                      setEditValues((prev) => ({ ...prev, [field]: v }))
                    }
                  >
                    <SelectTrigger id={`smtp-${field}`} className="h-8 text-xs">
                      <SelectValue placeholder="选择 SSL 模式" />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="true">SSL/TLS(端口 465)</SelectItem>
                      <SelectItem value="false">STARTTLS(端口 587)</SelectItem>
                    </SelectContent>
                  </Select>
                ) : (
                  <Input
                    id={`smtp-${field}`}
                    type={isPassword ? "password" : isPort ? "number" : "text"}
                    placeholder={
                      isPassword
                        ? "输入新授权码(留空不修改)"
                        : `输入新值(当前:${maskedValue(field) || "未配置"})`
                    }
                    value={editValues[field] ?? ""}
                    onChange={(e) =>
                      setEditValues((prev) => ({
                        ...prev,
                        [field]: e.target.value,
                      }))
                    }
                    className="h-8 text-xs"
                  />
                )}
                <div className="flex items-center gap-1.5">
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => handleSaveField(field)}
                    disabled={!hasEdit || saving}
                    className="h-7 gap-1 px-2 text-[11px]"
                  >
                    {saving ? (
                      <Loader2 className="h-3 w-3 animate-spin" />
                    ) : (
                      <Save className="h-3 w-3" />
                    )}
                    保存
                  </Button>
                  {hasEdit && (
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={() =>
                        setEditValues((prev) => {
                          const next = { ...prev };
                          delete next[field];
                          return next;
                        })
                      }
                      className="h-7 px-2 text-[11px]"
                    >
                      取消
                    </Button>
                  )}
                </div>
              </div>
            );
          })}
        </div>

        <div className="rounded-md bg-blue-50 p-3 text-xs text-blue-700 dark:bg-blue-950/40 dark:text-blue-300">
          <div className="mb-1 flex items-center gap-1.5 font-medium">
            <FileText className="h-3.5 w-3.5" />
            配置说明
          </div>
          <ul className="ml-4 list-disc space-y-0.5">
            <li>
              <strong>163 邮箱:</strong>服务器 smtp.163.com / 端口 465 /
              SSL=true / user=完整邮箱地址 / password=客户端授权码(非登录密码)
            </li>
            <li>
              <strong>Gmail:</strong>服务器 smtp.gmail.com / 端口 587 /
              SSL=false(STARTTLS)/ password=应用专用密码
            </li>
            <li>
              <strong>QQ 邮箱:</strong>服务器 smtp.qq.com / 端口 465 /
              SSL=true / password=授权码
            </li>
            <li>
              点击「发送测试邮件」会向配置的发件人邮箱自发自收一封测试邮件,验证完整链路。
            </li>
            <li>
              修改后<strong>无需重启后端</strong>,立即生效。忘记密码验证码、交易通知邮件都会使用此配置。
            </li>
          </ul>
        </div>
      </div>
    </Section>
  );
}

function TelegramConfigTab() {
  const [config, setConfig] = useState<TelegramConfigState | null>(null);
  // bot_token 输入框(空表示不修改;输入新值表示替换)
  const [botTokenInput, setBotTokenInput] = useState("");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);
  const [pollStatus, setPollStatus] = useState<TelegramPollStatus | null>(null);
  const [pollLoading, setPollLoading] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [cfgR, pollR] = await Promise.allSettled([
        adminApi.getTelegramConfig(),
        telegramApi.getPollStatus(),
      ]);
      const cfgRes = cfgR.status === "fulfilled" ? cfgR.value : null;
      const pollRes = pollR.status === "fulfilled" ? pollR.value : null;
      const failures: string[] = [];
      if (cfgR.status === "rejected") failures.push("Telegram配置");
      if (pollR.status === "rejected") failures.push("轮询状态");
      if (cfgRes) {
        setConfig(cfgRes.config as unknown as TelegramConfigState);
        setBotTokenInput("");
      }
      if (pollRes) setPollStatus(pollRes);
      if (failures.length) {
        setError(`部分数据加载失败:${failures.join("、")}`);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载 Telegram 配置失败");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  async function handleSave() {
    if (!config) return;
    setSaving(true);
    setError(null);
    setSuccess(null);
    try {
      const payload: Record<string, unknown> = {
        enabled: config.enabled,
        chat_id: config.chat_id,
        group_id: config.group_id,
        webhook_url: config.webhook_url,
        poll_mode: config.poll_mode,
      };
      // bot_token:仅在用户输入新值时提交(空值 / 脱敏值后端保留原值)
      if (botTokenInput.trim()) {
        payload.bot_token = botTokenInput.trim();
      }
      const res = await adminApi.updateTelegramConfig({ config: payload });
      setConfig(res.config as unknown as TelegramConfigState);
      setBotTokenInput("");
      setSuccess("Telegram 配置已保存");
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存失败");
    } finally {
      setSaving(false);
    }
  }

  /** 启动长轮询。 */
  async function handleStartPoll() {
    setPollLoading(true);
    setError(null);
    setSuccess(null);
    try {
      await telegramApi.startPoll();
      setSuccess("长轮询已启动");
      const pollRes = await telegramApi.getPollStatus();
      setPollStatus(pollRes);
    } catch (err) {
      setError(err instanceof Error ? err.message : "启动长轮询失败");
    } finally {
      setPollLoading(false);
    }
  }

  /** 停止长轮询。 */
  async function handleStopPoll() {
    setPollLoading(true);
    setError(null);
    setSuccess(null);
    try {
      await telegramApi.stopPoll();
      setSuccess("长轮询已停止");
      const pollRes = await telegramApi.getPollStatus();
      setPollStatus(pollRes);
    } catch (err) {
      setError(err instanceof Error ? err.message : "停止长轮询失败");
    } finally {
      setPollLoading(false);
    }
  }

  if (loading || !config) {
    return (
      <Section>
        <div className="flex h-48 items-center justify-center">
          <Loader2 className="h-4 w-4 animate-spin text-muted-foreground" />
        </div>
      </Section>
    );
  }

  return (
    <Section
      title="Telegram 机器人配置"
      subtitle="Bot Token / User ID / Group ID / Webhook URL / 轮询模式 / 启用开关(Bot Token 脱敏显示)"
      icon={<Send className="h-4 w-4" />}
      actions={
        <>
          <Button variant="outline" size="sm" onClick={load} disabled={saving}>
            <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} />
            刷新
          </Button>
          <Button size="sm" onClick={handleSave} disabled={saving}>
            {saving ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Save className="h-3.5 w-3.5" />
            )}
            保存
          </Button>
        </>
      }
    >
      {error && (
        <div className="mb-3 flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-2.5 py-1.5 text-xs text-danger">
          <AlertCircle className="h-3.5 w-3.5 shrink-0" />
          {error}
        </div>
      )}
      {success && (
        <div className="mb-3 flex items-center gap-2 rounded-md border border-success/30 bg-success/10 px-2.5 py-1.5 text-xs text-success">
          <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />
          {success}
        </div>
      )}
      <div className="space-y-4">
        {/* 启用开关 */}
        <div className="flex items-center justify-between rounded-md border border-border bg-background/40 px-3 py-2.5">
          <div>
            <Label className="text-xs font-medium">启用 Telegram 机器人</Label>
            <p className="mt-0.5 text-[11px] text-muted-foreground">
              关闭后所有发送 / 接收方法返回 False / 空(不 mock)
            </p>
          </div>
          <Switch
            checked={config.enabled}
            onCheckedChange={(checked) =>
              setConfig({ ...config, enabled: checked })
            }
          />
        </div>

        {/* Bot Token(脱敏显示) */}
        <div className="space-y-1.5">
          <Label className="text-xs font-medium">Bot Token</Label>
          <Input
            className="h-9 font-mono text-xs"
            type="password"
            placeholder={
              config.bot_token_configured
                ? `已配置(${config.bot_token_masked}),输入新值替换`
                : "输入 Telegram Bot Token"
            }
            value={botTokenInput}
            onChange={(e) => setBotTokenInput(e.target.value)}
          />
          <p className="text-[11px] text-muted-foreground">
            {config.bot_token_configured
              ? `当前: ${config.bot_token_masked}(留空保留原值)`
              : "未配置。从 @BotFather 获取。"}
          </p>
        </div>

        {/* User ID / Group ID */}
        <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
          <div className="space-y-1.5">
            <Label className="text-xs font-medium">User ID(默认通知 chat_id)</Label>
            <Input
              className="h-9 font-mono text-xs"
              value={config.chat_id}
              onChange={(e) =>
                setConfig({ ...config, chat_id: e.target.value })
              }
              placeholder="如 8664982803"
            />
          </div>
          <div className="space-y-1.5">
            <Label className="text-xs font-medium">Group ID(群组 chat_id)</Label>
            <Input
              className="h-9 font-mono text-xs"
              value={config.group_id}
              onChange={(e) =>
                setConfig({ ...config, group_id: e.target.value })
              }
              placeholder="如 -1003945437390"
            />
          </div>
        </div>

        {/* Webhook URL */}
        <div className="space-y-1.5">
          <Label className="text-xs font-medium">Webhook URL</Label>
          <Input
            className="h-9 font-mono text-xs"
            value={config.webhook_url}
            onChange={(e) =>
              setConfig({ ...config, webhook_url: e.target.value })
            }
            placeholder="https://your-domain/api/v1/telegram/webhook(留空使用长轮询)"
          />
          <p className="text-[11px] text-muted-foreground">
            HTTPS 公网回调地址;留空或开启轮询模式时使用 getUpdates 长轮询。
          </p>
        </div>

        {/* 轮询模式开关 */}
        <div className="flex items-center justify-between rounded-md border border-border bg-background/40 px-3 py-2.5">
          <div>
            <Label className="text-xs font-medium">长轮询模式</Label>
            <p className="mt-0.5 text-[11px] text-muted-foreground">
              开启后即使配置了 Webhook 也使用 getUpdates 拉取(无需公网地址)
            </p>
          </div>
          <Switch
            checked={config.poll_mode}
            onCheckedChange={(checked) =>
              setConfig({ ...config, poll_mode: checked })
            }
          />
        </div>

        {/* 长轮询运行状态 + 控制按钮 */}
        <div className="rounded-md border border-border bg-background/40 p-3">
          <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
            <div className="min-w-0">
              <p className="text-xs font-medium">长轮询运行状态</p>
              <p className="mt-0.5 break-words text-[11px] text-muted-foreground">
                {pollStatus
                  ? `可用: ${pollStatus.available ? "✅" : "❌"} · 运行中: ${
                      pollStatus.poll_running ? "✅" : "❌"
                    }`
                  : "未获取到状态"}
              </p>
            </div>
            <div className="flex shrink-0 items-center gap-2">
              <Button
                variant="outline"
                size="sm"
                className="h-7"
                onClick={handleStartPoll}
                disabled={
                  pollLoading || pollStatus?.poll_running || !config.enabled
                }
              >
                {pollLoading ? (
                  <Loader2 className="h-3 w-3 animate-spin" />
                ) : (
                  <Zap className="h-3 w-3" />
                )}
                启动
              </Button>
              <Button
                variant="outline"
                size="sm"
                className="h-7"
                onClick={handleStopPoll}
                disabled={pollLoading || !pollStatus?.poll_running}
              >
                停止
              </Button>
            </div>
          </div>
          {pollStatus?.webhook_info &&
            Object.keys(pollStatus.webhook_info).length > 0 && (
              <div className="mt-1 rounded bg-background/60 p-2 font-mono text-[11px] text-muted-foreground">
                <pre className="whitespace-pre-wrap break-all">
                  {JSON.stringify(pollStatus.webhook_info, null, 2)}
                </pre>
              </div>
            )}
        </div>
      </div>
    </Section>
  );
}

/* ----------------------- IM 配置(飞书 + Telegram) ----------------------- */

/** IM 配置结构(飞书应用 + Telegram)。 */
interface ImConfigState {
  feishu: {
    enabled?: boolean;
    app_id?: string;
    app_secret?: string;
    verification_token?: string;
    chat_id?: string;
  };
  telegram: {
    enabled?: boolean;
    bot_token?: string;
    chat_id?: string;
  };
}

/** IM 配置 Tab:聚合飞书应用凭证与 Telegram 机器人,统一保存到 /admin/config/im。 */
function ImConfigTab() {
  const [config, setConfig] = useState<ImConfigState | null>(null);
  // 敏感字段单独输入:空值表示不修改,输入新值表示替换
  const [feishuSecretInput, setFeishuSecretInput] = useState("");
  const [feishuTokenInput, setFeishuTokenInput] = useState("");
  const [tgBotTokenInput, setTgBotTokenInput] = useState("");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await adminApi.getImConfig();
      setConfig(res.config as unknown as ImConfigState);
      setFeishuSecretInput("");
      setFeishuTokenInput("");
      setTgBotTokenInput("");
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载 IM 配置失败");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  async function handleSave() {
    if (!config) return;
    setSaving(true);
    setError(null);
    setSuccess(null);
    try {
      const feishu: Record<string, unknown> = {
        enabled: config.feishu?.enabled ?? false,
        app_id: config.feishu?.app_id ?? "",
        chat_id: config.feishu?.chat_id ?? "",
      };
      if (feishuSecretInput.trim()) feishu.app_secret = feishuSecretInput.trim();
      if (feishuTokenInput.trim()) feishu.verification_token = feishuTokenInput.trim();

      const telegram: Record<string, unknown> = {
        enabled: config.telegram?.enabled ?? false,
        chat_id: config.telegram?.chat_id ?? "",
      };
      if (tgBotTokenInput.trim()) telegram.bot_token = tgBotTokenInput.trim();

      const res = await adminApi.updateImConfig({ config: { feishu, telegram } });
      setConfig(res.config as unknown as ImConfigState);
      setFeishuSecretInput("");
      setFeishuTokenInput("");
      setTgBotTokenInput("");
      setSuccess("IM 配置已保存");
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存失败");
    } finally {
      setSaving(false);
    }
  }

  if (loading || !config) {
    return (
      <Section>
        <div className="flex h-48 items-center justify-center">
          <Loader2 className="h-4 w-4 animate-spin text-muted-foreground" />
        </div>
      </Section>
    );
  }

  return (
    <Section
      title="IM 配置"
      subtitle="飞书应用凭证 + Telegram 机器人,统一保存(敏感字段脱敏显示)"
      icon={<MessageSquare className="h-4 w-4" />}
      actions={
        <>
          <Button variant="outline" size="sm" onClick={load} disabled={saving}>
            <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} />
            刷新
          </Button>
          <Button size="sm" onClick={handleSave} disabled={saving}>
            {saving ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Save className="h-3.5 w-3.5" />
            )}
            保存
          </Button>
        </>
      }
    >
      {error && (
        <div className="mb-3 flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-2.5 py-1.5 text-xs text-danger">
          <AlertCircle className="h-3.5 w-3.5 shrink-0" />
          {error}
        </div>
      )}
      {success && (
        <div className="mb-3 flex items-center gap-2 rounded-md border border-success/30 bg-success/10 px-2.5 py-1.5 text-xs text-success">
          <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />
          {success}
        </div>
      )}
      <div className="space-y-6">
        {/* 飞书 */}
        <div className="space-y-3">
          <div className="flex items-center justify-between">
            <h4 className="text-sm font-medium text-foreground">飞书应用</h4>
            <div className="flex items-center gap-2">
              <Label className="text-xs text-muted-foreground">启用</Label>
              <Switch
                checked={config.feishu?.enabled ?? false}
                onCheckedChange={(v) =>
                  setConfig({
                    ...config,
                    feishu: { ...config.feishu, enabled: v },
                  })
                }
              />
            </div>
          </div>
          <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
            <div className="space-y-1.5">
              <Label className="text-xs">App ID</Label>
              <Input
                className="h-8"
                placeholder="cli_xxxxxxxx"
                value={config.feishu?.app_id ?? ""}
                onChange={(e) =>
                  setConfig({
                    ...config,
                    feishu: { ...config.feishu, app_id: e.target.value },
                  })
                }
              />
            </div>
            <div className="space-y-1.5">
              <Label className="text-xs">Chat ID</Label>
              <Input
                className="h-8"
                placeholder="oc_xxxxxxxx(群聊 ID)"
                value={config.feishu?.chat_id ?? ""}
                onChange={(e) =>
                  setConfig({
                    ...config,
                    feishu: { ...config.feishu, chat_id: e.target.value },
                  })
                }
              />
            </div>
            <div className="space-y-1.5">
              <Label className="text-xs">App Secret(留空不修改)</Label>
              <Input
                className="h-8"
                type="password"
                placeholder={config.feishu?.app_secret ? "已配置(输入新值替换)" : "输入 App Secret"}
                value={feishuSecretInput}
                onChange={(e) => setFeishuSecretInput(e.target.value)}
              />
            </div>
            <div className="space-y-1.5">
              <Label className="text-xs">Verification Token(留空不修改)</Label>
              <Input
                className="h-8"
                type="password"
                placeholder={config.feishu?.verification_token ? "已配置(输入新值替换)" : "输入 Verification Token"}
                value={feishuTokenInput}
                onChange={(e) => setFeishuTokenInput(e.target.value)}
              />
            </div>
          </div>
        </div>

        {/* Telegram */}
        <div className="space-y-3 border-t border-border pt-4">
          <div className="flex items-center justify-between">
            <h4 className="text-sm font-medium text-foreground">Telegram 机器人</h4>
            <div className="flex items-center gap-2">
              <Label className="text-xs text-muted-foreground">启用</Label>
              <Switch
                checked={config.telegram?.enabled ?? false}
                onCheckedChange={(v) =>
                  setConfig({
                    ...config,
                    telegram: { ...config.telegram, enabled: v },
                  })
                }
              />
            </div>
          </div>
          <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
            <div className="space-y-1.5">
              <Label className="text-xs">Bot Token(留空不修改)</Label>
              <Input
                className="h-8"
                type="password"
                placeholder={config.telegram?.bot_token ? "已配置(输入新值替换)" : "输入 Bot Token"}
                value={tgBotTokenInput}
                onChange={(e) => setTgBotTokenInput(e.target.value)}
              />
            </div>
            <div className="space-y-1.5">
              <Label className="text-xs">Chat ID</Label>
              <Input
                className="h-8"
                placeholder="Telegram 群组 / 用户 Chat ID"
                value={config.telegram?.chat_id ?? ""}
                onChange={(e) =>
                  setConfig({
                    ...config,
                    telegram: { ...config.telegram, chat_id: e.target.value },
                  })
                }
              />
            </div>
          </div>
        </div>
      </div>
    </Section>
  );
}

/* ----------------------- 主页面 ----------------------- */

/** 格式化 Diff 中的值(用于显示):对象 / 数组用 JSON,标量原样。 */
function formatDiffValue(v: unknown): string {
  if (v === null || v === undefined) return "—";
  if (typeof v === "object") {
    try {
      return JSON.stringify(v);
    } catch {
      return String(v);
    }
  }
  return String(v);
}

/** Diff 变更类型 → Badge 变体 + 中文标签 + 图标。 */
function changeTypeMeta(t: ConfigDiffEntry["change_type"]): {
  label: string;
  variant: "success" | "danger" | "warning" | "info" | "muted";
  Icon: typeof Plus;
} {
  switch (t) {
    case "added":
      return { label: "新增", variant: "success", Icon: Plus };
    case "removed":
      return { label: "删除", variant: "danger", Icon: Minus };
    case "modified":
      return { label: "修改", variant: "warning", Icon: Edit3 };
  }
}

/**
 * 配置 Diff 浏览器(ASO-4.2 / 4.4 复用)。
 *
 * 展示变更项列表:左侧路径 + 中间旧值 + 箭头 + 右侧新值,
 * 顶部统计标签(新增 / 删除 / 修改 / 未变更)。供导入预览复用。
 *
 * 注:此组件渲染后端 ``ConfigDiffResult`` 结构(含 added/removed/modified/unchanged
 * 计数 + changes 数组),与 ``components/admin/config-diff-viewer.tsx`` 的通用
 * ``ConfigDiffViewer``(渲染前端 ``ConfigChange[]``,用于保存前 Diff)用途不同。
 * 命名加 ``Import`` 前缀以区分,避免与通用组件命名冲突(ASO-4.4)。
 */
function ConfigImportDiffViewer({ diff }: { diff: ConfigDiffResult | null }) {
  if (!diff) {
    return (
      <div className="py-8 text-center text-sm text-muted-foreground">
        暂无 Diff 数据
      </div>
    );
  }
  return (
    <div className="space-y-3">
      {/* 统计标签 */}
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <Badge variant="success" className="gap-1">
          <Plus className="h-3 w-3" />
          新增 {diff.added}
        </Badge>
        <Badge variant="danger" className="gap-1">
          <Minus className="h-3 w-3" />
          删除 {diff.removed}
        </Badge>
        <Badge variant="warning" className="gap-1">
          <Edit3 className="h-3 w-3" />
          修改 {diff.modified}
        </Badge>
        <Badge variant="muted" className="gap-1">
          未变更 {diff.unchanged}
        </Badge>
      </div>

      {diff.changes.length === 0 ? (
        <p className="py-6 text-center text-sm text-muted-foreground">
          无任何变更,配置完全一致
        </p>
      ) : (
        <div className="max-h-[400px] overflow-auto rounded-md border border-border">
          <Table>
            <TableHeader>
              <TableRow className="hover:bg-transparent">
                <TableHead className="min-w-[140px]">字段路径</TableHead>
                <TableHead className="min-w-[100px]">旧值</TableHead>
                <TableHead className="w-[40px] text-center">→</TableHead>
                <TableHead className="min-w-[100px]">新值</TableHead>
                <TableHead className="w-[60px]">类型</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {diff.changes.map((c, i) => {
                const meta = changeTypeMeta(c.change_type);
                return (
                  <TableRow key={`${c.path}-${i}`}>
                    <TableCell>
                      <div className="flex flex-col gap-0.5">
                        <span className="break-all font-mono text-[11px] text-foreground">
                          {c.path}
                        </span>
                        <span className="text-[11px] text-muted-foreground">
                          {c.section}
                        </span>
                      </div>
                    </TableCell>
                    <TableCell className="font-mono text-[11px] text-muted-foreground">
                      <div className="max-w-[220px] break-all" title={formatDiffValue(c.before)}>
                        {formatDiffValue(c.before)}
                      </div>
                    </TableCell>
                    <TableCell className="text-center text-muted-foreground">
                      <GitCompareArrows className="mx-auto h-3 w-3" />
                    </TableCell>
                    <TableCell className="font-mono text-[11px] text-foreground">
                      <div className="max-w-[220px] break-all" title={formatDiffValue(c.after)}>
                        {formatDiffValue(c.after)}
                      </div>
                    </TableCell>
                    <TableCell>
                      <Badge variant={meta.variant} className="gap-1 text-[11px]">
                        <meta.Icon className="h-2.5 w-2.5" />
                        {meta.label}
                      </Badge>
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </div>
      )}
    </div>
  );
}

/**
 * 配置导入对话框(ASO-4.2)。
 *
 * 流程:
 * 1. 用户选择 JSON 配置文件(导出文件的副本);
 * 2. 自动调用 previewImportConfig 获取 Diff 预览;
 * 3. 用户确认后调用 importConfig 实际应用(后端需 ?confirm=true);
 * 4. 应用成功后回调 onApplied,触发父组件刷新当前 Tab。
 *
 * 安全说明:
 * - 敏感字段(api_key/secret/token)在导出时已脱敏,
 *   导入时后端会自动跳过脱敏值(保留目标环境原值);
 * - 所有变更落审计日志(action=admin.config.import)。
 */
function ConfigImportDialog({
  open,
  onOpenChange,
  onApplied,
}: {
  open: boolean;
  onOpenChange: (v: boolean) => void;
  onApplied?: () => void;
}) {
  const [file, setFile] = useState<File | null>(null);
  const [previewing, setPreviewing] = useState(false);
  const [applying, setApplying] = useState(false);
  const [diff, setDiff] = useState<ConfigDiffResult | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [importResult, setImportResult] = useState<ConfigImportResult | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const reset = useCallback(() => {
    setFile(null);
    setDiff(null);
    setPreviewError(null);
    setImportResult(null);
    if (fileInputRef.current) fileInputRef.current.value = "";
  }, []);

  const handleFileChange = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const f = e.target.files?.[0] ?? null;
    setFile(f);
    setDiff(null);
    setPreviewError(null);
    setImportResult(null);
    if (!f) return;

    // 文件大小校验(20MB,比后端单文件 10MB 略宽裕)
    if (f.size > 20 * 1024 * 1024) {
      setPreviewError("文件过大,上限 20MB");
      return;
    }
    if (!f.name.toLowerCase().endsWith(".json")) {
      setPreviewError("仅支持 .json 配置文件");
      return;
    }

    // 自动调用 preview
    setPreviewing(true);
    try {
      const r = await adminApi.previewImportConfig(f);
      setDiff(r);
    } catch (err) {
      setPreviewError(
        err instanceof Error ? err.message : "Diff 预览失败,请检查文件格式",
      );
    } finally {
      setPreviewing(false);
    }
  };

  const handleApplyImport = async () => {
    if (!file) return;
    setApplying(true);
    try {
      const r = await adminApi.importConfig(file);
      setImportResult(r);
      toast.success(r.message);
      onApplied?.();
      // 不立即关闭对话框,展示结果摘要供用户确认
    } catch (err) {
      toast.error(`导入失败:${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setApplying(false);
    }
  };

  const handleClose = (v: boolean) => {
    if (!v) reset();
    onOpenChange(v);
  };

  return (
    <Dialog open={open} onOpenChange={handleClose}>
      <DialogContent className="max-w-4xl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Upload className="h-4 w-4 text-primary" />
            导入配置
          </DialogTitle>
          <DialogDescription>
            上传导出的 JSON 配置文件,系统将对比当前配置生成 Diff 预览。
            敏感字段(密钥)在导出时已脱敏,导入时自动跳过脱敏值,保留目标环境原值。
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-3 py-2">
          {/* 文件选择 */}
          <div className="space-y-1.5">
            <Label className="text-xs">配置 JSON 文件</Label>
            <Input
              ref={fileInputRef}
              type="file"
              accept=".json"
              onChange={handleFileChange}
              disabled={previewing || applying}
            />
            {file && (
              <p className="text-[11px] text-muted-foreground">
                已选择:{file.name} ({(file.size / 1024).toFixed(1)} KB)
              </p>
            )}
          </div>

          {/* 错误提示 */}
          {previewError && (
            <div className="flex items-center gap-2 rounded-md border border-danger/40 bg-danger/10 px-3 py-2 text-xs text-danger">
              <AlertCircle className="h-3.5 w-3.5 shrink-0" />
              {previewError}
            </div>
          )}

          {/* 加载中 */}
          {previewing && (
            <div className="flex items-center justify-center py-6 text-sm text-muted-foreground">
              <Loader2 className="mr-2 h-4 w-4 animate-spin" />
              正在生成 Diff 预览...
            </div>
          )}

          {/* Diff 预览 */}
          {diff && !importResult && (
            <div className="space-y-2">
              <div className="text-xs font-medium text-foreground">
                <GitCompareArrows className="mr-1 inline h-3.5 w-3.5" />
                变更预览(共 {diff.changes.length} 项)
              </div>
              <ConfigImportDiffViewer diff={diff} />
            </div>
          )}

          {/* 导入结果 */}
          {importResult && (
            <div className="space-y-2 rounded-md border border-success/40 bg-success/10 p-3 text-xs">
              <div className="flex items-center gap-2 font-medium text-success">
                <CheckCircle2 className="h-4 w-4" />
                导入成功
              </div>
              <p className="text-foreground/80">{importResult.message}</p>
              <p className="text-[11px] text-muted-foreground">
                跳过脱敏字段 {importResult.skipped_masked} 个(保留目标环境原值)
              </p>
            </div>
          )}

          {/* 安全提示 */}
          {!importResult && (
            <div className="rounded-md border border-info/30 bg-info/10 px-3 py-2 text-[11px] text-info">
              <ShieldCheck className="mr-1 inline h-3 w-3" />
              所有导入操作将写入审计日志,可在「审计日志」页面追溯。敏感字段以脱敏值提交时不会覆盖原值。
            </div>
          )}
        </div>

        <DialogFooter className="gap-2">
          <Button variant="outline" onClick={() => handleClose(false)}>
            {importResult ? "关闭" : "取消"}
          </Button>
          {!importResult && (
            <Button
              onClick={handleApplyImport}
              disabled={!file || !diff || applying || diff.changes.length === 0}
              className="gap-1.5"
            >
              {applying ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Upload className="h-4 w-4" />
              )}
              {applying ? "应用中..." : `确认导入(${diff?.changes.length ?? 0} 项变更)`}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export default function AdminConfigPage() {
  return (
    <Suspense fallback={<ConfigSkeleton />}>
      <AdminConfigContent />
    </Suspense>
  );
}

/** SSR / Suspense 降级时展示的骨架。 */
function ConfigSkeleton() {
  return (
    <div className="flex min-h-[40vh] items-center justify-center">
      <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
    </div>
  );
}

/** 实际渲染逻辑;用 useSearchParams 读取 ?tab= 实现深链直达指定 Tab。
 *  合法 tab 值:models / exchanges / risk / notifications / system / im / keys / telegram。
 *  非法值或缺失时回退到 models。
 */
const VALID_TABS = ["models", "exchanges", "risk", "notifications", "system", "im", "keys", "telegram", "smtp"] as const;

function AdminConfigContent() {
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const queryTab = searchParams.get("tab") ?? "";
  const initialTab = (VALID_TABS as readonly string[]).includes(queryTab) ? queryTab : "models";
  const [activeTab, setActiveTab] = useState<string>(initialTab);
  const [importOpen, setImportOpen] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [refreshKey, setRefreshKey] = useState(0);
  const t = useTranslations("adminConfigPage");

  /** 切换 Tab 时同步到 URL(?tab=xxx),便于深链分享与重定向复用。 */
  const handleTabChange = useCallback(
    (value: string) => {
      setActiveTab(value);
      const params = new URLSearchParams(searchParams.toString());
      params.set("tab", value);
      router.replace(`${pathname}?${params.toString()}`, { scroll: false });
    },
    [router, pathname, searchParams],
  );

  /** 导出全量配置(脱敏),触发浏览器下载 JSON 文件。 */
  const handleExport = async () => {
    setExporting(true);
    try {
      const bundle = await adminApi.exportConfig();
      const json = JSON.stringify(bundle, null, 2);
      const blob = new Blob([json], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      const ts = new Date().toISOString().replace(/[:.]/g, "-").slice(0, 19);
      a.href = url;
      a.download = `quantflow-config-${ts}.json`;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      URL.revokeObjectURL(url);
      toast.success(`配置已导出(${Object.keys(bundle.config).length} 个配置段)`);
    } catch (err) {
      toast.error(`导出失败:${err instanceof Error ? err.message : String(err)}`);
    } finally {
      setExporting(false);
    }
  };

  /** 导入成功后:关闭对话框 + 强制刷新所有 Tab。 */
  const handleApplied = useCallback(() => {
    setRefreshKey((k) => k + 1);
  }, []);

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<SlidersHorizontal className="h-5 w-5" />}
      actions={
        /* 移动端 390px 视口:按钮只显图标,桌面显图标+文字;
         * 高权限 Badge 移动端隐藏(信息非关键,避免挤兑)。 */
        <div className="flex items-center gap-1.5">
          <Button
            variant="outline"
            size="sm"
            onClick={handleExport}
            disabled={exporting}
            title={t("actions.exportHint")}
            className="h-8 px-2 sm:px-3"
          >
            {exporting ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Download className="h-3.5 w-3.5" />
            )}
            <span className="hidden sm:inline">{t("actions.export")}</span>
          </Button>
          <Button
            variant="outline"
            size="sm"
            onClick={() => setImportOpen(true)}
            title={t("actions.importHint")}
            className="h-8 px-2 sm:px-3"
          >
            <Upload className="h-3.5 w-3.5" />
            <span className="hidden sm:inline">{t("actions.import")}</span>
          </Button>
          <Button
            variant="outline"
            size="sm"
            onClick={() => setRefreshKey((k) => k + 1)}
            title={t("actions.refreshHint")}
            className="h-8 px-2 sm:px-3"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            <span className="hidden sm:inline">{t("actions.refresh")}</span>
          </Button>
          <Badge variant="warning" className="hidden gap-1.5 sm:flex">
            <SlidersHorizontal className="h-3.5 w-3.5" />
            {t("privileged")}
          </Badge>
        </div>
      }
    >
      <ConfigImportDialog
        open={importOpen}
        onOpenChange={setImportOpen}
        onApplied={handleApplied}
      />

      <Tabs value={activeTab} onValueChange={handleTabChange} key={refreshKey}>
        {/* S-移动端菜单修复(2026-07-27):9 Tab 全 grid 网格,无横滑/堆叠。
         * 移动端 grid-cols-3(3×3 网格);平板 grid-cols-5(5+4 两行);桌面 lg:grid-cols-9(一行完整显示)。
         * 来源:用户需求"固定 2*2 或 1*4 显示完的,不要下滑菜单"。 */}
        <TabsList className="grid h-auto w-full grid-cols-3 gap-1 p-1 sm:grid-cols-5 lg:grid-cols-9">
          <TabsTrigger value="models" className="gap-1 justify-center px-2 py-2 text-xs">
            <Brain className="h-3.5 w-3.5" />
            <span>{t("tabs.models")}</span>
          </TabsTrigger>
          <TabsTrigger value="exchanges" className="gap-1 justify-center px-2 py-2 text-xs">
            <Building className="h-3.5 w-3.5" />
            <span>{t("tabs.exchanges")}</span>
          </TabsTrigger>
          <TabsTrigger value="risk" className="gap-1 justify-center px-2 py-2 text-xs">
            <ShieldCheck className="h-3.5 w-3.5" />
            <span>{t("tabs.risk")}</span>
          </TabsTrigger>
          <TabsTrigger value="notifications" className="gap-1 justify-center px-2 py-2 text-xs">
            <Bell className="h-3.5 w-3.5" />
            <span>{t("tabs.notifications")}</span>
          </TabsTrigger>
          <TabsTrigger value="system" className="gap-1 justify-center px-2 py-2 text-xs">
            <Settings className="h-3.5 w-3.5" />
            <span>{t("tabs.system")}</span>
          </TabsTrigger>
          <TabsTrigger value="im" className="gap-1 justify-center px-2 py-2 text-xs">
            <MessageSquare className="h-3.5 w-3.5" />
            <span>{t("tabs.im")}</span>
          </TabsTrigger>
          <TabsTrigger value="keys" className="gap-1 justify-center px-2 py-2 text-xs">
            <Key className="h-3.5 w-3.5" />
            <span>{t("tabs.keys")}</span>
          </TabsTrigger>
          <TabsTrigger value="telegram" className="gap-1 justify-center px-2 py-2 text-xs">
            <Send className="h-3.5 w-3.5" />
            <span>{t("tabs.telegram")}</span>
          </TabsTrigger>
          <TabsTrigger value="smtp" className="gap-1 justify-center px-2 py-2 text-xs">
            <Bell className="h-3.5 w-3.5" />
            <span>{t("tabs.smtp")}</span>
          </TabsTrigger>
        </TabsList>

        {/* 模型配置 */}
        <TabsContent value="models">
            <VisualConfigEditor
              title="模型配置"
              description="DeepSeek 主模型 + 免费模型路由配置 / 语义缓存 / 限流参数"
              loadFn={adminApi.getModelsConfig}
              saveFn={adminApi.updateModelsConfig}
              schema={MODELS_SCHEMA}
            />
        </TabsContent>

        {/* 交易所配置 */}
        <TabsContent value="exchanges">
            <VisualConfigEditor
              title="交易所配置"
              description="支持的交易所 / testnet 覆盖 / 连接超时 / 限流开关"
              loadFn={adminApi.getExchangesConfig}
              saveFn={adminApi.updateExchangesConfig}
              schema={EXCHANGES_SCHEMA}
            />
        </TabsContent>

        {/* 风控规则 */}
        <TabsContent value="risk">
            <RiskRulesTab />
        </TabsContent>

        {/* 通知模板 */}
        <TabsContent value="notifications">
            <NotificationTemplatesTab />
        </TabsContent>

        {/* 系统参数 */}
        <TabsContent value="system">
            <VisualConfigEditor
              title="系统参数"
              description="环境 / 调试 / 限流窗口 / 行情总线 / Token 过期 等"
              loadFn={adminApi.getSystemConfig}
              saveFn={adminApi.updateSystemConfig}
              schema={SYSTEM_SCHEMA}
            />
        </TabsContent>

        {/* IM 配置(飞书 + Telegram) */}
        <TabsContent value="im">
            <ImConfigTab />
        </TabsContent>

        {/* API Key 管理 */}
        <TabsContent value="keys">
            <KeysTab />
        </TabsContent>

        {/* Telegram 机器人配置 */}
        <TabsContent value="telegram">
            <TelegramConfigTab />
        </TabsContent>

        {/* SMTP 邮件配置(QF-SOLO-018 S-3) */}
        <TabsContent value="smtp">
            <SMTPConfigTab />
        </TabsContent>
      </Tabs>
    </PageShell>
  );
}
