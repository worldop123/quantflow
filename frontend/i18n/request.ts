import { getRequestConfig } from "next-intl/server";
import { cookies, headers } from "next/headers";

import { defaultLocale, locales } from "./routing";

/**
 * next-intl 请求配置(非路由模式)。
 *
 * 语言检测优先级:
 *   1. cookie `NEXT_LOCALE`(由设置页语言切换写入);
 *   2. `Accept-Language` 请求头(取第一个受支持语言,兼容 `zh-CN` 等区域子标签);
 *   3. 默认 `zh`。
 *
 * messages 按 locale 动态 import;locale 非法时回退默认语言,确保永不抛错。
 */
export default getRequestConfig(async () => {
  const cookieStore = await cookies();
  const headerList = await headers();

  let locale = cookieStore.get("NEXT_LOCALE")?.value;

  if (!locale || !locales.includes(locale as (typeof locales)[number])) {
    // 解析 Accept-Language: "zh-CN,zh;q=0.9,en;q=0.8"
    const accept = headerList.get("accept-language") ?? "";
    const preferred = accept
      .split(",")
      .map((part) => part.split(";")[0].trim().toLowerCase())
      .flatMap((tag) => [tag, tag.split("-")[0]]);
    locale =
      preferred.find((tag) =>
        locales.includes(tag as (typeof locales)[number]),
      ) ?? defaultLocale;
  }

  if (!locales.includes(locale as (typeof locales)[number])) {
    locale = defaultLocale;
  }

  return {
    locale,
    messages: (await import(`../messages/${locale}.json`)).default,
  };
});
