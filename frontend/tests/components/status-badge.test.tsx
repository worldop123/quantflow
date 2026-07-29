/**
 * StatusBadge 组件测试模板(QF-P3-1)。
 *
 * 本模板演示"依赖 next-intl useTranslations 的组件如何测试":
 *  - useTranslations 在 jsdom 下无 NextIntlClientProvider 上下文会抛错;
 *  - 标准做法是用 NextIntlClientProvider 包裹,传入测试用 messages;
 *  - 这样可同时验证 i18n key 是否真的存在于 messages 中(顺便检测缺失键)。
 *
 * 模式复用:任何使用 useTranslations 的组件,复制本文件 → 改 import + messages 即可。
 *
 * 备注:status-badge.tsx 顶部的 "use client" 在 vitest 中无害(被当作字符串字面量忽略);
 * framer-motion 不参与本组件渲染,无需特殊处理。
 */
import { describe, it, expect } from "vitest";
import { render, screen } from "@testing-library/react";
import { NextIntlClientProvider } from "next-intl";

import { StatusBadge, type TraderStatus } from "@/components/dashboard/status-badge";

// 测试用 messages:与 messages/zh.json 的 statusBadge 命名空间对齐
// (key 必须覆盖组件可能调用的所有 t(...) 否则渲染出键名而非文案)
const MESSAGES = {
  statusBadge: {
    running: "运行中",
    starting: "启动中",
    paused: "已暂停",
    stopped: "已停止",
    warning: "警告",
    error: "错误",
  },
} as const;

/** 包裹 next-intl Provider 的渲染助手,减少每个 it 的样板。 */
function renderWithIntl(ui: React.ReactElement) {
  return render(
    <NextIntlClientProvider locale="zh" messages={MESSAGES}>
      {ui}
    </NextIntlClientProvider>,
  );
}

describe("StatusBadge", () => {
  describe("6 种状态渲染", () => {
    const cases: Array<{ status: TraderStatus; label: string }> = [
      { status: "running", label: "运行中" },
      { status: "starting", label: "启动中" },
      { status: "paused", label: "已暂停" },
      { status: "stopped", label: "已停止" },
      { status: "warning", label: "警告" },
      { status: "error", label: "错误" },
    ];

    for (const { status, label } of cases) {
      it(`status="${status}" 渲染文案 "${label}"`, () => {
        renderWithIntl(<StatusBadge status={status} />);
        expect(screen.getByText(label)).toBeInTheDocument();
      });
    }
  });

  describe("状态点 className", () => {
    it("running 状态点使用 bg-success 类", () => {
      const { container } = renderWithIntl(<StatusBadge status="running" />);
      const dot = container.querySelector(".status-dot");
      expect(dot).not.toBeNull();
      expect(dot).toHaveClass("bg-success");
    });

    it("error 状态点使用 bg-danger 类", () => {
      const { container } = renderWithIntl(<StatusBadge status="error" />);
      const dot = container.querySelector(".status-dot");
      expect(dot).toHaveClass("bg-danger");
    });

    it("paused 状态点使用 bg-primary 类(信息蓝)", () => {
      const { container } = renderWithIntl(<StatusBadge status="paused" />);
      const dot = container.querySelector(".status-dot");
      expect(dot).toHaveClass("bg-primary");
    });
  });

  describe("Badge variant 映射", () => {
    it("running → success variant(border-success/30 bg-success/10 text-success)", () => {
      const { container } = renderWithIntl(<StatusBadge status="running" />);
      // Badge 是 div,variant 通过 className 表达
      const badge = container.firstChild as HTMLElement;
      expect(badge).toHaveClass("text-success");
    });

    it("error → danger variant(text-danger)", () => {
      const { container } = renderWithIntl(<StatusBadge status="error" />);
      const badge = container.firstChild as HTMLElement;
      expect(badge).toHaveClass("text-danger");
    });
  });

  describe("自定义 className 透传", () => {
    it("外部 className 合并到 Badge 根元素", () => {
      const { container } = renderWithIntl(
        <StatusBadge status="running" className="ml-2" />,
      );
      const badge = container.firstChild as HTMLElement;
      expect(badge).toHaveClass("ml-2");
      // 内置 gap-1.5 仍保留(不被覆盖)
      expect(badge).toHaveClass("gap-1.5");
    });
  });

  describe("未知状态防御性回退", () => {
    it("未定义的 status 回退到 stopped 文案(STATUS_MAP ?? stopped)", () => {
      // 故意传一个不在 union 内的值(类型断言绕过),验证运行时回退
      renderWithIntl(
        <StatusBadge status={"unknown" as unknown as TraderStatus} />,
      );
      expect(screen.getByText("已停止")).toBeInTheDocument();
    });
  });
});
