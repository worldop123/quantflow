"use client";

/**
 * QF-P2-4 / QF-P2-5c OAuth 第三方登录按钮组件。
 *
 * 流程:
 * 1. 组件挂载时调 GET /api/auth/oauth/providers 拉取已配置的 provider 列表
 * 2. 渲染对应品牌按钮(Google / GitHub / 微信 / QQ / Apple / 飞书 / 钉钉)
 * 3. 用户点击 → window.location.href = /api/auth/oauth/{provider}/login
 *    后端生成 state 并 302 跳转到 provider 授权页
 * 4. 授权完成后,provider 回调后端 /api/auth/oauth/{provider}/callback
 *    后端换 token + 拉 userinfo + 登录/创建用户 → 302 跳前端 /oauth/callback?access_token=...
 * 5. 前端 /oauth/callback 页面存 token 后跳转首页
 *
 * 设计原则:
 * - 未配置任何 provider 时不渲染分割线与按钮(避免登录页空按钮)
 * - 加载中显示骨架占位,失败显示友好错误(不打扰主登录流程)
 * - 品牌图标用自托管 SVG(无外网依赖,首屏零 CLS,符合 QF-P2-2 设计原则)
 * - 排序:国际(Google / GitHub / Apple)→ 国内(微信 / QQ / 飞书 / 钉钉)
 *   来源:参考文档库/oauth-china-providers.md(2026-07-26 飞书 v2 + 钉钉扩展)
 */
import { useEffect, useState } from "react";
import { Loader2 } from "lucide-react";

import { oauthApi, type OAuthProvider } from "@/lib/api";
import { cn } from "@/lib/utils";

/** provider → 品牌展示信息(图标 + 主色 + 文案)。 */
const PROVIDER_META: Record<
  string,
  { label: string; bgClass: string; textClass: string; icon: React.ReactNode }
> = {
  google: {
    label: "Google",
    bgClass: "bg-white hover:bg-gray-50 border-input",
    textClass: "text-gray-700",
    icon: <GoogleIcon />,
  },
  github: {
    label: "GitHub",
    bgClass: "bg-[#24292e] hover:bg-[#1a1e22] border-[#24292e]",
    textClass: "text-white",
    icon: <GithubIcon />,
  },
  wechat: {
    label: "微信",
    bgClass: "bg-[#07c160] hover:bg-[#06ad56] border-[#07c160]",
    textClass: "text-white",
    icon: <WechatIcon />,
  },
  qq: {
    label: "QQ",
    bgClass: "bg-[#12b7f5] hover:bg-[#0fa3da] border-[#12b7f5]",
    textClass: "text-white",
    icon: <QQIcon />,
  },
  apple: {
    label: "Apple",
    bgClass: "bg-black hover:bg-gray-900 border-black",
    textClass: "text-white",
    icon: <AppleIcon />,
  },
  // QF-P2-5c(solo-018 S-4):飞书 + 钉钉(国内 provider,品牌主色对齐官方)
  feishu: {
    label: "飞书",
    bgClass: "bg-[#3370FF] hover:bg-[#2c5fdd] border-[#3370FF]",
    textClass: "text-white",
    icon: <FeishuIcon />,
  },
  dingtalk: {
    label: "钉钉",
    bgClass: "bg-[#1677FF] hover:bg-[#1266db] border-[#1677FF]",
    textClass: "text-white",
    icon: <DingtalkIcon />,
  },
};

