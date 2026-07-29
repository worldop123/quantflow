"use client";

/**
 * 个人资料页(/profile)— 设计系统 v2 "Mission Control" 重写版。
 *
 * 结构:PageShell → 基本信息(Section)→ 修改密码(Section)→
 *       修改邮箱(Section,两步流程)→ 安全设置/2FA(Section)。
 * 全部业务逻辑(头像上传 / 密码修改 / 邮箱两步变更 / TOTP 启停)保持不变。
 */

import * as React from "react";
import { useTranslations } from "next-intl";
import { useRouter } from "next/navigation";
import {
  UserCircle,
  KeyRound,
  Loader2,
  Save,
  AlertCircle,
  CheckCircle2,
  Mail,
  ShieldCheck,
  Building2,
  Camera,
  QrCode,
} from "lucide-react";

import { Label } from "@/components/ui/label";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Badge } from "@/components/ui/badge";
import { Switch } from "@/components/ui/switch";
import { PageShell, Section } from "@/components/terminal";

import {
  authApi,
  profileApi,
  userConfigApi,
  type UserProfile,
} from "@/lib/api";
import { toast } from "@/components/ui/toast";
import { cn } from "@/lib/utils";

/** TOTP setup 响应(后端 /api/user/totp/setup):secret + otpauth URI + 后端生成二维码 data URL。 */
interface TotpSetupData {
  secret: string;
  otpauth_uri: string;
  qr_url: string;
}

/** 头像上传大小上限:1MB。 */
const AVATAR_MAX_BYTES = 1 * 1024 * 1024;
/** 允许的头像 MIME 类型。 */
const AVATAR_ALLOWED_TYPES = ["image/png", "image/jpeg", "image/webp"];

type SaveState = { type: "idle" | "saving" | "ok" | "err"; msg?: string };

function StatusLine({ state }: { state: SaveState }) {
  if (state.type === "idle") return null;
  return (
    <p
      className={cn(
        "text-xs",
        state.type === "saving" && "text-muted-foreground",
        state.type === "ok" && "text-success",
        state.type === "err" && "text-danger",
      )}
    >
      {state.type === "saving" && <Loader2 className="mr-1 inline h-3 w-3 animate-spin" />}
      {state.type === "ok" && <CheckCircle2 className="mr-1 inline h-3 w-3" />}
      {state.type === "err" && <AlertCircle className="mr-1 inline h-3 w-3" />}
      {state.msg}
    </p>
  );
}

