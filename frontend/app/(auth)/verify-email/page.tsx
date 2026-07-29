"use client";

import { useState, FormEvent, Suspense } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import {
  Activity,
  AlertCircle,
  Loader2,
  Mail,
  CheckCircle2,
  ArrowLeft,
} from "lucide-react";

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

function VerifyEmailForm() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const initialEmail = searchParams.get("email") || "";

  const [email, setEmail] = useState(initialEmail);
  const [code, setCode] = useState("");
  const [loading, setLoading] = useState(false);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState(false);
  const [info, setInfo] = useState<string | null>(null);

  async function handleSendCode() {
    setError(null);
    setInfo(null);
    if (!email.trim()) {
      setError("请输入邮箱");
      return;
    }
    setSending(true);
    try {
      const res = await authApi.sendEmailCode({
        email: email.trim(),
        purpose: "register",
      });
      if (res.sent) {
        setInfo("验证码已发送至邮箱,5 分钟内有效");
      } else if (res.reason === "rate_limited") {
        setError("发送过于频繁,请稍候 60 秒再试");
      } else if (res.reason === "already_verified") {
        setInfo("邮箱已激活,无需再次验证");
      } else {
        setError("SMTP 未配置或发送失败,请联系管理员");
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "发送失败");
    } finally {
      setSending(false);
    }
  }

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setInfo(null);
    if (!email.trim()) {
      setError("请输入邮箱");
      return;
    }
    if (!/^\d{4,8}$/.test(code.trim())) {
      setError("验证码应为 4-8 位数字");
      return;
    }
    setLoading(true);
    try {
      const res = await authApi.verifyEmail({
        email: email.trim(),
        code: code.trim(),
      });
      if (res.verified) {
        setSuccess(true);
        setTimeout(() => router.push("/login"), 3000);
      } else {
        setError(res.message || "验证失败");
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "验证失败");
    } finally {
      setLoading(false);
    }
  }

  if (success) {
    return (
      <Card className="border-border bg-card/60 backdrop-blur">
        <CardContent className="p-6">
          <div className="flex flex-col items-center gap-3 py-6 text-center">
            <div className="flex h-12 w-12 items-center justify-center rounded-full bg-success/15">
              <CheckCircle2 className="h-6 w-6 text-success" />
            </div>
            <div className="space-y-1">
              <h3 className="text-base font-semibold">邮箱验证成功</h3>
              <p className="text-xs text-muted-foreground">
                即将跳转到登录页,请使用账号登录
              </p>
            </div>
            <Link
              href="/login"
              className="mt-2 text-xs text-primary hover:underline"
            >
              立即前往登录
            </Link>
          </div>
        </CardContent>
      </Card>
    );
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
          <CardTitle className="text-lg">邮箱验证</CardTitle>
          <CardDescription className="mt-1">
            激活账户:输入注册邮箱,我们将发送验证码
          </CardDescription>
        </div>
      </CardHeader>
      <CardContent className="p-6 pt-0">
        <form onSubmit={handleSubmit} className="space-y-4">
          <div className="space-y-1.5">
            <Label htmlFor="email">注册邮箱</Label>
            <div className="flex flex-wrap gap-2">
              <div className="relative min-w-0 flex-1">
                <Mail className="absolute left-2.5 top-2.5 h-4 w-4 text-muted-foreground" />
                <Input
                  id="email"
                  type="email"
                  autoComplete="email"
                  placeholder="you@example.com"
                  className="w-full pl-9"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                />
              </div>
              <Button
                type="button"
                variant="secondary"
                onClick={handleSendCode}
                disabled={sending || !email.trim()}
              >
                {sending ? <Loader2 className="h-4 w-4 animate-spin" /> : "发送验证码"}
              </Button>
            </div>
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="code">验证码</Label>
            <Input
              id="code"
              inputMode="numeric"
              autoComplete="one-time-code"
              placeholder="6 位数字"
              maxLength={8}
              value={code}
              onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))}
            />
          </div>

          {info && (
            <div className="flex items-center gap-1.5 rounded-md border border-info/30 bg-info/10 px-3 py-2 text-xs text-info">
              <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />
              {info}
            </div>
          )}

          {error && (
            <div className="flex items-center gap-1.5 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-xs text-danger">
              <AlertCircle className="h-3.5 w-3.5 shrink-0" />
              {error}
            </div>
          )}

          <Button type="submit" className="w-full" disabled={loading || !code}>
            {loading ? (
              <>
                <Loader2 className="h-4 w-4 animate-spin" />
                验证中
              </>
            ) : (
              "激活账户"
            )}
          </Button>
        </form>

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

export default function VerifyEmailPage() {
  return (
    <Suspense fallback={<div className="h-32 animate-pulse rounded-md bg-muted/20" />}>
      <VerifyEmailForm />
    </Suspense>
  );
}
