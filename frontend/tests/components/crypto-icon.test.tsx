/**
 * CryptoIcon 组件测试模板(QF-P3-1)。
 *
 * 选此组件作为入门模板的原因:
 *  - 纯展示组件,无 hooks / 无外部状态 / 无网络请求,jsdom 环境可直接渲染。
 *  - 含分支逻辑(内置图标 / 未知币种回退 / fallbackCircle 开关),可演示
 *    "结构断言 + 交互触发 + 边界条件"三类用例的标准写法。
 *  - 暴露导出函数 listSupportedCryptoIcons,可演示对工具函数的覆盖。
 *
 * 复用要点:新写组件测试时,复制本文件 → 改 import → 改断言即可。
 * 常用查询 API:
 *   - screen.getByRole("img", { name: "BTC" }) — 按 role + accessible name
 *   - container.querySelector("svg circle") — 按需下钻 DOM
 *   - toHaveAttribute / toHaveClass — jest-dom 自定义匹配器
 */
import { describe, it, expect } from "vitest";
import { render, screen } from "@testing-library/react";

import { CryptoIcon, listSupportedCryptoIcons } from "@/components/ui/crypto-icon";

describe("CryptoIcon", () => {
  describe("内置图标渲染", () => {
    it("BTC 渲染为带 aria-label 的 svg", () => {
      render(<CryptoIcon symbol="btc" size={24} />);
      const img = screen.getByRole("img", { name: "BTC" });
      expect(img).toBeInTheDocument();
      expect(img.tagName).toBe("svg");
      // 尺寸透传到 width/height 属性
      expect(img).toHaveAttribute("width", "24");
      expect(img).toHaveAttribute("height", "24");
    });

    it("大小写不敏感:USDT / usdt / Usdt 等价", () => {
      const { rerender } = render(<CryptoIcon symbol="USDT" />);
      expect(screen.getByRole("img", { name: "USDT" })).toBeInTheDocument();

      rerender(<CryptoIcon symbol="usdt" />);
      // 归一化后仍为 USDT
      expect(screen.getByRole("img", { name: "USDT" })).toBeInTheDocument();
    });

    it("非字母数字字符被归一化剔除(如 'btc/' → 'BTC')", () => {
      render(<CryptoIcon symbol="btc/" />);
      expect(screen.getByRole("img", { name: "BTC" })).toBeInTheDocument();
    });

    it("自定义 className 透传到 svg 容器", () => {
      render(<CryptoIcon symbol="eth" className="rounded-full border" />);
      const img = screen.getByRole("img", { name: "ETH" });
      expect(img).toHaveClass("rounded-full", "border");
    });

    it("默认 size=24", () => {
      render(<CryptoIcon symbol="eth" />);
      const img = screen.getByRole("img", { name: "ETH" });
      expect(img).toHaveAttribute("width", "24");
      expect(img).toHaveAttribute("height", "24");
    });

    it("自定义 size 透传", () => {
      render(<CryptoIcon symbol="eth" size={32} />);
      const img = screen.getByRole("img", { name: "ETH" });
      expect(img).toHaveAttribute("width", "32");
    });
  });

  describe("未知币种回退", () => {
    it("fallbackCircle=true(默认):渲染首字母圆形徽标 svg", () => {
      render(<CryptoIcon symbol="FOO" />);
      // 未知币种回退路径也产出 role="img" svg(便于一致性查询)
      const img = screen.getByRole("img", { name: "FOO" });
      expect(img.tagName).toBe("svg");
      // 文字首字母应出现在 svg <text> 内
      expect(img.querySelector("text")?.textContent).toBe("F");
    });

    it("fallbackCircle=false:渲染 span(无圆形背景)", () => {
      const { container } = render(
        <CryptoIcon symbol="FOO" fallbackCircle={false} />,
      );
      // span 渲染路径,无 role="img"(只有 svg 路径才标 role)
      const span = container.querySelector("span");
      expect(span).not.toBeNull();
      expect(span?.textContent).toBe("F");
    });

    it("未知币种颜色基于 symbol hash 稳定派生(同 symbol 同 hue)", () => {
      const { rerender, container } = render(<CryptoIcon symbol="ABC" />);
      const fill1 = container.querySelector("circle")?.getAttribute("fill");
      expect(fill1).toMatch(/^hsl\(\d+ 65% 45%\)$/);

      rerender(<CryptoIcon symbol="XYZ" />);
      const fill2 = container.querySelector("circle")?.getAttribute("fill");
      // 不同 symbol 通常产生不同 hue(极小概率碰撞,断言非相等已足够)
      expect(fill1).not.toEqual(fill2);
    });
  });

  describe("listSupportedCryptoIcons 工具函数", () => {
    it("返回非空数组且全部大写", () => {
      const symbols = listSupportedCryptoIcons();
      expect(Array.isArray(symbols)).toBe(true);
      expect(symbols.length).toBeGreaterThan(10);
      for (const s of symbols) {
        expect(s).toBe(s.toUpperCase());
        expect(s).toMatch(/^[A-Z0-9]+$/);
      }
    });

    it("包含主流币种 BTC / ETH / USDT", () => {
      const symbols = listSupportedCryptoIcons();
      expect(symbols).toContain("BTC");
      expect(symbols).toContain("ETH");
      expect(symbols).toContain("USDT");
    });
  });
});
