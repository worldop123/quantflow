"use client";

/**
 * 主题切换器(QF-P2-2)。
 *
 * 下拉菜单展示已注册的主题(dark-trader / midnight / carbon),
 * 点击切换时通过 pluginRegistry.applyTheme 实时写入 CSS 变量,
 * 并持久化到 localStorage(下次刷新由 layout 内联脚本兜底无闪烁)。
 *
 * 设计要点:
 *  - 仅客户端渲染(DropdownMenu 触发后才读 pluginRegistry)
 *  - 预览色块用主题 preview 三色,直观可见
 *  - 当前主题带 check 标记
 *  - 主题切换后无需刷新,变量实时生效
 */

import { useEffect, useState } from "react";
import { useTranslations } from "next-intl";
import { Check, Palette } from "lucide-react";

import {
  pluginRegistry,
  type ThemePlugin,
} from "@/lib/plugin-registry";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

export function ThemeSwitcher() {
  const t = useTranslations("topbar");
  const [themes, setThemes] = useState<ThemePlugin[]>([]);
  const [current, setCurrent] = useState<string | null>(null);
  const [mounted, setMounted] = useState(false);

  useEffect(() => {
    setMounted(true);
    setThemes(pluginRegistry.getThemes());
    setCurrent(pluginRegistry.getCurrentTheme());
  }, []);

  // 服务端首屏不渲染(避免与 localStorage 主题态不一致)
  if (!mounted) {
    return (
      <Button
        variant="ghost"
        size="icon"
        className="h-8 w-8"
        aria-label={t("themeSwitcher")}
      >
        <Palette className="h-4 w-4" />
      </Button>
    );
  }

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          variant="ghost"
          size="icon"
          className="h-8 w-8"
          aria-label={t("themeSwitcher")}
          title={t("themeSwitcher")}
        >
          <Palette className="h-4 w-4" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-56">
        <DropdownMenuLabel className="flex items-center justify-between">
          <span>{t("chooseTheme")}</span>
          {current && (
            <span className="text-[11px] font-normal text-muted-foreground">
              {themes.find((x) => x.name === current)?.label ?? current}
            </span>
          )}
        </DropdownMenuLabel>
        <DropdownMenuSeparator />
        {themes.length === 0 && (
          <div className="px-2 py-3 text-xs text-muted-foreground">
            无可用主题
          </div>
        )}
        {themes.map((theme) => {
          const isActive = theme.name === current;
          return (
            <DropdownMenuItem
              key={theme.name}
              className="flex items-center gap-2 cursor-pointer"
              onClick={() => {
                const ok = pluginRegistry.applyTheme(theme.name);
                if (ok) setCurrent(theme.name);
              }}
            >
              <div className="flex h-5 w-8 shrink-0 overflow-hidden rounded border border-border">
                <span
                  className="h-full flex-1"
                  style={{
                    background: theme.preview?.background ?? "#0a0e14",
                  }}
                />
                <span
                  className="h-full w-2"
                  style={{
                    background: theme.preview?.primary ?? "#3b82f6",
                  }}
                />
                <span
                  className="h-full w-2"
                  style={{
                    background: theme.preview?.accent ?? "#1e2530",
                  }}
                />
              </div>
              <div className="flex-1 min-w-0">
                <div className="text-sm font-medium truncate">{theme.label}</div>
                {theme.description && (
                  <div className="text-[11px] text-muted-foreground truncate">
                    {theme.description}
                  </div>
                )}
              </div>
              <Check
                className={cn(
                  "h-4 w-4 shrink-0 text-primary",
                  isActive ? "opacity-100" : "opacity-0",
                )}
              />
            </DropdownMenuItem>
          );
        })}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
