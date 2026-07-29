"use client";

import { useEffect, useState, FormEvent, useCallback } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Activity, AlertCircle, Loader2, MailCheck } from "lucide-react";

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
import { authApi } from "@/lib/api";
import { redirectIfAuthenticated } from "@/lib/auth";
import { OAuthProviders } from "@/components/auth/oauth-providers";
import { CaptchaWidget } from "@/components/auth/captcha-widget";

export default function RegisterPage() {
  const router = useRouter();
  const [tenantName, setTenantName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  // QF-P2-5b(solo-018):注册邮箱验证码
  const [emailCode, setEmailCode] = useState("");
  const [emailVerifyEnabled, setEmailVerifyEnabled] = useState(true);
  const [sendingCode, setSendingCode] = useState(false);
  const [codeCountdown, setCodeCountdown] = useState(0);
  const [codeTip, setCodeTip] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // F-1(solo-019):注册图形/算术验证码(与 email_code 并存,防脚本批量注册)
  const [captcha, setCaptcha] = useState<{ captcha_id: string; captcha_answer: string }>({
    captcha_id: "",
    captcha_answer: "",
  });
  const [captchaEnabled, setCaptchaEnabled] = useState(true);
  // 注册失败时 +1,作为 CaptchaWidget 的 key 强制重新挂载刷新验证码
  const [captchaRefreshKey, setCaptchaRefreshKey] = useState(0);

  // 首屏拉取验证码配置,决定是否渲染邮箱验证码输入
  useEffect(() => {
    void redirectIfAuthenticated().catch(() => {});
    let cancelled = false;
    (async () => {
      try {
        const cfg = await authApi.getCaptchaConfig();
        if (!cancelled) setEmailVerifyEnabled(cfg.register_email_verification_enabled);
      } catch {
        if (!cancelled) setEmailVerifyEnabled(true); // 降级开启
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  // 倒计时
  useEffect(() => {
    if (codeCountdown <= 0) return;
    const t = setTimeout(() => setCodeCountdown((s) => s - 1), 1000);
    return () => clearTimeout(t);
  }, [codeCountdown]);

  const handleSendCode = useCallback(async () => {
    setCodeTip(null);
    const em = email.trim();
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(em)) {
      setCodeTip("请先输入有效邮箱");
      return;
    }
    setSendingCode(true);
    try {
      const res = await authApi.sendEmailCode({ email: em, purpose: "register" });
      if (res.sent) {
        setCodeCountdown(60);
        setCodeTip("验证码已发送,请查收邮件(5 分钟内有效)");
      } else if (res.reason === "rate_limited") {
        setCodeTip("发送太频繁,请 60 秒后再试");
      } else if (res.reason === "already_verified") {
        setCodeTip("该邮箱已注册,请直接登录");
      } else {
        setCodeTip("发送失败,请稍后重试");
      }
    } catch (err) {
      setCodeTip(err instanceof Error ? err.message : "发送失败");
    } finally {
      setSendingCode(false);
    }
  }, [email]);

  const refreshCaptcha = useCallback(() => {
    setCaptchaRefreshKey((k) => k + 1);
    setCaptcha({ captcha_id: "", captcha_answer: "" });
  }, []);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    if (!tenantName.trim() || !email.trim() || !password) {
      setError("请填写完整信息");
      return;
    }
    if (password.length < 8) {
      setError("密码至少 8 位");
      return;
    }
    if (password !== confirm) {
      setError("两次输入的密码不一致");
      return;
    }
    if (emailVerifyEnabled && !emailCode.trim()) {
      setError("请输入邮箱验证码");
      return;
    }
    if (captchaEnabled && (!captcha.captcha_id || !captcha.captcha_answer.trim())) {
      setError("请输入验证码");
      return;
    }
    setLoading(true);
    try {
      const slugBase = tenantName.trim().toLowerCase().replace(/[^a-z0-9]/g, "-").replace(/-+/g, "-").replace(/^-|-$/g, "") || "org";
      const slug = `${slugBase}-${Date.now().toString(36).slice(-4)}`;
      await authApi.register({
        name: tenantName.trim(),
        slug,
        admin_email: email.trim(),
        admin_password: password,
        email_code: emailVerifyEnabled ? emailCode.trim() : undefined,
        captcha_id: captchaEnabled ? captcha.captcha_id : undefined,
        captcha_answer: captchaEnabled ? captcha.captcha_answer.trim() : undefined,
      });
      // QF-P2-5b:注册成功跳登录页(避免自动登录需重复图形验证码),URL 带 registered=1 由登录页展示提示
      router.push("/login?registered=1");
    } catch (err) {
      const msg = err instanceof Error ? err.message : "注册失败,请重试";
      setError(msg);
      // 注册失败(尤其验证码错误)时刷新验证码,防止重复提交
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
          <CardTitle className="text-lg">创建账户</CardTitle>
          <CardDescription className="mt-1">
            注册即可开始使用 AI 量化交易控制台
          </CardDescription>
        </div>
      </CardHeader>
      <CardContent className="p-6 pt-0">
        <form onSubmit={handleSubmit} className="space-y-4">
          <div className="space-y-1.5">
            <Label htmlFor="tenant">工作区名称</Label>
            <Input
              id="tenant"
              placeholder="如:我的量化团队"
              value={tenantName}
              onChange={(e) => setTenantName(e.target.value)}
              autoComplete="organization"
              className="h-11"
            />
          </div>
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

          {/* QF-P2-5b(solo-018):注册邮箱验证码(开关关闭时不渲染) */}
          {emailVerifyEnabled && (
            <div className="space-y-1.5">
              <Label htmlFor="email-code">邮箱验证码</Label>
              <div className="flex items-stretch gap-2">
                <div className="relative flex-1">
                  <MailCheck className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
                  <Input
                    id="email-code"
                    type="text"
                    inputMode="numeric"
                    autoComplete="one-time-code"
                    maxLength={6}
                    placeholder="6 位验证码"
                    value={emailCode}
                    onChange={(e) => setEmailCode(e.target.value.replace(/\D/g, ""))}
                    className="h-11 pl-9"
                  />
                </div>
                <Button
                  type="button"
                  variant="outline"
                  size="default"
                  className="h-11 shrink-0 px-3 text-xs min-w-[96px]"
                  onClick={handleSendCode}
                  disabled={sendingCode || codeCountdown > 0}
                >
                  {sendingCode ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : codeCountdown > 0 ? (
                    `${codeCountdown}s 后重发`
                  ) : (
                    "发送验证码"
                  )}
                </Button>
              </div>
              {codeTip && (
                <p className="text-[11px] text-muted-foreground break-words">{codeTip}</p>
              )}
            </div>
          )}

          <div className="space-y-1.5">
            <Label htmlFor="password">密码</Label>
            <Input
              id="password"
              type="password"
              autoComplete="new-password"
              placeholder="至少 8 位"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="h-11"
            />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="confirm">确认密码</Label>
            <Input
              id="confirm"
              type="password"
              autoComplete="new-password"
              placeholder="再次输入密码"
              value={confirm}
              onChange={(e) => setConfirm(e.target.value)}
              className="h-11"
            />
          </div>

          {/* F-1(solo-019):注册图形/算术验证码(与 email_code 并存,防脚本批量注册) */}
          <CaptchaWidget
            key={captchaRefreshKey}
            onChange={setCaptcha}
            onEnabledChange={setCaptchaEnabled}
          />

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
                创建中…
              </>
            ) : (
              "创建账户"
            )}
          </Button>
        </form>

        <p className="mt-4 text-center text-xs text-muted-foreground">
          已有账号?{" "}
          <Link
            href="/login"
            className="font-medium text-primary hover:underline"
          >
            返回登录
          </Link>
        </p>

        <div className="mt-4">
          <OAuthProviders />
        </div>
      </CardContent>
    </Card>
  );
}
