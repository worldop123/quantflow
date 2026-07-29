"use client";

import * as React from "react";
import { useRouter } from "next/navigation";
import {
  AlertCircle,
  AlertTriangle,
  Loader2,
  X,
  Cpu,
  Boxes,
  Plug,
  Coins,
  ShieldAlert,
  Target,
  Search,
  Check,
  ChevronDown,
  RefreshCw,
  Info,
  Sparkles,
  Key,
  ExternalLink,
  ShieldCheck,
  CandlestickChart,
  Layers,
  SlidersHorizontal,
} from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Badge } from "@/components/ui/badge";
import { Switch } from "@/components/ui/switch";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Card,
  CardContent,
  CardHeader,
  CardTitle,
  CardDescription,
} from "@/components/ui/card";
import { ScrollArea } from "@/components/ui/scroll-area";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import {
  AlertDialog,
  AlertDialogContent,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogCancel,
  AlertDialogAction,
} from "@/components/ui/alert-dialog";
import {
  type ConnectorPlugin,
  type StrategyPlugin,
  type AIEnginePlugin,
  type AIEngineModel,
  type TradeType,
  type RiskLevel,
  type TraderCreateInput,
  type ConfigSchema,
  type ConfigSchemaProperty,
  type Trader,
  type InstrumentItem,
  type ApiKey,
  pluginsApi,
  tradersApi,
  instrumentsApi,
  keysApi,
  api,
  rlApi,
  type PresetModel,
} from "@/lib/api";
import { cn } from "@/lib/utils";
import { useTranslations, useLocale } from "next-intl";

/* -------------------- 插件回退数据(后端未就绪时使用) -------------------- */

/** 本地扩展:带英文翻译的配置模式属性(仅回退数据使用,不修改 lib/api.ts)。 */
type LocalizedSchemaProperty = ConfigSchemaProperty & {
  title_en?: string;
  description_en?: string;
};

/** 本地扩展:带英文翻译的策略插件(仅回退数据使用)。 */
type LocalizedStrategyPlugin = StrategyPlugin & {
  description_en?: string;
  category_en?: string;
  config_schema?: Omit<ConfigSchema, "properties"> & {
    properties: Record<string, LocalizedSchemaProperty>;
  };
};

const FALLBACK_CONNECTORS: ConnectorPlugin[] = [
  {
    id: "binance",
    name: "Binance",
    trade_types: ["spot", "futures"],
    symbols: ["BTC/USDT", "ETH/USDT", "BNB/USDT", "SOL/USDT", "XRP/USDT"],
    testnet_supported: true,
  },
  {
    id: "okx",
    name: "OKX",
    trade_types: ["spot", "futures", "options"],
    symbols: ["BTC/USDT", "ETH/USDT", "SOL/USDT", "DOGE/USDT", "TON/USDT"],
    testnet_supported: true,
  },
  {
    id: "bybit",
    name: "Bybit",
    trade_types: ["spot", "futures"],
    symbols: ["BTC/USDT", "ETH/USDT", "SOL/USDT", "ARB/USDT", "OP/USDT"],
    testnet_supported: true,
  },
  {
    id: "gate",
    name: "Gate.io",
    trade_types: ["spot", "futures"],
    symbols: ["BTC/USDT", "ETH/USDT", "GT/USDT", "SOL/USDT"],
    testnet_supported: false,
  },
];

const FALLBACK_STRATEGIES: LocalizedStrategyPlugin[] = [
  {
    id: "trend-follow",
    name: "trend-follow",
    display_name: "趋势跟踪",
    display_name_en: "Trend Following",
    description: "基于均线与动量的趋势跟踪策略",
    description_en: "Moving average and momentum-based trend following strategy",
    category: "趋势",
    category_en: "Trend",
    config_schema: {
      type: "object",
      properties: {
        fast_period: {
          type: "integer",
          title: "快线周期",
          title_en: "Fast Period",
          default: 12,
          minimum: 1,
          maximum: 200,
        },
        slow_period: {
          type: "integer",
          title: "慢线周期",
          title_en: "Slow Period",
          default: 26,
          minimum: 1,
          maximum: 400,
        },
        signal_period: {
          type: "integer",
          title: "信号周期",
          title_en: "Signal Period",
          default: 9,
          minimum: 1,
          maximum: 100,
        },
        side: {
          type: "string",
          title: "交易方向",
          title_en: "Trade Direction",
          default: "both",
          enum: ["long", "short", "both"],
        },
        use_trailing_stop: {
          type: "boolean",
          title: "启用移动止损",
          title_en: "Enable Trailing Stop",
          default: true,
        },
      },
      required: ["fast_period", "slow_period"],
    },
    default_params: {
      fast_period: 12,
      slow_period: 26,
      signal_period: 9,
      side: "both",
      use_trailing_stop: true,
    },
  },
  {
    id: "grid",
    name: "grid",
    display_name: "网格交易",
    display_name_en: "Grid",
    description: "区间震荡行情中的网格套利策略",
    description_en: "Grid arbitrage strategy for ranging markets",
    category: "网格",
    category_en: "Grid",
    config_schema: {
      type: "object",
      properties: {
        grid_count: {
          type: "integer",
          title: "网格数量",
          title_en: "Grid Count",
          default: 10,
          minimum: 2,
          maximum: 100,
        },
        upper_price: {
          type: "number",
          title: "价格上界",
          title_en: "Upper Price Bound",
          default: 0,
          minimum: 0,
        },
        lower_price: {
          type: "number",
          title: "价格下界",
          title_en: "Lower Price Bound",
          default: 0,
          minimum: 0,
        },
        geometric: {
          type: "boolean",
          title: "等比网格",
          title_en: "Geometric Grid",
          default: false,
        },
      },
      required: ["grid_count"],
    },
    default_params: {
      grid_count: 10,
      upper_price: 0,
      lower_price: 0,
      geometric: false,
    },
  },
  {
    id: "arbitrage",
    name: "arbitrage",
    display_name: "跨期套利",
    display_name_en: "Arbitrage",
    description: "利用价差进行低风险套利",
    description_en: "Low-risk arbitrage exploiting price spreads",
    category: "套利",
    category_en: "Arbitrage",
    config_schema: {
      type: "object",
      properties: {
        spread_threshold: {
          type: "number",
          title: "触发价差(%)",
          title_en: "Spread Trigger (%)",
          default: 0.5,
          minimum: 0,
          maximum: 100,
        },
        hold_seconds: {
          type: "integer",
          title: "持仓时长(秒)",
          title_en: "Hold Duration (sec)",
          default: 60,
          minimum: 1,
        },
      },
      required: ["spread_threshold"],
    },
    default_params: { spread_threshold: 0.5, hold_seconds: 60 },
  },
  {
    id: "ai_adaptive",
    name: "ai_adaptive",
    display_name: "AI 自决策",
    display_name_en: "AI Adaptive",
    description: "调用 TradingAgents 多智能体引擎自动决策,评级映射为买卖信号",
    description_en: "Calls TradingAgents multi-agent engine for auto-decisions; ratings mapped to buy/sell signals",
    category: "AI",
    category_en: "AI",
    config_schema: {
      type: "object",
      properties: {
        symbol: {
          type: "string",
          title: "目标交易对",
          title_en: "Target Symbol",
          default: "BTC/USDT",
          description: "填 ALL 遍历全币种择优执行",
          description_en: "Set ALL to scan all symbols and pick the best",
        },
        debate_rounds: {
          type: "integer",
          title: "辩论轮数",
          title_en: "Debate Rounds",
          default: 1,
          minimum: 1,
          maximum: 3,
        },
        risk_discuss_rounds: {
          type: "integer",
          title: "风控辩论轮数",
          title_en: "Risk Debate Rounds",
          default: 1,
          minimum: 1,
          maximum: 3,
        },
        analysis_interval_sec: {
          type: "integer",
          title: "分析间隔(秒)",
          title_en: "Analysis Interval (sec)",
          default: 300,
          minimum: 1,
          description: "多智能体分析最小间隔,避免每轮决策都触发 LLM",
          description_en: "Minimum interval between multi-agent analyses to avoid LLM calls every cycle",
        },
        max_positions: {
          type: "integer",
          title: "最大持仓数",
          title_en: "Max Positions",
          default: 10,
          minimum: 1,
        },
        amount_per_position_usd: {
          type: "number",
          title: "单仓预算(USD)",
          title_en: "Budget Per Position (USD)",
          default: 100,
          minimum: 0,
        },
        max_concurrent_analysis: {
          type: "integer",
          title: "最大并发分析数",
          title_en: "Max Concurrent Analyses",
          default: 5,
          minimum: 1,
          description: "ALL 模式下并发调用决策引擎的上限",
          description_en: "Upper limit on concurrent decision engine calls in ALL mode",
        },
      },
      required: [],
    },
    default_params: {
      symbol: "BTC/USDT",
      debate_rounds: 1,
      risk_discuss_rounds: 1,
      analysis_interval_sec: 300,
      max_positions: 10,
      amount_per_position_usd: 100,
      max_concurrent_analysis: 5,
    },
  },
  {
    id: "rl_strategy",
    name: "rl_strategy",
    display_name: "RL 强化学习",
    display_name_en: "RL Strategy",
    description: "基于 PPO 模型预测目标仓位;无自有模型时自动回退预置通用模型(SD-3)",
    description_en: "PPO model predicts target positions; auto-falls back to preset generic model when no custom model (SD-3)",
    category: "AI",
    category_en: "AI",
    config_schema: {
      type: "object",
      properties: {
        symbol: {
          type: "string",
          title: "目标交易对",
          title_en: "Target Symbol",
          default: "BTC/USDT",
        },
        timeframe: {
          type: "string",
          title: "K 线周期",
          title_en: "Timeframe",
          default: "1h",
        },
        model_path: {
          type: "string",
          title: "模型路径(可选)",
          title_en: "Model Path (optional)",
          description: "留空时自动使用预置通用模型(BTC/ETH 1h)",
          description_en: "Leave empty to auto-use preset generic model (BTC/ETH 1h)",
          default: "",
        },
        amount: {
          type: "number",
          title: "每次开仓数量",
          title_en: "Order Quantity",
          default: 0.01,
          minimum: 0,
        },
        window: {
          type: "integer",
          title: "观察回看窗口",
          title_en: "Lookback Window",
          default: 20,
          minimum: 5,
        },
        weight_threshold: {
          type: "number",
          title: "权重偏差阈值",
          title_en: "Weight Deviation Threshold",
          default: 0.05,
          minimum: 0,
        },
      },
      required: ["symbol", "amount"],
    },
    default_params: {
      symbol: "BTC/USDT",
      timeframe: "1h",
      model_path: "",
      amount: 0.01,
      window: 20,
      weight_threshold: 0.05,
    },
  },
];

/** 构造回退用的 models_by_usage(DeepSeek Flash 决策 + Pro 分析/进化)。 */
function _fallbackModelsByUsage(models: string[]): Partial<{
  decision: AIEngineModel[];
  analysis: AIEngineModel[];
  evolution: AIEngineModel[];
}> {
  const make = (mid: string, usage: "decision" | "analysis" | "evolution") => {
    const label = { decision: "Decision", analysis: "Analysis", evolution: "Evolution" }[usage];
    return {
      id: mid,
      name: mid,
      usage,
      usage_label: label,
      description: `${mid} · ${label} usage`,
    };
  };
  return {
    decision: models.map((m) => make(m, "decision")),
    analysis: models.map((m) => make(m, "analysis")),
    evolution: models.map((m) => make(m, "evolution")),
  };
}

const _FALLBACK_DS_MODELS = ["deepseek-v4-flash", "deepseek-v4-pro"];

const FALLBACK_AI_ENGINES: AIEnginePlugin[] = [
  {
    id: "deepseek",
    name: "DeepSeek",
    description: "DeepSeek LLM decision engine (Flash for fast decisions + Pro for deep analysis and strategy evolution)",
    llm_models: _FALLBACK_DS_MODELS,
    models_by_usage: _fallbackModelsByUsage(_FALLBACK_DS_MODELS),
  },
];

/* ----------------------------- 表单值 ------------------------------ */

interface FormValues {
  name: string;
  exchange: string;
  trade_type: TradeType;
  symbols: string[];
  strategy_plugin: string;
  strategy_params: Record<string, unknown>;
  ai_engine_plugin: string;
  /** 决策模型(2026-07-25 三选器之一,要求低延迟)。 */
  decision_model: string;
  /** 分析模型(要求深度推理)。 */
  analysis_model: string;
  /** 策略进化模型(要求长上下文+推理)。 */
  evolution_model: string;
  /** 绑定的用户 API Key id(2026-07-25,为空时提示去配置)。 */
  api_key_id: string;
  risk_level: RiskLevel;
  capital_usd: string;
  /** testnet 已废弃为独立 toggle:由 api_key_id 的 Key 推导。保留字段仅为向后兼容提交。 */
  testnet: boolean;
  take_profit_pct: string;
  stop_loss_pct: string;
  auto_start: boolean;
  /** K 线周期配置模式(2026-07-27):auto=AI 全自动 / all=全部时间段 / manual=手动指定。 */
  kline_mode: "auto" | "all" | "manual";
  /** manual 模式下用户手动选中的周期列表(如 ["1m","1h"]);auto/all 模式下仅作回显。 */
  kline_timeframes: string[];
  /** 每个 timeframe 投喂的 K 线根数(字符串形式,提交时转 number;50-2000)。 */
  kline_limit: string;
}

