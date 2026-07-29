import { Activity, ShieldCheck, Zap, LineChart } from "lucide-react";

/**
 * 认证布局(登录 / 注册页用,无侧边栏)。
 * 桌面端左右分栏:左侧品牌展示,右侧表单。
 *
 * QF-P2-2(2026-07-26)美化增强:
 *  - 左侧加第二层径向渐变光晕(主色到透明),与原网格背景叠加营造层次
 *  - 右侧表单区加 radial-gradient 微妙背景,让 Card 不浮在纯色上
 *  - 右侧表单容器加 animate-slide-up CSS 入场动画(所有 auth 页统一受益)
 */
export default function AuthLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <div className="flex min-h-screen bg-background">
      {/* 左侧品牌展示(桌面端) */}
      <div className="relative hidden w-1/2 flex-col justify-between overflow-hidden border-r border-border bg-card p-10 lg:flex">
        {/* 背景网格 + 光晕 */}
        <div
          className="pointer-events-none absolute inset-0 opacity-[0.12]"
          style={{
            backgroundImage:
              "linear-gradient(hsl(var(--border)) 1px, transparent 1px), linear-gradient(90deg, hsl(var(--border)) 1px, transparent 1px)",
            backgroundSize: "40px 40px",
          }}
        />
        {/* QF-P2-2:径向渐变叠加层(主色由中心向外渐隐) */}
        <div
          className="pointer-events-none absolute inset-0"
          style={{
            background:
              "radial-gradient(ellipse 80% 60% at 50% 40%, hsl(var(--primary) / 0.08), transparent 70%)",
          }}
        />
        <div className="pointer-events-none absolute -top-32 -right-24 h-96 w-96 rounded-full bg-primary/20 blur-[120px]" />
        <div className="pointer-events-none absolute bottom-0 -left-24 h-80 w-80 rounded-full bg-primary/10 blur-[120px]" />

        <div className="relative flex items-center gap-2.5">
          <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-gradient-to-br from-primary to-primary/60 shadow-sm">
            <Activity className="h-5 w-5 text-primary-foreground" strokeWidth={2.5} />
          </div>
          <div className="flex flex-col leading-none">
            <span className="text-base font-semibold tracking-tight">
              QuantFlow
            </span>
            <span className="text-[11px] font-medium uppercase tracking-wider text-muted-foreground">
              AI Trading
            </span>
          </div>
        </div>

        <div className="relative space-y-6">
          <h2 className="text-3xl font-semibold leading-tight tracking-tight">
            全自动 AI 驱动的
            <br />
            综合量化交易平台
          </h2>
          <p className="max-w-md text-sm leading-relaxed text-muted-foreground">
            一站式管理多交易所 AI 交易员、策略回测、实时风控与持仓监控,
            覆盖加密资产并预留股票 / 期权等多资产扩展。
          </p>
          <ul className="space-y-3">
            {[
              { icon: Zap, text: "毫秒级行情与下单,7×24 全自动运行" },
              { icon: LineChart, text: "可视化策略回测与收益分析" },
              { icon: ShieldCheck, text: "企业级风控与密钥安全管理" },
            ].map(({ icon: Icon, text }) => (
              <li key={text} className="flex items-center gap-3 text-sm">
                <span className="flex h-7 w-7 items-center justify-center rounded-md border border-border bg-background/60 text-primary">
                  <Icon className="h-3.5 w-3.5" />
                </span>
                <span className="text-muted-foreground">{text}</span>
              </li>
            ))}
          </ul>
        </div>

        <div className="relative text-xs text-muted-foreground/60">
          © 2026 QuantFlow · 仅供专业用户使用,交易有风险
        </div>
      </div>

      {/* 右侧表单区 */}
      <div
        className="relative flex flex-1 items-center justify-center p-6"
        style={{
          background:
            "radial-gradient(circle at 50% 30%, hsl(var(--primary) / 0.04), transparent 60%)",
        }}
      >
        {/* QF-P2-2:统一入场动画(所有 auth 页的 Card 都受益,无需逐页加 FadeIn) */}
        <div className="w-full max-w-sm animate-slide-up">{children}</div>
      </div>
    </div>
  );
}
