"use client";

/**
 * 我的账户页(/account)— 设计系统 v2 "Mission Control" 重写版。
 *
 * 结构:PageShell → 身份区(Section)→ 用量 KPI 带(KpiStrip)→
 *       快捷入口(Section 内嵌菜单式链接)→ 二步验证(TotpManager)。
 * 数据来源:getCurrentUser + profileApi.get + billingApi.usage(逻辑不变)。
 */

import { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import {
  UserCircle,
  Settings,
  KeyRound,
  Bell,
  CreditCard,
  Coins,
  Sparkles,
  Puzzle,
  LogOut,
  Copy,
  Check,
  ChevronRight,
  LayoutGrid,
  type LucideIcon,
} from "lucide-react";

import { TotpManager } from "@/components/auth/totp-manager";
import { Avatar, AvatarFallback } from "@/components/ui/avatar";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { toast } from "@/components/ui/toast";
import { PageShell, Section, KpiStrip } from "@/components/terminal";
import {
  profileApi,
  billingApi,
  type UserProfile,
  type UsageStats,
} from "@/lib/api";
import { getCurrentUser, getUserInitials, logout } from "@/lib/auth";
import type { User } from "@/lib/api";
import { cn } from "@/lib/utils";
import { formatCompact, formatNumber } from "@/lib/format";

/** 角色 Badge 颜色映射。 */
const ROLE_VARIANT: Record<
  string,
  "default" | "secondary" | "success" | "warning" | "danger"
> = {
  super_admin: "danger",
  tenant_admin: "warning",
  developer: "secondary",
  trader: "success",
  risk: "default",
  viewer: "default",
};

/** 角色 i18n 标签。 */
const ROLE_LABEL: Record<string, string> = {
  super_admin: "系统管理员",
  tenant_admin: "租户管理员",
  developer: "开发者",
  trader: "交易员",
  risk: "风控",
  viewer: "观察者",
};

/** 快捷入口配置。 */
interface QuickLink {
  href: string;
  icon: LucideIcon;
  titleKey: string;
  descKey: string;
}

const QUICK_LINKS: QuickLink[] = [
  { href: "/profile", icon: UserCircle, titleKey: "profile", descKey: "profileDesc" },
  { href: "/settings", icon: Settings, titleKey: "settings", descKey: "settingsDesc" },
  { href: "/api-keys", icon: KeyRound, titleKey: "apiKeys", descKey: "apiKeysDesc" },
  { href: "/notifications", icon: Bell, titleKey: "notifications", descKey: "notificationsDesc" },
  { href: "/billing", icon: CreditCard, titleKey: "billing", descKey: "billingDesc" },
  { href: "/tokens", icon: Coins, titleKey: "tokens", descKey: "tokensDesc" },
  { href: "/free-models", icon: Sparkles, titleKey: "freeModels", descKey: "freeModelsDesc" },
  { href: "/plugins", icon: Puzzle, titleKey: "plugins", descKey: "pluginsDesc" },
];

export default function AccountPage() {
  const t = useTranslations("accountPage");
  const router = useRouter();
  const [user, setUser] = useState<User | null>(null);
  const [profile, setProfile] = useState<UserProfile | null>(null);
  const [usage, setUsage] = useState<UsageStats | null>(null);
  const [loading, setLoading] = useState(true);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const u = await getCurrentUser();
        if (cancelled) return;
        setUser(u);
        // 并行拉取 profile + usage
        const [p, usg] = await Promise.allSettled([
          profileApi.get(),
          billingApi.usage(),
        ]);
        if (cancelled) return;
        if (p.status === "fulfilled") setProfile(p.value);
        if (usg.status === "fulfilled") setUsage(usg.value);
      } catch {
        // 静默:getCurrentUser 失败时 auth 层会跳转登录
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  /** 复制工作区 ID 到剪贴板。 */
  async function handleCopyTenantId() {
    const tid = user?.tenant_id ?? profile?.tenant_id;
    if (!tid) return;
    try {
      await navigator.clipboard.writeText(tid);
      setCopied(true);
      toast.success(t("tenantIdCopied"));
      setTimeout(() => setCopied(false), 2000);
    } catch {
      toast.error("复制失败");
    }
  }

  function handleLogout() {
    logout();
    router.push("/login");
  }

  const displayName = profile?.name ?? user?.name ?? user?.email ?? t("user");
  const email = profile?.email ?? user?.email ?? "";
  const role = profile?.role ?? user?.role ?? "viewer";
  const tenantName = user?.tenant_name ?? t("myWorkspace");
  const tenantId = user?.tenant_id ?? profile?.tenant_id ?? "";

  // 用量百分比计算
  const llmPct =
    usage && usage.max_llm_calls_month && usage.max_llm_calls_month > 0
      ? Math.min(100, ((usage.llm_calls ?? 0) / usage.max_llm_calls_month) * 100)
      : null;
  const traderPct =
    usage && usage.max_traders && usage.max_traders > 0
      ? Math.min(100, ((usage.active_traders ?? 0) / usage.max_traders) * 100)
      : null;
  const positionPct =
    usage && usage.max_position_usd && usage.max_position_usd > 0
      ? Math.min(100, ((usage.position_usd ?? 0) / usage.max_position_usd) * 100)
      : null;

  /** 用量指标带的着色:≥90% 危险,≥70% 中性偏警示(用 neutral 防误读)。 */
  const usageTone = (pct: number | null): "down" | "neutral" =>
    pct !== null && pct >= 90 ? "down" : "neutral";

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<UserCircle className="h-5 w-5" />}
      actions={
        <Button variant="outline" size="sm" onClick={handleLogout}>
          <LogOut className="h-4 w-4" />
          {t("logout")}
        </Button>
      }
    >
      {/* 1. 身份区:头像 + 姓名 + 角色 + 工作区(一个面板,非卡片堆) */}
      <Section>
        {loading ? (
          <div className="flex items-center gap-4">
            <Skeleton className="h-16 w-16 rounded-full" />
            <div className="flex-1 space-y-2">
              <Skeleton className="h-5 w-32" />
              <Skeleton className="h-4 w-48" />
              <Skeleton className="h-4 w-24" />
            </div>
          </div>
        ) : (
          <div className="flex flex-col gap-4 sm:flex-row sm:items-center">
            <Avatar className="h-16 w-16 border-2 border-primary/20">
              <AvatarFallback className="bg-primary/15 text-lg font-semibold text-primary">
                {getUserInitials(user)}
              </AvatarFallback>
            </Avatar>
            <div className="min-w-0 flex-1 space-y-1.5">
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="truncate text-lg font-semibold text-foreground">
                  {displayName}
                </h2>
                <Badge variant={ROLE_VARIANT[role] ?? "default"} className="shrink-0">
                  {ROLE_LABEL[role] ?? role}
                </Badge>
              </div>
              {email && (
                <p className="truncate text-sm text-muted-foreground">{email}</p>
              )}
              <div className="flex flex-wrap items-center gap-2 text-xs">
                <span className="text-muted-foreground">{t("workspace")}:</span>
                <span className="font-medium text-foreground">{tenantName}</span>
                {tenantId && (
                  <button
                    onClick={handleCopyTenantId}
                    className="inline-flex items-center gap-1 rounded font-mono text-[11px] text-muted-foreground transition-colors hover:text-foreground"
                    title={t("copyTenantId")}
                  >
                    {tenantId.slice(0, 8)}...
                    {copied ? (
                      <Check className="h-3 w-3 text-success" />
                    ) : (
                      <Copy className="h-3 w-3" />
                    )}
                  </button>
                )}
              </div>
            </div>
          </div>
        )}
      </Section>

      {/* 2. 用量概览:一体 KPI 带(数值 + 配额 hint + 超阈值着色) */}
      <KpiStrip
        items={[
          {
            label: t("llmCalls"),
            value: loading ? "—" : formatNumber(usage?.llm_calls ?? 0, 0),
            hint:
              usage?.max_llm_calls_month != null && usage.max_llm_calls_month > 0
                ? `/ ${formatCompact(usage.max_llm_calls_month)} · ${(llmPct ?? 0).toFixed(1)}%`
                : undefined,
            tone: usageTone(llmPct),
          },
          {
            label: t("activeTraders"),
            value: loading ? "—" : formatNumber(usage?.active_traders ?? 0, 0),
            hint:
              usage?.max_traders != null && usage.max_traders > 0
                ? `/ ${formatNumber(usage.max_traders, 0)} · ${(traderPct ?? 0).toFixed(1)}%`
                : undefined,
            tone: usageTone(traderPct),
          },
          {
            label: t("positionUsd"),
            value: loading ? "—" : `$${formatCompact(usage?.position_usd ?? 0)}`,
            hint:
              usage?.max_position_usd != null && usage.max_position_usd > 0
                ? `/ $${formatCompact(usage.max_position_usd)} · ${(positionPct ?? 0).toFixed(1)}%`
                : undefined,
            tone: usageTone(positionPct),
          },
        ]}
      />

      {/* 3. 快捷入口:单面板内嵌菜单式链接(平铺行,非独立卡片) */}
      <Section
        title={t("quickLinks")}
        icon={<LayoutGrid className="h-4 w-4" />}
        padded={false}
      >
        <div className="grid grid-cols-1 divide-y divide-border/60 sm:grid-cols-2 sm:divide-y-0 lg:grid-cols-4">
          {QUICK_LINKS.map((link) => {
            const Icon = link.icon;
            return (
              <Link
                key={link.href}
                href={link.href}
                className={cn(
                  "group flex items-center gap-3 px-4 py-3 transition-colors hover:bg-accent/40",
                  "border-border/60 max-sm:border-b max-sm:last:border-b-0 sm:border-b sm:[&:nth-child(-n+4)]:border-b-0 lg:border-b-0",
                  "sm:odd:border-r lg:[&:not(:nth-child(4n))]:border-r",
                )}
              >
                <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-md bg-primary/10 text-primary transition-colors group-hover:bg-primary/20">
                  <Icon className="h-4 w-4" />
                </span>
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-sm font-medium text-foreground">
                    {t(`links.${link.titleKey}`)}
                  </span>
                  <span className="block truncate text-xs text-muted-foreground">
                    {t(`links.${link.descKey}`)}
                  </span>
                </span>
                <ChevronRight className="h-3.5 w-3.5 shrink-0 text-muted-foreground/50 transition-transform group-hover:translate-x-0.5 group-hover:text-muted-foreground" />
              </Link>
            );
          })}
        </div>
      </Section>

      {/* 4. 二步验证(TOTP)管理 */}
      <TotpManager />
    </PageShell>
  );
}
