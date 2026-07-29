"use client";

/**
 * QF-P2-5(solo-018):注册验证码组件。
 *
 * 行为:
 * 1. 挂载时先调 /api/auth/captcha/config 拿开关 + 类型
 * 2. enabled=false 时组件返回 null(父组件也据此决定是否渲染)
 * 3. enabled=true 时调 /api/auth/captcha 拿 captcha_id + svg_base64 渲染
 * 4. 点刷新按钮重新拉取(captcha_id 变化,旧 id 作废)
 * 5. 用户输入答案,通过 onChange 回调把 {captcha_id, captcha_answer} 传给父组件
 *
 * 移动端响应式:
 * - SVG 容器固定高度 h-11(44px,可触达),宽度自适应
 * - 输入框 flex-1 占满剩余空间
 * - 整体 flex 布局,375px 视口无溢出
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { Loader2, RefreshCw } from "lucide-react";

import { authApi } from "@/lib/api";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { cn } from "@/lib/utils";

interface CaptchaWidgetProps {
  /** 父组件接收 captcha_id + answer 的回调(每次刷新或输入变化时触发)。 */
  onChange: (value: { captcha_id: string; captcha_answer: string }) => void;
  /** 父组件接收 captcha 是否启用的回调(enabled=false 时父组件不需校验)。 */
  onEnabledChange?: (enabled: boolean) => void;
  /** 是否在挂载时自动加载(默认 true;若父组件想控制加载时机可设 false)。 */
  autoload?: boolean;
}

interface CaptchaData {
  captcha_id: string;
  captcha_type: "arithmetic" | "image";
  svg_base64: string;
  enabled: boolean;
}

export function CaptchaWidget({
  onChange,
  onEnabledChange,
  autoload = true,
}: CaptchaWidgetProps) {
  const [enabled, setEnabled] = useState<boolean | null>(null);
  const [captchaType, setCaptchaType] = useState<"arithmetic" | "image">("arithmetic");
  const [captcha, setCaptcha] = useState<CaptchaData | null>(null);
  const [answer, setAnswer] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // 防止 onEnabledChange 重复触发(StrictMode 双调用)
  const lastEnabledRef = useRef<boolean | null>(null);

  const fetchCaptcha = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await authApi.getCaptcha();
      if (!data.enabled) {
        // captcha 被管理员关闭,组件隐藏
        setEnabled(false);
        onEnabledChange?.(false);
        return;
      }
      setCaptcha(data);
      setCaptchaType(data.captcha_type);
      setEnabled(true);
      // 答案清空,触发 onChange 让父组件知道新 captcha_id(但 answer 为空)
      setAnswer("");
      onChange({ captcha_id: data.captcha_id, captcha_answer: "" });
    } catch (err) {
      setError(err instanceof Error ? err.message : "验证码加载失败");
      setEnabled(false);
      onEnabledChange?.(false);
    } finally {
      setLoading(false);
    }
  }, [onChange, onEnabledChange]);

  // 首屏加载:先拿 config 决定是否渲染,再拿 captcha
  useEffect(() => {
    if (!autoload) return;
    let cancelled = false;
    (async () => {
      try {
        const cfg = await authApi.getCaptchaConfig();
        if (cancelled) return;
        setEnabled(cfg.enabled);
        setCaptchaType(cfg.captcha_type);
        if (lastEnabledRef.current !== cfg.enabled) {
          lastEnabledRef.current = cfg.enabled;
          onEnabledChange?.(cfg.enabled);
        }
        if (cfg.enabled) {
          await fetchCaptcha();
        }
      } catch {
        if (!cancelled) {
          // config 拿不到时降级隐藏(不阻断注册)
          setEnabled(false);
          onEnabledChange?.(false);
        }
      }
    })();
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [autoload]);

  // 答案变化时同步给父组件
  const handleAnswerChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const v = e.target.value;
    setAnswer(v);
    if (captcha) {
      onChange({ captcha_id: captcha.captcha_id, captcha_answer: v });
    }
  };

  // enabled=false / 还在加载 config:不渲染(父组件不需要校验)
  if (enabled === null) {
    // config 加载中:渲染占位(避免页面跳动)
    return (
      <div className="space-y-1.5">
        <Label>验证码</Label>
        <div className="flex h-11 items-center gap-2 text-xs text-muted-foreground">
          <Loader2 className="h-3.5 w-3.5 animate-spin" />
          验证码加载中
        </div>
      </div>
    );
  }
  if (enabled === false) {
    // captcha 关闭:不渲染
    return null;
  }

  const placeholder =
    captchaType === "arithmetic" ? "输入计算结果" : "输入图中字符(不区分大小写)";

  return (
    <div className="space-y-1.5">
      <Label htmlFor="captcha-answer">验证码</Label>
      <div className="flex items-stretch gap-2">
        {/* SVG 验证码图片:点击刷新 */}
        <button
          type="button"
          onClick={fetchCaptcha}
          disabled={loading}
          aria-label="点击刷新验证码"
          className={cn(
            "relative flex h-11 w-32 shrink-0 items-center justify-center overflow-hidden rounded-md border border-input bg-muted/30 transition-colors",
            "hover:border-primary/50 hover:bg-muted/50 focus:outline-none focus:ring-2 focus:ring-ring focus:ring-offset-1",
            "active:scale-[0.98]",
          )}
        >
          {loading ? (
            <Loader2 className="h-4 w-4 animate-spin text-muted-foreground" />
          ) : captcha?.svg_base64 ? (
            <img
              src={`data:image/svg+xml;base64,${captcha.svg_base64}`}
              alt="验证码"
              className="h-full w-full object-cover"
              draggable={false}
            />
          ) : (
            <span className="text-xs text-muted-foreground">点击加载</span>
          )}
        </button>
        {/* 输入框:flex-1 占满剩余空间 */}
        <Input
          id="captcha-answer"
          type="text"
          autoComplete="off"
          inputMode={captchaType === "arithmetic" ? "numeric" : "text"}
          placeholder={placeholder}
          value={answer}
          onChange={handleAnswerChange}
          className="h-11 flex-1"
          maxLength={captchaType === "arithmetic" ? 4 : 8}
        />
        {/* 显式刷新按钮(辅助,移动端可触达) */}
        <button
          type="button"
          onClick={fetchCaptcha}
          disabled={loading}
          aria-label="刷新验证码"
          className="flex h-11 w-11 shrink-0 items-center justify-center rounded-md border border-input bg-background text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus:outline-none focus:ring-2 focus:ring-ring focus:ring-offset-1"
        >
          <RefreshCw className={cn("h-4 w-4", loading && "animate-spin")} />
        </button>
      </div>
      {error && (
        <p className="text-xs text-danger">{error}</p>
      )}
      <p className="text-[11px] text-muted-foreground">
        {captchaType === "arithmetic" ? "算出结果并填入,点击图片可刷新" : "输入图中字符,不区分大小写"}
      </p>
    </div>
  );
}
