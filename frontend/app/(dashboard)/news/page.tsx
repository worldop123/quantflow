"use client";

/**
 * 新闻舆情页(设计系统 v2 "Mission Control" 重写)。
 *
 * 功能保留(与旧版逐项对齐):
 * - 新闻列表(按发布时间倒序,symbol/source 过滤 + 分页)
 * - 情绪分布统计(positive/negative/neutral,本页)— KpiStrip
 * - NewsPoller 运行状态(running/last_run/error_count/fetched_count)
 * - 新闻详情 Dialog(正文 / 分类 / 情绪 / 原文外链)
 * - 过滤器重置 + 手动刷新
 *
 * 数据来自 newsApi:list / getStatus。
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import { useTranslations } from "next-intl";
import {
  Newspaper,
  RefreshCw,
  Filter,
  ExternalLink,
  TrendingUp,
  TrendingDown,
  Minus,
} from "lucide-react";

import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
} from "@/components/ui/dialog";
import { ScrollArea } from "@/components/ui/scroll-area";

import {
  newsApi,
  type NewsArticleItem,
  type NewsListResponse,
  type NewsPollerStatus,
} from "@/lib/api";
import { formatNumber, formatDateTime, formatRelativeTime } from "@/lib/format";
import { cn } from "@/lib/utils";
import {
  PageShell,
  Section,
  KpiStrip,
  DataTable,
  LiveBadge,
  type ColumnDef,
} from "@/components/terminal";

/** 情绪标签 → 颜色 / 图标。 */
function sentimentTone(label?: string | null): {
  className: string;
  Icon: typeof TrendingUp;
  badge: "success" | "danger" | "default";
} {
  const l = (label ?? "").toLowerCase();
  if (l === "positive" || l === "bullish")
    return { className: "text-success", Icon: TrendingUp, badge: "success" };
  if (l === "negative" || l === "bearish")
    return { className: "text-danger", Icon: TrendingDown, badge: "danger" };
  return { className: "text-muted-foreground", Icon: Minus, badge: "default" };
}

const PAGE_SIZE = 20;