const DEFAULT_VALUES: FormValues = {
  name: "",
  exchange: "",
  trade_type: "spot",
  symbols: [],
  strategy_plugin: "",
  strategy_params: {},
  ai_engine_plugin: "",
  decision_model: "",
  analysis_model: "",
  evolution_model: "",
  api_key_id: "",
  risk_level: "medium",
  capital_usd: "1000",
  testnet: false,
  take_profit_pct: "10",
  stop_loss_pct: "5",
  auto_start: false,
  // 2026-07-27:K 线周期配置默认值。
  // - kline_mode 默认 "auto"(AI 全自动决策),契合用户"AI 全自动"诉求;
  // - kline_timeframes 默认 ["1m","1h"](manual 模式回显用,与后端默认一致);
  // - kline_limit 默认 "300"(与后端 DEFAULT_KLINE_LIMIT 一致,兼顾速度与数据量)。
  kline_mode: "auto",
  kline_timeframes: ["1m", "1h"],
  kline_limit: "300",
};

/** 策略展示名:按 locale 选 display_name / display_name_en,回退 name(技术 id)。 */
function strategyDisplayName(s: StrategyPlugin, locale: string): string {
  if (locale === "en" && s.display_name_en) return s.display_name_en;
  return s.display_name || s.name;
}

/** 策略描述:按 locale 选 description / description_en。 */
function strategyDescription(s: StrategyPlugin, locale: string): string | undefined {
  const ls = s as LocalizedStrategyPlugin;
  if (locale === "en" && ls.description_en) return ls.description_en;
  return s.description;
}

/** 策略分类:按 locale 选 category / category_en。 */
function strategyCategory(s: StrategyPlugin, locale: string): string | undefined {
  const ls = s as LocalizedStrategyPlugin;
  if (locale === "en" && ls.category_en) return ls.category_en;
  return s.category;
}

/* ------------------------- 动态策略参数渲染 ------------------------- */

function defaultsFromSchema(
  schema?: ConfigSchema,
): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  if (!schema?.properties) return out;
  for (const [key, prop] of Object.entries(schema.properties)) {
    out[key] = prop.default ?? (prop.type === "boolean" ? false : "");
  }
  return out;
}

