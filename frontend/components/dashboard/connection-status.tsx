"use client";

/**
 * 系统连接状态指示器(2026-07-25 重构)。
 *
 * 修复用户反馈"右上角持续显示已断开"问题:
 * 1. 旧实现仅追踪 WebSocket 单一连接状态,WS 在重连/页面切换期间会短暂显示"已断开",
 *    给用户造成"系统断开"的误判。
 * 2. 新实现分别追踪两个关键服务:
 *    - API 服务(HTTP):定时轮询 /health 端点(30s 一次,失败 3 次才标记断开)
 *    - 实时推送(WebSocket):复用 WSClient 单例状态
 * 3. 状态判定:
 *    - 两者均正常 → 绿色"已连接"
 *    - API 正常 + WS 未就绪 → 黄色"实时断开"(明确标识是实时推送服务)
 *    - API 断开 → 红色"API 断开"
 *    - 两者均断开 → 红色"已断开"
 * 4. 鼠标悬停显示 Tooltip,分别列出两个服务的状态,明确标识断开的具体服务类型。
 */

import { useEffect, useRef, useState } from "react";
import { useTranslations } from "next-intl";

import { getWSClient, type WSStatus } from "@/lib/ws";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/components/ui/tooltip";

/** HTTP API 健康状态。 */
type ApiHealth = "ok" | "down" | "checking";

/** 健康检查轮询间隔(ms)。30s 足够及时,又不至于频繁打 /health。 */
const HEALTH_POLL_INTERVAL_MS = 30_000;
/** 连续失败多少次才标记 API 断开(避免单次网络抖动误报)。 */
const HEALTH_FAIL_THRESHOLD = 3;
/** 单次健康检查超时(ms)。 */
const HEALTH_TIMEOUT_MS = 5_000;

interface CombinedStatusConfig {
  /** i18n 键名(对应 connectionStatus 命名空间下的子键)。 */
  labelKey: "live" | "connecting" | "apiDown" | "realtimeDown" | "disconnected" | "offline";
  dotClass: string;
  textClass: string;
  pulse: boolean;
}

/** 根据 API + WS 综合状态推导显示配置。
 *
 * 2026-07-26 UX 修复:用户反馈"页眉持续显示实时断开",排查发现旧逻辑把
 * WS 的 `connecting` / `reconnecting` / `idle` 三种"非 open 状态"全部归为
 * `realtimeDown`(实时断开),但 `connecting`/`reconnecting` 实际是"正在连接",
 * 重连成功就会变成 `open`。把"正在连接"显示为"实时断开"会让用户误以为系统断开。
 *
 * 现细分:
 * - `open` → "已连接"(绿色)
 * - `connecting` / `reconnecting` → "连接中"(黄色 + pulse,表明正在重连)
 * - `idle`(初始未启动,登录前) → "连接中"(同样显示 pulse,等价于正在初始化)
 * - `closed` / `error`(真正断开/失败) → "实时断开"(黄色,无 pulse)
 */
function configFor(api: ApiHealth, ws: WSStatus): CombinedStatusConfig {
  // API 断开:红色(最严重,后端不可用)
  if (api === "down") {
    // WS 也未就绪 → 完全断开
    const wsReady = ws === "open";
    if (!wsReady && ws !== "connecting" && ws !== "reconnecting") {
      return {
        labelKey: "disconnected",
        dotClass: "bg-danger",
        textClass: "text-danger",
        pulse: false,
      };
    }
    return {
      labelKey: "apiDown",
      dotClass: "bg-danger",
      textClass: "text-danger",
      pulse: false,
    };
  }

  // API 正常,检查 WS
  if (ws === "open") {
    return {
      labelKey: "live",
      dotClass: "bg-success",
      textClass: "text-success",
      pulse: true,
    };
  }

  // API 正常 + WS 正在连接/重连/初始 idle → 显示"连接中"(不误报为断开)
  if (ws === "connecting" || ws === "reconnecting" || ws === "idle") {
    return {
      labelKey: "connecting",
      dotClass: "bg-warning",
      textClass: "text-warning",
      pulse: true,
    };
  }

  // WS closed/error,但 API 正常 → 真正的实时推送断开(非致命)
  return {
    labelKey: "realtimeDown",
    dotClass: "bg-warning",
    textClass: "text-warning",
    pulse: false,
  };
}

