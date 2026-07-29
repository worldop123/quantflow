"use client";

import * as React from "react";
import { useTranslations } from "next-intl";
import { Palette, Check } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { pluginRegistry, type ThemePlugin } from "@/lib/plugin-registry";
import {
  registerBuiltinThemes,
  builtinThemes,
  DEFAULT_THEME,
} from "@/lib/themes";

/** 颜色圆点。 */
function ColorDot({ color }: { color: string }) {
  return (
    <span
      className="h-3.5 w-3.5 shrink-0 rounded-full ring-1 ring-border"
      style={{ backgroundColor: color }}
    />
  );
}

export interface ThemeSwitcherProps {
  className?: string;
  /** 紧凑模式:仅显示图标与圆点,适合顶栏。 */
  compact?: boolean;
}

/** 主题切换器:下拉选择主题,实时预览。 */
export function ThemeSwitcher({ className, compact }: ThemeSwitcherProps) {
  const t = useTranslations("common");
  const [current, setCurrent] = React.useState<string>(DEFAULT_THEME);

  React.useEffect(() => {
    registerBuiltinThemes();
    const stored = pluginRegistry.getStoredTheme();
    setCurrent(stored && pluginRegistry.getTheme(stored) ? stored : DEFAULT_THEME);
  }, []);

  const themes = builtinThemes;
  const activeTheme = themes.find((t) => t.name === current) ?? themes[0];

  function handleSelect(name: string) {
    if (pluginRegistry.applyTheme(name)) {
      setCurrent(name);
    }
  }

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          variant="outline"
          size={compact ? "icon" : "sm"}
          className={className}
          aria-label={t("theme.ariaLabel")}
        >
          {compact ? (
            <Palette className="h-4 w-4" />
          ) : (
            <>
              <Palette className="h-4 w-4" />
              <span className="text-xs">{activeTheme ? t(`themes.${activeTheme.name}.label`) : ""}</span>
            </>
          )}
          {!compact && (
            <span className="ml-1 flex items-center gap-1">
              {activeTheme?.preview && (
                <>
                  <ColorDot color={activeTheme.preview.background} />
                  <ColorDot color={activeTheme.preview.primary} />
                </>
              )}
            </span>
          )}
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-56">
        <DropdownMenuLabel>{t("theme.switcherLabel")}</DropdownMenuLabel>
        <DropdownMenuSeparator />
        {themes.map((theme: ThemePlugin) => {
          const active = theme.name === current;
          return (
            <DropdownMenuItem
              key={theme.name}
              onClick={() => handleSelect(theme.name)}
              className="flex items-center justify-between gap-2"
            >
              <div className="flex items-center gap-2.5">
                {theme.preview ? (
                  <span className="flex">
                    <ColorDot color={theme.preview.background} />
                    <ColorDot color={theme.preview.primary} />
                    <ColorDot color={theme.preview.accent} />
                  </span>
                ) : (
                  <Palette className="h-4 w-4 text-muted-foreground" />
                )}
                <div className="flex flex-col">
                  <span className="text-sm">{t(`themes.${theme.name}.label`)}</span>
                  <span className="text-[11px] text-muted-foreground">
                    {t(`themes.${theme.name}.desc`)}
                  </span>
                </div>
              </div>
              {active && (
                <Check className="h-4 w-4 text-primary" />
              )}
            </DropdownMenuItem>
          );
        })}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
