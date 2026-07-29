import type { Metadata } from "next";
import { NextIntlClientProvider } from "next-intl";
import { getLocale, getMessages } from "next-intl/server";

// QF-P2-2(2026-07-26):Inter 字体本地自托管方案。
// 此前用 next/font/google,在 Docker 容器内拉取 fonts.googleapis.com 失败
// (网络受限),导致 dev 模式编译卡住 + SSR 阻塞。
// 现改用 @fontsource/inter:npm 包内置 woff2 文件,完全本地化零外部网络请求,
// 容器内可正常加载。引入 4 个 weight(400 正文 / 500 强调 / 600 标题 / 700 粗体),
// 数字字符使用 Inter 的 tabular-nums cv02/cv03/cv04/cv11 features。
import "@fontsource/inter/400.css";
import "@fontsource/inter/500.css";
import "@fontsource/inter/600.css";
import "@fontsource/inter/700.css";

import "./globals.css";

export const metadata: Metadata = {
  title: "QuantFlow — 综合量化交易 + 多资产控制台",
  description: "全自动量化交易平台 · 多智能体 AI 决策 · 加密货币 / 期权 / 多资产",
};

/**
 * 主题初始化内联脚本。
 * 在首屏绘制前读取 localStorage 中持久化的主题变量并写入 <html>,
 * 避免刷新时出现默认主题闪烁(与 lib/plugin-registry 的 THEME_VARS_KEY 对应)。
 */
const themeInitScript = `
(function () {
  try {
    var raw = localStorage.getItem("qf_theme_vars");
    if (!raw) return;
    var vars = JSON.parse(raw);
    if (!vars || typeof vars !== "object") return;
    var root = document.documentElement;
    for (var k in vars) {
      if (Object.prototype.hasOwnProperty.call(vars, k)) {
        root.style.setProperty(k, vars[k]);
      }
    }
  } catch (e) {}
})();
`;

export default async function RootLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  // next-intl(非路由模式):按 cookie / Accept-Language 检测语言并加载 messages
  const locale = await getLocale();
  const messages = await getMessages();

  return (
    <html lang={locale === "en" ? "en" : "zh-CN"} className={`dark`} suppressHydrationWarning>
      <body className="min-h-screen bg-background font-sans antialiased">
        <script dangerouslySetInnerHTML={{ __html: themeInitScript }} />
        <NextIntlClientProvider messages={messages}>
          {children}
        </NextIntlClientProvider>
      </body>
    </html>
  );
}
