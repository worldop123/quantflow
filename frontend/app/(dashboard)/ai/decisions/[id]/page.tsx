"use client";

/**
 * AI 决策辩论回放页(设计系统 v2 "Mission Control" 重写)。
 *
 * 功能层级(与旧版逐项对齐,无遗漏):
 * 1. 顶部概览:信号 / 评级 / schema 版本 + 元信息(时间/交易所/日期/模型/延迟)
 *    + 5 项关键指标(目标价 / 入场价 / 止损 / 当前价 / 仓位)→ KpiStrip
 *    + 执行摘要 + 投资逻辑
 * 2. 决策管线时间轴:9 阶段高亮(市场数据 → … → 落库)
 * 3. 3-tab:辩论回放(多空/分析师/风控/交易员/研究/反思)
 *           市场数据快照(新闻/链上/鲸鱼/基本面/指标/知识库)
 *           原始 JSON(decision_json 兜底)
 * 4. 页脚:决策 ID + 返回
 *
 * 结构:PageShell → Section 概览 → KpiStrip → Section 时间轴 → Tabs(Section 分区)。
 * TerminalPanel/MetricCard 散卡 → Section + KpiStrip;isEmpty → EmptyState。
 */

import * as React from "react";
import { useParams, useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import {
  Brain,
  AlertCircle,
  ArrowLeft,
  TrendingUp,
  TrendingDown,
  Minus,
  ShieldCheck,
  FileText,
  ScrollText,
  Lightbulb,
  Newspaper,
  Waves,
  BarChart3,
  Fish,
  Clock,
  Cpu,
  ChevronRight,
  CheckCircle2,
  Database,
  Target,
  Gauge,
  Loader2,
} from "lucide-react";

import { Label } from "@/components/ui/label";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { ScrollArea } from "@/components/ui/scroll-area";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  PageShell,
  Section,
  KpiStrip,
  EmptyState,
  LiveBadge,
} from "@/components/terminal";

import { aiApi, type DecisionDetail } from "@/lib/api";

/** 管线阶段(与后端 service.run_analysis _emit 顺序对齐)。 */
const PIPELINE_STAGES: { key: string; labelKey: string; icon: typeof Brain }[] =
  [
    { key: "market_data", labelKey: "marketData", icon: Database },
    { key: "analysts", labelKey: "analysts", icon: Brain },
    { key: "debate", labelKey: "debate", icon: TrendingUp },
    { key: "research", labelKey: "research", icon: FileText },
    { key: "trader", labelKey: "traderProposal", icon: ScrollText },
    { key: "risk", labelKey: "riskDebate", icon: ShieldCheck },
    { key: "reflection", labelKey: "reflection", icon: Lightbulb },
    { key: "portfolio", labelKey: "portfolioManager", icon: Target },
    { key: "persist", labelKey: "persist", icon: CheckCircle2 },
  ];

/** 分析师角色 → 中文展示名 + 图标 + 颜色。 */
const ANALYST_META: Record<
  string,
  { label: string; icon: typeof Brain; color: string }
> = {
  market: { label: "技术分析师", icon: BarChart3, color: "text-primary" },
  sentiment: { label: "情绪分析师", icon: Gauge, color: "text-warning" },
  news: { label: "新闻分析师", icon: Newspaper, color: "text-info" },
  fundamentals: {
    label: "基本面分析师",
    icon: TrendingUp,
    color: "text-success",
  },
  onchain: { label: "链上数据分析师", icon: Fish, color: "text-primary" },
};

/** 评级 → 颜色 / 图标映射。 */
function ratingTone(rating: string | null): {
  className: string;
  Icon: typeof TrendingUp;
} {
  const r = (rating ?? "").toLowerCase();
  if (r.includes("buy") || r.includes("overweight"))
    return { className: "text-success", Icon: TrendingUp };
  if (r.includes("sell") || r.includes("underweight"))
    return { className: "text-danger", Icon: TrendingDown };
  return { className: "text-muted-foreground", Icon: Minus };
}

