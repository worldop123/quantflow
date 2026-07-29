"use client";

import { useEffect, useState } from "react";
import { Activity } from "lucide-react";
import { useTranslations } from "next-intl";

import { Sidebar } from "@/components/dashboard/sidebar";
import { Topbar } from "@/components/dashboard/topbar";
import { BottomNav } from "@/components/dashboard/bottom-nav";
import { Toaster } from "@/components/ui/toast";
import { getCurrentUser, isAuthenticated, requireAuth } from "@/lib/auth";
import { initTheme } from "@/lib/themes";
import { registerBuiltinUIPlugins } from "@/lib/register-ui-plugins";
import { getWSClient, WS_URL } from "@/lib/ws";
import type { User } from "@/lib/api";

export default function DashboardLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  const t = useTranslations("dashboardLayout");
  const [user, setUser] = useState<User | null>(null);
  const [loading, setLoading] = useState(true);
  const [mobileOpen, setMobileOpen] = useState(false);

  useEffect(() => {
    // 初始化主题注册表并应用已持久化的主题(无闪烁;首屏由内联脚本兜底)
    initTheme();
    // SD-4:注册内置 UI 组件插件(供 <PluginSlot> 渲染)
    registerBuiltinUIPlugins();

    // 路由守卫:未登录跳 /login
    if (!requireAuth()) return;

    let cancelled = false;
    (async () => {
      const u = await getCurrentUser();
      if (!cancelled) {
        if (!u) {
          // getCurrentUser() 返回 null 有两种情况:
          //  1. 401 鉴权失败:request() 已执行 clearTokens() + redirectToLogin(),
          //     此时 localStorage token 已被清除,跳转已触发,无需再 logout()。
          //  2. 瞬时网络/代理错误(500/abort/超时):token 仍在 localStorage,
          //     此时调 logout() 会误清会话并触发级联跳转——尤其在快速页面切换 /
          //     Next.js dev 代理过载时,误登出会导致后续所有页面鉴权失败。
          //     修复:token 仍在时判定为瞬时错误,保留会话,降级渲染(无 user)
          //     而非登出;用户刷新即可重试。
          if (isAuthenticated()) {
            // token 仍在 → 瞬时错误,不登出,降级渲染(无 user 顶栏占位)
            setLoading(false);
            return;
          }
          // token 已被 401 处理器清除,跳转已触发,无需重复 logout
          return;
        }
        setUser(u);
        setLoading(false);
        // QF-P0-1:用户已登录,自动建立 WebSocket 连接(行情/持仓/订单实时推送)。
        // WS 失败会自动降级为静态刷新(ws.ts 指数退避重连,不影响页面渲染)。
        try {
          const ws = getWSClient();
          if (ws.getStatus() === "idle") {
            ws.connect(WS_URL);
          }
        } catch {
          // WS 连接失败不阻断页面加载,后续会自动重连
        }
      }
    })();

    // 卸载时不主动断开 WS(单例,其他页面可能仍在使用);
    // ws.ts 内部管理重连,token 失效时会自动跳转登录。
    return () => {
      cancelled = true;
    };
  }, []);

  if (loading) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-background">
        <div className="flex flex-col items-center gap-3">
          <div className="relative flex h-10 w-10 items-center justify-center rounded-lg bg-gradient-to-br from-primary to-primary/60">
            <Activity className="h-5 w-5 text-primary-foreground" strokeWidth={2.5} />
            <span className="absolute inset-0 animate-ping rounded-lg bg-primary/20" />
          </div>
          <p className="text-sm text-muted-foreground">{t("loadingConsole")}</p>
        </div>
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-background">
      {/* 桌面侧边栏 */}
      <aside className="fixed inset-y-0 left-0 z-40 hidden w-60 border-r border-border lg:block">
        <Sidebar
          isAdmin={!!user?.is_system_admin}
          userRole={user?.role}
        />
      </aside>

      {/* 移动端抽屉 */}
      {mobileOpen && (
        <div className="fixed inset-0 z-50 lg:hidden">
          <div
            className="absolute inset-0 bg-black/60 backdrop-blur-sm"
            onClick={() => setMobileOpen(false)}
          />
          <div className="absolute inset-y-0 left-0 w-64 border-r border-border shadow-xl animate-in slide-in-from-left duration-200">
            <Sidebar
              isAdmin={!!user?.is_system_admin}
              userRole={user?.role}
              onNavigate={() => setMobileOpen(false)}
            />
          </div>
        </div>
      )}

      {/* 主内容区 */}
      <div className="lg:pl-60">
        <Topbar user={user} onMenuClick={() => setMobileOpen(true)} />
        <main className="mx-auto w-full max-w-[1600px] px-3 py-4 sm:p-4 md:p-6">{children}</main>
      </div>

      {/* 移动端底部导航(仅移动端显示,桌面端 lg:hidden) */}
      <BottomNav />

      {/* 全局 Toast(命令式 toast.success/error/info 渲染容器) */}
      <Toaster />
    </div>
  );
}