/** WS 状态 → 本地化标签(Tooltip 用)。 */
function wsStatusLabel(ws: WSStatus, t: ReturnType<typeof useTranslations>): string {
  switch (ws) {
    case "open":
      return t("wsLive");
    case "connecting":
      return t("wsConnecting");
    case "reconnecting":
      return t("wsReconnecting");
    case "error":
      return t("wsError");
    case "closed":
      return t("wsClosed");
    case "idle":
    default:
      return t("wsIdle");
  }
}

/** API 状态 → 本地化标签(Tooltip 用)。 */
function apiStatusLabel(api: ApiHealth, t: ReturnType<typeof useTranslations>): string {
  switch (api) {
    case "ok":
      return t("apiOk");
    case "down":
      return t("apiDownLabel");
    case "checking":
    default:
      return t("apiChecking");
  }
}

export function ConnectionStatus() {
  const t = useTranslations("connectionStatus");
  const [wsStatus, setWsStatus] = useState<WSStatus>("idle");
  const [apiHealth, setApiHealth] = useState<ApiHealth>("checking");
  // 使用 ref 跟踪连续失败次数(避免闭包陈旧值)
  const failCountRef = useRef(0);

  // 订阅 WS 状态变化
  useEffect(() => {
    const unsub = getWSClient().onStatus(setWsStatus);
    return unsub;
  }, []);

  // 定时轮询 /health(API 健康检查)
  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | null = null;

    async function checkHealth() {
      try {
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), HEALTH_TIMEOUT_MS);
        const resp = await fetch("/health", {
          method: "GET",
          signal: controller.signal,
          // 不带凭证,/health 是公开端点
          cache: "no-store",
        });
        clearTimeout(timeout);
        if (cancelled) return;
        if (resp.ok) {
          failCountRef.current = 0;
          setApiHealth("ok");
        } else {
          failCountRef.current += 1;
          if (failCountRef.current >= HEALTH_FAIL_THRESHOLD) {
            setApiHealth("down");
          }
        }
      } catch {
        if (cancelled) return;
        failCountRef.current += 1;
        if (failCountRef.current >= HEALTH_FAIL_THRESHOLD) {
          setApiHealth("down");
        }
      } finally {
        if (!cancelled) {
          timer = setTimeout(checkHealth, HEALTH_POLL_INTERVAL_MS);
        }
      }
    }

    // 首次立即检查,之后定时轮询
    checkHealth();

    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, []);

  const cfg = configFor(apiHealth, wsStatus);

  return (
    <TooltipProvider delayDuration={200}>
      <Tooltip>
        <TooltipTrigger asChild>
          <button
            type="button"
            className="flex shrink-0 items-center gap-2 rounded-md border border-border bg-muted/30 px-2.5 py-1 transition-colors hover:bg-muted/60 focus:outline-none focus:ring-1 focus:ring-ring"
            aria-label={t(cfg.labelKey)}
          >
            <span className="relative flex h-2 w-2 shrink-0">
              {cfg.pulse && (
                <span
                  className={`absolute inline-flex h-full w-full animate-ping rounded-full opacity-60 ${cfg.dotClass}`}
                />
              )}
              <span
                className={`relative inline-flex h-2 w-2 shrink-0 rounded-full ${cfg.dotClass}`}
              />
            </span>
            <span className={`whitespace-nowrap text-xs font-medium ${cfg.textClass}`}>
              {t(cfg.labelKey)}
            </span>
          </button>
        </TooltipTrigger>
        <TooltipContent side="bottom" align="end" className="w-56 p-3">
          <div className="space-y-1.5 text-xs">
            <div className="flex items-center justify-between gap-2">
              <span className="text-muted-foreground">{t("apiService")}:</span>
              <span
                className={
                  apiHealth === "ok"
                    ? "font-medium text-success"
                    : apiHealth === "down"
                      ? "font-medium text-danger"
                      : "font-medium text-warning"
                }
              >
                {apiStatusLabel(apiHealth, t)}
              </span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-muted-foreground">{t("realtimeService")}:</span>
              <span
                className={
                  wsStatus === "open"
                    ? "font-medium text-success"
                    : wsStatus === "error" || wsStatus === "closed"
                      ? "font-medium text-warning"
                      : "font-medium text-muted-foreground"
                }
              >
                {wsStatusLabel(wsStatus, t)}
              </span>
            </div>
            <div className="border-t border-border pt-1.5 text-[11px] text-muted-foreground">
              {t("tooltipHint")}
            </div>
          </div>
        </TooltipContent>
      </Tooltip>
    </TooltipProvider>
  );
}