function signalBadgeVariant(signal: string | null) {
  const s = (signal ?? "").toLowerCase();
  if (s.includes("buy") || s.includes("long")) return "success" as const;
  if (s.includes("sell") || s.includes("short")) return "danger" as const;
  return "muted" as const;
}

export default function DecisionReplayPage() {
  const t = useTranslations("ai");
  const tc = useTranslations("common");
  const router = useRouter();
  const params = useParams<{ id: string }>();
  const decisionId = params?.id ?? "";

  const [detail, setDetail] = React.useState<DecisionDetail | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);

  React.useEffect(() => {
    if (!decisionId) return;
    setLoading(true);
    setError(null);
    aiApi
      .getDecisionDetail(decisionId)
      .then((d) => setDetail(d))
      .catch((e: unknown) => {
        const msg = e instanceof Error ? e.message : String(e);
        // 404 时给出更友好提示(决策不存在或无权访问)
        if (msg.includes("404")) {
          setError(t("replayNotFound"));
        } else {
          setError(msg);
        }
      })
      .finally(() => setLoading(false));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [decisionId]);

  return (
    <PageShell
      title={t("replayTitle")}
      description={t("replayDescription")}
      icon={<Brain className="h-5 w-5" />}
      status={detail ? <LiveBadge state="live" /> : undefined}
      actions={
        <Button
          variant="outline"
          size="sm"
          onClick={() => router.push("/ai")}
        >
          <ArrowLeft className="h-4 w-4" />
          {t("backToList")}
        </Button>
      }
    >
      {loading ? (
        <Section>
          <div className="flex items-center justify-center py-14">
            <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
          </div>
        </Section>
      ) : error ? (
        <Section padded={false}>
          <EmptyState
            icon={<AlertCircle className="h-5 w-5" />}
            title={error}
            action={
              <Button
                variant="outline"
                size="sm"
                onClick={() => router.push("/ai")}
              >
                <ArrowLeft className="h-4 w-4" />
                {t("backToList")}
              </Button>
            }
          />
        </Section>
      ) : detail ? (
        <DecisionReplayView detail={detail} t={t} tc={tc} />
      ) : null}
    </PageShell>
  );
}

/* ---------------- 决策回放主视图 ---------------- */

