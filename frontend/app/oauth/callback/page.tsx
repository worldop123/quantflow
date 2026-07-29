"use client";

/**
 * QF-P2-4 OAuth 第三方登录回调页面。
 *
 * 流程:
 * 1. 后端 /api/auth/oauth/{provider}/callback 处理完 OAuth 后,
 *    302 跳转到本页面,query 参数携带 access_token / refresh_token / provider / is_new_user
 * 2. 本页面在客户端读取 query 参数,存到 localStorage(与 /login 流程一致)
 * 3. 存储成功后跳转首页 /
 * 4. 若 query 含 error 字段,展示友好错误信息 + 返回登录页按钮
 *
 * URL 形态:
 * - 成功:/oauth/callback?access_token=xxx&refresh_token=xxx&provider=google&is_new_user=false
 * - 失败:/oauth/callback?error=invalid_state&provider=google
 *         /oauth/callback?error=token_exchange_failed&provider=github&detail=...
 *
 * 注意:Next.js 14+ 要求使用 useSearchParams 的组件包裹在 <Suspense> 中,
 * 否则整个 client component 会推迟到客户端渲染(deopt to client-side rendering),
 * 导致 SSR 阶段页面不输出任何 HTML。本文件用 Suspense 包裹内部 CallbackHandler。
 */
import { Suspense, useEffect, useRef } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { AlertCircle, CheckCircle2, Loader2 } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { setTokens } from "@/lib/api";

/** 错误码 → 友好提示文案。 */
const ERROR_MESSAGES: Record<string, string> = {
  missing_params: "授权回调缺少必要参数,请重试登录。",
  invalid_state: "登录状态校验失败(CSRF 保护),请重新登录。",
  state_provider_mismatch: "登录状态与回调 provider 不匹配,请重新登录。",
  provider_disabled: "该第三方登录已被管理员禁用,请改用其他方式登录。",
  token_exchange_failed: "授权码换取令牌失败,请稍后重试或联系管理员。",
  userinfo_failed: "拉取第三方账号信息失败,请稍后重试。",
  user_create_failed: "用户创建/登录失败,请稍后重试或联系管理员。",
  access_denied: "您已取消授权,可重新点击登录按钮再次授权。",
};

export default function OAuthCallbackPage() {
  return (
    <Suspense fallback={<CallbackSkeleton />}>
      <CallbackHandler />
    </Suspense>
  );
}

/** 加载骨架(SSR 阶段或 Suspense 降级时展示)。 */
function CallbackSkeleton() {
  return (
    <Card className="border-border bg-card/60 backdrop-blur">
      <CardHeader className="space-y-3 p-6 pb-4 text-center">
        <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-full">
          <Loader2 className="h-10 w-10 animate-spin text-primary" />
        </div>
        <CardTitle className="text-lg">正在处理第三方登录…</CardTitle>
        <CardDescription>请稍候,正在完成授权流程…</CardDescription>
      </CardHeader>
    </Card>
  );
}

/** 实际处理 OAuth 回调参数的内部组件。 */
function CallbackHandler() {
  const router = useRouter();
  const params = useSearchParams();
  const accessToken = params.get("access_token");
  const refreshToken = params.get("refresh_token");
  const error = params.get("error");
  const provider = params.get("provider") ?? "";
  const detail = params.get("detail") ?? "";
  const isNewUser = params.get("is_new_user") === "true";

  // 状态:loading(处理中)/ success(成功)/ error(失败)
  // 由于 useSearchParams 是同步的,首次渲染即可拿到参数,这里只用于触发跳转的副作用
  // 注意:为避免严格模式双触发,跳转逻辑放到 useEffect 中
  const status: "loading" | "success" | "error" =
    error ? "error" : accessToken && refreshToken ? "success" : "loading";

  const errorMsg = error
    ? (() => {
        const baseMsg = ERROR_MESSAGES[error] ?? `登录失败(${error})`;
        return detail ? `${baseMsg} 详情:${detail}` : baseMsg;
      })()
    : !accessToken || !refreshToken
      ? `授权回调参数异常${provider ? `(provider: ${provider})` : ""},请重新登录。`
      : "";

  // 成功:存 token + 跳转首页(useEffect 防止双触发)
  useEffectOnce(() => {
    if (status === "success" && accessToken && refreshToken) {
      setTokens({ access_token: accessToken, refresh_token: refreshToken });
      const delay = isNewUser ? 1500 : 500;
      const timer = window.setTimeout(() => {
        router.push("/");
      }, delay);
      return () => window.clearTimeout(timer);
    }
    return undefined;
  });

  return (
    <Card className="border-border bg-card/60 backdrop-blur">
      <CardHeader className="space-y-3 p-6 pb-4 text-center">
        <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-full">
          {status === "loading" && (
            <Loader2 className="h-10 w-10 animate-spin text-primary" />
          )}
          {status === "success" && (
            <CheckCircle2 className="h-10 w-10 text-success" />
          )}
          {status === "error" && (
            <AlertCircle className="h-10 w-10 text-danger" />
          )}
        </div>
        <CardTitle className="text-lg">
          {status === "loading" && "正在处理第三方登录…"}
          {status === "success" && "登录成功"}
          {status === "error" && "登录失败"}
        </CardTitle>
        <CardDescription>
          {status === "loading" && "请稍候,正在完成授权流程…"}
          {status === "success" && "即将跳转到控制台首页…"}
          {status === "error" && errorMsg}
        </CardDescription>
      </CardHeader>
      <CardContent className="p-6 pt-0">
        {status === "error" && (
          <div className="space-y-3">
            <Button
              className="w-full"
              onClick={() => router.push("/login")}
              type="button"
            >
              返回登录
            </Button>
            <Button
              variant="outline"
              className="w-full"
              onClick={() => router.push("/")}
              type="button"
            >
              返回首页
            </Button>
          </div>
        )}
        {status === "success" && (
          <p className="text-center text-xs text-muted-foreground">
            如未自动跳转,请点击
            <button
              type="button"
              onClick={() => router.push("/")}
              className="ml-1 font-medium text-primary hover:underline"
            >
              这里
            </button>
          </p>
        )}
      </CardContent>
    </Card>
  );
}

/**
 * 一次性 useEffect 封装(仅在 mount 时执行一次)。
 *
 * 用途:跳转首页副作用只需要执行一次,避免 React StrictMode 双触发导致 setTimeout 被设置两次。
 * 注意:返回的 cleanup 也会被正确调用。
 */
function useEffectOnce(effect: () => (() => void) | void) {
  const mounted = useRef(false);
  const cleanupRef = useRef<(() => void) | void>(undefined);
  useEffect(() => {
    if (mounted.current) return;
    mounted.current = true;
    cleanupRef.current = effect();
    return () => {
      if (cleanupRef.current) cleanupRef.current();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
}
