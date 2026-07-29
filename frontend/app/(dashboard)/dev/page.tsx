"use client";

/**
 * 开发者中心索引页(设计系统 v2 "Mission Control" 重写)。
 *
 * 作为开发者中心入口,展示 5 个子页面入口:
 * - /dev/plugins   我的插件
 * - /dev/upload    上传插件
 * - /dev/debug     策略调试
 * - /dev/backtest  策略回测
 * - /dev/audit     审计只读
 *
 * 结构:PageShell → KpiStrip(3 项概览,并发拉取容错)→ Section 入口列表行。
 */

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import {
  Code2,
  Puzzle,
  Upload,
  Terminal,
  FlaskConical,
  ScrollText,
  ArrowRight,
  AlertCircle,
  Loader2,
  RefreshCw,
  BookOpen,
  type LucideIcon,
} from "lucide-react";
import { useTranslations } from "next-intl";

import { Button } from "@/components/ui/button";
import { devApi } from "@/lib/api";
import { cn } from "@/lib/utils";
import {
  PageShell,
  Section,
  KpiStrip,
  AnimatedNumber,
} from "@/components/terminal";

/* ----------------------------- 入口配置 ----------------------------- */

interface DevEntry {
  key: "plugins" | "upload" | "debug" | "backtest" | "audit" | "resources";
  href: string;
  icon: LucideIcon;
  /** 关联统计指标键。 */
  statKey?: "pluginsCount" | "decisionsCount" | "auditCount";
}

const ENTRIES: DevEntry[] = [
  { key: "plugins", href: "/dev/plugins", icon: Puzzle, statKey: "pluginsCount" },
  { key: "upload", href: "/dev/upload", icon: Upload },
  { key: "debug", href: "/dev/debug", icon: Terminal, statKey: "decisionsCount" },
  { key: "backtest", href: "/dev/backtest", icon: FlaskConical },
  { key: "audit", href: "/dev/audit", icon: ScrollText, statKey: "auditCount" },
  { key: "resources", href: "/dev/resources", icon: BookOpen },
];

/* ----------------------------- 概览统计 ----------------------------- */

interface DevOverview {
  pluginsCount: number;
  decisionsCount: number;
  auditCount: number;
}

const EMPTY_OVERVIEW: DevOverview = {
  pluginsCount: 0,
  decisionsCount: 0,
  auditCount: 0,
};

/**
 * 并发拉取 3 个端点概览统计(Promise.allSettled 容错,任一失败不影响其他)。
 *
 * 为减少首屏等待,各端点 page_size=1(只取 total 字段),实际列表数据进入子页面再加载。
 */
async function loadOverview(): Promise<DevOverview> {
  const [pluginsR, decisionsR, auditR] = await Promise.allSettled([
    devApi.listMySubmissions({ page: 1, page_size: 1 }),
    devApi.listDecisions({ page: 1, page_size: 1 }),
    devApi.listAuditLogs({ page: 1, page_size: 1 }),
  ]);
  return {
    pluginsCount:
      pluginsR.status === "fulfilled" ? (pluginsR.value.total ?? 0) : 0,
    decisionsCount:
      decisionsR.status === "fulfilled" ? (decisionsR.value.total ?? 0) : 0,
    auditCount: auditR.status === "fulfilled" ? (auditR.value.total ?? 0) : 0,
  };
}

/* ----------------------------- 页面 ----------------------------- */

export default function DevIndexPage() {
  const t = useTranslations("devHomePage");
  const [overview, setOverview] = useState<DevOverview>(EMPTY_OVERVIEW);
  const [loading, setLoading] = useState(true);
  const [partialError, setPartialError] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setPartialError(false);
    try {
      const ov = await loadOverview();
      setOverview(ov);
      // 任一接口失败 → 提示部分加载失败,但已成功项照常展示
      if (
        ov.pluginsCount === 0 &&
        ov.decisionsCount === 0 &&
        ov.auditCount === 0
      ) {
        setPartialError(true);
      }
    } catch {
      setPartialError(true);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<Code2 className="h-5 w-5" />}
      actions={
        <Button variant="outline" size="sm" onClick={load} disabled={loading}>
          <RefreshCw className={cn("h-4 w-4", loading && "animate-spin")} />
          {t("refreshOverview")}
        </Button>
      }
    >
      {/* 概览提示:部分加载失败时展示,但不阻断入口 */}
      {partialError && !loading && (
        <div className="mb-4 flex items-center gap-2 rounded-md border border-warning/30 bg-warning/10 px-3 py-2 text-sm text-warning sm:mb-6">
          <AlertCircle className="h-4 w-4 shrink-0" />
          {t("partialError")}
        </div>
      )}

      {/* 一体式 KPI 指标带:3 项概览统计 */}
      <KpiStrip
        items={[
          {
            label: t("kpi.plugins"),
            value: (
              <AnimatedNumber
                value={loading ? null : overview.pluginsCount}
                format={(v) => String(Math.round(v))}
              />
            ),
          },
          {
            label: t("kpi.decisions"),
            value: (
              <AnimatedNumber
                value={loading ? null : overview.decisionsCount}
                format={(v) => String(Math.round(v))}
              />
            ),
          },
          {
            label: t("kpi.audit"),
            value: (
              <AnimatedNumber
                value={loading ? null : overview.auditCount}
                format={(v) => String(Math.round(v))}
              />
            ),
          },
        ]}
      />

      {/* 工具入口列表(整行可点,非卡片网格) */}
      <Section
        title={t("entriesTitle")}
        subtitle={t("entriesDesc")}
        icon={<Code2 className="h-4 w-4" />}
        padded={false}
      >
        <ul className="divide-y divide-border/60">
          {ENTRIES.map((entry) => {
            const Icon = entry.icon;
            const stat = entry.statKey ? overview[entry.statKey] : undefined;
            return (
              <li key={entry.href}>
                <Link
                  href={entry.href}
                  className="group flex items-center gap-3 px-4 py-3.5 transition-colors hover:bg-accent/40"
                >
                  <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-md border border-border bg-surface-3 text-primary">
                    <Icon className="h-4 w-4" />
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
                      <span className="text-sm font-medium text-foreground">
                        {t(`entries.${entry.key}.title`)}
                      </span>
                      {stat !== undefined && (
                        <span className="font-mono text-[11px] tabular-nums text-muted-foreground">
                          {loading ? (
                            <Loader2 className="inline h-3 w-3 animate-spin" />
                          ) : stat > 0 ? (
                            t("statCount", { count: stat })
                          ) : (
                            t("statEmpty")
                          )}
                        </span>
                      )}
                    </span>
                    <span className="mt-0.5 block truncate text-xs text-muted-foreground">
                      {t(`entries.${entry.key}.desc`)}
                    </span>
                    <span className="mt-0.5 block truncate text-[11px] text-muted-foreground/70">
                      {t(`entries.${entry.key}.hint`)}
                    </span>
                  </span>
                  <span className="flex shrink-0 items-center gap-1 text-xs text-muted-foreground transition-colors group-hover:text-primary">
                    {t("enter")}
                    <ArrowRight className="h-3.5 w-3.5 transition-transform group-hover:translate-x-0.5" />
                  </span>
                </Link>
              </li>
            );
          })}
        </ul>
      </Section>
    </PageShell>
  );
}
