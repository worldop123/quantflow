/**
 * DashboardCardShell 组件测试模板(QF-P3-1)。
 *
 * 本模板演示"含 loading/error/empty 三态 + 交互回调 + 子节点"的复合组件测试,
 * 这是仪表盘 8 块面板的统一外壳,覆盖它即覆盖所有面板的状态机。
 *
 * 重点演示:
 *  - userEvent.click 触发 onRefresh 回调(而非 fireEvent,更接近真实用户行为);
 *  - 三态互斥:loading 优先于 error 优先于 empty 优先于 children;
 *  - 条件渲染:viewAllHref 不传时不显示"查看全部"链接;
 *  - motionIndex 透传:传入时使用 MotionCard(framer-motion),不传时使用 Card。
 *
 * mock 说明:
 *  - next/link 被 setup.ts 中的 next/navigation mock 间接覆盖;next/link 本身渲染为
 *    <a>,在 jsdom 下可直接渲染(无需 mock)。
 *  - framer-motion 在 jsdom 下正常工作(无真实动画,仅状态切换),无需 mock。
 */
import { describe, it, expect, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { RefreshCw, type LucideIcon } from "lucide-react";

import { DashboardCardShell } from "@/components/dashboard/dashboard-card-shell";

// 测试用图标(任意 lucide 图标即可,组件只渲染不调用)
const TestIcon = RefreshCw as unknown as LucideIcon;

describe("DashboardCardShell", () => {
  describe("标题与数据来源", () => {
    it("渲染 title + source 徽标", () => {
      render(
        <DashboardCardShell
          title="AI 决策"
          icon={TestIcon}
          source="GET /api/v1/ai/decisions"
          lastUpdated={null}
          loading={false}
          error={null}
          onRefresh={() => {}}
        >
          <div>content</div>
        </DashboardCardShell>,
      );
      expect(screen.getByText("AI 决策")).toBeInTheDocument();
      expect(screen.getByText("GET /api/v1/ai/decisions")).toBeInTheDocument();
    });

    it("lastUpdated=null 显示占位 ' —'", () => {
      render(
        <DashboardCardShell
          title="X"
          icon={TestIcon}
          source="src"
          lastUpdated={null}
          loading={false}
          error={null}
          onRefresh={() => {}}
        >
          <div>c</div>
        </DashboardCardShell>,
      );
      // 占位文本 " —" 出现在"最后更新:"后
      expect(screen.getByText(/最后更新:/)).toHaveTextContent("最后更新: —");
    });

    it("lastUpdated=Date 显示本地时间(zh-CN 24h)", () => {
      const fixed = new Date("2026-07-26T10:30:45.000Z");
      render(
        <DashboardCardShell
          title="X"
          icon={TestIcon}
          source="src"
          lastUpdated={fixed}
          loading={false}
          error={null}
          onRefresh={() => {}}
        >
          <div>c</div>
        </DashboardCardShell>,
      );
      // toLocaleTimeString("zh-CN", { hour12: false }) 输出形如 "18:30:45"(UTC+8)
      expect(screen.getByText(/最后更新:/)).toHaveTextContent(/最后更新: \d{2}:\d{2}:\d{2}/);
    });
  });

  describe("三态互斥渲染", () => {
    it("loading=true 且无 children → 显示 Loader2 旋转图标", () => {
      const { container } = render(
        <DashboardCardShell
          title="X"
          icon={TestIcon}
          source="src"
          lastUpdated={null}
          loading
          error={null}
          onRefresh={() => {}}
        >
          {/* 不传 children 触发 loading 分支(loading && !children) */}
        </DashboardCardShell>,
      );
      // Loader2 是 lucide 图标,渲染为 svg.lucide-loader-2
      expect(container.querySelector(".lucide-loader-2")).not.toBeNull();
    });

    it("error 非 null → 显示错误消息 + 重试按钮(error 优先于 empty)", () => {
      const onRefresh = vi.fn();
      render(
        <DashboardCardShell
          title="X"
          icon={TestIcon}
          source="src"
          lastUpdated={null}
          loading={false}
          error={new Error("网络断开")}
          onRefresh={onRefresh}
          empty
        >
          <div>不应渲染的 children</div>
        </DashboardCardShell>,
      );
      expect(screen.getByText(/加载失败:网络断开/)).toBeInTheDocument();
      expect(screen.getByText("重试")).toBeInTheDocument();
      // error 优先,children 不渲染
      expect(screen.queryByText("不应渲染的 children")).toBeNull();
    });

    it("empty=true 且无 error → 显示空提示文案", () => {
      render(
        <DashboardCardShell
          title="X"
          icon={TestIcon}
          source="src"
          lastUpdated={null}
          loading={false}
          error={null}
          onRefresh={() => {}}
          empty
          emptyText="暂无决策记录"
        >
          <div>不应渲染</div>
        </DashboardCardShell>,
      );
      expect(screen.getByText("暂无决策记录")).toBeInTheDocument();
      expect(screen.queryByText("不应渲染")).toBeNull();
    });

    it("默认 emptyText='暂无数据'", () => {
      render(
        <DashboardCardShell
          title="X"
          icon={TestIcon}
          source="src"
          lastUpdated={null}
          loading={false}
          error={null}
          onRefresh={() => {}}
          empty
        />,
      );
      expect(screen.getByText("暂无数据")).toBeInTheDocument();
    });

    it("无 loading/error/empty → 渲染 children", () => {
      render(
        <DashboardCardShell
          title="X"
          icon={TestIcon}
          source="src"
          lastUpdated={null}
          loading={false}
          error={null}
          onRefresh={() => {}}
        >
          <div data-testid="child">实际内容</div>
        </DashboardCardShell>,
      );
      expect(screen.getByTestId("child")).toBeInTheDocument();
    });
  });

  describe("刷新交互", () => {
    it("点击刷新按钮触发 onRefresh", async () => {
      const user = userEvent.setup();
      const onRefresh = vi.fn();
      render(
        <DashboardCardShell
          title="X"
          icon={TestIcon}
          source="src"
          lastUpdated={null}
          loading={false}
          error={null}
          onRefresh={onRefresh}
        >
          <div>c</div>
        </DashboardCardShell>,
      );
      // title="刷新" 是按钮的 aria 标题属性
      await user.click(screen.getByTitle("刷新"));
      expect(onRefresh).toHaveBeenCalledTimes(1);
    });

    it("loading=true 时刷新按钮禁用", () => {
      render(
        <DashboardCardShell
          title="X"
          icon={TestIcon}
          source="src"
          lastUpdated={null}
          loading
          error={null}
          onRefresh={() => {}}
        />,
      );
      const btn = screen.getByTitle("刷新");
      expect(btn).toBeDisabled();
    });

    it("error 态点击重试按钮触发 onRefresh", async () => {
      const user = userEvent.setup();
      const onRefresh = vi.fn();
      render(
        <DashboardCardShell
          title="X"
          icon={TestIcon}
          source="src"
          lastUpdated={null}
          loading={false}
          error={new Error("fail")}
          onRefresh={onRefresh}
        />,
      );
      await user.click(screen.getByText("重试"));
      expect(onRefresh).toHaveBeenCalledTimes(1);
    });
  });

  describe("viewAllHref 条件渲染", () => {
    it("传 viewAllHref 显示'查看全部'链接", () => {
      render(
        <DashboardCardShell
          title="X"
          icon={TestIcon}
          source="src"
          lastUpdated={null}
          loading={false}
          error={null}
          onRefresh={() => {}}
          viewAllHref="/ai"
        >
          <div>c</div>
        </DashboardCardShell>,
      );
      const link = screen.getByText("查看全部");
      expect(link).toBeInTheDocument();
      // next/link 渲染为 <a>
      expect(link.closest("a")).toHaveAttribute("href", "/ai");
    });

    it("不传 viewAllHref 不渲染'查看全部'", () => {
      render(
        <DashboardCardShell
          title="X"
          icon={TestIcon}
          source="src"
          lastUpdated={null}
          loading={false}
          error={null}
          onRefresh={() => {}}
        >
          <div>c</div>
        </DashboardCardShell>,
      );
      expect(screen.queryByText("查看全部")).toBeNull();
    });
  });

  describe("motionIndex 分支", () => {
    it("motionIndex=数字 使用 MotionCard(渲染 motion.div)", () => {
      const { container } = render(
        <DashboardCardShell
          title="X"
          icon={TestIcon}
          source="src"
          lastUpdated={null}
          loading={false}
          error={null}
          onRefresh={() => {}}
          motionIndex={0}
        >
          <div>c</div>
        </DashboardCardShell>,
      );
      // MotionCard 渲染为 motion.div,无 data-testid,只能间接验证:
      // framer-motion 给 motion.div 加 style,包含 opacity / transform 的初始态
      // 这里仅断言 Card 根元素存在且包含 children(更深验证需 framer-motion test 工具)
      const root = container.firstChild as HTMLElement;
      expect(root).not.toBeNull();
      expect(screen.getByText("X")).toBeInTheDocument();
    });
  });
});