function ParamField({
  name,
  prop,
  value,
  onChange,
}: {
  name: string;
  prop: ConfigSchemaProperty;
  value: unknown;
  onChange: (v: unknown) => void;
}) {
  const t = useTranslations("traderForm");
  const locale = useLocale();
  const lp = prop as LocalizedSchemaProperty;
  const label = (locale === "en" && lp.title_en) ? lp.title_en : (prop.title ?? name);
  const description = (locale === "en" && lp.description_en) ? lp.description_en : prop.description;
  const id = `param-${name}`;

  if (prop.type === "boolean") {
    return (
      <div className="flex items-center justify-between rounded-md border border-input bg-background/40 px-3 py-2">
        <div className="space-y-0.5 pr-3">
          <Label htmlFor={id} className="text-xs">
            {label}
          </Label>
          {description && (
            <p className="text-[11px] text-muted-foreground">
              {description}
            </p>
          )}
        </div>
        <Switch
          id={id}
          checked={Boolean(value)}
          onCheckedChange={onChange}
        />
      </div>
    );
  }

  if (prop.type === "string" && prop.enum && prop.enum.length > 0) {
    return (
      <div className="space-y-1.5">
        <Label htmlFor={id} className="text-xs">
          {label}
        </Label>
        <Select value={String(value ?? "")} onValueChange={onChange}>
          <SelectTrigger id={id} className="h-8 text-xs">
            <SelectValue placeholder={t("selectPlaceholder")} />
          </SelectTrigger>
          <SelectContent>
            {prop.enum.map((opt) => (
              <SelectItem key={String(opt)} value={String(opt)}>
                {String(opt)}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        {description && (
          <p className="text-[11px] text-muted-foreground">{description}</p>
        )}
      </div>
    );
  }

  const isNumber = prop.type === "number" || prop.type === "integer";
  return (
    <div className="space-y-1.5">
      <Label htmlFor={id} className="text-xs">
        {label}
      </Label>
      <Input
        id={id}
        type={isNumber ? "number" : "text"}
        value={value === undefined || value === null ? "" : String(value)}
        min={prop.minimum}
        max={prop.maximum}
        step={prop.type === "integer" ? 1 : prop.multipleOf}
        onChange={(e) =>
          onChange(
            isNumber
              ? e.target.value === ""
                ? ""
                : Number(e.target.value)
              : e.target.value,
          )
        }
        className="h-8 text-xs"
      />
      {description && (
        <p className="text-[11px] text-muted-foreground">{description}</p>
      )}
    </div>
  );
}

/** 继承型参数字段:只读展示从表单顶部自动继承的值(symbol/exchange),
 *  不再让用户手动填,消除"新建交易员选过交易对/交易所,策略参数里又填一遍"的重复配置。
 *  值为空时显示占位提示(引导用户去上方选择交易对/交易所)。 */
function InheritedParamField({
  name,
  prop,
  value,
}: {
  name: string;
  prop: ConfigSchemaProperty;
  value: unknown;
}) {
  const t = useTranslations("traderForm");
  const label = prop.title ?? name;
  const display = value === undefined || value === null ? "" : String(value);
  const isEmpty = !display;
  return (
    <div className="space-y-1.5">
      <Label
        htmlFor={`param-${name}`}
        className="flex items-center gap-1.5 text-xs text-muted-foreground"
      >
        <Check className="h-3 w-3 shrink-0 text-success" />
        {label}
      </Label>
      <div className="flex h-8 items-center rounded-md border border-success/30 bg-success/5 px-2.5">
        {isEmpty ? (
          <span className="text-[11px] italic text-muted-foreground">
            {t("strategyParams.inheritedEmpty")}
          </span>
        ) : (
          <span className="truncate font-mono text-xs text-foreground">
            {display}
          </span>
        )}
      </div>
      <p className="text-[11px] text-muted-foreground">
        {t("strategyParams.inheritedHint")}
      </p>
    </div>
  );
}

/* ------------------------------- 表单 ------------------------------ */

export interface TraderFormProps {
  /** 提交:由调用方执行真实 API 调用,返回创建/更新后的交易员(失败返回 undefined)。 */
  onSubmit: (values: TraderCreateInput) => Promise<Trader | void>;
  /** 提交并完成后续(启动/热加载)后的回调(如跳转列表)。 */
  onSubmitted?: (trader: Trader) => void;
  onCancel?: () => void;
  submitting?: boolean;
  submitLabel?: string;
  className?: string;
  /** 编辑模式:传入交易员 id,提交后走热加载/重启流程。 */
  traderId?: string;
}

/** 全币种占位符(不限币种),选中后提交 symbols=["ALL"]。 */
const ALL_SYMBOL = "ALL";

/** 交易所支持的全部标准 K 线周期(2026-07-27 用户需求)。
 *  与后端 ``ai.kline_config.ALL_STANDARD_TIMEFRAMES`` 保持一致,
 *  供 "manual" 模式下用户多选;按短→长周期排序便于挑选。 */
const STANDARD_TIMEFRAMES: readonly string[] = [
  "1m", "3m", "5m", "15m", "30m",
  "1h", "2h", "4h", "6h", "8h", "12h",
  "1d", "3d", "1w", "1M",
];

/** "auto" 模式下 AI 全自动决策使用的周期组合(与后端 AUTO_TIMEFRAMES 一致)。
 *  供 UI 回显"AI 将使用哪些周期"提示,实际展开由后端 resolve_kline_timeframes 完成。 */
const AUTO_TIMEFRAMES_PREVIEW: readonly string[] = ["5m", "15m", "1h", "4h", "1d"];

/** 实盘安全资金阈值(USD):用户明确要求"实盘小额测试"。
 *  实盘 + 资金 > 该阈值 → 显示"建议先 ≤ $100 小额验证"提示;
 *  实盘 + auto_start → 需勾选风险确认 + 弹窗二次确认。
 *  数值与文案的"$100"硬编码联动,改动需同步 i18n 文案。 */
const MAINNET_SAFE_CAPITAL_USD = 100;

/** 派生策略参数 symbol 字段值:从表单顶部已选交易对导出,避免用户重复填写。
 *  - 含 ALL → "ALL"(全币种择优)
 *  - 单个 → 该交易对
 *  - 多个 → 逗号拼接
 *  - 空 → 空串(校验会拦截) */
function deriveSymbolParam(symbols: string[]): string {
  if (symbols.includes(ALL_SYMBOL)) return "ALL";
  if (symbols.length === 0) return "";
  if (symbols.length === 1) return symbols[0];
  return symbols.join(",");
}

/** 策略参数中需自动继承表单顶部选择的字段名集合。
 *  这些字段不再让用户手动填,提交时由表单顶部 symbols/exchange 自动派生,
 *  消除"新建交易员选过交易对/交易所,策略参数里又填一遍"的重复配置。 */
const INHERITED_PARAM_KEYS = new Set(["symbol", "exchange"]);

interface FormNotice {
  type: "success" | "info" | "warning" | "error";
  message: string;
  action?: { label: string; onClick: () => void };
}

export function TraderForm({
  onSubmit,
  onSubmitted,
  onCancel,
  submitting,
  submitLabel,
  className,
  traderId,
}: TraderFormProps) {
  const router = useRouter();
  const t = useTranslations("traderForm");
  const tc = useTranslations("common");
  const locale = useLocale();
  const effectiveSubmitLabel = submitLabel ?? t("submitLabelDefault");
  const [values, setValues] = React.useState<FormValues>(DEFAULT_VALUES);
  const [errors, setErrors] = React.useState<Record<string, string>>({});

  const [connectors, setConnectors] = React.useState<ConnectorPlugin[]>([]);
  const [strategies, setStrategies] = React.useState<StrategyPlugin[]>([]);
  const [aiEngines, setAIEngines] = React.useState<AIEnginePlugin[]>([]);
  const [pluginsLoading, setPluginsLoading] = React.useState(true);

  // 交易对(Instrument)拉取状态
  const [instruments, setInstruments] = React.useState<InstrumentItem[]>([]);
  const [instrumentsLoading, setInstrumentsLoading] = React.useState(false);
  const [instrumentsError, setInstrumentsError] = React.useState<string | null>(
    null,
  );
  const [symbolMenuOpen, setSymbolMenuOpen] = React.useState(false);
  const [symbolSearch, setSymbolSearch] = React.useState("");

  // 用户 API Key 列表(2026-07-25):用于交易员绑定用户自己的交易所 Key。
  // 按当前选中的交易所过滤;testnet 标签从 Key 的 is_testnet 推导,不再有独立 toggle。
  const [apiKeys, setApiKeys] = React.useState<ApiKey[]>([]);
  const [apiKeysLoading, setApiKeysLoading] = React.useState(false);

  // 策略参数折叠
  const [paramsOpen, setParamsOpen] = React.useState(true);

  // SD-3:RL 预置模型可用性(选 RL 策略时展示)
  const [presetModels, setPresetModels] = React.useState<PresetModel[]>([]);

  // 提交后通知(编辑模式热加载/重启提示)
  const [notice, setNotice] = React.useState<FormNotice | null>(null);

  // 2026-07-25 实盘人性化保护:实盘 + auto_start 需显式风险确认,避免误操作烧真钱。
  // 1) ackRisk:勾选"我已知晓实盘将使用真实资金,风险自担"(仅 实盘+auto_start 时显示)
  // 2) showMainnetConfirm:通过 validate 后弹二次确认弹窗,展示 4 项确认要点
  // 3) confirmItems:弹窗内 4 项独立勾选(全部勾选才允许最终提交)
  // 4) pendingPayloadRef:缓存待提交 payload,弹窗通过后才真正调用 onSubmit
  const [ackRisk, setAckRisk] = React.useState(false);
  const [showMainnetConfirm, setShowMainnetConfirm] = React.useState(false);
  const [confirmItems, setConfirmItems] = React.useState<boolean[]>([
    false,
    false,
    false,
    false,
  ]);
  const pendingPayloadRef = React.useRef<TraderCreateInput | null>(null);

  // QF-S6-2026(2026-07-26):3 步向导状态。原 6 段 Card 平铺改为 3 步分步流程,
  // 每步只渲染对应 Card,降低用户认知负担(用户明确要求"≤3 步,人性化整洁简便")。
  // - step 1:账户与连接(basic + apiKey)
  // - step 2:标的与策略(symbols + strategy)
  // - step 3:AI 与风控(ai + capital + auto_start + 提交)
  const [step, setStep] = React.useState<1 | 2 | 3>(1);
  // 当前步骤的校验错误(切换步骤时清空,避免上一步错误残留显示)
  const [stepErrors, setStepErrors] = React.useState<Record<string, string>>({});

  /** 校验单步必填项,返回该步是否可推进(不写入全局 errors,只返回结果 + 错误对象)。
   *  与 validate() 区别:validate() 校验全部字段用于最终提交;
   *  validateStep() 只校验当前步字段,用于"下一步"按钮启用判断。 */
  function validateStep(s: 1 | 2 | 3): {
    ok: boolean;
    errors: Record<string, string>;
  } {
    const e: Record<string, string> = {};
    if (s === 1) {
      if (!values.name.trim()) e.name = t("validations.nameRequired");
      if (!values.exchange) e.exchange = t("validations.exchangeRequired");
      if (!values.api_key_id) e.api_key_id = t("validations.apiKeyRequired");
    } else if (s === 2) {
      if (values.symbols.length === 0)
        e.symbols = t("validations.symbolsRequired");
      if (!values.strategy_plugin)
        e.strategy_plugin = t("validations.strategyRequired");
      // 2026-07-27:K 线配置校验
      // - manual 模式必须至少选 1 个周期(auto/all 模式无需手选)
      // - kline_limit 必须在 50-2000 之间
      if (
        values.kline_mode === "manual" &&
        values.kline_timeframes.length === 0
      )
        e.kline_timeframes = t("validations.klineTimeframesRequired");
      const kl = Number(values.kline_limit);
      if (
        !values.kline_limit ||
        Number.isNaN(kl) ||
        kl < 50 ||
        kl > 2000
      )
        e.kline_limit = t("validations.klineLimitInvalid");
    } else if (s === 3) {
      if (!values.ai_engine_plugin)
        e.ai_engine_plugin = t("validations.aiEngineRequired");
      if (!values.decision_model)
        e.decision_model = t("validations.decisionModelRequired");
      if (!values.analysis_model)
        e.analysis_model = t("validations.analysisModelRequired");
      if (!values.evolution_model)
        e.evolution_model = t("validations.evolutionModelRequired");
      const capital = Number(values.capital_usd);
      if (!values.capital_usd || Number.isNaN(capital) || capital <= 0)
        e.capital_usd = t("validations.capitalInvalid");
      const tp = Number(values.take_profit_pct);
      if (Number.isNaN(tp) || tp < 0 || tp > 100)
        e.take_profit_pct = t("validations.takeProfitInvalid");
      const sl = Number(values.stop_loss_pct);
      if (Number.isNaN(sl) || sl < 0 || sl > 100)
        e.stop_loss_pct = t("validations.stopLossInvalid");
      if (needsRiskAck && !ackRisk)
        e.ackRisk = t("sections.apiKey.ackRiskRequired");
    }
    return { ok: Object.keys(e).length === 0, errors: e };
  }

  /** 当前步是否可推进(实时计算,用于"下一步"按钮 disabled 与进度条完成态)。 */
  const currentStepOk = validateStep(step).ok;

  /** 推进到下一步:校验通过才推进,失败则把错误写入 stepErrors 显示。 */
  function goNext() {
    const { ok, errors } = validateStep(step);
    if (!ok) {
      setStepErrors(errors);
      setErrors((prev) => ({ ...prev, ...errors }));
      return;
    }
    setStepErrors({});
    setErrors((prev) => {
      // 清空当前步字段的错误(避免残留),保留其他步错误
      const next = { ...prev };
      const stepFields =
        step === 1
          ? ["name", "exchange", "api_key_id"]
          : step === 2
            ? ["symbols", "strategy_plugin", "kline_timeframes", "kline_limit"]
            : [
                "ai_engine_plugin",
                "decision_model",
                "analysis_model",
                "evolution_model",
                "capital_usd",
                "take_profit_pct",
                "stop_loss_pct",
                "ackRisk",
              ];
      for (const f of stepFields) delete next[f];
      return next;
    });
    if (step < 3) setStep((s) => (s + 1) as 1 | 2 | 3);
    // 滚动到顶部,让用户看到新步骤
    if (typeof window !== "undefined") {
      window.scrollTo({ top: 0, behavior: "smooth" });
    }
  }

  /** 回到上一步:不清空错误(用户可能想回看),只切换 step。 */
  function goPrev() {
    setStepErrors({});
    if (step > 1) setStep((s) => (s - 1) as 1 | 2 | 3);
    if (typeof window !== "undefined") {
      window.scrollTo({ top: 0, behavior: "smooth" });
    }
  }

  /** 跳转到指定步骤(仅允许跳到已完成或当前步骤,不允许跳过未完成步骤)。 */
  function goToStep(target: 1 | 2 | 3) {
    // 只允许向回跳(到已完成的步骤)或停留在当前
    if (target <= step) {
      setStep(target);
      setStepErrors({});
      if (typeof window !== "undefined") {
        window.scrollTo({ top: 0, behavior: "smooth" });
      }
    }
  }

  // 加载插件数据(后端未就绪时回退到内置数据,保证表单可用)
  React.useEffect(() => {
    let cancelled = false;
    (async () => {
      setPluginsLoading(true);
      // 使用 allSettled:单个插件源失败时降级到内置数据,不阻断表单初始化
      const [cR, sR, aR] = await Promise.allSettled([
        pluginsApi.listConnectors(),
        pluginsApi.listStrategies(),
        pluginsApi.listAIEngines(),
      ]);
      if (cancelled) return;
      const c = cR.status === "fulfilled" ? cR.value : null;
      const s = sR.status === "fulfilled" ? sR.value : null;
      const a = aR.status === "fulfilled" ? aR.value : null;
      const conn = c && c.length ? c : FALLBACK_CONNECTORS;
      const strat = s && s.length ? s : FALLBACK_STRATEGIES;
      const ai = a && a.length ? a : FALLBACK_AI_ENGINES;
      setConnectors(conn);
      setStrategies(strat);
      setAIEngines(ai);
      // 初始化三个模型选择器:优先取 models_by_usage.decision[0],回退 llm_models[0]
      const firstEngine = ai[0];
      const mbu = firstEngine?.models_by_usage;
      const defaultDecision =
        mbu?.decision?.[0]?.id || firstEngine?.llm_models[0] || "";
      const defaultAnalysis =
        mbu?.analysis?.[0]?.id || mbu?.decision?.[0]?.id || defaultDecision;
      const defaultEvolution =
        mbu?.evolution?.[0]?.id || mbu?.analysis?.[0]?.id || defaultDecision;
      setValues((v) => ({
        ...v,
        exchange: v.exchange || conn[0]?.name || "",
        trade_type:
          v.trade_type && conn[0]?.trade_types.includes(v.trade_type)
            ? v.trade_type
            : conn[0]?.trade_types[0] ?? "spot",
        strategy_plugin: v.strategy_plugin || strat[0]?.id || "",
        strategy_params:
          v.strategy_plugin || strat[0]?.id
            ? v.strategy_params
            : defaultsFromSchema(strat[0]?.config_schema),
        ai_engine_plugin: v.ai_engine_plugin || firstEngine?.id || "",
        decision_model: v.decision_model || defaultDecision,
        analysis_model: v.analysis_model || defaultAnalysis,
        evolution_model: v.evolution_model || defaultEvolution,
      }));
      setPluginsLoading(false);
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  // SD-3:加载 RL 预置模型清单(用于 RL 策略选中时展示"预置可用"标识)
  React.useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const resp = await rlApi.getPresetModels();
        if (!cancelled && resp?.available) {
          setPresetModels(resp.items);
        }
      } catch {
        // 预置模型 API 不可用时不影响表单主流程(降级为无标识)
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  // 当前选中的连接器(用于联动交易类型与交易对)
  const activeConnector = connectors.find((c) => c.name === values.exchange);
  const availableTradeTypes = activeConnector?.trade_types ?? [
    "spot",
    "futures",
    "options",
  ];
  const activeExchangeId = activeConnector?.id;

  // 当前选中的策略(用于动态渲染参数表单)
  const activeStrategy = strategies.find(
    (s) => s.id === values.strategy_plugin,
  );

  // 当前选中的 AI 引擎(用于按用途渲染三个模型选择器)
  const activeAIEngine = aiEngines.find(
    (e) => e.id === values.ai_engine_plugin,
  );
  const activeModelsByUsage = activeAIEngine?.models_by_usage;

  // 当前选中交易所对应的 API Key 列表(按 exchange id 过滤)
  // 后端 ApiKey.exchange 为枚举值(如 "binance"),connectors[].id 也是交易所 id(如 "binance")
  // 但 connectors[].name 是展示名(如 "Binance");需用 activeExchangeId(id)匹配 Key.exchange
  const availableApiKeys = React.useMemo(
    () => apiKeys.filter((k) => k.exchange.toLowerCase() === (activeExchangeId || "").toLowerCase()),
    [apiKeys, activeExchangeId],
  );
  const activeApiKey = availableApiKeys.find((k) => k.id === values.api_key_id);
  // testnet 由所选 API Key 推导(绑了 Key 就以 Key 为准;无 Key 时为 false)
  const derivedTestnet = activeApiKey?.is_testnet ?? false;

  // 2026-07-25 实盘人性化派生量:
  // - isMainnet:已选实盘 Key(用于触发资金阈值提示与风险确认)
  // - capitalNum:分配资金数值(用于与 MAINNET_SAFE_CAPITAL_USD 比较)
  // - isCapitalOverSafe:实盘 + 资金 > $100,显示加粗"建议先小额"提示
  // - needsRiskAck:实盘 + auto_start,需勾选确认 + 弹窗二次确认才能提交
  const isMainnet = !!activeApiKey && !derivedTestnet;
  const capitalNum = Number(values.capital_usd) || 0;
  const isCapitalOverSafe =
    isMainnet && capitalNum > MAINNET_SAFE_CAPITAL_USD;
  const needsRiskAck = isMainnet && values.auto_start;

  // 切换 API Key(实盘 → 模拟盘 或反之)时,重置风险确认状态,
  // 避免用户在实盘勾过确认后切到模拟盘再切回实盘时残留勾选状态。
  React.useEffect(() => {
    setAckRisk(false);
    setConfirmItems([false, false, false, false]);
  }, [values.api_key_id, values.auto_start]);

  // 拉取用户全部 API Key(用于交易员绑定用户自己的交易所 Key)
  React.useEffect(() => {
    let cancelled = false;
    (async () => {
      setApiKeysLoading(true);
      try {
        const keys = await keysApi.list();
        if (!cancelled) setApiKeys(keys ?? []);
      } catch {
        // API Key 列表加载失败不阻断表单(降级为空列表,提示去配置)
        if (!cancelled) setApiKeys([]);
      } finally {
        if (!cancelled) setApiKeysLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  // 拉取某交易所全部活跃交易对(供多选)
  const loadInstruments = React.useCallback(
    (exchangeId: string, isTestnet: boolean) => {
      setInstrumentsLoading(true);
      setInstrumentsError(null);
      instrumentsApi
        .listAll(exchangeId, isTestnet)
        .then((items) => setInstruments(items))
        .catch((err) => {
          setInstrumentsError(
            err instanceof Error ? err.message : t("loadInstrumentsFailed"),
          );
          setInstruments([]);
        })
        .finally(() => setInstrumentsLoading(false));
    },
    [t],
  );

  // 交易所/网络变更后自动拉取该交易所全部活跃交易对
  // testnet 由所选 API Key 推导(derivedTestnet),不再读 values.testnet
  React.useEffect(() => {
    if (!activeExchangeId) return;
    loadInstruments(activeExchangeId, derivedTestnet);
  }, [activeExchangeId, derivedTestnet, loadInstruments]);

  // 通知自动消失(成功/信息类)
  React.useEffect(() => {
    if (!notice || notice.type === "warning" || notice.type === "error") return;
    const t = setTimeout(() => setNotice(null), 5000);
    return () => clearTimeout(t);
  }, [notice]);

  // 切换交易所:校验当前交易类型是否仍受支持,并清空已选交易对 + API Key 绑定
  function handleExchangeChange(name: string) {
    const conn = connectors.find((c) => c.name === name);
    const types = conn?.trade_types ?? ["spot"];
    const nextType = types.includes(values.trade_type)
      ? values.trade_type
      : types[0];
    // 切换交易所时清空已绑定的 API Key(不同交易所的 Key 不通用)
    setValues((v) => ({
      ...v,
      exchange: name,
      trade_type: nextType,
      symbols: [],
      api_key_id: "",
    }));
    setSymbolSearch("");
    setSymbolMenuOpen(false);
  }

  // 切换策略:重置策略参数为该策略的默认值,并展开参数面板
  function handleStrategyChange(id: string) {
    const strat = strategies.find((s) => s.id === id);
    setValues((v) => {
      // 2026-07-25 人性化:策略参数里的 symbol/exchange 自动继承表单顶部已选值,
      // 不让用户在策略参数里重复填一遍交易对/交易所。
      const params = { ...defaultsFromSchema(strat?.config_schema) };
      const props = strat?.config_schema?.properties ?? {};
      if (props.symbol) params.symbol = deriveSymbolParam(v.symbols);
      if (props.exchange) params.exchange = v.exchange;
      return {
        ...v,
        strategy_plugin: id,
        strategy_params: params,
      };
    });
    setParamsOpen(true);
  }

  // 2026-07-25 人性化:表单顶部 symbols/exchange 变化时,自动同步到策略参数的
  // symbol/exchange(仅当当前策略 schema 含该字段),消除重复配置。
  // 用户改选交易对/交易所后,策略参数里的目标交易对/交易所立即跟随更新,
  // 无需手动再填一遍。
  React.useEffect(() => {
    const props = activeStrategy?.config_schema?.properties;
    if (!props) return;
    setValues((v) => {
      let changed = false;
      const params = { ...v.strategy_params };
      if (props.symbol) {
        const next = deriveSymbolParam(v.symbols);
        if (params.symbol !== next) {
          params.symbol = next;
          changed = true;
        }
      }
      if (props.exchange && params.exchange !== v.exchange) {
        params.exchange = v.exchange;
        changed = true;
      }
      return changed ? { ...v, strategy_params: params } : v;
    });
  }, [values.symbols, values.exchange, activeStrategy]);

  // 切换 AI 引擎:按用途重置三个模型选择器(优先 models_by_usage,回退 llm_models)
  function handleAIEngineChange(id: string) {
    const engine = aiEngines.find((e) => e.id === id);
    const mbu = engine?.models_by_usage;
    const dec = mbu?.decision?.[0]?.id || engine?.llm_models[0] || "";
    const ana = mbu?.analysis?.[0]?.id || mbu?.decision?.[0]?.id || dec;
    const evo = mbu?.evolution?.[0]?.id || mbu?.analysis?.[0]?.id || dec;
    setValues((v) => ({
      ...v,
      ai_engine_plugin: id,
      decision_model: dec,
      analysis_model: ana,
      evolution_model: evo,
    }));
  }

  /* ----------------------- 交易对多选逻辑 ----------------------- */
  const symbolOptions = React.useMemo(
    () => Array.from(new Set(instruments.map((i) => i.symbol))).sort(),
    [instruments],
  );
  const filteredSymbols = React.useMemo(() => {
    const q = symbolSearch.trim().toUpperCase();
    if (!q) return symbolOptions;
    return symbolOptions.filter((s) => s.toUpperCase().includes(q));
  }, [symbolOptions, symbolSearch]);

  const isAllSelected = values.symbols.includes(ALL_SYMBOL);
  const allFilteredSelected =
    filteredSymbols.length > 0 &&
    filteredSymbols.every((s) => values.symbols.includes(s));

  function toggleAllSymbol() {
    setValues((v) => ({
      ...v,
      symbols: v.symbols.includes(ALL_SYMBOL) ? [] : [ALL_SYMBOL],
    }));
    setSymbolSearch("");
  }
  function toggleSymbol(sym: string) {
    setValues((v) => {
      if (v.symbols.includes(sym)) {
        return { ...v, symbols: v.symbols.filter((s) => s !== sym) };
      }
      // 选择具体交易对时清除 ALL(全币种与指定币种互斥)
      const rest = v.symbols.filter((s) => s !== ALL_SYMBOL);
      return { ...v, symbols: [...rest, sym] };
    });
  }
  function toggleSelectAll() {
    setValues((v) => {
      if (allFilteredSelected) {
        return { ...v, symbols: [] };
      }
      const merged = Array.from(
        new Set([...v.symbols.filter((s) => s !== ALL_SYMBOL), ...filteredSymbols]),
      );
      return { ...v, symbols: merged };
    });
  }
  function removeSymbol(sym: string) {
    setValues((v) => ({ ...v, symbols: v.symbols.filter((s) => s !== sym) }));
  }

  function setParam(key: string, val: unknown) {
    setValues((v) => ({
      ...v,
      strategy_params: { ...v.strategy_params, [key]: val },
    }));
  }

  function validate(): boolean {
    const e: Record<string, string> = {};
    if (!values.name.trim()) e.name = t("validations.nameRequired");
    if (!values.exchange) e.exchange = t("validations.exchangeRequired");
    if (values.symbols.length === 0) e.symbols = t("validations.symbolsRequired");
    if (!values.strategy_plugin) e.strategy_plugin = t("validations.strategyRequired");
    if (!values.ai_engine_plugin) e.ai_engine_plugin = t("validations.aiEngineRequired");
    if (!values.decision_model) e.decision_model = t("validations.decisionModelRequired");
    if (!values.analysis_model) e.analysis_model = t("validations.analysisModelRequired");
    if (!values.evolution_model) e.evolution_model = t("validations.evolutionModelRequired");
    // API Key 必选:用户必须绑定自己的交易所 Key(不再用系统配置的 Key)
    if (!values.api_key_id) {
      e.api_key_id = t("validations.apiKeyRequired");
    }
    // 2026-07-25 实盘人性化:实盘 + auto_start 必须先勾选风险确认才能提交
    // (只校验勾选状态,二次确认弹窗在 handleSubmit 内打开)
    if (needsRiskAck && !ackRisk) {
      e.ackRisk = t("sections.apiKey.ackRiskRequired");
    }
    const capital = Number(values.capital_usd);
    if (!values.capital_usd || Number.isNaN(capital) || capital <= 0)
      e.capital_usd = t("validations.capitalInvalid");
    const tp = Number(values.take_profit_pct);
    if (Number.isNaN(tp) || tp < 0 || tp > 100)
      e.take_profit_pct = t("validations.takeProfitInvalid");
    const sl = Number(values.stop_loss_pct);
    if (Number.isNaN(sl) || sl < 0 || sl > 100)
      e.stop_loss_pct = t("validations.stopLossInvalid");
    // 2026-07-27:K 线配置最终提交校验(与 validateStep step2 一致)
    if (
      values.kline_mode === "manual" &&
      values.kline_timeframes.length === 0
    )
      e.kline_timeframes = t("validations.klineTimeframesRequired");
    const kl = Number(values.kline_limit);
    if (!values.kline_limit || Number.isNaN(kl) || kl < 50 || kl > 2000)
      e.kline_limit = t("validations.klineLimitInvalid");
    setErrors(e);
    return Object.keys(e).length === 0;
  }

  // 编辑模式:提交后热加载配置(后端无 reload 端点时提示重启)
  async function applyHotReload() {
    if (!traderId) return;
    try {
      await api.post(`/api/v1/traders/${traderId}/reload`);
      setNotice({
        type: "success",
        message: t("notice.hotReloadSuccess"),
      });
    } catch {
      setNotice({
        type: "warning",
        message: t("notice.hotReloadFallback"),
        action: { label: t("notice.restartLabel"), onClick: handleRestart },
      });
    }
  }
  async function handleRestart() {
    if (!traderId) return;
    try {
      await tradersApi.start(traderId);
      setNotice({ type: "success", message: t("notice.restartSuccess") });
    } catch (err) {
      setNotice({
        type: "error",
        message: err instanceof Error ? err.message : t("notice.restartFailed"),
      });
    }
  }

  /** 构造提交 payload(从表单当前值派生)。 */
  function buildPayload(): TraderCreateInput {
    return {
      name: values.name.trim(),
      exchange: values.exchange,
      trade_type: values.trade_type,
      symbols: values.symbols,
      strategy_plugin: values.strategy_plugin,
      strategy_params: values.strategy_params,
      ai_engine_plugin: values.ai_engine_plugin,
      // 2026-07-25:按用途三选器提交(decision/analysis/evolution);
      // llm_model 字段已废弃,后端 TraderCreateSchema 优先读 decision_model,
      // 为兼容老调用方仍保留 llm_model 可选字段,此处不再传。
      decision_model: values.decision_model,
      analysis_model: values.analysis_model,
      evolution_model: values.evolution_model,
      api_key_id: values.api_key_id || undefined,
      risk_level: values.risk_level,
      capital_usd: Number(values.capital_usd),
      testnet: derivedTestnet,
      take_profit_pct: Number(values.take_profit_pct),
      stop_loss_pct: Number(values.stop_loss_pct),
      // 2026-07-27:K 线周期配置提交。
      // - kline_timeframes:按模式展开为后端可识别的标记
      //   auto → ["auto"] / all → ["all"] / manual → 用户选中的周期数组
      //   后端 resolve_kline_timeframes 会把 ["auto"]/["all"] 展开为实际周期组合。
      // - kline_limit:每个周期投喂的 K 线根数(50-2000),后端 Field 已校验范围。
      kline_timeframes:
        values.kline_mode === "auto"
          ? ["auto"]
          : values.kline_mode === "all"
            ? ["all"]
            : values.kline_timeframes.length > 0
              ? values.kline_timeframes
              : undefined,
      kline_limit: Number(values.kline_limit) || undefined,
      auto_start: values.auto_start,
    };
  }

  /** 实际执行提交(已通过校验与二次确认)。 */
  async function doActualSubmit(payload: TraderCreateInput) {
    try {
      const trader = await onSubmit(payload);
      if (!trader) return; // 父组件已处理错误
      if (traderId) {
        await applyHotReload();
      } else if (values.auto_start && trader.id) {
        // 后端创建时已按 auto_start 自动启动;若状态仍为 stopped/error 再保险调用一次
        if (trader.status === "stopped" || trader.status === "error") {
          try {
            await tradersApi.start(trader.id);
          } catch {
            /* 启动失败不阻断,后端已记录 */
          }
        }
      }
      onSubmitted?.(trader);
    } catch {
      // onSubmit 抛出由父组件处理
    } finally {
      // 关闭确认弹窗 + 重置待提交缓存(无论成功失败)
      pendingPayloadRef.current = null;
      setShowMainnetConfirm(false);
      setConfirmItems([false, false, false, false]);
    }
  }

  async function handleSubmit(ev: React.FormEvent) {
    ev.preventDefault();
    if (!validate()) return;
    const payload = buildPayload();

    // 2026-07-25 实盘人性化:实盘 + auto_start 需弹窗二次确认
    // (用户已勾选 ackRisk 才走到这里;弹窗内 4 项独立勾选全部通过才执行真正提交)
    if (needsRiskAck) {
      pendingPayloadRef.current = payload;
      setShowMainnetConfirm(true);
      return;
    }
    await doActualSubmit(payload);
  }

  /** 二次确认弹窗:用户勾完 4 项确认 → 点击"确认启动实盘" → 真正提交。 */
  async function handleMainnetConfirm() {
    const payload = pendingPayloadRef.current;
    if (!payload) {
      setShowMainnetConfirm(false);
      return;
    }
    await doActualSubmit(payload);
  }

  const fieldError = (k: string) =>
    errors[k] ? (
      <p className="flex items-center gap-1 text-[11px] text-danger">
        <AlertCircle className="h-3 w-3" />
        {errors[k]}
      </p>
    ) : null;

  // 渲染交易对选项行(sym 为 ALL_SYMBOL 时走全币种切换)
  function renderSymbolRow(sym: string, label?: string, special?: boolean) {
    const checked = values.symbols.includes(sym);
    return (
      <button
        key={sym}
        type="button"
        onClick={() => (special ? toggleAllSymbol() : toggleSymbol(sym))}
        className={cn(
          "flex w-full items-center gap-2 px-2.5 py-1.5 text-left text-xs transition-colors hover:bg-accent",
          special && "border-b border-border/60 bg-muted/30",
        )}
      >
        <span
          className={cn(
            "flex h-4 w-4 shrink-0 items-center justify-center rounded border",
            checked
              ? "border-primary bg-primary text-primary-foreground"
              : "border-border bg-background",
          )}
        >
          {checked && <Check className="h-3 w-3" />}
        </span>
        <span
          className={cn(
            "flex-1 truncate font-mono",
            special && "font-sans font-medium",
          )}
        >
          {label ?? sym}
        </span>
      </button>
    );
  }

  return (
    <form onSubmit={handleSubmit} className={cn("space-y-4", className)}>
      {/* QF-S6-2026(2026-07-26):3 步进度条导航 — 替代原 6 段锚点跳转。
          - 已完成步骤(绿圈勾号)可点击回退;
          - 当前步骤(蓝圈高亮)不可跳过;
          - 未完成步骤(灰圈)不可点击;
          - 移动端:进度条横滑,标签隐藏只显示数字+图标;
          - 顶部显示步骤标题与描述,让用户知道当前在做什么。
          用户明确要求"≤3 步,人性化整洁简便"。 */}
      <div className="sticky top-0 z-20 -mx-1 mb-3 rounded-lg border border-border bg-card/95 p-3 backdrop-blur-card">
        {/* 步骤进度条 */}
        <div className="flex items-center gap-1 sm:gap-2">
          {([
            {
              n: 1 as const,
              title: t("stepper.step1.title"),
              shortTitle: t("stepper.step1.shortTitle"),
              desc: t("stepper.step1.desc"),
              icon: Plug,
            },
            {
              n: 2 as const,
              title: t("stepper.step2.title"),
              shortTitle: t("stepper.step2.shortTitle"),
              desc: t("stepper.step2.desc"),
              icon: Boxes,
            },
            {
              n: 3 as const,
              title: t("stepper.step3.title"),
              shortTitle: t("stepper.step3.shortTitle"),
              desc: t("stepper.step3.desc"),
              icon: Cpu,
            },
          ]).map((s, i) => {
            const Icon = s.icon;
            const isCompleted = step > s.n;
            const isCurrent = step === s.n;
            const isUpcoming = step < s.n;
            // 已完成 = 当前步已通过校验且不是当前步;或回退过的步
            const canClick = step > s.n; // 只允许向回跳
            return (
              <div key={s.n} className="flex flex-1 items-center">
                {/* 圆圈+标签按钮 */}
                <button
                  type="button"
                  onClick={() => canClick && goToStep(s.n)}
                  disabled={!canClick}
                  className={cn(
                    "group flex min-w-0 flex-1 items-center gap-1.5 rounded-md px-1.5 py-1 text-left transition-colors sm:gap-2 sm:px-2",
                    canClick
                      ? "cursor-pointer hover:bg-accent/40"
                      : "cursor-default",
                  )}
                  title={s.title}
                >
                  {/* 圆圈:已完成(绿勾)/当前(蓝数字+脉冲)/未完成(灰数字) */}
                  <span
                    className={cn(
                      "flex h-6 w-6 shrink-0 items-center justify-center rounded-full border-2 text-[11px] font-bold transition-all sm:h-7 sm:w-7 sm:text-xs",
                      isCompleted &&
                        "border-success bg-success text-success-foreground",
                      isCurrent &&
                        "border-primary bg-primary/10 text-primary ring-2 ring-primary/20",
                      isUpcoming &&
                        "border-border bg-background/40 text-muted-foreground",
                    )}
                  >
                    {isCompleted ? (
                      <Check className="h-3 w-3 sm:h-3.5 sm:w-3.5" />
                    ) : (
                      <Icon className="h-3 w-3 sm:h-3.5 sm:w-3.5" />
                    )}
                  </span>
                  {/* 标签:桌面端显示完整标题,移动端只显示 shortTitle */}
                  <span className="min-w-0 flex-1">
                    <span
                      className={cn(
                        "block truncate text-[11px] font-medium sm:text-xs",
                        isCurrent
                          ? "text-foreground"
                          : isCompleted
                            ? "text-success"
                            : "text-muted-foreground",
                      )}
                    >
                      <span className="sm:hidden">{s.shortTitle}</span>
                      <span className="hidden sm:inline">{s.title}</span>
                    </span>
                    {/* 当前步骤显示描述,其他隐藏(节省空间) */}
                    {isCurrent && (
                      <span className="hidden truncate text-[11px] text-muted-foreground sm:block">
                        {s.desc}
                      </span>
                    )}
                  </span>
                </button>
                {/* 连接线(最后一个步骤不显示) */}
                {i < 2 && (
                  <div
                    className={cn(
                      "mx-0.5 h-0.5 w-3 shrink-0 rounded-full transition-colors sm:w-6",
                      step > s.n ? "bg-success" : "bg-border",
                    )}
                  />
                )}
              </div>
            );
          })}
        </div>
        {/* 移动端:当前步骤描述单独一行显示(桌面端已在上方显示) */}
        <div className="mt-2 flex items-center justify-between sm:hidden">
          <span className="text-[11px] text-muted-foreground">
            {step === 1 && t("stepper.step1.desc")}
            {step === 2 && t("stepper.step2.desc")}
            {step === 3 && t("stepper.step3.desc")}
          </span>
          <span className="shrink-0 text-[11px] font-medium text-primary">
            {t("stepper.stepIndicator", { current: step, total: 3 })}
          </span>
        </div>
        {/* 桌面端:右侧步骤计数 */}
        <div className="mt-1 hidden items-center justify-end sm:flex">
          <span className="text-[11px] font-medium text-primary">
            {t("stepper.stepIndicator", { current: step, total: 3 })}
          </span>
        </div>
      </div>

      {/* QF-S6-2026:步骤 1 — 账户与连接(basic + apiKey)。
          只在 step===1 时渲染,降低用户认知负担。 */}
      {step === 1 && (
        <>
      {/* 基本信息 */}
      <Card id="trader-form-section-basic">
        <CardHeader className="p-4 pb-3">
          <CardTitle className="flex items-center gap-2">
            <Plug className="h-4 w-4 text-primary" />
            {t("sections.basic.title")}
          </CardTitle>
          <CardDescription>{t("sections.basic.desc")}</CardDescription>
        </CardHeader>
        <CardContent className="grid gap-4 p-4 pt-0 sm:grid-cols-2">
          <div className="space-y-1.5">
            <Label htmlFor="name">{t("fields.name")}</Label>
            <Input
              id="name"
              placeholder={t("fields.namePlaceholder")}
              value={values.name}
              onChange={(e) =>
                setValues((v) => ({ ...v, name: e.target.value }))
              }
            />
            {fieldError("name")}
          </div>
          <div className="space-y-1.5">
            <Label>{t("fields.exchange")}</Label>
            <Select
              value={values.exchange}
              onValueChange={handleExchangeChange}
              disabled={pluginsLoading}
            >
              <SelectTrigger>
                <SelectValue placeholder={t("fields.exchangePlaceholder")} />
              </SelectTrigger>
              <SelectContent>
                {connectors.map((c) => (
                  <SelectItem key={c.id} value={c.name}>
                    {c.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            {fieldError("exchange")}
          </div>
          <div className="space-y-1.5 sm:col-span-2">
            <Label>{t("fields.tradeType")}</Label>
            <TooltipProvider>
              <div className="flex flex-wrap gap-2">
                {(["spot", "futures", "options"] as TradeType[]).map((tt) => {
                  const supported = availableTradeTypes.includes(tt);
                  const active = values.trade_type === tt;
                  const ttLabel =
                    tt === "spot"
                      ? t("tradeType.spot")
                      : tt === "futures"
                        ? t("tradeType.futures")
                        : t("tradeType.options");
                  return (
                    <Tooltip key={tt}>
                      <TooltipTrigger asChild>
                        <button
                          type="button"
                          disabled={!supported}
                          onClick={() =>
                            setValues((v) => ({ ...v, trade_type: tt }))
                          }
                          className={cn(
                            "rounded-md border px-3 py-1.5 text-xs font-medium transition-colors",
                            active
                              ? "border-primary bg-primary/15 text-primary"
                              : supported
                                ? "border-border bg-transparent text-muted-foreground hover:bg-accent hover:text-foreground"
                                : "cursor-not-allowed border-border/50 text-muted-foreground/40",
                          )}
                        >
                          {ttLabel}
                        </button>
                      </TooltipTrigger>
                      {!supported && (
                        <TooltipContent>{t("fields.tradeTypeUnsupported")}</TooltipContent>
                      )}
                    </Tooltip>
                  );
                })}
              </div>
            </TooltipProvider>
          </div>
        </CardContent>
      </Card>

      {/* 交易所账号 (API Key) — 按已选交易所筛选,实盘/模拟盘清晰区分 */}
      <Card>
        <CardHeader className="p-4 pb-3">
          <CardTitle className="flex items-center gap-2">
            <Key className="h-4 w-4 text-primary" />
            {t("sections.apiKey.title")}
          </CardTitle>
          <CardDescription>{t("sections.apiKey.desc")}</CardDescription>
        </CardHeader>
        <CardContent className="space-y-2 p-4 pt-0">
          {/* 未选交易所:提示先选 */}
          {!activeExchangeId ? (
            <div className="flex items-center gap-2 rounded-md border border-dashed border-border bg-muted/20 p-4 text-xs text-muted-foreground">
              <Info className="h-3.5 w-3.5 shrink-0" />
              {t("sections.apiKey.selectFirst")}
            </div>
          ) : apiKeysLoading ? (
            <div className="flex items-center gap-2 rounded-md border border-border bg-muted/20 p-4 text-xs text-muted-foreground">
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
              {t("sections.apiKey.loading")}
            </div>
          ) : availableApiKeys.length === 0 ? (
            /* 该交易所未配置任何 Key:醒目空状态 + 去配置按钮 */
            <div className="space-y-2 rounded-md border border-warning/40 bg-warning/5 p-4">
              <div className="flex items-center gap-2 text-xs font-medium text-warning">
                <AlertCircle className="h-3.5 w-3.5 shrink-0" />
                {t("sections.apiKey.empty")}
              </div>
              <p className="text-[11px] text-muted-foreground">
                {t("sections.apiKey.emptyHint")}
              </p>
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="h-7 gap-1"
                onClick={() => router.push("/api-keys")}
              >
                <ExternalLink className="h-3 w-3" />
                {t("sections.apiKey.goConfig")}
              </Button>
            </div>
          ) : (
            /* 有 Key:卡片列表,单选 */
            <div className="space-y-2">
              {availableApiKeys.map((k) => {
                const selected = k.id === values.api_key_id;
                const isTestnet = k.is_testnet;
                // 2026-07-25 实盘人性化:实盘卡片左侧加红色竖条 + 加粗边框,
                // 让用户在视觉上一眼区分"这是真钱"。模拟盘保持原样 + 加"推荐首次"小标。
                return (
                  <button
                    key={k.id}
                    type="button"
                    onClick={() =>
                      setValues((v) => ({ ...v, api_key_id: k.id }))
                    }
                    className={cn(
                      "relative flex w-full flex-col gap-2 overflow-hidden rounded-md border p-3 pl-4 text-left transition-colors",
                      selected
                        ? isTestnet
                          ? "border-success bg-success/5 ring-1 ring-success/30"
                          : "border-warning bg-warning/5 ring-1 ring-warning/40"
                        : "border-border bg-background/40 hover:bg-accent/30",
                      // 实盘卡片左侧 4px 红色竖条,模拟盘左侧 4px 绿色竖条
                      "before:absolute before:inset-y-0 before:left-0 before:w-1",
                      isTestnet
                        ? "before:bg-success"
                        : "before:bg-warning",
                    )}
                  >
                    {/* 第一行:label + 实盘/模拟盘 badge + 选中指示 */}
                    <div className="flex items-center gap-2">
                      <span
                        className={cn(
                          "flex h-4 w-4 shrink-0 items-center justify-center rounded-full border",
                          selected
                            ? isTestnet
                              ? "border-success bg-success text-success-foreground"
                              : "border-warning bg-warning text-warning-foreground"
                            : "border-border",
                        )}
                      >
                        {selected && <Check className="h-2.5 w-2.5" />}
                      </span>
                      <span className="min-w-0 flex-1 truncate text-xs font-medium text-foreground">
                        {k.label || k.masked_key || k.id}
                      </span>
                      {/* 模拟盘"推荐首次使用"小标 */}
                      {isTestnet && (
                        <Badge
                          variant="info"
                          className="shrink-0 gap-1 text-[11px]"
                        >
                          <Sparkles className="h-2.5 w-2.5" />
                          {t("sections.apiKey.recommendedFirst")}
                        </Badge>
                      )}
                      <Badge
                        variant={isTestnet ? "success" : "warning"}
                        className="shrink-0 gap-1 text-[11px]"
                      >
                        {isTestnet ? (
                          <ShieldCheck className="h-2.5 w-2.5" />
                        ) : (
                          <AlertTriangle className="h-2.5 w-2.5" />
                        )}
                        {isTestnet
                          ? t("sections.apiKey.testnet")
                          : t("sections.apiKey.mainnet")}
                      </Badge>
                    </div>
                    {/* 第二行:脱敏 key + 权限 */}
                    <div className="flex flex-wrap items-center gap-1.5 pl-6">
                      <code className="rounded bg-muted/40 px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground">
                        {k.masked_key || "—"}
                      </code>
                      {k.permissions && Object.keys(k.permissions).length > 0 && (
                        <span className="flex flex-wrap gap-1">
                          {k.permissions.read && (
                            <Badge variant="outline" className="text-[11px]">
                              {t("sections.apiKey.permRead")}
                            </Badge>
                          )}
                          {k.permissions.trade && (
                            <Badge variant="outline" className="text-[11px]">
                              {t("sections.apiKey.permTrade")}
                            </Badge>
                          )}
                          {k.permissions.withdraw && (
                            <Badge variant="danger" className="text-[11px]">
                              {t("sections.apiKey.permWithdraw")}
                            </Badge>
                          )}
                        </span>
                      )}
                    </div>
                    {/* 第三行:实盘/模拟盘提示 */}
                    <p
                      className={cn(
                        "flex items-center gap-1 pl-6 text-[11px]",
                        isTestnet ? "text-success" : "text-warning",
                      )}
                    >
                      {isTestnet ? (
                        <ShieldCheck className="h-3 w-3 shrink-0" />
                      ) : (
                        <AlertTriangle className="h-3 w-3 shrink-0" />
                      )}
                      {isTestnet
                        ? t("sections.apiKey.testnetSafe")
                        : t("sections.apiKey.mainnetWarning")}
                    </p>
                  </button>
                );
              })}
              {/* 新建 Key 快捷入口 */}
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="h-7 gap-1 text-xs text-muted-foreground"
                onClick={() => router.push("/api-keys")}
              >
                <ExternalLink className="h-3 w-3" />
                {t("sections.apiKey.addNew")}
              </Button>
            </div>
          )}
          {fieldError("api_key_id")}
        </CardContent>
      </Card>
        </>
      )}

      {/* QF-S6-2026:步骤 2 — 标的与策略(symbols + strategy)。 */}
      {step === 2 && (
        <>
      {/* 交易对 */}
      <Card>
        <CardHeader className="p-4 pb-3">
          <CardTitle className="flex items-center gap-2">
            <Coins className="h-4 w-4 text-primary" />
            {t("sections.symbols.title")}
          </CardTitle>
          <CardDescription>{t("sections.symbols.desc")}</CardDescription>
        </CardHeader>
        <CardContent className="space-y-3 p-4 pt-0">
          {/* 多选触发器 + 下拉面板 */}
          <div className="relative">
            <button
              type="button"
              onClick={() => setSymbolMenuOpen((o) => !o)}
              disabled={instrumentsLoading && instruments.length === 0}
              className="flex h-9 w-full items-center justify-between rounded-md border border-input bg-background/40 px-3 text-left text-xs transition-colors hover:bg-accent/40 disabled:cursor-not-allowed disabled:opacity-60"
            >
              <span className="flex min-w-0 items-center gap-2 truncate text-muted-foreground">
                {instrumentsLoading && instruments.length === 0 ? (
                  <>
                    <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin" />
                    {t("symbols.loading")}
                  </>
                ) : isAllSelected ? (
                  <Badge variant="info" className="font-mono">
                    {t("symbols.allSymbols")}
                  </Badge>
                ) : values.symbols.length > 0 ? (
                  <span className="truncate text-foreground">
                    {t("symbols.selected", { count: values.symbols.length })}
                  </span>
                ) : (
                  t("symbols.clickToSelect")
                )}
              </span>
              <ChevronDown
                className={cn(
                  "h-4 w-4 shrink-0 text-muted-foreground transition-transform",
                  symbolMenuOpen && "rotate-180",
                )}
              />
            </button>

            {symbolMenuOpen && (
              <>
                <div
                  className="fixed inset-0 z-40"
                  onClick={() => setSymbolMenuOpen(false)}
                />
                <div className="absolute z-50 mt-1 w-full overflow-hidden rounded-md border border-border bg-popover shadow-md">
                  {/* 搜索框 */}
                  <div className="flex items-center gap-2 border-b border-border/60 px-2.5 py-2">
                    <Search className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
                    <input
                      autoFocus
                      value={symbolSearch}
                      onChange={(e) => setSymbolSearch(e.target.value)}
                      placeholder={t("symbols.searchPlaceholder")}
                      className="h-6 flex-1 bg-transparent text-xs outline-none placeholder:text-muted-foreground"
                    />
                    {symbolSearch && (
                      <button
                        type="button"
                        onClick={() => setSymbolSearch("")}
                        className="text-muted-foreground hover:text-foreground"
                        aria-label={t("symbols.clearSearch")}
                      >
                        <X className="h-3.5 w-3.5" />
                      </button>
                    )}
                  </div>

                  {/* 全选 / 全不选 */}
                  <div className="flex items-center justify-between gap-2 border-b border-border/60 px-2.5 py-1.5">
                    <button
                      type="button"
                      onClick={toggleSelectAll}
                      disabled={filteredSymbols.length === 0}
                      className="flex items-center gap-1.5 text-[11px] text-primary hover:underline disabled:opacity-50"
                    >
                      <Check className="h-3 w-3" />
                      {allFilteredSelected ? t("symbols.unselectAll") : t("symbols.selectAll")}
                      {symbolSearch && ` (${filteredSymbols.length})`}
                    </button>
                    <span className="text-[11px] text-muted-foreground">
                      {t("symbols.totalCount", { count: symbolOptions.length })}
                    </span>
                  </div>

                  {/* 选项列表 */}
                  <ScrollArea className="h-60">
                    {instrumentsLoading && instruments.length === 0 ? (
                      <div className="flex items-center justify-center gap-2 py-6 text-xs text-muted-foreground">
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        {t("symbols.loadingMore")}
                      </div>
                    ) : instrumentsError ? (
                      <div className="space-y-2 px-2.5 py-4 text-center">
                        <p className="text-[11px] text-danger">
                          {instrumentsError}
                        </p>
                        <Button
                          type="button"
                          variant="outline"
                          size="sm"
                          onClick={() => {
                            if (activeExchangeId) {
                              loadInstruments(activeExchangeId, derivedTestnet);
                            }
                          }}
                        >
                          <RefreshCw className="h-3.5 w-3.5" />
                          {t("symbols.retry")}
                        </Button>
                      </div>
                    ) : filteredSymbols.length === 0 ? (
                      <div className="py-6 text-center text-[11px] text-muted-foreground">
                        {symbolSearch ? t("symbols.noMatch") : t("symbols.noSymbols")}
                      </div>
                    ) : (
                      <>
                        {/* ALL 固定置顶(仅在未搜索时显示) */}
                        {!symbolSearch &&
                          renderSymbolRow(
                            ALL_SYMBOL,
                            t("symbols.allSymbolsFull"),
                            true,
                          )}
                        {filteredSymbols.slice(0, 500).map((s) => renderSymbolRow(s))}
                        {filteredSymbols.length > 500 && (
                          <div className="px-2.5 py-2 text-center text-[11px] text-muted-foreground">
                            {t("symbols.moreHidden", {
                              count: filteredSymbols.length - 500,
                            })}
                          </div>
                        )}
                      </>
                    )}
                  </ScrollArea>
                </div>
              </>
            )}
          </div>

          {/* 已选交易对 Badge */}
          {values.symbols.length > 0 && (
            <div className="flex flex-wrap gap-1.5">
              {values.symbols.map((s) => (
                <Badge
                  key={s}
                  variant="info"
                  className="gap-1 font-mono text-[11px]"
                >
                  {s === ALL_SYMBOL ? t("symbols.allSymbols") : s}
                  <button
                    type="button"
                    onClick={() => removeSymbol(s)}
                    className="ml-0.5 rounded-sm hover:bg-primary/20"
                    aria-label={t("symbols.remove", { symbol: s })}
                  >
                    <X className="h-3 w-3" />
                  </button>
                </Badge>
              ))}
            </div>
          )}

          {/* 数量提示 / 错误 */}
          <div className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
            <Info className="h-3 w-3 shrink-0" />
            {instrumentsError ? (
              <span className="text-danger">{instrumentsError}</span>
            ) : instrumentsLoading ? (
              <span>{t("symbols.loading")}</span>
            ) : isAllSelected ? (
              <span>{t("symbols.selectedAll", { total: symbolOptions.length })}</span>
            ) : (
              <span>
                {t("symbols.selectedCount", {
                  selected: values.symbols.length,
                  total: symbolOptions.length,
                })}
              </span>
            )}
          </div>
          {fieldError("symbols")}
        </CardContent>
      </Card>

      {/* 策略配置 */}
      <Card>
        <CardHeader className="p-4 pb-3">
          <CardTitle className="flex items-center gap-2">
            <Boxes className="h-4 w-4 text-primary" />
            {t("sections.strategy.title")}
          </CardTitle>
          <CardDescription>{t("sections.strategy.desc")}</CardDescription>
        </CardHeader>
        <CardContent className="space-y-4 p-4 pt-0">
          <div className="space-y-1.5">
            <Label>{t("fields.strategyPlugin")}</Label>
            <Select
              value={values.strategy_plugin}
              onValueChange={handleStrategyChange}
              disabled={pluginsLoading}
            >
              <SelectTrigger>
                <SelectValue placeholder={t("fields.strategyPlaceholder")} />
              </SelectTrigger>
              <SelectContent>
                {strategies.map((s) => (
                  <SelectItem key={s.id} value={s.id}>
                    {s.name}
                    {strategyCategory(s, locale) ? ` · ${strategyCategory(s, locale)}` : ""}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            {activeStrategy && strategyDescription(activeStrategy, locale) && (
              <p className="text-[11px] text-muted-foreground">
                {strategyDescription(activeStrategy, locale)}
              </p>
            )}
            {fieldError("strategy_plugin")}
            {/* SD-3:RL 策略选中时展示预置模型可用性 */}
            {values.strategy_plugin === "rl_strategy" && (
              <div className="flex items-center gap-1.5 rounded-md border border-border/60 bg-muted/30 px-2.5 py-1.5">
                <Sparkles className="h-3 w-3 shrink-0 text-primary" />
                {presetModels.length > 0 ? (
                  <span className="text-[11px] text-muted-foreground">
                    {t("strategyParams.presetAvailable")}
                    {presetModels.map((m) => `${m.symbol} ${m.timeframe}`).join(", ")}
                    {t("strategyParams.presetAutoFallback")}
                  </span>
                ) : (
                  <span className="text-[11px] text-muted-foreground">
                    {t("strategyParams.noPreset")}
                  </span>
                )}
              </div>
            )}
          </div>

          {/* 动态策略参数(依据 config_schema 渲染,可折叠) */}
          {activeStrategy?.config_schema?.properties &&
            Object.keys(activeStrategy.config_schema.properties).length > 0 && (
              <div className="overflow-hidden rounded-md border border-border/70 bg-muted/20">
                <button
                  type="button"
                  onClick={() => setParamsOpen((o) => !o)}
                  className="flex w-full items-center justify-between px-3 py-2 text-left text-[11px] font-medium text-muted-foreground transition-colors hover:bg-accent/40"
                >
                  <span>
                    {t("strategyParams.title")}
                    {values.strategy_plugin === "ai_adaptive" && t("strategyParams.aiAdaptiveSuffix")}
                  </span>
                  <ChevronDown
                    className={cn(
                      "h-3.5 w-3.5 transition-transform",
                      paramsOpen && "rotate-180",
                    )}
                  />
                </button>
                {paramsOpen && (
                  <div className="grid gap-3 p-3 pt-0 sm:grid-cols-2">
                    {Object.entries(
                      activeStrategy.config_schema.properties,
                    ).map(([key, prop]) =>
                      // 2026-07-25 人性化:symbol/exchange 自动继承表单顶部选择,
                      // 渲染为只读字段而非可编辑输入,消除重复配置。
                      INHERITED_PARAM_KEYS.has(key) ? (
                        <InheritedParamField
                          key={key}
                          name={key}
                          prop={prop}
                          value={values.strategy_params[key]}
                        />
                      ) : (
                        <ParamField
                          key={key}
                          name={key}
                          prop={prop}
                          value={values.strategy_params[key]}
                          onChange={(v) => setParam(key, v)}
                        />
                      ),
                    )}
                  </div>
                )}
              </div>
            )}
        </CardContent>
      </Card>

      {/* 2026-07-27:K 线周期配置(用户要求 AI 添加交易员时可配 K 线时间段 + 投喂根数)。
          三种模式:
          - auto:AI 全自动决策(默认,5m/15m/1h/4h/1d 短中长覆盖)
          - all:全部标准时间段(15 个周期,数据量最大,清洗最全)
          - manual:手动多选具体周期
          + kline_limit:每个周期投喂的 K 线根数(50-2000) */}
      <Card>
        <CardHeader className="p-4 pb-3">
          <CardTitle className="flex items-center gap-2">
            <CandlestickChart className="h-4 w-4 text-primary" />
            {t("sections.kline.title")}
          </CardTitle>
          <CardDescription>{t("sections.kline.desc")}</CardDescription>
        </CardHeader>
        <CardContent className="space-y-4 p-4 pt-0">
          {/* 模式选择:3 个卡片按钮 */}
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
            {([
              {
                mode: "auto" as const,
                icon: Sparkles,
                title: t("sections.kline.modeAuto"),
                desc: t("sections.kline.modeAutoDesc"),
              },
              {
                mode: "all" as const,
                icon: Layers,
                title: t("sections.kline.modeAll"),
                desc: t("sections.kline.modeAllDesc"),
              },
              {
                mode: "manual" as const,
                icon: SlidersHorizontal,
                title: t("sections.kline.modeManual"),
                desc: t("sections.kline.modeManualDesc"),
              },
            ]).map((m) => {
              const Icon = m.icon;
              const active = values.kline_mode === m.mode;
              return (
                <button
                  key={m.mode}
                  type="button"
                  onClick={() =>
                    setValues((v) => ({ ...v, kline_mode: m.mode }))
                  }
                  className={cn(
                    "flex flex-col gap-1 rounded-md border p-2.5 text-left transition-colors",
                    active
                      ? "border-primary bg-primary/10 ring-1 ring-primary/20"
                      : "border-border bg-background/40 hover:bg-accent/40",
                  )}
                >
                  <div className="flex items-center gap-1.5">
                    <Icon
                      className={cn(
                        "h-3.5 w-3.5 shrink-0",
                        active ? "text-primary" : "text-muted-foreground",
                      )}
                    />
                    <span
                      className={cn(
                        "text-xs font-medium",
                        active ? "text-primary" : "text-foreground",
                      )}
                    >
                      {m.title}
                    </span>
                    {active && (
                      <Check className="ml-auto h-3 w-3 shrink-0 text-primary" />
                    )}
                  </div>
                  <p className="text-[11px] leading-tight text-muted-foreground">
                    {m.desc}
                  </p>
                </button>
              );
            })}
          </div>

          {/* manual 模式:周期多选网格 */}
          {values.kline_mode === "manual" && (
            <div className="space-y-2">
              <div className="flex items-center justify-between">
                <Label className="text-xs">
                  {t("sections.kline.manualSelect")}
                </Label>
                <span className="text-[11px] text-muted-foreground">
                  {t("sections.kline.manualCount", {
                    count: values.kline_timeframes.length,
                  })}
                </span>
              </div>
              <div className="grid grid-cols-3 gap-1.5 sm:grid-cols-5">
                {STANDARD_TIMEFRAMES.map((tf) => {
                  const checked = values.kline_timeframes.includes(tf);
                  return (
                    <button
                      key={tf}
                      type="button"
                      onClick={() =>
                        setValues((v) => {
                          if (v.kline_timeframes.includes(tf)) {
                            return {
                              ...v,
                              kline_timeframes: v.kline_timeframes.filter(
                                (x) => x !== tf,
                              ),
                            };
                          }
                          return {
                            ...v,
                            kline_timeframes: [...v.kline_timeframes, tf],
                          };
                        })
                      }
                      className={cn(
                        "flex h-8 items-center justify-center rounded-md border font-mono text-xs transition-colors",
                        checked
                          ? "border-primary bg-primary/15 text-primary"
                          : "border-border bg-background/40 text-muted-foreground hover:bg-accent/40 hover:text-foreground",
                      )}
                    >
                      {tf}
                    </button>
                  );
                })}
              </div>
              {values.kline_timeframes.length === 0 && (
                <p className="flex items-center gap-1 text-[11px] text-warning">
                  <AlertCircle className="h-3 w-3 shrink-0" />
                  {t("sections.kline.manualEmpty")}
                </p>
              )}
            </div>
          )}

          {/* kline_limit 数值输入 + 预设 */}
          <div className="space-y-1.5">
            <Label htmlFor="kline_limit" className="text-xs">
              {t("sections.kline.limitLabel")}
            </Label>
            <div className="flex flex-wrap items-center gap-2">
              <div className="relative w-32">
                <Input
                  id="kline_limit"
                  type="number"
                  min={50}
                  max={2000}
                  step={1}
                  value={values.kline_limit}
                  onChange={(e) =>
                    setValues((v) => ({ ...v, kline_limit: e.target.value }))
                  }
                  className="h-8 pr-8 text-xs"
                />
                <span className="pointer-events-none absolute inset-y-0 right-2.5 flex items-center text-[11px] text-muted-foreground">
                  {t("sections.kline.limitUnit")}
                </span>
              </div>
              {/* 预设按钮:快速选择常用根数 */}
              {(["100", "300", "1000", "2000"] as const).map((p) => {
                const active = values.kline_limit === p;
                return (
                  <button
                    key={p}
                    type="button"
                    onClick={() =>
                      setValues((v) => ({ ...v, kline_limit: p }))
                    }
                    className={cn(
                      "rounded-md border px-2 py-1 font-mono text-[11px] transition-colors",
                      active
                        ? "border-primary bg-primary/10 text-primary"
                        : "border-border bg-transparent text-muted-foreground hover:bg-accent/40 hover:text-foreground",
                    )}
                  >
                    {p}
                  </button>
                );
              })}
            </div>
            <p className="text-[11px] text-muted-foreground">
              {t("sections.kline.limitHint")}
            </p>
            {fieldError("kline_limit")}
          </div>

          {/* 模式说明:动态显示当前模式的特点 + 实际生效的周期 */}
          <div className="rounded-md border border-border/60 bg-muted/20 px-3 py-2">
            <p className="text-[11px] leading-relaxed text-muted-foreground">
              {values.kline_mode === "auto" && (
                <>
                  <Sparkles className="mr-1 inline h-3 w-3 shrink-0 text-primary" />
                  {t("sections.kline.autoHint")}
                  <span className="mt-1 block font-mono text-[11px] text-primary">
                    {AUTO_TIMEFRAMES_PREVIEW.join(" · ")}
                  </span>
                </>
              )}
              {values.kline_mode === "all" && (
                <>
                  <Layers className="mr-1 inline h-3 w-3 shrink-0 text-primary" />
                  {t("sections.kline.allHint")}
                  <span className="mt-1 block font-mono text-[11px] text-primary">
                    {STANDARD_TIMEFRAMES.join(" · ")}
                  </span>
                </>
              )}
              {values.kline_mode === "manual" && (
                <>
                  <SlidersHorizontal className="mr-1 inline h-3 w-3 shrink-0 text-primary" />
                  {t("sections.kline.manualHint")}
                  {values.kline_timeframes.length > 0 && (
                    <span className="mt-1 block font-mono text-[11px] text-primary">
                      {values.kline_timeframes.join(" · ")}
                    </span>
                  )}
                </>
              )}
            </p>
          </div>
        </CardContent>
      </Card>
        </>
      )}

      {/* QF-S6-2026:步骤 3 — AI 与风控(ai + capital)。 */}
      {step === 3 && (
        <>
      {/* AI 配置 */}
      <Card>
        <CardHeader className="p-4 pb-3">
          <CardTitle className="flex items-center gap-2">
            <Cpu className="h-4 w-4 text-primary" />
            {t("sections.ai.title")}
          </CardTitle>
          <CardDescription>{t("sections.ai.desc")}</CardDescription>
        </CardHeader>
        <CardContent className="grid gap-4 p-4 pt-0 sm:grid-cols-2">
          <div className="space-y-1.5">
            <Label>{t("fields.aiEngine")}</Label>
            <Select
              value={values.ai_engine_plugin}
              onValueChange={handleAIEngineChange}
              disabled={pluginsLoading}
            >
              <SelectTrigger>
                <SelectValue placeholder={t("fields.aiEnginePlaceholder")} />
              </SelectTrigger>
              <SelectContent>
                {aiEngines.map((e) => (
                  <SelectItem key={e.id} value={e.id}>
                    {e.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            {fieldError("ai_engine_plugin")}
          </div>
          <div className="space-y-1.5">
            <Label>{t("fields.decisionModel")}</Label>
            <Select
              value={values.decision_model}
              onValueChange={(v) =>
                setValues((val) => ({ ...val, decision_model: v }))
              }
              disabled={!values.ai_engine_plugin}
            >
              <SelectTrigger>
                <SelectValue placeholder={t("fields.decisionModelPlaceholder")} />
              </SelectTrigger>
              <SelectContent>
                {(aiEngines.find((e) => e.id === values.ai_engine_plugin)
                  ?.models_by_usage?.decision ??
                  aiEngines
                    .find((e) => e.id === values.ai_engine_plugin)
                    ?.llm_models.map((m) => ({
                      id: m,
                      name: m,
                      usage: "decision" as const,
                      usage_label: t("usageLabel.decision"),
                    })) ??
                  []).map((m) => (
                  <SelectItem key={m.id} value={m.id}>
                    {m.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            {fieldError("decision_model")}
          </div>
          <div className="space-y-1.5">
            <Label>{t("fields.analysisModel")}</Label>
            <Select
              value={values.analysis_model}
              onValueChange={(v) =>
                setValues((val) => ({ ...val, analysis_model: v }))
              }
              disabled={!values.ai_engine_plugin}
            >
              <SelectTrigger>
                <SelectValue placeholder={t("fields.analysisModelPlaceholder")} />
              </SelectTrigger>
              <SelectContent>
                {(aiEngines.find((e) => e.id === values.ai_engine_plugin)
                  ?.models_by_usage?.analysis ??
                  aiEngines
                    .find((e) => e.id === values.ai_engine_plugin)
                    ?.llm_models.map((m) => ({
                      id: m,
                      name: m,
                      usage: "analysis" as const,
                      usage_label: t("usageLabel.analysis"),
                    })) ??
                  []).map((m) => (
                  <SelectItem key={m.id} value={m.id}>
                    {m.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            {fieldError("analysis_model")}
          </div>
          <div className="space-y-1.5">
            <Label>{t("fields.evolutionModel")}</Label>
            <Select
              value={values.evolution_model}
              onValueChange={(v) =>
                setValues((val) => ({ ...val, evolution_model: v }))
              }
              disabled={!values.ai_engine_plugin}
            >
              <SelectTrigger>
                <SelectValue placeholder={t("fields.evolutionModelPlaceholder")} />
              </SelectTrigger>
              <SelectContent>
                {(aiEngines.find((e) => e.id === values.ai_engine_plugin)
                  ?.models_by_usage?.evolution ??
                  aiEngines
                    .find((e) => e.id === values.ai_engine_plugin)
                    ?.llm_models.map((m) => ({
                      id: m,
                      name: m,
                      usage: "evolution" as const,
                      usage_label: t("usageLabel.evolution"),
                    })) ??
                  []).map((m) => (
                  <SelectItem key={m.id} value={m.id}>
                    {m.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            {fieldError("evolution_model")}
          </div>
          <div className="space-y-1.5 sm:col-span-2">
            <Label>{t("fields.riskLevel")}</Label>
            <div className="grid grid-cols-1 gap-2 lg:grid-cols-2 lg:grid-cols-4">
              {(["low", "medium", "high", "aggressive"] as RiskLevel[]).map((r) => {
                const active = values.risk_level === r;
                const rLabel =
                  r === "low"
                    ? t("riskLevel.low")
                    : r === "medium"
                      ? t("riskLevel.medium")
                      : r === "high"
                        ? t("riskLevel.high")
                        : t("riskLevel.aggressive");
                const rDesc =
                  r === "low"
                    ? t("riskLevelDesc.low")
                    : r === "medium"
                      ? t("riskLevelDesc.medium")
                      : r === "high"
                        ? t("riskLevelDesc.high")
                        : t("riskLevelDesc.aggressive");
                return (
                  <button
                    key={r}
                    type="button"
                    onClick={() =>
                      setValues((v) => ({ ...v, risk_level: r }))
                    }
                    className={cn(
                      "rounded-md border px-2.5 py-2 text-left transition-colors",
                      active
                        ? "border-primary bg-primary/10"
                        : "border-border bg-transparent hover:bg-accent/60",
                    )}
                  >
                    <div
                      className={cn(
                        "text-xs font-medium",
                        active ? "text-primary" : "text-foreground",
                      )}
                    >
                      {rLabel}
                    </div>
                    <div className="mt-0.5 text-[11px] text-muted-foreground">
                      {rDesc}
                    </div>
                  </button>
                );
              })}
            </div>
          </div>
        </CardContent>
      </Card>

      {/* 资金与止盈止损 */}
      <Card>
        <CardHeader className="p-4 pb-3">
          <CardTitle className="flex items-center gap-2">
            <Target className="h-4 w-4 text-primary" />
            {t("sections.capital.title")}
          </CardTitle>
          <CardDescription>{t("sections.capital.desc")}</CardDescription>
        </CardHeader>
        <CardContent className="grid gap-4 p-4 pt-0 sm:grid-cols-2">
          <div className="space-y-1.5">
            <Label htmlFor="capital_usd">{t("fields.capital")}</Label>
            <div className="relative">
              <Input
                id="capital_usd"
                type="number"
                min={0}
                step="any"
                className={cn(
                  "pr-10",
                  // 实盘超阈值时输入框边框变红,视觉强化
                  isCapitalOverSafe && "border-warning ring-1 ring-warning/30",
                )}
                value={values.capital_usd}
                onChange={(e) =>
                  setValues((v) => ({ ...v, capital_usd: e.target.value }))
                }
              />
              <span className="pointer-events-none absolute inset-y-0 right-3 flex items-center text-xs text-muted-foreground">
                USD
              </span>
            </div>
            {/* 2026-07-25 实盘人性化:实盘时显示 $10 / $50 / $100 一键小额预设,
                方便用户快速选择推荐的试单金额。模拟盘不显示(模拟盘随便测)。 */}
            {isMainnet && (
              <div className="flex flex-wrap gap-1.5">
                {(
                  [
                    { v: "10", label: t("sections.apiKey.presetSmall"), hint: t("sections.apiKey.presetSmallHint") },
                    { v: "50", label: t("sections.apiKey.presetMedium"), hint: t("sections.apiKey.presetMediumHint") },
                    { v: "100", label: t("sections.apiKey.presetSafe"), hint: t("sections.apiKey.presetSafeHint") },
                  ] as const
                ).map((p) => {
                  const active = values.capital_usd === p.v;
                  return (
                    <Tooltip key={p.v}>
                      <TooltipTrigger asChild>
                        <button
                          type="button"
                          onClick={() =>
                            setValues((v) => ({ ...v, capital_usd: p.v }))
                          }
                          className={cn(
                            "rounded-md border px-2 py-1 text-[11px] font-medium transition-colors",
                            active
                              ? "border-success bg-success/10 text-success"
                              : "border-border bg-transparent text-muted-foreground hover:bg-accent/40 hover:text-foreground",
                          )}
                        >
                          {p.label}
                        </button>
                      </TooltipTrigger>
                      <TooltipContent>{p.hint}</TooltipContent>
                    </Tooltip>
                  );
                })}
              </div>
            )}
            {/* 实盘提示:≤ $100 安心 / > $100 加粗提醒 */}
            {isMainnet && (
              <p
                className={cn(
                  "flex items-start gap-1 text-[11px]",
                  isCapitalOverSafe ? "text-warning" : "text-success",
                )}
              >
                {isCapitalOverSafe ? (
                  <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" />
                ) : (
                  <ShieldCheck className="mt-0.5 h-3 w-3 shrink-0" />
                )}
                <span>
                  {isCapitalOverSafe
                    ? t("sections.apiKey.mainnetCapitalOverLimit")
                    : t("sections.apiKey.mainnetCapitalHint")}
                </span>
              </p>
            )}
            {fieldError("capital_usd")}
          </div>
          <div className="space-y-1.5">
            <Label>{t("sections.apiKey.currentMode")}</Label>
            <div className="flex min-h-9 flex-wrap items-center gap-2 rounded-md border border-input bg-background/40 px-3 py-2">
              {activeApiKey ? (
                <>
                  <Badge
                    variant={derivedTestnet ? "success" : "warning"}
                    className="gap-1 text-[11px]"
                  >
                    {derivedTestnet ? (
                      <ShieldCheck className="h-2.5 w-2.5" />
                    ) : (
                      <AlertCircle className="h-2.5 w-2.5" />
                    )}
                    {derivedTestnet
                      ? t("sections.apiKey.testnet")
                      : t("sections.apiKey.mainnet")}
                  </Badge>
                  <span className="text-xs text-muted-foreground">
                    {derivedTestnet
                      ? t("sections.apiKey.useTestnet")
                      : t("sections.apiKey.useMainnet")}
                  </span>
                  {activeConnector?.testnet_supported === false &&
                    derivedTestnet && (
                      <span className="text-[11px] text-warning">
                        {t("sections.apiKey.testnetUnsupported")}
                      </span>
                    )}
                </>
              ) : (
                <span className="text-xs italic text-muted-foreground">
                  {t("sections.apiKey.noKeys")}
                </span>
              )}
            </div>
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="take_profit_pct">
              {t("fields.takeProfit")}
            </Label>
            <div className="relative">
              <Input
                id="take_profit_pct"
                type="number"
                min={0}
                max={100}
                step="any"
                className="pr-9 text-success"
                value={values.take_profit_pct}
                onChange={(e) =>
                  setValues((v) => ({
                    ...v,
                    take_profit_pct: e.target.value,
                  }))
                }
              />
              <span className="pointer-events-none absolute inset-y-0 right-3 flex items-center text-xs text-muted-foreground">
                %
              </span>
            </div>
            {fieldError("take_profit_pct")}
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="stop_loss_pct">
              <span className="flex items-center gap-1">
                <ShieldAlert className="h-3.5 w-3.5 text-danger" />
                {t("fields.stopLoss")}
              </span>
            </Label>
            <div className="relative">
              <Input
                id="stop_loss_pct"
                type="number"
                min={0}
                max={100}
                step="any"
                className="pr-9 text-danger"
                value={values.stop_loss_pct}
                onChange={(e) =>
                  setValues((v) => ({
                    ...v,
                    stop_loss_pct: e.target.value,
                  }))
                }
              />
              <span className="pointer-events-none absolute inset-y-0 right-3 flex items-center text-xs text-muted-foreground">
                %
              </span>
            </div>
            {fieldError("stop_loss_pct")}
          </div>
        </CardContent>
      </Card>
        </>
      )}

      {/* 提交后通知(编辑模式热加载/重启提示) */}
      {notice && (
        <div
          className={cn(
            "flex items-center justify-between gap-3 rounded-md border px-3 py-2 text-xs",
            notice.type === "success" && "border-success/30 bg-success/10 text-success",
            notice.type === "info" && "border-primary/30 bg-primary/10 text-primary",
            notice.type === "warning" && "border-warning/30 bg-warning/10 text-warning",
            notice.type === "error" && "border-danger/30 bg-danger/10 text-danger",
          )}
        >
          <span className="flex min-w-0 items-center gap-1.5">
            {notice.type === "error" || notice.type === "warning" ? (
              <AlertCircle className="h-3.5 w-3.5 shrink-0" />
            ) : (
              <Info className="h-3.5 w-3.5 shrink-0" />
            )}
            <span className="truncate">{notice.message}</span>
          </span>
          <div className="flex shrink-0 items-center gap-2">
            {notice.action && (
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={notice.action.onClick}
              >
                <RefreshCw className="h-3.5 w-3.5" />
                {notice.action.label}
              </Button>
            )}
            <button
              type="button"
              onClick={() => setNotice(null)}
              className="text-muted-foreground hover:text-foreground"
              aria-label={t("closeNotice")}
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      )}

      {/* QF-S6-2026:提交栏 — 根据 step 显示不同按钮组合。
          - step 1/2:左空,右"取消/返回"+"下一步"(主按钮,校验失败时禁用)
          - step 3:左 auto_start + 风险确认,右"上一步"+"取消/返回"+"创建交易员"(提交)
          auto_start toggle 仅在 step 3 显示(避免用户在未完成配置时就开启)。 */}
      <div className="flex flex-col-reverse gap-3 sm:flex-row sm:items-center sm:justify-between">
        {/* 左侧:auto_start + 风险确认(仅 step 3 显示) */}
        <div className="flex flex-col gap-2">
          {step === 3 && (
            <>
              <label className="flex cursor-pointer items-center gap-2 text-xs text-muted-foreground">
                <Switch
                  checked={values.auto_start}
                  onCheckedChange={(c) =>
                    setValues((v) => ({ ...v, auto_start: c }))
                  }
                />
                {t("autoStart")}
              </label>
              {/* 2026-07-25 实盘人性化:auto_start + 实盘 时强制显示风险确认勾选框,
                  未勾选则提交按钮禁用 + validate 报错。 */}
              {needsRiskAck && (
                <div className="space-y-1">
                  <label
                    className={cn(
                      "flex cursor-pointer items-start gap-2 rounded-md border px-2.5 py-2 text-[11px] transition-colors",
                      ackRisk
                        ? "border-success bg-success/5 text-success"
                        : "border-warning bg-warning/5 text-warning",
                    )}
                  >
                    <Checkbox
                      checked={ackRisk}
                      onCheckedChange={(v) => setAckRisk(v === true)}
                      className="mt-0.5"
                    />
                    <span className="flex items-start gap-1">
                      <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" />
                      <span>{t("sections.apiKey.ackRiskLabel")}</span>
                    </span>
                  </label>
                  {fieldError("ackRisk")}
                </div>
              )}
            </>
          )}
          {/* step 1/2 显示提示:本步必填项未完成时引导用户 */}
          {step < 3 && !currentStepOk && (
            <p className="flex items-center gap-1 text-[11px] text-muted-foreground">
              <Info className="h-3 w-3 shrink-0" />
              {t("stepper.incompleteHint")}
            </p>
          )}
        </div>
        {/* 右侧:按钮组(上一步 + 取消/返回 + 下一步/提交) */}
        <div className="flex flex-col gap-2 sm:flex-row sm:justify-end">
          {/* 上一步按钮:step 2/3 显示 */}
          {step > 1 && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={goPrev}
              disabled={submitting}
              className="w-full sm:w-auto"
            >
              {t("stepper.prev")}
            </Button>
          )}
          {/* 取消/返回按钮:所有步骤都显示 */}
          {onCancel ? (
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={onCancel}
              disabled={submitting}
              className="w-full sm:w-auto"
            >
              {t("cancel")}
            </Button>
          ) : (
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => router.back()}
              disabled={submitting}
              className="w-full sm:w-auto"
            >
              {t("back")}
            </Button>
          )}
          {/* 下一步按钮:step 1/2 显示(校验失败时禁用) */}
          {step < 3 ? (
            <Button
              type="button"
              size="sm"
              onClick={goNext}
              disabled={submitting || pluginsLoading || !currentStepOk}
              className="w-full sm:w-auto"
            >
              {pluginsLoading ? (
                <>
                  <Loader2 className="h-4 w-4 animate-spin" />
                  {t("submitting")}
                </>
              ) : (
                <>
                  {t("stepper.next")}
                  <ChevronDown className="h-4 w-4 -rotate-90" />
                </>
              )}
            </Button>
          ) : (
            /* 提交按钮:step 3 显示 */
            <Button
              type="submit"
              size="sm"
              disabled={submitting || pluginsLoading}
              className="w-full sm:w-auto"
            >
              {submitting ? (
                <>
                  <Loader2 className="h-4 w-4 animate-spin" />
                  {t("submitting")}
                </>
              ) : (
                effectiveSubmitLabel
              )}
            </Button>
          )}
        </div>
      </div>

      {/* 2026-07-25 实盘人性化:实盘 + auto_start 提交前二次确认弹窗。
          用户必须勾完 4 项独立确认,才能点击"确认启动实盘"执行真正提交。 */}
      <AlertDialog open={showMainnetConfirm} onOpenChange={setShowMainnetConfirm}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>
              <AlertTriangle className="h-5 w-5 text-warning" />
              {t("sections.apiKey.confirmDialogTitle")}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {t("sections.apiKey.confirmDialogDesc", {
                capital: capitalNum,
              })}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <div className="space-y-2">
            {[0, 1, 2, 3].map((i) => (
              <label
                key={i}
                className={cn(
                  "flex cursor-pointer items-start gap-2 rounded-md border px-3 py-2 text-xs transition-colors",
                  confirmItems[i]
                    ? "border-success bg-success/5"
                    : "border-border bg-background/40 hover:bg-accent/40",
                )}
              >
                <Checkbox
                  checked={confirmItems[i]}
                  onCheckedChange={(v) => {
                    setConfirmItems((arr) => {
                      const next = [...arr];
                      next[i] = v === true;
                      return next;
                    });
                  }}
                  className="mt-0.5"
                />
                <span className="flex items-start gap-1 text-foreground">
                  <Check
                    className={cn(
                      "mt-0.5 h-3 w-3 shrink-0",
                      confirmItems[i] ? "text-success" : "text-muted-foreground/40",
                    )}
                  />
                  {t(`sections.apiKey.confirmItem${i + 1}`)}
                </span>
              </label>
            ))}
          </div>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={submitting}>
              {t("sections.apiKey.confirmCancel")}
            </AlertDialogCancel>
            <AlertDialogAction
              onClick={(e) => {
                e.preventDefault();
                void handleMainnetConfirm();
              }}
              disabled={submitting || !confirmItems.every(Boolean)}
              className="bg-warning text-warning-foreground hover:bg-warning/90"
            >
              {submitting ? t("submitting") : t("sections.apiKey.confirmStart")}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </form>
  );
}
