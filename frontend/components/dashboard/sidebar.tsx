"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useTranslations } from "next-intl";
import { Activity, ChevronRight } from "lucide-react";

import { cn } from "@/lib/utils";
import {
  itemVisible,
  navGroups,
  type NavGroup,
  type UserRole,
} from "@/lib/nav";
import { PluginSlot } from "@/components/plugin-slot";

/* ────────────────────────── 折叠状态持久化键 ────────────────────────── */
const EXPANDED_STORAGE_KEY = "qf:nav-expanded:v1";

function isActive(pathname: string, href: string): boolean {
  if (href === "/") return pathname === "/";
  return pathname === href || pathname.startsWith(`${href}/`);
}

/** 找到当前路由命中的导航组(用于自动展开)。 */
function findActiveGroupKey(pathname: string): string | undefined {
  // 精确匹配优先,再回退 startsWith(避免 /admin 同时命中 /admin/users 等)
  for (const g of navGroups) {
    if (g.items.some((i) => i.href === pathname)) return g.key;
  }
  for (const g of navGroups) {
    if (g.items.some((i) => isActive(pathname, i.href))) return g.key;
  }
  return undefined;
}

/* ────────────────────────── 品牌区 ────────────────────────── */
function BrandLogo() {
  const t = useTranslations("topbar");
  return (
    <div className="flex h-14 items-center gap-2.5 border-b border-border px-4">
      <div className="relative flex h-8 w-8 items-center justify-center rounded-md bg-gradient-to-br from-primary to-primary/60 shadow-sm">
        <Activity className="h-4 w-4 text-primary-foreground" strokeWidth={2.5} />
      </div>
      <div className="flex flex-col leading-none">
        <span className="text-sm font-semibold tracking-tight text-foreground">
          QuantFlow
        </span>
        <span className="text-xs font-medium tracking-wide text-muted-foreground">
          {t("brand")}
        </span>
      </div>
    </div>
  );
}

/* ────────────────────────── 可折叠分组 ────────────────────────── */
function CollapsibleGroup({
  group,
  expanded,
  onToggle,
  pathname,
  onNavigate,
  userRole,
  isAdmin,
}: {
  group: NavGroup;
  expanded: boolean;
  onToggle: () => void;
  pathname: string;
  onNavigate?: () => void;
  userRole?: string;
  isAdmin: boolean;
}) {
  const t = useTranslations("nav");
  // ASO-3.4:项级过滤 —— 同组内按 NavItem.roles 细粒度控制可见性。
  // super_admin 始终可见全部(isAdmin 兜底);其余角色按 item.roles 过滤。
  const visibleItems = group.items.filter((it) =>
    itemVisible(it, userRole, isAdmin),
  );
  // 若组内所有项均被过滤掉,整组不渲染(避免空标题占位)。
  if (visibleItems.length === 0) return null;
  // 组内是否有命中(用于标题高亮 + 即便收起也让用户感知)
  const hasActive = visibleItems.some((i) => isActive(pathname, i.href));
  const groupId = `nav-group-${group.key}`;

  return (
    <div className="mb-1.5">
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={expanded}
        aria-controls={groupId}
        className={cn(
          "group flex w-full items-center gap-1.5 rounded-md px-2.5 py-1.5 text-left transition-colors",
          hasActive
            ? "text-foreground"
            : "text-muted-foreground hover:bg-accent/50 hover:text-foreground",
        )}
      >
        <ChevronRight
          className={cn(
            "h-3 w-3 shrink-0 text-muted-foreground/70 transition-transform duration-200",
            expanded && "rotate-90",
          )}
        />
        <span className="text-[11px] font-semibold uppercase tracking-wider">
          {t(`groups.${group.key}`)}
        </span>
        <span className="ml-auto text-[11px] font-normal text-muted-foreground/50">
          {visibleItems.length}
        </span>
      </button>

      {/* 展开:渲染子项;收起:仅保留标题(高度 0,避免预留空白造成堆叠) */}
      <div
        id={groupId}
        className={cn(
          "grid transition-[grid-template-rows] duration-200 ease-out",
          expanded ? "grid-rows-[1fr] pt-0.5" : "grid-rows-[0fr]",
        )}
      >
        <div className="overflow-hidden">
          <div className="space-y-0.5 pl-1">
            {visibleItems.map((item) => {
              const active = isActive(pathname, item.href);
              const Icon = item.icon;
              return (
                <Link
                  key={item.href}
                  href={item.href}
                  onClick={onNavigate}
                  title={t(`items.${item.key}.desc`)}
                  className={cn(
                    "group relative flex items-center gap-2.5 rounded-md px-2.5 py-1.5 text-sm font-medium transition-all duration-150",
                    active
                      ? "nav-active-gradient text-foreground"
                      : "text-muted-foreground hover:bg-accent/50 hover:text-foreground",
                  )}
                >
                  {active && (
                    <span className="absolute left-0 top-1/2 h-4 w-0.5 -translate-y-1/2 rounded-full bg-primary" />
                  )}
                  <Icon
                    className={cn(
                      "h-4 w-4 shrink-0",
                      active
                        ? "text-primary"
                        : "text-muted-foreground group-hover:text-foreground",
                    )}
                  />
                  <span className="truncate">
                    {t(`items.${item.key}.title`)}
                  </span>
                </Link>
              );
            })}
          </div>
        </div>
      </div>
    </div>
  );
}

