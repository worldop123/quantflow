"use client";

import { useEffect, useState, FormEvent, useCallback } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Activity, AlertCircle, Loader2, KeyRound, CheckCircle2 } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Card,
  CardContent,
  CardHeader,
  CardDescription,
  CardTitle,
} from "@/components/ui/card";
import { authApi, setTokens, type TotpLoginChallenge } from "@/lib/api";
import { redirectIfAuthenticated } from "@/lib/auth";
import { OAuthProviders } from "@/components/auth/oauth-providers";
import { CaptchaWidget } from "@/components/auth/captcha-widget";

export default function LoginPage() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const justRegistered = searchParams.get("registered") === "1";
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [captcha, setCaptcha] = useState<{ captcha_id: string; captcha_answer: string }>({
    captcha_id: "",
    captcha_answer: "",
  });
  const [captchaEnabled, setCaptchaEnabled] = useState(true);
  // 登录失败时 +1,作为 CaptchaWidget 的 key 强制重新挂载刷新验证码
  const [captchaRefreshKey, setCaptchaRefreshKey] = useState(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    void redirectIfAuthenticated().catch(() => {});
  }, []);

  const refreshCaptcha = useCallback(() => {
    setCaptchaRefreshKey((k) => k + 1);
    setCaptcha({ captcha_id: "", captcha_answer: "" });
  }, []);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    if (!email.trim() || !password) {
      setError("请输入邮箱与密码");
      return;
    }
    if (captchaEnabled && (!captcha.captcha_id || !captcha.captcha_answer.trim())) {
      setError("请输入验证码");
      return;
    }
    setLoading(true);
    try {
      const res = await authApi.login({
        email: email.trim(),
        password,
        captcha_id: captchaEnabled ? captcha.captcha_id : undefined,
        captcha_answer: captchaEnabled ? captcha.captcha_answer.trim() : undefined,
      });

      if ("challenge" in res && typeof (res as TotpLoginChallenge).challenge === "string") {
        const challenge = res as TotpLoginChallenge;
        const params = new URLSearchParams({
          challenge: challenge.challenge,
          email: challenge.email_masked,
          expires: String(challenge.expires_in),
        });
        router.push(`/login/totp?${params.toString()}`);
        return;
      }

      const token = res as { access_token: string; refresh_token: string };
      setTokens({
        access_token: token.access_token,
        refresh_token: token.refresh_token,
      });
      window.location.href = "/";
    } catch (err) {
      const msg = err instanceof Error ? err.message : "登录失败,请重试";
      setError(msg);
      // 登录失败(尤其验证码错误)时刷新验证码,防止重复提交
      if (captchaEnabled) refreshCaptcha();
    } finally {
      setLoading(false);
    }
  }

  return (
    <Card className="border-border bg-card/60 backdrop-blur">
      <CardHeader className="space-y-3 p-6 pb-4">
        <div className="flex items-center gap-2.5 lg:hidden">
          <div className="flex h-8 w-8 items-center justify-center rounded-md bg-gradient-to-br from-primary to-primary/60">
            <Activity className="h-4 w-4 text-primary-foreground" strokeWidth={2.5} />
          </div>
          <span className="text-sm font-semibold tracking-tight">QuantFlow</span>
        </div>
        <div>
          <CardTitle className="text-lg">欢迎回来</CardTitle>
          <CardDescription className="mt-1">
            使用邮箱与密码登录控制台
          </CardDescription>
        </div>
      </CardHeader>
      <CardContent className="p-6 pt-0">
        <form onSubmit={handleSubmit} className="space-y-4">
          <div className="space-y-1.5">
            <Label htmlFor="email">邮箱</Label>
            <Input
              id="email"
              type="email"
              autoComplete="email"
              inputMode="email"
              placeholder="y**@***********"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              className="h-11"
            />
          </div>
          <div className="space-y-1.5">
            <div className="flex items-center justify-between">
              <Label htmlFor="password">密码</Label>
              <Link
                href="/forgot-password"
                className="text-xs text-muted-foreground hover:text-foreground inline-flex items-center gap-1"
              >
                <KeyRound className="h-3 w-3" />
                忘记密码?
              </Link>
            </div>
            <Input
              id="password"
              type="password"
              autoComplete="current-password"
              placeholder="请输入密码"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="h-11"
            />
          </div>

          {/* QF-P2-5b(solo-018):登录图形/算术验证码(后台可开关) */}
          <CaptchaWidget
            key={captchaRefreshKey}
            onChange={setCaptcha}
            onEnabledChange={setCaptchaEnabled}
          />

          {justRegistered && (
            <div className="flex items-start gap-1.5 rounded-md border border-emerald-500/30 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-600 dark:text-emerald-400">
              <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0" />
              <span className="break-words">注册成功,请使用邮箱与密码登录</span>
            </div>
          )}

          {error && (
            <div className="flex items-start gap-1.5 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-xs text-danger">
              <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
              <span className="break-words">{error}</span>
            </div>
          )}

          <Button type="submit" className="h-11 w-full" disabled={loading}>
            {loading ? (
              <>
                <Loader2 className="h-4 w-4 animate-spin" />
                正在登录
              </>
            ) : (
              "登录"
            )}
          </Button>
        </form>

        <p className="mt-4 text-center text-xs text-muted-foreground">
          还没有账号?{" "}
          <Link
            href="/register"
            className="font-medium text-primary hover:underline"
          >
            立即注册
          </Link>
        </p>

        <div className="mt-4">
          <OAuthProviders />
        </div>
      </CardContent>
    </Card>
  );
}