export function OAuthProviders() {
  const [providers, setProviders] = useState<OAuthProvider[] | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);

  useEffect(() => {
    let cancelled = false;
    oauthApi
      .listProviders()
      .then((res) => {
        if (cancelled) return;
        setProviders(res.providers ?? []);
      })
      .catch(() => {
        if (cancelled) return;
        setLoadFailed(true);
        // 失败时静默降级:渲染空列表(不阻塞主登录流程)
        setProviders([]);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  // 加载中:渲染占位骨架(高度与最终按钮一致,避免布局抖动)
  if (providers === null) {
    return (
      <div className="space-y-2" aria-busy="true">
        <div className="h-9 w-full animate-pulse rounded-md bg-muted/50" />
      </div>
    );
  }

  // 无可用 provider:不渲染(避免分割线 + 空按钮)
  if (providers.length === 0) {
    return null;
  }

  return (
    <div className="space-y-3">
      {/* 分割线:"或使用第三方账号登录" */}
      <div className="relative my-2">
        <div className="absolute inset-0 flex items-center">
          <span className="w-full border-t border-border" />
        </div>
        <div className="relative flex justify-center">
          <span className="bg-card px-2 text-[11px] uppercase tracking-wider text-muted-foreground">
            或使用第三方账号
          </span>
        </div>
      </div>

      {/* provider 按钮网格(2 列;1 个时占满) */}
      <div
        className={cn(
          "grid gap-2",
          providers.length === 1 ? "grid-cols-1" : "grid-cols-2",
        )}
      >
        {providers.map((p) => {
          const meta = PROVIDER_META[p.provider] ?? {
            label: p.name || p.provider,
            bgClass: "bg-muted hover:bg-muted/80 border-border",
            textClass: "text-foreground",
            icon: null,
          };
          return (
            <button
              key={p.provider}
              type="button"
              onClick={() => handleProviderLogin(p.provider)}
              className={cn(
                "inline-flex h-9 items-center justify-center gap-2 rounded-md border px-3 text-xs font-medium transition-colors",
                "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-1",
                meta.bgClass,
                meta.textClass,
              )}
              aria-label={`使用 ${meta.label} 登录`}
            >
              {meta.icon}
              <span>{meta.label}</span>
            </button>
          );
        })}
      </div>

      {loadFailed && (
        <p className="text-center text-[11px] text-muted-foreground/70">
          第三方登录加载失败,请稍后重试
        </p>
      )}
    </div>
  );
}

/** 点击 provider 按钮:跳后端 /api/auth/oauth/{provider}/login。 */
function handleProviderLogin(provider: string) {
  if (typeof window === "undefined") return;
  const url = oauthApi.loginUrl(provider);
  window.location.href = url;
}

/* ---------------- 品牌 SVG 图标(自托管,无外网依赖) ---------------- */

/** Google 多色 G 图标(官方四色规范)。 */
function GoogleIcon() {
  return (
    <svg
      width="14"
      height="14"
      viewBox="0 0 18 18"
      aria-hidden="true"
      role="img"
    >
      <path
        fill="#4285F4"
        d="M17.64 9.2c0-.637-.057-1.251-.164-1.84H9v3.481h4.844a4.14 4.14 0 0 1-1.796 2.717v2.258h2.908c1.702-1.567 2.684-3.874 2.684-6.615z"
      />
      <path
        fill="#34A853"
        d="M9 18c2.43 0 4.467-.806 5.956-2.18l-2.908-2.259c-.806.54-1.837.86-3.048.86-2.344 0-4.328-1.584-5.036-3.711H.957v2.332A8.997 8.997 0 0 0 9 18z"
      />
      <path
        fill="#FBBC05"
        d="M3.964 10.71A5.41 5.41 0 0 1 3.682 9c0-.593.102-1.17.282-1.71V4.958H.957A8.996 8.996 0 0 0 0 9c0 1.452.348 2.827.957 4.042l3.007-2.332z"
      />
      <path
        fill="#EA4335"
        d="M9 3.58c1.321 0 2.508.454 3.44 1.345l2.582-2.58C13.463.891 11.426 0 9 0A8.997 8.997 0 0 0 .957 4.958L3.964 7.29C4.672 5.163 6.656 3.58 9 3.58z"
      />
    </svg>
  );
}

/** GitHub Octocat 图标(单色白)。 */
function GithubIcon() {
  return (
    <svg
      width="14"
      height="14"
      viewBox="0 0 16 16"
      fill="currentColor"
      aria-hidden="true"
      role="img"
    >
      <path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.012 8.012 0 0 0 16 8c0-4.42-3.58-8-8-8z" />
    </svg>
  );
}

/** 微信图标(单色白)。 */
function WechatIcon() {
  return (
    <svg
      width="14"
      height="14"
      viewBox="0 0 24 24"
      fill="currentColor"
      aria-hidden="true"
      role="img"
    >
      <path d="M8.69 4C5.43 4 2.79 6.21 2.79 8.94c0 1.49.74 2.83 1.91 3.77L4.18 14.5l2.36-1.18c.66.18 1.36.29 2.09.31-.18-.49-.28-1.01-.28-1.55 0-2.93 2.5-5.3 5.59-5.3.2 0 .39.01.58.03C14.69 5.06 11.97 4 8.69 4zm-2.6 2.06a.93.93 0 1 1 0 1.86.93.93 0 0 1 0-1.86zm5.2 0a.93.93 0 1 1 0 1.86.93.93 0 0 1 0-1.86zm4.43 2.46c-3.13 0-5.67 2.13-5.67 4.76 0 1.32.64 2.5 1.66 3.34l-.5 1.42 1.84-.92c.81.23 1.69.36 2.61.36.21 0 .42-.01.62-.02-.16-.42-.25-.86-.25-1.32 0-2.39 2.04-4.33 4.55-4.33.21 0 .42.01.62.04-.32-2.66-3.06-4.13-5.48-4.13zm-1.93 1.74a.76.76 0 1 1 0 1.52.76.76 0 0 1 0-1.52zm3.86 0a.76.76 0 1 1 0 1.52.76.76 0 0 1 0-1.52zm4.92 3.5c-2.4 0-4.34 1.78-4.34 3.98 0 2.19 1.94 3.97 4.34 3.97.62 0 1.21-.12 1.75-.33l1.55.83-.45-1.26c.86-.71 1.4-1.74 1.4-2.85 0-2.2-1.94-3.97-4.34-3.97zm-1.42 1.45a.62.62 0 1 1 0 1.24.62.62 0 0 1 0-1.24zm2.84 0a.62.62 0 1 1 0 1.24.62.62 0 0 1 0-1.24z" />
    </svg>
  );
}

/** QQ 企鹅图标(单色白)。 */
function QQIcon() {
  return (
    <svg
      width="14"
      height="14"
      viewBox="0 0 24 24"
      fill="currentColor"
      aria-hidden="true"
      role="img"
    >
      <path d="M12.003 0c-2.265 0-4.113 1.83-4.113 4.113 0 .42.064.822.183 1.2-1.075.534-2.46 1.715-3.146 3.416-.51 1.266-.583 2.682-.218 4.176.182.747.486 1.522.91 2.324-.95.85-1.55 2.16-1.62 3.66-.04.83.07 1.71.33 2.61-.07.13-.13.27-.18.42-.36 1.03-.06 2.04.66 2.27.69.22 1.55-.32 1.91-1.27.06.03.13.06.2.09.18 1.04.93 1.83 1.84 1.83.83 0 1.54-.66 1.78-1.58.36.05.73.08 1.1.08.36 0 .72-.03 1.06-.08.24.92.95 1.58 1.78 1.58.91 0 1.66-.79 1.84-1.83.07-.03.14-.06.2-.09.36.95 1.22 1.49 1.91 1.27.72-.23 1.02-1.24.66-2.27-.05-.15-.11-.29-.18-.42.26-.9.37-1.78.33-2.61-.07-1.5-.67-2.81-1.62-3.66.424-.802.728-1.577.91-2.324.365-1.494.292-2.91-.218-4.176-.686-1.7-2.07-2.882-3.146-3.416.12-.378.183-.78.183-1.2C16.116 1.83 14.268 0 12.003 0zm-1.74 4.65c.31 0 .56.36.56.8 0 .44-.25.8-.56.8-.31 0-.56-.36-.56-.8 0-.44.25-.8.56-.8zm3.48 0c.31 0 .56.36.56.8 0 .44-.25.8-.56.8-.31 0-.56-.36-.56-.8 0-.44.25-.8.56-.8z" />
    </svg>
  );
}

/** Apple 图标(单色,带叶子,符合 Apple Human Interface Guidelines)。 */
function AppleIcon() {
  return (
    <svg
      width="14"
      height="14"
      viewBox="0 0 24 24"
      fill="currentColor"
      aria-hidden="true"
      role="img"
    >
      <path d="M17.05 12.04c-.03-2.62 2.14-3.88 2.24-3.94-1.22-1.79-3.13-2.04-3.81-2.07-1.62-.16-3.17.95-3.99.95-.83 0-2.07-.93-3.42-.9-1.76.03-3.39 1.02-4.3 2.6-1.84 3.18-.47 7.88 1.32 10.47.88 1.27 1.93 2.69 3.3 2.63 1.32-.05 1.82-.85 3.42-.85 1.59 0 2.05.85 3.45.83 1.43-.03 2.33-1.29 3.2-2.56 1.01-1.47 1.43-2.9 1.45-2.97-.03-.01-2.78-1.07-2.81-4.25-.03-2.66 2.17-3.93 2.27-3.99-1.24-1.82-3.16-2.02-3.84-2.05zm-2.7-3.71c.72-.87 1.21-2.08 1.08-3.29-1.04.04-2.31.7-3.06 1.57-.67.76-1.26 2-1.1 3.18 1.17.09 2.36-.59 3.08-1.46z" />
    </svg>
  );
}

/**
 * 飞书图标(单色白,简化品牌标识)。
 * 来源:飞书开放平台品牌资产,简化为纸张飞行造型。
 * QF-P2-5c(solo-018 S-4)新增。
 */
function FeishuIcon() {
  return (
    <svg
      width="14"
      height="14"
      viewBox="0 0 24 24"
      fill="currentColor"
      aria-hidden="true"
      role="img"
    >
      <path d="M3 5.5L11.5 9 21 4.5 10.5 0 3 5.5zm0 6L11.5 15 21 10.5 10.5 6 3 11.5zm0 6L11.5 21 21 16.5 10.5 12 3 17.5z" />
    </svg>
  );
}

/**
 * 钉钉图标(单色白,简化品牌标识)。
 * 来源:钉钉开放平台品牌资产,简化为对话框 + 闪电造型(代表即时沟通)。
 * QF-P2-5c(solo-018 S-4)新增。
 */
function DingtalkIcon() {
  return (
    <svg
      width="14"
      height="14"
      viewBox="0 0 24 24"
      fill="currentColor"
      aria-hidden="true"
      role="img"
    >
      <path d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm5.5 7.5l-3 4.5h2.2l-.4 1.2-3.3 1.6.5 2.4-3.2-2.6-3.5 1.4 1.6-3.6L5 11l4.5-.4 1.8-3.6 1.5 3.8 4.7-.3z" />
    </svg>
  );
}

/* ---------------- 内部加载占位(防止 SSR/client 闪烁) ---------------- */

export function OAuthProvidersSkeleton() {
  return (
    <div className="space-y-2">
      <div className="h-9 w-full animate-pulse rounded-md bg-muted/50" />
    </div>
  );
}

/** Loading indicator(未使用,保留供未来扩展)。 */
export function OAuthProvidersLoading() {
  return (
    <div className="flex items-center justify-center py-2 text-xs text-muted-foreground">
      <Loader2 className="mr-1.5 h-3 w-3 animate-spin" />
      加载第三方登录…
    </div>
  );
}
