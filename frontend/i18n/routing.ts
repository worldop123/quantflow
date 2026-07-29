import { defineRouting } from "next-intl/routing";

/**
 * 路由与语言配置(非路由模式:URL 不带语言前缀,语言由 `NEXT_LOCALE` cookie 决定)。
 *
 * 扩展全球语言时,只需:
 *   1. 向 `locales` 数组追加新语言(如 "ja" / "ko");
 *   2. 在 `frontend/messages/` 下新增对应 `{locale}.json`;
 *   3. 在 `localeNames` 补充本地化名称(供语言切换下拉展示)。
 * 即可在设置页切换并自动加载对应文案。
 */
export const routing = defineRouting({
  locales: ["zh", "en"],
  defaultLocale: "zh",
});

/** 受支持的语言列表。 */
export const locales = routing.locales;
/** 默认语言。 */
export const defaultLocale = routing.defaultLocale;
/** 语言标识类型。 */
export type Locale = (typeof locales)[number];

/** next-intl 在非路由模式下检测语言的 cookie 名(设置页语言切换写入此 cookie)。 */
export const LOCALE_COOKIE_NAME = "NEXT_LOCALE";

/** 语言切换下拉用:locale -> 本地化显示名称。 */
export const localeNames: Record<Locale, string> = {
  zh: "简体中文",
  en: "English",
};
