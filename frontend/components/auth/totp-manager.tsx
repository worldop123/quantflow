"use client";

/**
 * TOTP 二步验证管理组件(QF-P2-3)。
 *
 * 集成在 /account 页面,提供完整生命周期:
 * 1. 状态查询(enabled / has_secret)
 * 2. 启用流程(setup → 扫码 + 首检 → confirm)
 * 3. 关闭流程(校验当前密码 + 动态码 → disable)
 *
 * 设计:卡片式,默认折叠状态展示;展开时显示 setup/disable 表单。
 */

import { useEffect, useState } from "react";
import {
  Shield,
  ShieldCheck,
  ShieldAlert,
  QrCode,
  Loader2,
  AlertCircle,
  CheckCircle2,
  Eye,
  EyeOff,
  Copy,
  Check,
} from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardHeader,
  CardTitle,
  CardDescription,
} from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
  DialogFooter,
} from "@/components/ui/dialog";
import { authApi } from "@/lib/api";
import { toast } from "@/components/ui/toast";

type Status = "idle" | "loading" | "setup" | "disable";

export function TotpManager() {
  const [status, setStatus] = useState<Status>("loading");
  const [enabled, setEnabled] = useState(false);
  const [hasSecret, setHasSecret] = useState(false);

  // setup 状态
  const [setupData, setSetupData] = useState<{
    secret: string;
    otpauth_uri: string;
    qr_url: string;
  } | null>(null);
  const [setupCode, setSetupCode] = useState("");
  const [setupLoading, setSetupLoading] = useState(false);
  const [setupError, setSetupError] = useState<string | null>(null);
  const [showSecret, setShowSecret] = useState(false);
  const [copied, setCopied] = useState(false);

  // disable 状态
  const [disableDialogOpen, setDisableDialogOpen] = useState(false);
  const [disablePassword, setDisablePassword] = useState("");
  const [disableCode, setDisableCode] = useState("");
  const [disableLoading, setDisableLoading] = useState(false);
  const [disableError, setDisableError] = useState<string | null>(null);

  async function fetchStatus() {
    setStatus("loading");
    try {
      const res = await authApi.totpStatus();
      setEnabled(res.enabled);
      setHasSecret(res.has_secret);
      setStatus("idle");
    } catch (err) {
      // 静默失败:用户可能未登录,跳过显示
      setStatus("idle");
      setEnabled(false);
      setHasSecret(false);
    }
  }

  useEffect(() => {
    fetchStatus();
  }, []);

  // ---- 启用流程 ----
  async function handleStartSetup() {
    setSetupLoading(true);
    setSetupError(null);
    try {
      const res = await authApi.totpSetup();
      setSetupData(res);
      setStatus("setup");
      setSetupCode("");
    } catch (err) {
      setSetupError(err instanceof Error ? err.message : "生成二维码失败");
    } finally {
      setSetupLoading(false);
    }
  }

  async function handleConfirmSetup() {
    if (!/^\d{6}$/.test(setupCode.trim())) {
      setSetupError("请输入 6 位动态码");
      return;
    }
    setSetupLoading(true);
    setSetupError(null);
    try {
      const res = await authApi.totpConfirm({ code: setupCode.trim() });
      if (res.enabled) {
        toast.success("二步验证已启用");
        setEnabled(true);
        setHasSecret(true);
        setStatus("idle");
        setSetupData(null);
        setSetupCode("");
      } else {
        setSetupError(res.message || "校验失败");
      }
    } catch (err) {
      setSetupError(err instanceof Error ? err.message : "校验失败");
    } finally {
      setSetupLoading(false);
    }
  }

  function handleCancelSetup() {
    setStatus("idle");
    setSetupData(null);
    setSetupCode("");
    setSetupError(null);
  }

  async function handleCopySecret() {
    if (!setupData) return;
    try {
      await navigator.clipboard.writeText(setupData.secret);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      toast.error("复制失败");
    }
  }

  // ---- 关闭流程 ----
  function handleOpenDisable() {
    setDisableDialogOpen(true);
    setDisablePassword("");
    setDisableCode("");
    setDisableError(null);
  }

  async function handleConfirmDisable() {
    if (!disablePassword) {
      setDisableError("请输入当前密码");
      return;
    }
    if (!/^\d{6}$/.test(disableCode.trim())) {
      setDisableError("请输入 6 位动态码");
      return;
    }
    setDisableLoading(true);
    setDisableError(null);
    try {
      const res = await authApi.totpDisable({
        current_password: disablePassword,
        code: disableCode.trim(),
      });
      if (res.disabled) {
        toast.success("二步验证已关闭");
        setEnabled(false);
        setHasSecret(false);
        setDisableDialogOpen(false);
      } else {
        setDisableError(res.message || "关闭失败");
      }
    } catch (err) {
      setDisableError(err instanceof Error ? err.message : "关闭失败");
    } finally {
      setDisableLoading(false);
    }
  }

  // ---- 渲染 ----
  if (status === "loading") {
    return (
      <Card>
        <CardHeader className="p-4 pb-2">
          <CardTitle className="flex items-center gap-2 text-base">
            <Shield className="h-4 w-4" />
            二步验证(TOTP)
          </CardTitle>
        </CardHeader>
        <CardContent className="p-4 pt-0">
          <div className="flex h-16 items-center justify-center">
            <Loader2 className="h-4 w-4 animate-spin text-muted-foreground" />
          </div>
        </CardContent>
      </Card>
    );
  }

  if (status === "idle") {
    return (
      <Card>
        <CardHeader className="p-4 pb-2">
          <CardTitle className="flex items-center justify-between text-base">
            <span className="flex items-center gap-2">
              <Shield className="h-4 w-4" />
              二步验证(TOTP)
            </span>
            {enabled ? (
              <Badge variant="success" className="gap-1">
                <ShieldCheck className="h-3 w-3" />
                已启用
              </Badge>
            ) : (
              <Badge variant="secondary" className="gap-1">
                <ShieldAlert className="h-3 w-3" />
                未启用
              </Badge>
            )}
          </CardTitle>
          <CardDescription>
            Google Authenticator 二步验证,提升账户安全等级
          </CardDescription>
        </CardHeader>
        <CardContent className="p-4 pt-0">
          {enabled ? (
            <div className="space-y-3">
              <div className="rounded-md border border-success/30 bg-success/5 p-3 text-xs text-success">
                <div className="flex items-center gap-1.5 font-medium">
                  <CheckCircle2 className="h-3.5 w-3.5" />
                  已绑定 Google Authenticator
                </div>
                <p className="mt-1 text-success/80">
                  登录时需额外输入 6 位动态码。请妥善保管 Authenticator 设备。
                </p>
              </div>
              <Button variant="outline" className="w-full" onClick={handleOpenDisable}>
                关闭二步验证
              </Button>
            </div>
          ) : (
            <div className="space-y-3">
              <div className="rounded-md border border-warning/30 bg-warning/5 p-3 text-xs text-warning">
                <div className="flex items-center gap-1.5 font-medium">
                  <AlertCircle className="h-3.5 w-3.5" />
                  账户尚未启用二步验证
                </div>
                <p className="mt-1 text-warning/80">
                  启用后,即使密码泄露,攻击者也无法登录。
                </p>
              </div>
              <Button className="w-full" onClick={handleStartSetup} disabled={setupLoading}>
                {setupLoading ? (
                  <>
                    <Loader2 className="h-4 w-4 animate-spin" />
                    生成二维码
                  </>
                ) : (
                  <>
                    <QrCode className="h-4 w-4" />
                    启用二步验证
                  </>
                )}
              </Button>
            </div>
          )}
        </CardContent>

        {/* 关闭对话框 */}
        <Dialog open={disableDialogOpen} onOpenChange={setDisableDialogOpen}>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>关闭二步验证</DialogTitle>
              <DialogDescription>
                请输入当前密码与 Google Authenticator 中显示的 6 位动态码,以确认关闭。
              </DialogDescription>
            </DialogHeader>
            <div className="space-y-4">
              <div className="space-y-1.5">
                <Label htmlFor="disable-password">当前密码</Label>
                <Input
                  id="disable-password"
                  type="password"
                  autoComplete="current-password"
                  value={disablePassword}
                  onChange={(e) => setDisablePassword(e.target.value)}
                />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="disable-code">动态码</Label>
                <Input
                  id="disable-code"
                  inputMode="numeric"
                  autoComplete="one-time-code"
                  placeholder="6 位数字"
                  maxLength={6}
                  value={disableCode}
                  onChange={(e) => setDisableCode(e.target.value.replace(/\D/g, ""))}
                  className="text-center font-mono tracking-[0.3em]"
                />
              </div>
              {disableError && (
                <div className="flex items-center gap-1.5 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-xs text-danger">
                  <AlertCircle className="h-3.5 w-3.5 shrink-0" />
                  {disableError}
                </div>
              )}
            </div>
            <DialogFooter>
              <Button
                variant="outline"
                onClick={() => setDisableDialogOpen(false)}
                disabled={disableLoading}
              >
                取消
              </Button>
              <Button
                variant="destructive"
                onClick={handleConfirmDisable}
                disabled={disableLoading}
              >
                {disableLoading ? (
                  <>
                    <Loader2 className="h-4 w-4 animate-spin" />
                    关闭中
                  </>
                ) : (
                  "确认关闭"
                )}
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      </Card>
    );
  }

  // status === "setup":扫码 + 首检
  return (
    <Card>
      <CardHeader className="p-4 pb-2">
        <CardTitle className="flex items-center gap-2 text-base">
          <QrCode className="h-4 w-4" />
          扫描二维码绑定
        </CardTitle>
        <CardDescription>
          打开 Google Authenticator → 添加账户 → 扫描二维码
        </CardDescription>
      </CardHeader>
      <CardContent className="p-4 pt-0">
        {setupData ? (
          <div className="space-y-4">
            {/* 二维码 */}
            <div className="flex justify-center rounded-md border border-border bg-white p-3">
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img
                src={setupData.qr_url}
                alt="TOTP 二维码"
                className="h-48 w-48"
              />
            </div>

            {/* Secret(可手动输入) */}
            <div className="space-y-1.5">
              <Label className="flex items-center justify-between">
                <span>密钥(无法扫码时手动输入)</span>
                <button
                  type="button"
                  onClick={() => setShowSecret((s) => !s)}
                  className="text-xs text-muted-foreground hover:text-foreground"
                >
                  {showSecret ? <EyeOff className="h-3 w-3 inline" /> : <Eye className="h-3 w-3 inline" />}
                  {showSecret ? " 隐藏" : " 显示"}
                </button>
              </Label>
              <div className="flex items-center gap-2">
                <Input
                  readOnly
                  type={showSecret ? "text" : "password"}
                  value={setupData.secret}
                  className="font-mono text-xs"
                />
                <Button
                  type="button"
                  variant="outline"
                  size="icon"
                  onClick={handleCopySecret}
                  title="复制密钥"
                >
                  {copied ? (
                    <Check className="h-4 w-4 text-success" />
                  ) : (
                    <Copy className="h-4 w-4" />
                  )}
                </Button>
              </div>
            </div>

            {/* 首检动态码 */}
            <div className="space-y-1.5">
              <Label htmlFor="setup-code">输入 Authenticator 显示的 6 位动态码</Label>
              <Input
                id="setup-code"
                inputMode="numeric"
                autoComplete="one-time-code"
                placeholder="000000"
                maxLength={6}
                value={setupCode}
                onChange={(e) => setSetupCode(e.target.value.replace(/\D/g, ""))}
                className="text-center text-xl font-mono tracking-[0.3em]"
              />
            </div>

            {setupError && (
              <div className="flex items-center gap-1.5 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-xs text-danger">
                <AlertCircle className="h-3.5 w-3.5 shrink-0" />
                {setupError}
              </div>
            )}

            <div className="flex gap-2">
              <Button
                variant="outline"
                className="flex-1"
                onClick={handleCancelSetup}
                disabled={setupLoading}
              >
                取消
              </Button>
              <Button
                className="flex-1"
                onClick={handleConfirmSetup}
                disabled={setupLoading || setupCode.length !== 6}
              >
                {setupLoading ? (
                  <>
                    <Loader2 className="h-4 w-4 animate-spin" />
                    绑定中
                  </>
                ) : (
                  "确认绑定"
                )}
              </Button>
            </div>
          </div>
        ) : (
          <div className="flex h-32 items-center justify-center">
            <Loader2 className="h-4 w-4 animate-spin text-muted-foreground" />
          </div>
        )}
      </CardContent>
    </Card>
  );
}
