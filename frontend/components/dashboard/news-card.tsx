"use client";

import { Newspaper } from "lucide-react";

import { newsApi, type NewsArticleItem } from "@/lib/api";
import { useStaticRefresh } from "@/lib/use-static-refresh";
import { Badge } from "@/components/ui/badge";
import { DashboardCardShell } from "./dashboard-card-shell";

/**
 * 新闻快讯面板(QF-P1-1):展示最近 5 条加密货币新闻。
 *
 * 数据源:GET /api/v1/news?page_size=5
 * 刷新:60s
 * 数据来源:NewsPoller 周期拉取 CryptoCompare + CryptoPanic
 */
export function NewsCard({ intervalSec = 60 }: { intervalSec?: number }) {
  const { data, loading, error, refresh, lastUpdated } = useStaticRefresh<
    NewsArticleItem[]
  >(
    async () => (await newsApi.list({ page: 1, page_size: 5 }))?.items ?? [],
    { intervalSec, immediate: true },
  );

  const news = data ?? [];

  return (
    <DashboardCardShell
      title="新闻快讯(最近 5 条)"
      icon={Newspaper}
      source="GET /api/v1/news"
      lastUpdated={lastUpdated}
      loading={loading && news.length === 0}
      error={error}
      onRefresh={refresh}
      viewAllHref="/news"
      empty={news.length === 0}
      emptyText="暂无新闻快讯"
    >
      <ul className="space-y-2">
        {news.map((n) => (
          <li
            key={n.id}
            className="rounded-md border border-border/60 bg-card/40 p-2.5 text-xs transition-all duration-150 hover:border-border hover:bg-accent/40"
          >
            <a
              href={n.url}
              target="_blank"
              rel="noopener noreferrer"
              className="mb-1 block line-clamp-2 font-medium text-foreground hover:text-primary hover:underline"
            >
              {n.title}
            </a>
            <div className="flex items-center justify-between text-[11px] text-muted-foreground/70">
              <div className="flex items-center gap-1">
                <Badge variant="outline" className="text-[11px] font-normal">
                  {n.source}
                </Badge>
                {n.symbol && (
                  <Badge variant="secondary" className="text-[11px]">
                    {n.symbol}
                  </Badge>
                )}
                {n.sentiment_label && (
                  <Badge
                    variant={
                      n.sentiment_label === "positive"
                        ? "default"
                        : n.sentiment_label === "negative"
                          ? "danger"
                          : "secondary"
                    }
                    className="text-[11px]"
                  >
                    {n.sentiment_label}
                  </Badge>
                )}
              </div>
              <span>
                {new Date(n.published_on).toLocaleString("zh-CN", {
                  hour12: false,
                  month: "2-digit",
                  day: "2-digit",
                  hour: "2-digit",
                  minute: "2-digit",
                })}
              </span>
            </div>
          </li>
        ))}
      </ul>
    </DashboardCardShell>
  );
}