export default function ProfilePage() {
  const t = useTranslations("profile");
  const tc = useTranslations("common");
  const router = useRouter();

  const [profile, setProfile] = React.useState<UserProfile | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [name, setName] = React.useState("");

  const [profileState, setProfileState] = React.useState<SaveState>({ type: "idle" });

  // 修改密码表单
  const [currentPwd, setCurrentPwd] = React.useState("");
  const [newPwd, setNewPwd] = React.useState("");
  const [confirmPwd, setConfirmPwd] = React.useState("");
  const [pwdState, setPwdState] = React.useState<SaveState>({ type: "idle" });

  // 头像上传
  const [avatarUploading, setAvatarUploading] = React.useState(false);
  const avatarInputRef = React.useRef<HTMLInputElement | null>(null);

  // 2FA 状态
  const [twoFAEnabled, setTwoFAEnabled] = React.useState(false);
  const [twoFALoading, setTwoFALoading] = React.useState(false);
  // 启用流程中的临时态:totpSetup 返回的 secret + qr_url,confirm 成功后清空
  const [twoFASetup, setTwoFASetup] = React.useState<TotpSetupData | null>(null);
  const [twoFACode, setTwoFACode] = React.useState("");
  // 关闭流程:打开关闭面板的开关(开关点击 OFF 时不立即翻转,先收当前密码 + 6 位码)
  const [twoFADisableOpen, setTwoFADisableOpen] = React.useState(false);
  // 关闭流程中的 6 位码(独立字段,避免与启用流程串扰)
  const [twoFADisableCode, setTwoFADisableCode] = React.useState("");
  // 关闭流程中的当前密码(后端 totpDisable 强制校验)
  const [twoFADisablePwd, setTwoFADisablePwd] = React.useState("");

  // solo-003 S-3:邮箱修改表单(两步流程)
  // step1 = 发起修改(填新邮箱 + 当前密码) → step2 = 输入验证码确认
  const [emailChangeStep, setEmailChangeStep] = React.useState<1 | 2>(1);
  const [ecNewEmail, setEcNewEmail] = React.useState("");
  const [ecCurrentPassword, setEcCurrentPassword] = React.useState("");
  const [ecCode, setEcCode] = React.useState("");
  const [ecState, setEcState] = React.useState<SaveState>({ type: "idle" });
  // 验证码倒计时(60s 频控):>0 时禁用发送按钮
  const [ecCountdown, setEcCountdown] = React.useState(0);
  const ecCountdownTimer = React.useRef<ReturnType<typeof setInterval> | null>(null);

  // 倒计时清理(组件卸载时清 timer)
  React.useEffect(() => {
    return () => {
      if (ecCountdownTimer.current) {
        clearInterval(ecCountdownTimer.current);
      }
    };
  }, []);

  function startEcCountdown() {
    // 清理旧 timer
    if (ecCountdownTimer.current) {
      clearInterval(ecCountdownTimer.current);
    }
    setEcCountdown(60);
    ecCountdownTimer.current = setInterval(() => {
      setEcCountdown((prev) => {
        if (prev <= 1) {
          if (ecCountdownTimer.current) {
            clearInterval(ecCountdownTimer.current);
            ecCountdownTimer.current = null;
          }
          return 0;
        }
        return prev - 1;
      });
    }, 1000);
  }

  // S-3 第一步:发起邮箱修改请求(校验密码 + 发验证码到新邮箱)
  async function requestEmailChange() {
    if (!ecNewEmail.trim() || !ecCurrentPassword) {
      setEcState({ type: "err", msg: t("saveFailed") });
      return;
    }
    setEcState({ type: "saving", msg: tc("saving") });
    try {
      const resp = await userConfigApi.requestEmailChange({
        new_email: ecNewEmail.trim(),
        current_password: ecCurrentPassword,
      });
      if (resp.sent) {
        // 验证码已发送,进入第二步
        setEmailChangeStep(2);
        setEcState({ type: "ok", msg: t("emailChangeRequested") });
        startEcCountdown();
      } else {
        // 后端返回原因(频控 / 密码错 / 相同邮箱 / 已注册)
        const msg = resp.message || t("emailChangeFailed");
        // 翻译常见后端 message 到 i18n key
        let translated = msg;
        if (msg.includes("频繁")) translated = t("emailChangeRateLimited");
        else if (msg.includes("密码不正确")) translated = t("emailChangeWrongPassword");
        else if (msg.includes("相同")) translated = t("emailChangeSameEmail");
        else if (msg.includes("已被注册")) translated = t("emailChangeAlreadyRegistered");
        setEcState({ type: "err", msg: translated });
      }
    } catch (e) {
      setEcState({
        type: "err",
        msg: e instanceof Error ? e.message : t("emailChangeFailed"),
      });
    }
  }

  // S-3 第二步:提交验证码确认修改
  async function confirmEmailChange() {
    if (!ecCode.trim()) {
      setEcState({ type: "err", msg: t("emailChangeWrongCode") });
      return;
    }
    setEcState({ type: "saving", msg: tc("saving") });
    try {
      const resp = await userConfigApi.confirmEmailChange({
        new_email: ecNewEmail.trim(),
        code: ecCode.trim(),
      });
      if (resp.changed) {
        toast.success(t("emailChangedOk"));
        // 邮箱修改成功 + 所有 token 已撤销,跳转登录页
        setTimeout(() => {
          router.push("/login");
        }, 1500);
      } else {
        // 验证码错误 / 已注册 / 已过期
        let translated = resp.message || t("emailChangeFailed");
        if (translated.includes("验证码错误")) translated = t("emailChangeWrongCode");
        else if (translated.includes("已被注册")) translated = t("emailChangeAlreadyRegistered");
        setEcState({ type: "err", msg: translated });
      }
    } catch (e) {
      setEcState({
        type: "err",
        msg: e instanceof Error ? e.message : t("emailChangeFailed"),
      });
    }
  }

  // 重置邮箱修改表单
  function resetEmailChangeForm() {
    setEmailChangeStep(1);
    setEcNewEmail("");
    setEcCurrentPassword("");
    setEcCode("");
    setEcState({ type: "idle" });
  }

  React.useEffect(() => {
    profileApi
      .get()
      .then((p) => {
        setProfile(p);
        setName(p.name ?? "");
      })
      .catch((e) => {
        // 401 由 api.ts 自动跳转登录,无需重复提示;其他错误显式告知用户
        const status = (e as { status?: number })?.status;
        if (status !== 401) {
          const msg = e instanceof Error ? e.message : String(e);
          toast.error(`${tc("loadFailed")}: ${msg}`);
        }
      })
      .finally(() => setLoading(false));
    // TOTP 状态由 /api/user/totp/status 独立获取(ProfileRead 不含 totp_enabled,
    // 旧代码读 p.totp_enabled 永远 undefined → 已启用用户开关仍显示"未启用")
    authApi
      .totpStatus()
      .then((s) => setTwoFAEnabled(Boolean(s.enabled)))
      .catch(() => {});
  }, [tc]);

  async function saveProfile() {
    setProfileState({ type: "saving", msg: tc("saving") });
    try {
      const p = await profileApi.update({ name: name.trim() });
      setProfile(p);
      setProfileState({ type: "ok", msg: t("profileUpdated") });
    } catch (e) {
      setProfileState({
        type: "err",
        msg: e instanceof Error ? e.message : t("saveFailed"),
      });
    }
  }

  async function savePassword() {
    if (newPwd.length < 8) {
      setPwdState({ type: "err", msg: t("passwordTooShort") });
      return;
    }
    if (newPwd !== confirmPwd) {
      setPwdState({ type: "err", msg: t("passwordMismatch") });
      return;
    }
    setPwdState({ type: "saving", msg: tc("saving") });
    try {
      await profileApi.changePassword({
        current_password: currentPwd,
        new_password: newPwd,
      });
      setCurrentPwd("");
      setNewPwd("");
      setConfirmPwd("");
      setPwdState({ type: "ok", msg: t("passwordUpdated") });
    } catch (e) {
      setPwdState({
        type: "err",
        msg: e instanceof Error ? e.message : t("saveFailed"),
      });
    }
  }

  /** 读取文件为 base64 data URL。 */
  function readFileAsDataURL(file: File): Promise<string> {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        const result = reader.result;
        if (typeof result === "string") resolve(result);
        else reject(new Error("readAsDataURL returned non-string"));
      };
      reader.onerror = () => reject(reader.error ?? new Error("FileReader error"));
      reader.readAsDataURL(file);
    });
  }

  /** 头像选择 → 校验 → base64 → PATCH /api/v1/auth/me。 */
  async function handleAvatarChange(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    // 重置 input.value 允许重复选择同一文件
    e.target.value = "";
    if (!file) return;

    if (!AVATAR_ALLOWED_TYPES.includes(file.type)) {
      toast.error(t("avatarInvalidType"));
      return;
    }
    if (file.size > AVATAR_MAX_BYTES) {
      toast.error(t("avatarTooLarge"));
      return;
    }

    setAvatarUploading(true);
    try {
      const dataUrl = await readFileAsDataURL(file);
      const updated = await profileApi.updateAvatar({
        avatar_data_url: dataUrl,
      });
      // 优先用接口返回的最新 profile,回退到本地拼接,确保立即更新显示
      setProfile((prev) =>
        prev
          ? { ...prev, ...updated, avatar_url: updated.avatar_url ?? dataUrl }
          : prev,
      );
      toast.success(t("avatarUpdated"));
    } catch (err) {
      const msg = err instanceof Error ? err.message : t("avatarUploadFailed");
      toast.error(`${t("avatarUploadFailed")}: ${msg}`);
    } finally {
      setAvatarUploading(false);
    }
  }

  /** 开启 2FA 开关:调 /api/user/totp/setup 拿 secret + 后端二维码,展示等用户扫码验证。 */
  async function handleEnable2FA() {
    setTwoFALoading(true);
    try {
      const setup = await authApi.totpSetup();
      setTwoFASetup(setup);
      setTwoFACode("");
    } catch (err) {
      // 失败仅提示,绝不渲染假二维码(mock secret 会导致用户扫码后永远无法验证)
      toast.error(
        `${t("twoFAEnableFailed")}: ${err instanceof Error ? err.message : ""}`.trimEnd(),
      );
    } finally {
      setTwoFALoading(false);
    }
  }

  /** 关闭 2FA 开关:若已启用,弹出 6 位码输入;取消则恢复开关。 */
  function handleSwitch2FA(checked: boolean) {
    if (checked) {
      // 从 OFF → ON:发起启用流程
      void handleEnable2FA();
    } else {
      // 从 ON → OFF
      if (twoFASetup && !twoFAEnabled) {
        // 仅处于 setup 阶段(未 verify):直接取消,清空 setup
        setTwoFASetup(null);
        setTwoFACode("");
      } else if (twoFAEnabled) {
        // 已真正启用:不立即翻转,先打开关闭面板收集 6 位码
        setTwoFADisableOpen(true);
      }
    }
  }

  /** 提交 6 位动态码完成 2FA 启用(后端 /api/user/totp/confirm)。 */
  async function handleVerify2FA() {
    const code = twoFACode.trim();
    if (!/^\d{6}$/.test(code)) {
      toast.error(t("twoFACodeInvalid"));
      return;
    }
    setTwoFALoading(true);
    try {
      await authApi.totpConfirm({ code });
      setTwoFAEnabled(true);
      setTwoFASetup(null);
      setTwoFACode("");
      setProfile((prev) =>
        prev ? { ...prev, totp_enabled: true } : prev,
      );
      toast.success(t("twoFAVerified"));
    } catch (err) {
      toast.error(
        `${t("twoFAVerifyFailed")}: ${err instanceof Error ? err.message : ""}`.trimEnd(),
      );
    } finally {
      setTwoFALoading(false);
    }
  }

  /** 提交当前密码 + 6 位动态码关闭 2FA(后端 /api/user/totp/disable 强制校验密码)。 */
  async function handleDisable2FA() {
    const code = twoFADisableCode.trim();
    if (!twoFADisablePwd) {
      toast.error(t("twoFAPwdRequired"));
      return;
    }
    if (!/^\d{6}$/.test(code)) {
      toast.error(t("twoFACodeInvalid"));
      return;
    }
    setTwoFALoading(true);
    try {
      await authApi.totpDisable({ current_password: twoFADisablePwd, code });
      setTwoFAEnabled(false);
      setTwoFADisableOpen(false);
      setTwoFADisableCode("");
      setTwoFADisablePwd("");
      setProfile((prev) =>
        prev ? { ...prev, totp_enabled: false } : prev,
      );
      toast.success(t("twoFADisabledOk"));
    } catch (err) {
      toast.error(
        `${t("twoFADisableFailed")}: ${err instanceof Error ? err.message : ""}`.trimEnd(),
      );
    } finally {
      setTwoFALoading(false);
    }
  }

  if (loading) {
    return (
      <PageShell title={t("title")} description={t("description")} icon={<UserCircle className="h-5 w-5" />}>
        <div className="flex min-h-[320px] items-center justify-center">
          <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
        </div>
      </PageShell>
    );
  }

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<UserCircle className="h-5 w-5" />}
    >
      {/* 基本信息 */}
      <Section
        title={t("basicInfo")}
        subtitle={`${t("email")} / ${t("role")} / ${t("tenant")}`}
        icon={<UserCircle className="h-4 w-4" />}
        contentClassName="space-y-4"
      >
        {/* 头像 */}
        <div className="flex items-center gap-4">
          <button
            type="button"
            onClick={() => avatarInputRef.current?.click()}
            disabled={avatarUploading}
            aria-label={t("avatarUpload")}
            className="group relative flex h-16 w-16 shrink-0 items-center justify-center overflow-hidden rounded-full border border-border bg-secondary transition-colors hover:border-primary disabled:cursor-not-allowed disabled:opacity-60"
          >
            {profile?.avatar_url ? (
              // eslint-disable-next-line @next/next/no-img-element
              <img
                src={profile.avatar_url}
                alt={t("avatar")}
                className="h-full w-full object-cover"
              />
            ) : (
              <span className="text-xl font-semibold uppercase text-secondary-foreground">
                {(profile?.email ?? "?").charAt(0)}
              </span>
            )}
            <span className="pointer-events-none absolute inset-0 flex items-center justify-center bg-black/40 opacity-0 transition-opacity group-hover:opacity-100">
              {avatarUploading ? (
                <Loader2 className="h-4 w-4 animate-spin text-white" />
              ) : (
                <Camera className="h-4 w-4 text-white" />
              )}
            </span>
          </button>
          <input
            ref={avatarInputRef}
            type="file"
            accept={AVATAR_ALLOWED_TYPES.join(",")}
            onChange={handleAvatarChange}
            className="hidden"
          />
          <div className="grid gap-0.5">
            <Label className="text-xs">{t("avatar")}</Label>
            <p className="text-[11px] text-muted-foreground">
              {t("avatarUpload")} · PNG / JPG / WebP · ≤ 1MB
            </p>
          </div>
        </div>

        {/* 显示名(可编辑) */}
        <div className="grid gap-1.5 sm:max-w-md">
          <Label className="text-xs">{t("displayName")}</Label>
          <Input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder={profile?.email ?? ""}
            maxLength={128}
          />
          <div className="flex items-center gap-3">
            <Button onClick={saveProfile} disabled={profileState.type === "saving"}>
              {profileState.type === "saving" ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Save className="h-4 w-4" />
              )}
              {t("updateProfile")}
            </Button>
            <StatusLine state={profileState} />
          </div>
        </div>

        {/* 只读信息 */}
        <div className="grid grid-cols-1 gap-3 lg:grid-cols-3">
          <div className="grid min-w-0 gap-1">
            <Label className="text-xs text-muted-foreground">{t("email")}</Label>
            <div className="flex min-w-0 items-center gap-2 text-sm">
              <Mail className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
              <span className="truncate font-medium text-foreground">{profile?.email}</span>
            </div>
          </div>
          <div className="grid gap-1">
            <Label className="text-xs text-muted-foreground">{t("role")}</Label>
            <div className="flex items-center gap-2 text-sm">
              <ShieldCheck className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
              <Badge variant="outline" className="font-mono text-[11px]">
                {profile?.role ?? "—"}
              </Badge>
            </div>
          </div>
          <div className="grid min-w-0 gap-1">
            <Label className="text-xs text-muted-foreground">{t("tenant")}</Label>
            <div className="flex min-w-0 items-center gap-2 text-sm">
              <Building2 className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
              <span className="truncate font-medium text-foreground">
                {profile?.tenant_name || profile?.tenant_id || "—"}
              </span>
            </div>
          </div>
        </div>
      </Section>

      {/* 修改密码 */}
      <Section
        title={t("changePassword")}
        subtitle={`${t("newPassword")} ≥ 8`}
        icon={<KeyRound className="h-4 w-4" />}
        contentClassName="space-y-4"
      >
        <div className="grid gap-3 sm:max-w-md">
          <div className="grid gap-1.5">
            <Label className="text-xs">{t("currentPassword")}</Label>
            <Input
              type="password"
              value={currentPwd}
              onChange={(e) => setCurrentPwd(e.target.value)}
              autoComplete="current-password"
            />
          </div>
          <div className="grid gap-1.5">
            <Label className="text-xs">{t("newPassword")}</Label>
            <Input
              type="password"
              value={newPwd}
              onChange={(e) => setNewPwd(e.target.value)}
              autoComplete="new-password"
            />
          </div>
          <div className="grid gap-1.5">
            <Label className="text-xs">{t("confirmPassword")}</Label>
            <Input
              type="password"
              value={confirmPwd}
              onChange={(e) => setConfirmPwd(e.target.value)}
              autoComplete="new-password"
            />
          </div>
          <div className="flex items-center gap-3">
            <Button
              onClick={savePassword}
              disabled={
                pwdState.type === "saving" ||
                !currentPwd ||
                !newPwd ||
                !confirmPwd
              }
            >
              {pwdState.type === "saving" ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Save className="h-4 w-4" />
              )}
              {t("updatePassword")}
            </Button>
            <StatusLine state={pwdState} />
          </div>
        </div>
      </Section>

      {/* solo-003 S-3:修改邮箱(OWASP 双通知流程) */}
      <Section
        title={t("changeEmail")}
        subtitle={t("changeEmailDesc")}
        icon={<Mail className="h-4 w-4" />}
        contentClassName="space-y-4"
      >
        {/* 当前邮箱(只读) */}
        <div className="grid gap-1.5 sm:max-w-md">
          <Label className="text-xs">{t("currentEmail")}</Label>
          <Input value={profile?.email ?? ""} disabled />
        </div>

        {emailChangeStep === 1 ? (
          <>
            {/* 第一步:验证身份 + 发起修改 */}
            <div className="rounded-md border border-primary/30 bg-primary/5 px-3 py-2 text-[11px] text-primary">
              {t("emailChangeStep1")}
            </div>
            <div className="grid gap-3 sm:max-w-md">
              <div className="grid gap-1.5">
                <Label className="text-xs">{t("newEmail")}</Label>
                <Input
                  type="email"
                  placeholder="new@example.com"
                  value={ecNewEmail}
                  onChange={(e) => setEcNewEmail(e.target.value)}
                  autoComplete="email"
                />
              </div>
              <div className="grid gap-1.5">
                <Label className="text-xs">{t("currentPassword")}</Label>
                <Input
                  type="password"
                  placeholder="••••••••"
                  value={ecCurrentPassword}
                  onChange={(e) => setEcCurrentPassword(e.target.value)}
                  autoComplete="current-password"
                />
              </div>
              <div className="flex items-center gap-3">
                <Button
                  onClick={requestEmailChange}
                  disabled={
                    ecState.type === "saving" ||
                    !ecNewEmail.trim() ||
                    !ecCurrentPassword
                  }
                >
                  {ecState.type === "saving" ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    <Mail className="h-4 w-4" />
                  )}
                  {t("sendCode")}
                </Button>
                <StatusLine state={ecState} />
              </div>
            </div>
            <p className="text-[11px] leading-relaxed text-muted-foreground">
              {t("emailChangeOldEmailNotice")}
            </p>
          </>
        ) : (
          <>
            {/* 第二步:输入验证码确认 */}
            <div className="rounded-md border border-success/30 bg-success/5 px-3 py-2 text-[11px] text-success">
              {t("emailChangeStep2")} — {ecNewEmail}
            </div>
            <div className="grid gap-3 sm:max-w-md">
              <div className="grid gap-1.5">
                <Label className="text-xs">{t("emailCode")}</Label>
                <Input
                  inputMode="numeric"
                  pattern="[0-9]*"
                  maxLength={6}
                  placeholder={t("emailCodePlaceholder")}
                  value={ecCode}
                  onChange={(e) => setEcCode(e.target.value.replace(/\D/g, ""))}
                />
              </div>
              <div className="flex flex-wrap items-center gap-3">
                <Button
                  onClick={confirmEmailChange}
                  disabled={
                    ecState.type === "saving" || !ecCode.trim()
                  }
                >
                  {ecState.type === "saving" ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    <CheckCircle2 className="h-4 w-4" />
                  )}
                  {t("confirmChangeEmail")}
                </Button>
                <Button
                  variant="outline"
                  onClick={requestEmailChange}
                  disabled={
                    ecState.type === "saving" || ecCountdown > 0
                  }
                >
                  {ecCountdown > 0
                    ? t("sendCodeCountdown", { sec: ecCountdown })
                    : t("resendCode")}
                </Button>
                <Button
                  variant="ghost"
                  onClick={resetEmailChangeForm}
                  disabled={ecState.type === "saving"}
                >
                  {t("cancelChangeEmail")}
                </Button>
                <StatusLine state={ecState} />
              </div>
            </div>
          </>
        )}
      </Section>

      {/* 安全设置 / 2FA */}
      <Section
        title={t("securitySettings")}
        subtitle={t("securitySettingsDesc")}
        icon={<ShieldCheck className="h-4 w-4" />}
        contentClassName="space-y-4"
      >
        {/* 开关行 */}
        <div className="flex items-center justify-between gap-4">
          <div className="grid gap-0.5">
            <Label className="text-xs">{t("twoFA")}</Label>
            <p className="text-[11px] text-muted-foreground">{t("twoFADesc")}</p>
          </div>
          <div className="flex items-center gap-3">
            {twoFALoading && <Loader2 className="h-3.5 w-3.5 animate-spin text-muted-foreground" />}
            <Badge
              variant={twoFAEnabled ? "default" : "outline"}
              className="font-mono text-[11px]"
            >
              {twoFAEnabled ? t("twoFAEnabled") : t("twoFADisabled")}
            </Badge>
            <Switch
              checked={twoFAEnabled || !!twoFASetup}
              onCheckedChange={handleSwitch2FA}
              disabled={twoFALoading}
              aria-label={t("twoFA")}
            />
          </div>
        </div>

        {/* 启用流程:二维码 + 6 位码输入 */}
        {twoFASetup && !twoFAEnabled && (
          <div className="grid gap-3 rounded-md border border-border bg-muted/30 p-4 sm:max-w-md">
            <div className="flex items-center gap-2 text-xs font-medium">
              <QrCode className="h-3.5 w-3.5 text-primary" />
              {t("twoFAScanQR")}
            </div>
            <div className="flex justify-center">
              {/* 后端 /totp/setup 直接返回二维码 data URL,不经第三方服务(避免 secret 泄露) */}
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img
                src={twoFASetup.qr_url}
                alt="2FA QR"
                width={200}
                height={200}
                className="rounded border border-border bg-white"
              />
            </div>
            <div className="grid gap-1">
              <Label className="text-[11px] text-muted-foreground">
                {t("twoFAOrManual")}
              </Label>
              <code className="break-all rounded bg-background px-2 py-1 font-mono text-[11px]">
                {twoFASetup.secret}
              </code>
            </div>
            <div className="grid gap-1.5">
              <Label className="text-xs">{t("twoFAEnterCode")}</Label>
              <Input
                value={twoFACode}
                onChange={(e) =>
                  setTwoFACode(e.target.value.replace(/\D/g, "").slice(0, 6))
                }
                placeholder={t("twoFACodePlaceholder")}
                inputMode="numeric"
                maxLength={6}
                className="font-mono tracking-widest"
              />
            </div>
            <div className="flex items-center gap-2">
              <Button
                onClick={handleVerify2FA}
                disabled={twoFALoading || twoFACode.length !== 6}
              >
                {twoFALoading ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <ShieldCheck className="h-4 w-4" />
                )}
                {t("twoFAVerify")}
              </Button>
              <Button
                variant="ghost"
                onClick={() => {
                  setTwoFASetup(null);
                  setTwoFACode("");
                }}
                disabled={twoFALoading}
              >
                {tc("cancel")}
              </Button>
            </div>
          </div>
        )}

        {/* 关闭流程:当前密码 + 6 位码输入 */}
        {twoFADisableOpen && twoFAEnabled && (
          <div className="grid gap-3 rounded-md border border-border bg-muted/30 p-4 sm:max-w-md">
            <div className="flex items-center gap-2 text-xs font-medium">
              <KeyRound className="h-3.5 w-3.5 text-primary" />
              {t("twoFADisable")}
            </div>
            <div className="grid gap-1.5">
              <Label className="text-xs">{t("twoFACurrentPassword")}</Label>
              <Input
                type="password"
                autoComplete="current-password"
                value={twoFADisablePwd}
                onChange={(e) => setTwoFADisablePwd(e.target.value)}
                placeholder={t("twoFACurrentPasswordPlaceholder")}
              />
            </div>
            <div className="grid gap-1.5">
              <Label className="text-xs">{t("twoFAEnterCode")}</Label>
              <Input
                value={twoFADisableCode}
                onChange={(e) =>
                  setTwoFADisableCode(e.target.value.replace(/\D/g, "").slice(0, 6))
                }
                placeholder={t("twoFACodePlaceholder")}
                inputMode="numeric"
                maxLength={6}
                className="font-mono tracking-widest"
              />
            </div>
            <div className="flex items-center gap-2">
              <Button
                variant="destructive"
                onClick={handleDisable2FA}
                disabled={
                  twoFALoading || twoFADisableCode.length !== 6 || !twoFADisablePwd
                }
              >
                {twoFALoading ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <ShieldCheck className="h-4 w-4" />
                )}
                {t("twoFADisable")}
              </Button>
              <Button
                variant="ghost"
                onClick={() => {
                  setTwoFADisableOpen(false);
                  setTwoFADisableCode("");
                  setTwoFADisablePwd("");
                }}
                disabled={twoFALoading}
              >
                {tc("cancel")}
              </Button>
            </div>
          </div>
        )}
      </Section>
    </PageShell>
  );
}
