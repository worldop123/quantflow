"use client";

import { useState, FormEvent, useEffect, useCallback } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Activity, AlertCircle, Loader2, Mail, CheckCircle2, ArrowLeft } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Card, CardContent, CardHeader, CardDescription, CardTitle } from "@/components/ui/card";
import { authApi } from "@/lib/api";
import { CaptchaWidget } from "@/components/auth/captcha-widget";

export default function ForgotPasswordPage() {
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [sent, setSent] = useState(false);
  const [resendIn, setResendIn] = useState(0);
  // F-2(solo-019):忘记密码图形/算术验证码(防脚本批量触发重置邮件)
  const [captcha, setCaptcha] = useState<{ captcha_id: string; captcha_answer: string }>({
    captcha_id: "",
    captcha_answer: "",
  });
  const [captchaEnabled, setCaptchaEnabled] = useState(true);
  // 发送失败时 +1,作为 CaptchaWidget 的 key 强制重新挂载刷新验证码
  const [captchaRefreshKey, setCaptchaRefreshKey] = useState(0);

  useEffect(() => {
    if (resendIn <= 0) return;
    const timer = setInterval(() => setResendIn((s) => s - 1), 1000);
    return () => clearInterval(timer);
  }, [resendIn]);

  const refreshCaptcha = useCallback(() => {
    setCaptchaRefreshKey((k) => k + 1);
    setCaptcha({ captcha_id: "", captcha_answer: "" });
  }, []);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    if (!email.trim()) {
      setError("请输入邮箱");
      return;
    }
    if (captchaEnabled && (!captcha.captcha_id || !captcha.captcha_answer.trim())) {
      setError("请输入验证码");
      return;
    }
    setLoading(true);
    try {
      await authApi.forgotPassword({
        email: email.trim(),
        captcha_id: captchaEnabled ? captcha.captcha_id : undefined,
        captcha_answer: captchaEnabled ? captcha.captcha_answer.trim() : undefined,
      });
      setSent(true);
      setResendIn(60);
    } catch (err) {
      setError(err instanceof Error ? err.message : "发送失败,请稍后重试");
      // 验证码错误时刷新验证码,防止重复提交
      if (captchaEnabled) refreshCaptcha();
    } finally {
      setLoading(false);
    }
  }

  async function handleResend() {
    if (resendIn > 0 || loading) return;
    setError(null);
    if (captchaEnabled && (!captcha.captcha_id || !captcha.captcha_answer.trim())) {
      setError("请输入验证码");
      return;
    }
    setLoading(true);
    try {
      await authApi.forgotPassword({
        email: email.trim(),
        captcha_id: captchaEnabled ? captcha.captcha_id : undefined,
        captcha_answer: captchaEnabled ? captcha.captcha_answer.trim() : undefined,
      });
      setResendIn(60);
      // 重发成功后刷新验证码(下次重发需重新输入)
      if (captchaEnabled) refreshCaptcha();
    } catch (err) {
      setError(err instanceof Error ? err.message : "发送失败");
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
          <CardTitle className="text-lg">忘记密码</CardTitle>
          <CardDescription className="mt-1">
            输入注册邮箱,我们将发送验证码到你的邮箱
          </CardDescription>
        </div>
      </CardHeader>
      <CardContent className="p-6 pt-0">
        {sent ? (
          <div className="space-y-4">
            <div className="flex items-start gap-2 rounded-md border border-success/30 bg-success/10 px-3 py-3 text-xs text-success">
              <CheckCircle2 className="h-4 w-4 shrink-0 mt-0.5" />
              <div className="space-y-1">
                <p className="font-medium">验证码已发送</p>
                <p className="text-success/80">
                  若该邮箱已注册,验证码已发送至 <span className="font-mono">{email}</span>,5 分钟内有效。
                </p>
                <p className="text-success/70 pt-1">
                  未收到?请检查垃圾邮件/广告邮件文件夹,或确认该邮箱已在本站注册。
                  60 秒内不可重复发送。
                </p>
              </div>
            </div>
            {/* 重发时仍需重新输入验证码(F-2 防脚本) */}
            {captchaEnabled && (
              <CaptchaWidget
                key={captchaRefreshKey}
                onChange={setCaptcha}
                onEnabledChange={setCaptchaEnabled}
              />
            )}
            <Button
              type="button"
              className="w-full"
              onClick={() => router.push(`/reset-password?email=${encodeURIComponent(email.trim())}`)}
            >
              我已收到验证码,去重置密码
            </Button>
            <button
              type="button"
              onClick={handleResend}
              disabled={resendIn > 0 || loading}
              className="w-full text-center text-xs text-muted-foreground hover:text-foreground disabled:opacity-50"
            >
              {resendIn > 0 ? `重新发送(${resendIn}s)` : "重新发送验证码"}
            </button>
          </div>
        ) : (
          <form onSubmit={handleSubmit} className="space-y-4">
            <div className="space-y-1.5">
              <Label htmlFor="email">注册邮箱</Label>
              <div className="relative">
                <Mail className="absolute left-2.5 top-2.5 h-4 w-4 text-muted-foreground" />
                <Input
                  id="email"
                  type="email"
                  autoComplete="email"
                  placeholder="you@example.com"
                  className="pl-9"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                />
              </div>
            </div>

            {/* F-2(solo-019):忘记密码图形/算术验证码(防脚本批量触发重置邮件) */}
            <CaptchaWidget
              key={captchaRefreshKey}
              onChange={setCaptcha}
              onEnabledChange={setCaptchaEnabled}
            />

            {error && (
              <div className="flex items-center gap-1.5 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-xs text-danger">
                <AlertCircle className="h-3.5 w-3.5 shrink-0" />
                {error}
              </div>
            )}

            <Button type="submit" className="w-full" disabled={loading}>
              {loading ? (
                <>
                  <Loader2 className="h-4 w-4 animate-spin" />
                  发送中
                </>
              ) : (
                "发送验证码"
              )}
            </Button>
          </form>
        )}

        <p className="mt-4 text-center text-xs text-muted-foreground">
          <Link
            href="/login"
            className="inline-flex items-center gap-1 hover:text-foreground"
          >
            <ArrowLeft className="h-3 w-3" />
            返回登录
          </Link>
        </p>
      </CardContent>
    </Card>
  );
}