function DecisionReplayView({
  detail,
  t,
  tc,
}: {
  detail: DecisionDetail;
  t: (key: string) => string;
  tc: (key: string) => string;
}) {
  const tone = ratingTone(detail.rating);
  const debate = detail.debate;
  const analystReports = detail.analyst_reports || {};
  const market = detail.market_data;
  const portfolio =
    (detail.decision_json.portfolio_decision as Record<string, unknown>) || {};

  const bullFinal = debate.bull_final || "";
  const bearFinal = debate.bear_final || "";
  const riskHistory: unknown[] = debate.risk_history || [];
  const reflection = debate.reflection || "";
  const traderProposal = debate.trader_proposal || null;
  const researchPlan = debate.research_plan || null;

  const newsList: Array<Record<string, unknown>> = market.news_data || [];
  const onchainData = market.onchain_data || {};
  const fundamentals = market.fundamentals_data || {};
  const whaleTransfers: Array<Record<string, unknown>> =
    market.whale_transfers || [];
  const indicators = market.indicators || {};

  const exchange =
    (detail.decision_json.exchange as string) ||
    (portfolio.exchange as string) ||
    "";
  const tradeDate =
    (detail.decision_json.trade_date as string) ||
    (portfolio.trade_date as string) ||
    "";

  // 检查是否有辩论上下文(旧决策可能无)
  const hasDebateContext =
    Boolean(bullFinal) ||
    Boolean(bearFinal) ||
    riskHistory.length > 0 ||
    Boolean(reflection) ||
    Boolean(traderProposal) ||
    Boolean(researchPlan) ||
    Object.keys(analystReports).length > 0;

  return (
    <>
      {/* ===== 概览:信号/评级 + 元信息 + 摘要/投资逻辑 ===== */}
      <Section
        title={detail.symbol ?? "—"}
        icon={<Brain className="h-4 w-4" />}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant={signalBadgeVariant(detail.signal)}>
              {detail.signal ?? "—"}
            </Badge>
            <span className={`flex items-center gap-1 ${tone.className}`}>
              <tone.Icon className="h-4 w-4" />
              {detail.rating ?? "—"}
            </span>
            {detail.schema_version && (
              <Badge variant="outline" className="text-[11px]">
                {detail.schema_version}
              </Badge>
            )}
          </div>
        }
      >
        {/* 元信息行 */}
        <div className="mb-3 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
          <span className="flex items-center gap-1">
            <Clock className="h-3 w-3" />
            {new Date(detail.timestamp).toLocaleString("zh-CN", {
              hour12: false,
            })}
          </span>
          {exchange && (
            <span className="flex items-center gap-1">
              <Database className="h-3 w-3" />
              {t("exchangeLabel")}: {exchange}
            </span>
          )}
          {tradeDate && (
            <span>
              · {t("decisionDate")}: {tradeDate}
            </span>
          )}
          {detail.model && (
            <span className="flex items-center gap-1">
              <Cpu className="h-3 w-3" />
              {detail.model}
            </span>
          )}
          {detail.latency_ms > 0 && (
            <span className="flex items-center gap-1">
              <Gauge className="h-3 w-3" />
              {(detail.latency_ms / 1000).toFixed(2)}s
            </span>
          )}
        </div>

        {/* 执行摘要 */}
        <div className="grid gap-1.5">
          <Label className="text-xs text-muted-foreground">
            {t("summary")}
          </Label>
          <p className="whitespace-pre-wrap break-words text-sm leading-relaxed text-foreground">
            {detail.executive_summary ?? "—"}
          </p>
        </div>

        {/* 投资逻辑 */}
        {detail.investment_thesis && (
          <div className="mt-3 grid gap-1.5">
            <Label className="flex items-center gap-1 text-xs text-muted-foreground">
              <Lightbulb className="h-3 w-3" />
              {t("investmentThesis")}
            </Label>
            <p className="whitespace-pre-wrap break-words text-sm leading-relaxed text-foreground/90">
              {detail.investment_thesis}
            </p>
          </div>
        )}
      </Section>

      {/* ===== 关键指标带(替代 5 张散装 MetricCard)===== */}
      <KpiStrip
        items={[
          {
            label: t("priceTarget"),
            value:
              detail.price_target != null ? `$${detail.price_target}` : "—",
          },
          {
            label: t("entryPrice"),
            value:
              traderProposal?.entry_price != null
                ? `$${traderProposal.entry_price}`
                : "—",
            tone: traderProposal?.entry_price != null ? "up" : "neutral",
          },
          {
            label: t("stopLoss"),
            value:
              traderProposal?.stop_loss != null
                ? `$${traderProposal.stop_loss}`
                : "—",
            tone: traderProposal?.stop_loss != null ? "down" : "neutral",
          },
          {
            label: t("currentPrice"),
            value:
              market.current_price != null ? `$${market.current_price}` : "—",
          },
          {
            label: t("positionSizing"),
            value:
              traderProposal?.position_sizing != null
                ? `${traderProposal.position_sizing}`
                : "—",
          },
        ]}
      />

      {/* ===== 决策管线时间轴 ===== */}
      <Section
        title={t("pipelineTimeline")}
        subtitle={t("pipelineTimelineDesc")}
        icon={<Clock className="h-4 w-4" />}
      >
        <div className="flex flex-wrap items-stretch gap-1 overflow-x-auto">
          {PIPELINE_STAGES.map((stage, idx) => {
            const Icon = stage.icon;
            const hasStage = _stageHasData(stage.key, detail);
            return (
              <React.Fragment key={stage.key}>
                <div
                  className={`flex min-w-[110px] flex-col items-center gap-1.5 rounded-md border px-3 py-2 text-center transition-colors ${
                    hasStage
                      ? "stream-border border-primary/40 bg-primary/5 text-primary"
                      : "border-border text-muted-foreground opacity-60"
                  }`}
                  title={t(stage.labelKey)}
                >
                  <Icon className="h-4 w-4" />
                  <span className="text-[11px] font-medium leading-tight">
                    {t(stage.labelKey)}
                  </span>
                  <span className="text-[11px] text-muted-foreground">
                    {String(idx + 1).padStart(2, "0")}
                  </span>
                  {hasStage && (
                    <span className="status-dot status-dot-pulse bg-success" />
                  )}
                </div>
                {idx < PIPELINE_STAGES.length - 1 && (
                  <div className="flex items-center text-muted-foreground">
                    <ChevronRight className="h-3 w-3" />
                  </div>
                )}
              </React.Fragment>
            );
          })}
        </div>
      </Section>

      {/* ===== 3-tab:辩论回放 / 市场数据快照 / 原始 JSON ===== */}
      <Tabs defaultValue="debate" className="space-y-4">
        <TabsList className="grid h-auto w-full grid-cols-3">
          <TabsTrigger
            value="debate"
            className="flex-col gap-0.5 px-0.5 py-1 text-[10px] sm:flex-row sm:gap-1 sm:px-3 sm:text-xs"
          >
            <Brain className="h-3.5 w-3.5" />
            <span>{t("tabDebate")}</span>
          </TabsTrigger>
          <TabsTrigger
            value="market"
            className="flex-col gap-0.5 px-0.5 py-1 text-[10px] sm:flex-row sm:gap-1 sm:px-3 sm:text-xs"
          >
            <Database className="h-3.5 w-3.5" />
            <span>{t("tabMarketData")}</span>
          </TabsTrigger>
          <TabsTrigger
            value="raw"
            className="flex-col gap-0.5 px-0.5 py-1 text-[10px] sm:flex-row sm:gap-1 sm:px-3 sm:text-xs"
          >
            <FileText className="h-3.5 w-3.5" />
            <span>{t("tabRawJson")}</span>
          </TabsTrigger>
        </TabsList>

        {/* === Tab 1:辩论回放 === */}
        <TabsContent value="debate" className="mt-4 space-y-0">
          {!hasDebateContext ? (
            <Section padded={false}>
              <EmptyState
                icon={<Brain className="h-5 w-5" />}
                title={t("noDebateContext")}
              />
            </Section>
          ) : (
            <>
              {/* 多空辩论双栏 */}
              <div className="mb-4 grid grid-cols-1 gap-3 sm:mb-6 md:grid-cols-2">
                {bullFinal && (
                  <DebateCard
                    icon={<TrendingUp className="h-4 w-4 text-success" />}
                    title={t("bullFinal")}
                    tone="success"
                    content={bullFinal}
                  />
                )}
                {bearFinal && (
                  <DebateCard
                    icon={<TrendingDown className="h-4 w-4 text-danger" />}
                    title={t("bearFinal")}
                    tone="danger"
                    content={bearFinal}
                  />
                )}
              </div>

              {/* 分析师报告网格(5 个分析师) */}
              {Object.keys(analystReports).length > 0 && (
                <Section
                  title={t("analystReports")}
                  icon={<FileText className="h-4 w-4" />}
                >
                  <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                    {Object.entries(analystReports).map(([role, text]) => {
                      const meta = ANALYST_META[role] || {
                        label: role,
                        icon: FileText,
                        color: "text-muted-foreground",
                      };
                      const Icon = meta.icon;
                      const content =
                        typeof text === "string"
                          ? text
                          : JSON.stringify(text, null, 2);
                      return (
                        <div
                          key={role}
                          className="grid gap-1.5 rounded-md border border-border bg-muted/20 p-3"
                        >
                          <Label className="flex items-center gap-1.5 text-xs font-medium">
                            <Icon className={`h-3.5 w-3.5 ${meta.color}`} />
                            {meta.label}
                            <Badge
                              variant="outline"
                              className="ml-auto text-[11px]"
                            >
                              {role}
                            </Badge>
                          </Label>
                          <ScrollArea className="max-h-56">
                            <pre className="whitespace-pre-wrap break-words pr-3 text-xs leading-relaxed text-foreground/90">
                              {content}
                            </pre>
                          </ScrollArea>
                        </div>
                      );
                    })}
                  </div>
                </Section>
              )}

              {/* 风控辩论历史 */}
              {riskHistory.length > 0 && (
                <div className="mb-4 sm:mb-6">
                  <DebateCard
                    icon={<ShieldCheck className="h-4 w-4 text-warning" />}
                    title={`${t("riskHistory")} · ${riskHistory.length} ${tc("rounds")}`}
                    tone="warning"
                    content={riskHistory
                      .map((r, i) => {
                        const textR =
                          typeof r === "string"
                            ? r
                            : JSON.stringify(r, null, 2);
                        return `### ${t("roundLabel")} ${i + 1}\n${textR}`;
                      })
                      .join("\n\n---\n\n")}
                  />
                </div>
              )}

              {/* 交易员提案 + 研究计划 双栏 */}
              <div className="mb-4 grid grid-cols-1 gap-3 sm:mb-6 md:grid-cols-2">
                {traderProposal && (
                  <DebateCard
                    icon={
                      <ScrollText className="h-4 w-4 text-muted-foreground" />
                    }
                    title={t("traderProposal")}
                    tone="muted"
                    content={JSON.stringify(traderProposal, null, 2)}
                    mono
                  />
                )}
                {researchPlan && (
                  <DebateCard
                    icon={
                      <FileText className="h-4 w-4 text-muted-foreground" />
                    }
                    title={t("researchPlan")}
                    tone="muted"
                    content={JSON.stringify(researchPlan, null, 2)}
                    mono
                  />
                )}
              </div>

              {/* 历史反思 */}
              {reflection && (
                <div className="mb-4 sm:mb-6">
                  <DebateCard
                    icon={<Lightbulb className="h-4 w-4 text-warning" />}
                    title={t("reflection")}
                    tone="warning"
                    content={reflection}
                  />
                </div>
              )}
            </>
          )}
        </TabsContent>

        {/* === Tab 2:市场数据快照 === */}
        <TabsContent value="market" className="mt-4 space-y-0">
          {/* 新闻列表 */}
          <Section
            title={t("snapshotNews")}
            icon={<Newspaper className="h-4 w-4" />}
            padded={newsList.length > 0}
            actions={
              <Badge variant="muted" className="text-[11px]">
                {newsList.length} {tc("items")}
              </Badge>
            }
          >
            {newsList.length === 0 ? (
              <EmptyState compact title={t("noSnapshotData")} />
            ) : (
              <div className="space-y-2">
                {newsList.map((n, i) => (
                  <div
                    key={i}
                    className="rounded-md border border-border bg-muted/20 p-2.5"
                  >
                    <div className="flex items-start justify-between gap-2">
                      <span className="text-xs font-medium text-foreground">
                        {(n.title as string) || `News #${i + 1}`}
                      </span>
                      {n.sentiment_label != null && (
                        <Badge
                          variant={
                            (n.sentiment_label as string)
                              .toLowerCase()
                              .includes("pos")
                              ? "success"
                              : (n.sentiment_label as string)
                                    .toLowerCase()
                                    .includes("neg")
                                ? "danger"
                                : "muted"
                          }
                          className="text-[11px]"
                        >
                          {String(n.sentiment_label)}
                        </Badge>
                      )}
                    </div>
                    {(n.body as string) && (
                      <p className="mt-1 line-clamp-2 text-xs text-muted-foreground">
                        {String(n.body)}
                      </p>
                    )}
                    <div className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11px] text-muted-foreground">
                      {n.source != null && <span>· {String(n.source)}</span>}
                      {n.published_on != null && (
                        <span>
                          ·{" "}
                          {new Date(String(n.published_on)).toLocaleString(
                            "zh-CN",
                            { hour12: false },
                          )}
                        </span>
                      )}
                      {n.url != null && (
                        <a
                          href={String(n.url)}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="text-primary hover:underline"
                        >
                          ↗
                        </a>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </Section>

          {/* 链上指标 + 鲸鱼转账 双栏 */}
          <div className="grid gap-4 sm:gap-6 md:grid-cols-2">
            <Section
              title={t("snapshotOnchain")}
              icon={<Waves className="h-4 w-4" />}
              padded={Object.keys(onchainData).length > 0}
              className="mb-0"
            >
              {Object.keys(onchainData).length === 0 ? (
                <EmptyState compact title={t("noSnapshotData")} />
              ) : (
                <ScrollArea className="max-h-72">
                  <pre className="whitespace-pre-wrap break-words pr-3 text-xs leading-relaxed text-foreground/90">
                    {JSON.stringify(onchainData, null, 2)}
                  </pre>
                </ScrollArea>
              )}
            </Section>

            <Section
              title={t("snapshotWhale")}
              icon={<Fish className="h-4 w-4" />}
              padded={whaleTransfers.length > 0}
              className="mb-0"
              actions={
                <Badge variant="muted" className="text-[11px]">
                  {whaleTransfers.length} {tc("items")}
                </Badge>
              }
            >
              {whaleTransfers.length === 0 ? (
                <EmptyState compact title={t("noSnapshotData")} />
              ) : (
                <ScrollArea className="max-h-72">
                  <div className="space-y-1.5 pr-3">
                    {whaleTransfers.map((w, i) => (
                      <div
                        key={i}
                        className="rounded border border-border bg-muted/20 p-2 text-xs"
                      >
                        <pre className="whitespace-pre-wrap break-words leading-relaxed text-foreground/90">
                          {JSON.stringify(w, null, 2)}
                        </pre>
                      </div>
                    ))}
                  </div>
                </ScrollArea>
              )}
            </Section>
          </div>

          {/* 基本面 + 指标 双栏 */}
          <div className="mt-4 grid gap-4 sm:mt-6 sm:gap-6 md:grid-cols-2">
            <Section
              title={t("snapshotFundamentals")}
              icon={<BarChart3 className="h-4 w-4" />}
              padded={Object.keys(fundamentals).length > 0}
              className="mb-0"
            >
              {Object.keys(fundamentals).length === 0 ? (
                <EmptyState compact title={t("noSnapshotData")} />
              ) : (
                <ScrollArea className="max-h-72">
                  <pre className="whitespace-pre-wrap break-words pr-3 text-xs leading-relaxed text-foreground/90">
                    {JSON.stringify(fundamentals, null, 2)}
                  </pre>
                </ScrollArea>
              )}
            </Section>

            <Section
              title={t("snapshotIndicators")}
              icon={<Gauge className="h-4 w-4" />}
              padded={Object.keys(indicators).length > 0}
              className="mb-0"
            >
              {Object.keys(indicators).length === 0 ? (
                <EmptyState compact title={t("noSnapshotData")} />
              ) : (
                <ScrollArea className="max-h-72">
                  <pre className="whitespace-pre-wrap break-words pr-3 text-xs leading-relaxed text-foreground/90">
                    {JSON.stringify(indicators, null, 2)}
                  </pre>
                </ScrollArea>
              )}
            </Section>
          </div>

          {/* 知识库上下文 */}
          {market.knowledge_context && (
            <Section
              title={t("snapshotKnowledge")}
              icon={<Database className="h-4 w-4" />}
              className="mt-4 sm:mt-6"
            >
              <ScrollArea className="max-h-72">
                <pre className="whitespace-pre-wrap break-words pr-3 text-xs leading-relaxed text-foreground/90">
                  {market.knowledge_context}
                </pre>
              </ScrollArea>
            </Section>
          )}
        </TabsContent>

        {/* === Tab 3:原始 JSON === */}
        <TabsContent value="raw" className="mt-4">
          <Section
            title={t("rawJsonTitle")}
            subtitle={t("rawJsonDesc")}
            icon={<FileText className="h-4 w-4" />}
          >
            <ScrollArea className="max-h-[600px]">
              <pre className="whitespace-pre-wrap break-words pr-3 text-xs leading-relaxed text-foreground/90">
                {JSON.stringify(detail.decision_json, null, 2)}
              </pre>
            </ScrollArea>
          </Section>
        </TabsContent>
      </Tabs>

      {/* ===== 页脚:决策 ID + 返回 ===== */}
      <div className="flex items-center justify-between border-t border-border pt-4 text-xs text-muted-foreground">
        <span>
          {tc("decisionId")}:{" "}
          <code className="font-mono text-foreground/80">{detail.id}</code>
        </span>
        <Button
          variant="outline"
          size="sm"
          onClick={() => window.history.back()}
        >
          <ArrowLeft className="h-4 w-4" />
          {tc("back")}
        </Button>
      </div>
    </>
  );
}

/* ---------------- 子组件 ---------------- */

function DebateCard({
  icon,
  title,
  content,
  tone = "muted",
  mono = false,
}: {
  icon: React.ReactNode;
  title: string;
  content: string;
  tone?: "success" | "danger" | "warning" | "muted";
  mono?: boolean;
}) {
  const toneClass =
    tone === "success"
      ? "border-success/30 bg-success/5"
      : tone === "danger"
        ? "border-danger/30 bg-danger/5"
        : tone === "warning"
          ? "border-warning/30 bg-warning/5"
          : "border-border bg-muted/20";
  return (
    <div className={`grid gap-1.5 rounded-md border p-3 ${toneClass}`}>
      <Label className="flex items-center gap-1.5 text-xs font-medium text-foreground">
        {icon}
        {title}
      </Label>
      <ScrollArea className="max-h-72">
        <pre
          className={`whitespace-pre-wrap break-words pr-3 text-xs leading-relaxed text-foreground/90 ${mono ? "font-mono" : ""}`}
        >
          {content}
        </pre>
      </ScrollArea>
    </div>
  );
}

/** 检查时间轴某阶段是否有数据(供高亮判断)。 */
function _stageHasData(stage: string, detail: DecisionDetail): boolean {
  const m = detail.market_data;
  const d = detail.debate;
  switch (stage) {
    case "market_data":
      return (
        m.current_price != null ||
        (m.news_data?.length ?? 0) > 0 ||
        Object.keys(m.onchain_data || {}).length > 0 ||
        Object.keys(m.fundamentals_data || {}).length > 0 ||
        (m.whale_transfers?.length ?? 0) > 0
      );
    case "analysts":
      return Object.keys(detail.analyst_reports || {}).length > 0;
    case "debate":
      return Boolean(d.bull_final || d.bear_final);
    case "research":
      return Boolean(d.research_plan);
    case "trader":
      return Boolean(d.trader_proposal);
    case "risk":
      return (d.risk_history?.length ?? 0) > 0;
    case "reflection":
      return Boolean(d.reflection);
    case "portfolio":
      return Boolean(detail.rating);
    case "persist":
      return Boolean(detail.id);
    default:
      return false;
  }
}
