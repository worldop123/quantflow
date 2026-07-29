"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Avatar, AvatarFallback } from "@/components/ui/avatar";
import { Button } from "@/components/ui/button";
import { ConnectionStatus } from "@/components/dashboard/connection-status";
import { ThemeSwitcher } from "@/components/ui/theme-switcher";
import { logout, getUserInitials } from "@/lib/auth";
import type { User } from "@/lib/api";
import { LogOut, Settings, User as UserIcon, UserCircle, Menu } from "lucide-react";

interface TopbarProps {
  user: User | null;
  onMenuClick?: () => void;
}

export function Topbar({ user, onMenuClick }: TopbarProps) {
  const router = useRouter();
  const t = useTranslations("topbar");

  return (
    <header className="sticky top-0 z-30 flex h-14 items-center gap-3 border-b border-border bg-background/70 px-4 backdrop-blur-md backdrop-saturate-150 supports-[backdrop-filter]:bg-background/55">
      {/* 移动端菜单按钮 */}
      <Button
        variant="ghost"
        size="icon"
        className="lg:hidden -ml-2"
        onClick={onMenuClick}
        aria-label={t("openMenu")}
      >
        <Menu className="h-5 w-5" />
      </Button>

      {/* 品牌标识(QF-P2-5b:solo-018 响应式标题:移动端仅显示主名,大屏显示完整名+副标题)
          solo-20260728-001 S-2:桌面端品牌由 Sidebar BrandLogo 持有,Topbar 品牌仅移动端显示,
          消除"侧栏 QuantFlow + 顶栏再一遍"的品牌重复。 */}
      <div className="flex items-center gap-2 min-w-0 lg:hidden">
        <span className="relative flex h-2 w-2 shrink-0">
          {/* QF-UI-2026:外圈呼吸光晕 */}
          <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-primary/40" />
          <span className="relative inline-flex h-2 w-2 rounded-full bg-primary" />
        </span>
        <span
          className="truncate text-sm font-semibold text-foreground cursor-default"
          title={t("brandFull")}
        >
          <span className="sm:hidden">{t("brandShort")}</span>
          <span className="hidden sm:inline">{t("brandFull")}</span>
        </span>
      </div>

      <div className="ml-auto flex items-center gap-2 sm:gap-3">
        <ConnectionStatus />
        <ThemeSwitcher />

        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <button className="flex items-center gap-2 rounded-md p-1 pr-2 transition-colors hover:bg-accent/60 focus:outline-none focus:ring-1 focus:ring-ring">
              <Avatar className="h-7 w-7 border border-border">
                <AvatarFallback className="bg-primary/15 text-primary">
                  {getUserInitials(user)}
                </AvatarFallback>
              </Avatar>
              <span className="hidden sm:inline text-sm font-medium text-foreground max-w-[120px] truncate">
                {user?.name ?? user?.email ?? t("user")}
              </span>
            </button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className="w-56">
            <DropdownMenuLabel className="flex flex-col gap-0.5">
              <span className="text-sm font-medium text-foreground">
                {user?.name ?? t("user")}
              </span>
              <span className="text-xs font-normal text-muted-foreground truncate">
                {user?.email}
              </span>
            </DropdownMenuLabel>
            <DropdownMenuSeparator />
            <DropdownMenuItem asChild>
              <Link href="/account">
                <UserCircle className="h-4 w-4" />
                {t("account")}
              </Link>
            </DropdownMenuItem>
            <DropdownMenuItem asChild>
              <Link href="/profile">
                <UserIcon className="h-4 w-4" />
                {t("profile")}
              </Link>
            </DropdownMenuItem>
            <DropdownMenuItem asChild>
              <Link href="/settings">
                <Settings className="h-4 w-4" />
                {t("accountSettings")}
              </Link>
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuItem
              className="text-danger focus:text-danger"
              onClick={() => {
                logout();
                router.push("/login");
              }}
            >
              <LogOut className="h-4 w-4" />
              {t("logout")}
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
    </header>
  );
}
