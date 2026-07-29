"use client";

import { useState, FormEvent, useEffect, Suspense, useRef } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import {
  Activity,
  AlertCircle,
  Loader2,
  Shield,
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
import { authApi, setTokens } from "@/lib/api";

function TotpLoginForm() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const challenge = searchParams.get("challenge") || "";
  const emailMasked = searchParams.get("email") || "";
  const expires = Number(searchParams.get("expires") || 300);

  const [code, setCode] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [remaining, setRemaining] = useState(expires);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    inputRef.current?.focus();
  }, []);

  // 倒计时
  useEffect(() => {
    if (remaining <= 0) return;
    const timer = setInterval(() => setRemaining((s) => s - 1), 1000);
    return () => clearInterval(timer);
  }, [remaining]);

  // challenge 失效后回登录页
  useEffect(() => {
    if (remaining === 0) {
      setError("验证已超时,请重新登录");
      setTimeout(() => router.push("/login"), 2000);
    }
  }, [remaining, router]);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    if (!challenge) {
      setError("缺少二步验证凭证,请重新登录");
      return;
    }
    if (!/^\d{6}$/.test(code.trim())) {
      setError("请输入 6 位动态码");
      return;
    }
    setLoading(true);
    try {
      const res = await authApi.totpVerify({
        challenge,
        code: code.trim(),
      });
      setTokens({
        access_token: res.access_token,
        refresh_token: res.refresh_token,
      });
      window.location.href = "/";
    } catch (err) {
      const msg = err instanceof Error ? err.message : "动态码错误或已过期";
      setError(msg);
      setCode("");
      inputRef.current?.focus();
    } finally {
      setLoading(false);
    }
  }

  const mins = Math.floor(remaining / 60);
  const secs = remaining % 60;
  const expired = remaining <= 0;

  return (
    <Card className="border-border bg-card/60 backdrop-blur">
      <CardHeader className="space-y-3 p-6 pb-4">
        <div className="flex items-center gap-2.5 lg:hidden">
          <div className="flex h-8 w-8 items-center justify-center rounded-md bg-gradient-to-br from-primary to-primary/60">
            <Activity className="h-4 w-4 text-primary-foreground" strokeWidth={2.5} />
          </div>
          <span className="text-sm font-semibold tracking-tight">QuantFlow</span>
        </div>
        <div className="flex items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-md bg-primary/15">
            <Shield className="h-5 w-5 text-primary" />
          </div>
          <div>
            <CardTitle className="text-lg">二步验证</CardTitle>
            <CardDescription className="mt-0.5">
              请输入 Google Authenticator 中显示的 6 位动态码
            </CardDescription>
          </div>
        </div>
      </CardHeader>
      <CardContent className="p-6 pt-0">
        {emailMasked && (
          <div className="mb-4 rounded-md border border-border bg-muted/30 px-3 py-2 text-center text-xs text-muted-foreground">
            登录账号:<span className="font-mono text-foreground">{emailMasked}</span>
          </div>
        )}

        <form onSubmit={handleSubmit} className="space-y-4">
          <div className="space-y-1.5">
            <Label htmlFor="totp-code">动态码</Label>
            <Input
              ref={inputRef}
              id="totp-code"
              inputMode="numeric"
              autoComplete="one-time-code"
              placeholder="000000"
              maxLength={6}
              value={code}
              onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))}
              className="text-center text-2xl font-mono tracking-[0.3em]"
              disabled={expired || loading}
            />
            <p className="text-[11px] text-muted-foreground">
              打开 Google Authenticator(或兼容的 2FA 应用)获取最新动态码
            </p>
          </div>

          <div className="text-center text-[11px] text-muted-foreground">
            {expired ? (
              <span className="text-danger">已超时,请重新登录</span>
            ) : (
              <>
                剩余时间:
                <span className={`font-mono ${remaining < 60 ? "text-warning" : ""}`}>
                  {String(mins).padStart(2, "0")}:{String(secs).padStart(2, "0")}
                </span>
              </>
            )}
          </div>

          {error && (
            <div className="flex items-center gap-1.5 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-xs text-danger">
              <AlertCircle className="h-3.5 w-3.5 shrink-0" />
              {error}
            </div>
          )}

          <Button
            type="submit"
            className="w-full"
            disabled={loading || expired || code.length !== 6}
          >
            {loading ? (
              <>
                <Loader2 className="h-4 w-4 animate-spin" />
                验证中
              </>
            ) : (
              "完成登录"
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

export default function TotpLoginPage() {
  return (
    <Suspense fallback={<div className="h-32 animate-pulse rounded-md bg-muted/20" />}>
      <TotpLoginForm />
    </Suspense>
  );
}