export default function NewsPage() {
  const t = useTranslations("newsPage");

  // 过滤
  const [symbol, setSymbol] = useState<string>("");
  const [source, setSource] = useState<string>("");
  const [page, setPage] = useState<number>(1);

  // 列表
  const [list, setList] = useState<NewsListResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);

  // 详情
  const [detail, setDetail] = useState<NewsArticleItem | null>(null);

  // Poller 状态
  const [status, setStatus] = useState<NewsPollerStatus | null>(null);
  const [statusLoading, setStatusLoading] = useState(true);

  const loadList = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await newsApi.list({
        symbol: symbol || undefined,
        source: source || undefined,
        page,
        page_size: PAGE_SIZE,
      });
      setList(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载新闻列表失败");
    } finally {
      setLoading(false);
    }
  }, [symbol, source, page]);

  const loadStatus = useCallback(async () => {
    setStatusLoading(true);
    try {
      const data = await newsApi.getStatus();
      setStatus(data);
    } catch {
      // 状态加载失败不阻塞主列表
    } finally {
      setStatusLoading(false);
    }
  }, []);

  useEffect(() => {
    loadList();
  }, [loadList]);

  useEffect(() => {
    loadStatus();
  }, [loadStatus]);

  async function handleRefresh() {
    setRefreshing(true);
    await Promise.allSettled([loadList(), loadStatus()]);
    setRefreshing(false);
  }

  function handleResetFilters() {
    setSymbol("");
    setSource("");
    setPage(1);
  }

  // 派生
  const total = list?.total ?? 0;
  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const items = list?.items ?? [];

  // Poller 字段宽松提取
  const pollerRunning = Boolean(
    status && (status.running === true || status.is_running === true),
  );
  const pollerLastRun = (status?.last_run ?? status?.last_run_at ?? null) as
    | string
    | null;
  const pollerErrorCount = Number(status?.error_count ?? status?.errors ?? 0);
  const pollerFetchedCount = Number(
    status?.fetched_count ?? status?.total_fetched ?? 0,
  );

  // 当前页统计:情绪分布
  const sentimentStats = useMemo(() => {
    let pos = 0;
    let neg = 0;
    let neu = 0;
    for (const item of items) {
      const label = (item.sentiment_label ?? "").toLowerCase();
      if (label === "positive" || label === "bullish") pos += 1;
      else if (label === "negative" || label === "bearish") neg += 1;
      else neu += 1;
    }
    return { pos, neg, neu };
  }, [items]);

  /** 新闻列表列定义。 */
  const newsColumns = useMemo<ColumnDef<NewsArticleItem>[]>(
    () => [
      {
        key: "title",
        header: t("title"),
        render: (n) => (
          <button
            type="button"
            onClick={() => setDetail(n)}
            className="line-clamp-2 max-w-[420px] text-left text-sm font-medium leading-snug text-foreground hover:text-primary hover:underline"
          >
            {n.title}
          </button>
        ),
      },
      {
        key: "source",
        header: t("source"),
        render: (n) => (
          <Badge variant="outline" className="font-mono text-[11px]">
            {n.source}
          </Badge>
        ),
      },
      {
        key: "symbol",
        header: t("symbol"),
        hideOnMobile: true,
        render: (n) => (
          <span className="font-mono text-xs">{n.symbol ?? "—"}</span>
        ),
      },
      {
        key: "sentiment",
        header: t("sentiment"),
        render: (n) => {
          const tone = sentimentTone(n.sentiment_label);
          const ToneIcon = tone.Icon;
          return n.sentiment_label ? (
            <span
              className={cn("flex items-center gap-1 text-xs", tone.className)}
            >
              <ToneIcon className="h-3 w-3" />
              <span className="truncate">{n.sentiment_label}</span>
              {n.sentiment_score != null && (
                <span className="font-mono text-[11px] text-muted-foreground">
                  {n.sentiment_score > 0 ? "+" : ""}
                  {formatNumber(n.sentiment_score, 2)}
                </span>
              )}
            </span>
          ) : (
            <span className="text-xs text-muted-foreground">—</span>
          );
        },
      },
      {
        key: "published",
        header: t("publishedOn"),
        hideOnMobile: true,
        render: (n) => (
          <div className="flex flex-col text-xs text-muted-foreground">
            <span>{formatDateTime(n.published_on)}</span>
            <span className="text-[11px]">
              {formatRelativeTime(n.published_on)}
            </span>
          </div>
        ),
      },
      {
        key: "actions",
        header: t("actions"),
        align: "right",
        render: (n) => (
          <a
            href={n.url}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex text-muted-foreground hover:text-primary"
            title={n.url}
          >
            <ExternalLink className="h-3 w-3" />
          </a>
        ),
      },
    ],
    [t],
  );

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<Newspaper className="h-5 w-5" />}
      status={
        <LiveBadge
          state={pollerRunning ? "live" : "offline"}
          label={pollerRunning ? t("running") : t("no")}
        />
      }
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
      {/* Poller 状态 + 情绪分布 — 一体式 KPI 指标带 */}
      <KpiStrip
        items={[
          {
            label: t("pollerStatus"),
            value: statusLoading ? "—" : pollerRunning ? t("yes") : t("no"),
            tone: pollerRunning ? "up" : "neutral",
            hint: pollerLastRun
              ? `${t("lastRun")} ${formatDateTime(pollerLastRun)}`
              : t("running"),
          },
          {
            label: t("errorCount"),
            value: formatNumber(pollerErrorCount, 0),
            tone: pollerErrorCount > 0 ? "down" : "up",
            hint: pollerErrorCount > 0 ? "存在错误" : "正常",
          },
          {
            label: t("fetchedCount"),
            value: formatNumber(pollerFetchedCount, 0),
            hint: t("totalCount", { count: total }),
          },
          {
            label: t("positive"),
            value: sentimentStats.pos,
            tone: "up",
            hint: t("sentimentDist"),
          },
          {
            label: t("negative"),
            value: sentimentStats.neg,
            tone: sentimentStats.neg > 0 ? "down" : "neutral",
            hint: t("sentimentDist"),
          },
          {
            label: t("neutral"),
            value: sentimentStats.neu,
            hint: t("sentimentDist"),
          },
        ]}
      />

      {/* 过滤器 */}
      <Section
        title={t("filters")}
        subtitle={t("filtersDesc")}
        icon={<Filter className="h-4 w-4" />}
      >
        <div className="grid grid-cols-1 gap-3 lg:grid-cols-3">
          <div className="space-y-1">
            <label className="text-xs text-muted-foreground">{t("symbol")}</label>
            <Input
              className="h-8"
              placeholder="BTC / ETH"
              value={symbol}
              onChange={(e) => {
                setSymbol(e.target.value);
                setPage(1);
              }}
            />
          </div>
          <div className="space-y-1">
            <label className="text-xs text-muted-foreground">{t("source")}</label>
            <Input
              className="h-8"
              placeholder="coindesk / decrypt"
              value={source}
              onChange={(e) => {
                setSource(e.target.value);
                setPage(1);
              }}
            />
          </div>
          <div className="flex items-end">
            <Button
              variant="ghost"
              size="sm"
              className="h-8"
              onClick={handleResetFilters}
            >
              {t("resetFilters")}
            </Button>
          </div>
        </div>
      </Section>

      {/* 新闻列表 */}
      <Section
        title={t("newsList")}
        subtitle={t("totalCount", { count: total })}
        icon={<Newspaper className="h-4 w-4" />}
        padded={false}
        actions={
          <div className="flex items-center gap-2">
            <span className="text-xs text-muted-foreground">
              {t("pageInfo", { page, total: totalPages })}
            </span>
            <Button
              variant="outline"
              size="sm"
              className="h-7"
              onClick={() => setPage((p) => Math.max(1, p - 1))}
              disabled={page <= 1 || loading}
            >
              {t("prev")}
            </Button>
            <Button
              variant="outline"
              size="sm"
              className="h-7"
              onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
              disabled={page >= totalPages || loading}
            >
              {t("next")}
            </Button>
          </div>
        }
      >
        {error ? (
          <div className="flex items-center justify-between gap-2 p-4 text-sm text-danger">
            <span>{error}</span>
            <Button variant="outline" size="sm" onClick={loadList}>
              {t("retry")}
            </Button>
          </div>
        ) : (
          <DataTable
            columns={newsColumns}
            rows={items}
            rowKey={(n) => n.id}
            loading={loading && items.length === 0}
            emptyTitle={t("empty")}
            className="max-h-[640px] overflow-y-auto"
          />
        )}
      </Section>

      {/* 详情 Dialog */}
      <Dialog open={!!detail} onOpenChange={(open) => !open && setDetail(null)}>
        <DialogContent className="sm:max-w-2xl">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <Newspaper className="h-4 w-4 text-primary" />
              {t("detailTitle")}
            </DialogTitle>
            <DialogDescription>{t("detailDescription")}</DialogDescription>
          </DialogHeader>
          {detail && (
            <ScrollArea className="max-h-[70vh]">
              <div className="space-y-4 px-1">
                <div>
                  <h3 className="text-base font-semibold leading-snug">
                    {detail.title}
                  </h3>
                  <div className="mt-2 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                    <Badge variant="outline" className="font-mono text-[11px]">
                      {detail.source}
                    </Badge>
                    {detail.symbol && (
                      <Badge variant="outline" className="font-mono text-[11px]">
                        {detail.symbol}
                      </Badge>
                    )}
                    {detail.sentiment_label && (
                      <Badge variant={sentimentTone(detail.sentiment_label).badge}>
                        {detail.sentiment_label}
                        {detail.sentiment_score != null && (
                          <span className="ml-1 font-mono text-[11px]">
                            {detail.sentiment_score > 0 ? "+" : ""}
                            {formatNumber(detail.sentiment_score, 2)}
                          </span>
                        )}
                      </Badge>
                    )}
                    <span>{formatDateTime(detail.published_on)}</span>
                    <a
                      href={detail.url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex text-primary hover:underline"
                    >
                      <ExternalLink className="mr-1 h-3 w-3" />
                      {t("readOriginal")}
                    </a>
                  </div>
                </div>

                {detail.categories && detail.categories.length > 0 && (
                  <div className="flex flex-wrap items-center gap-1">
                    <span className="text-xs text-muted-foreground">
                      {t("categories")}:
                    </span>
                    {detail.categories.map((cat) => (
                      <Badge key={cat} variant="outline" className="text-[11px]">
                        {cat}
                      </Badge>
                    ))}
                  </div>
                )}

                {detail.body && (
                  <div>
                    <div className="mb-2 text-xs text-muted-foreground">
                      {t("body")}:
                    </div>
                    <div className="whitespace-pre-wrap break-words rounded-md border border-border bg-muted/20 p-3 text-sm leading-relaxed text-foreground">
                      {detail.body}
                    </div>
                  </div>
                )}

                <div className="rounded-md border border-border bg-muted/10 p-3 text-xs text-muted-foreground">
                  <div className="flex flex-wrap gap-3">
                    <span>
                      {t("fetchedAt")}: {formatDateTime(detail.fetched_at)}
                    </span>
                    <span className="font-mono text-[11px]">id: {detail.id}</span>
                  </div>
                </div>
              </div>
            </ScrollArea>
          )}
        </DialogContent>
      </Dialog>
    </PageShell>
  );
}