/* ────────────────────────── 侧边栏 ────────────────────────── */
interface SidebarProps {
  onNavigate?: () => void;
  /** 是否为系统管理员(控制后台管理导航组可见性)。 */
  isAdmin?: boolean;
  /** 当前用户角色(用于按 NavGroup.roles / NavItem.roles 细粒度过滤)。 */
  userRole?: string;
}

export function Sidebar({ onNavigate, isAdmin = false, userRole }: SidebarProps) {
  const pathname = usePathname();
  const tCommon = useTranslations("common");

  // super_admin 看到所有分组(包含其他角色的菜单);
  // 普通用户:adminOnly 隐藏;roles 为空表示对所有角色可见,否则按角色过滤。
  const visibleGroups = useMemo(() => {
    return navGroups.filter((g) => {
      if (isAdmin) return true;
      if (g.adminOnly) return false;
      if (!g.roles || g.roles.length === 0) return true;
      return userRole
        ? (g.roles as string[]).includes(userRole)
        : false;
    });
  }, [isAdmin, userRole]);

  const activeGroupKey = useMemo(
    () => findActiveGroupKey(pathname),
    [pathname],
  );

  // 展开集合:默认展开当前路由所在组;用户可手动切换任意组。
  // SSR 安全:初始为空集,在客户端 effect 中读取 localStorage。
  const [expanded, setExpanded] = useState<Set<string>>(new Set());

  // 挂载时读取持久化状态
  useEffect(() => {
    try {
      const saved = localStorage.getItem(EXPANDED_STORAGE_KEY);
      if (saved) {
        const arr = JSON.parse(saved) as unknown;
        if (Array.isArray(arr)) {
          setExpanded(new Set(arr.filter((x): x is string => typeof x === "string")));
        }
      }
    } catch {
      /* 忽略损坏的存储 */
    }
  }, []);

  // 路由切换:确保当前所在组处于展开态(避免点进页面后侧边栏全收起)
  useEffect(() => {
    if (!activeGroupKey) return;
    setExpanded((prev) => {
      if (prev.has(activeGroupKey)) return prev;
      const next = new Set(prev);
      next.add(activeGroupKey);
      return next;
    });
  }, [activeGroupKey]);

  // 持久化展开状态
  useEffect(() => {
    try {
      localStorage.setItem(EXPANDED_STORAGE_KEY, JSON.stringify([...expanded]));
    } catch {
      /* 忽略存储失败 */
    }
  }, [expanded]);

  function toggleGroup(key: string) {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  }

  return (
    <div className="flex h-full flex-col border-r border-border bg-surface-1">
      <BrandLogo />
      <nav
        className="flex-1 overflow-y-auto scrollbar-thin px-2.5 py-3"
        aria-label={tCommon("sidebarNav")}
      >
        {visibleGroups.map((group) => (
          <CollapsibleGroup
            key={group.key}
            group={group}
            expanded={expanded.has(group.key)}
            onToggle={() => toggleGroup(group.key)}
            pathname={pathname}
            onNavigate={onNavigate}
            userRole={userRole}
            isAdmin={isAdmin}
          />
        ))}
      </nav>

      {/* SD-4:侧边栏底部扩展点(第三方 UI 组件挂载位;无组件时不渲染) */}
      <PluginSlot mountPoint="sidebar_bottom" />

      <div className="border-t border-border px-4 py-3">
        <div className="flex items-center justify-between text-[11px] text-muted-foreground/60">
          <span className="font-medium">QuantFlow v0.3.0</span>
          <span>© 2026</span>
        </div>
      </div>
    </div>
  );
}
