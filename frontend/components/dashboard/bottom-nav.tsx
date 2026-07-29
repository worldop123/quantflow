"use client";

import { useEffect } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useTranslations } from "next-intl";
import {
  LayoutDashboard,
  Wallet,
  Bot,
  Brain,
  UserCircle,
  type LucideIcon,
} from "lucide-react";

import { cn } from "@/lib/utils";

interface BottomNavItem {
  /** i18n 基键,对应 nav.bottom.{key} */
  key: string;
  href: string;
  icon: LucideIcon;
  /** 精确匹配(首页 /),否则前缀匹配 */
  exact?: boolean;
}

const ITEMS: BottomNavItem[] = [
  { key: "home", href: "/", icon: LayoutDashboard, exact: true },
  { key: "positions", href: "/positions", icon: Wallet },
  { key: "traders", href: "/traders", icon: Bot },
  { key: "ai", href: "/ai", icon: Brain },
  { key: "account", href: "/account", icon: UserCircle },
];

function isActive(pathname: string, item: BottomNavItem): boolean {
  if (item.exact) return pathname === item.href;
  return pathname === item.href || pathname.startsWith(item.href + "/");
}

export function BottomNav() {
  const pathname = usePathname();
  const t = useTranslations("nav");

  useEffect(() => {
    const updateNavHeight = () => {
      if (window.innerWidth < 1024) {
        document.documentElement.style.setProperty("--bottom-nav-h", "56px");
      } else {
        document.documentElement.style.removeProperty("--bottom-nav-h");
      }
    };

    updateNavHeight();
    window.addEventListener("resize", updateNavHeight);

    return () => {
      window.removeEventListener("resize", updateNavHeight);
      document.documentElement.style.removeProperty("--bottom-nav-h");
    };
  }, []);

  return (
    <nav
      className="fixed inset-x-0 bottom-0 z-30 h-14 border-t border-border bg-background/80 backdrop-blur supports-[backdrop-filter]:bg-background/60 lg:hidden"
      style={{
        paddingBottom: "env(safe-area-inset-bottom)",
        "--bottom-nav-h": "56px",
      } as React.CSSProperties}
      aria-label="移动端底部导航"
    >
      <ul className="flex h-14 items-stretch justify-around">
        {ITEMS.map((item) => {
          const active = isActive(pathname, item);
          const Icon = item.icon;
          return (
            <li key={item.href} className="flex-1">
              <Link
                href={item.href}
                className={cn(
                  "relative flex h-full flex-col items-center justify-center gap-0.5 transition-colors",
                  active
                    ? "text-primary"
                    : "text-muted-foreground hover:text-foreground",
                )}
                aria-current={active ? "page" : undefined}
              >
                {/* solo-20260728-001 S-2:active 顶部指示条,提升当前位置感知 */}
                {active && (
                  <span className="absolute inset-x-4 top-0 h-0.5 rounded-full bg-primary" />
                )}
                <Icon
                  className={cn("h-5 w-5", active && "stroke-[2.5]")}
                  strokeWidth={active ? 2.5 : 2}
                />
                <span className="text-[11px] font-medium leading-none">
                  {t(`bottom.${item.key}`)}
                </span>
              </Link>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}
