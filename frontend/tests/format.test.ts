/**
 * frontend/lib/format.ts 单元测试(GI-4b)。
 *
 * 覆盖金融数字格式化的边界:空值兜底、正负号、紧凑表示、脱敏、相对时间。
 * 纯函数无副作用,jsdom/node 环境均可运行。
 */
import { describe, it, expect } from "vitest";
import {
  formatNumber,
  formatPrice,
  formatCompact,
  formatPercent,
  formatPnL,
  pnlColorClass,
  maskKey,
} from "@/lib/format";

describe("formatNumber", () => {
  it("null/undefined/NaN 返回占位符", () => {
    expect(formatNumber(null)).toBe("—");
    expect(formatNumber(undefined)).toBe("—");
    expect(formatNumber(Number.NaN)).toBe("—");
  });

  it("默认 2 位小数 + 千分位", () => {
    expect(formatNumber(1234.567)).toBe("1,234.57");
    expect(formatNumber(0)).toBe("0.00");
  });

  it("自定义小数位", () => {
    expect(formatNumber(1234.5, 4)).toBe("1,234.5000");
    expect(formatNumber(1234.567, 0)).toBe("1,235");
  });

  it("负数保留负号", () => {
    expect(formatNumber(-320.1)).toBe("-320.10");
  });
});

describe("formatPrice", () => {
  it("与 formatNumber 行为一致(默认 2 位)", () => {
    expect(formatPrice(35000.123)).toBe("35,000.12");
    expect(formatPrice(null)).toBe("—");
  });
});

describe("formatCompact", () => {
  it("大额紧凑表示", () => {
    expect(formatCompact(1500)).toBe("1.5K");
    expect(formatCompact(3_400_000)).toBe("3.4M");
    expect(formatCompact(5_600_000_000)).toBe("5.6B");
  });

  it("空值占位", () => {
    expect(formatCompact(null)).toBe("—");
    expect(formatCompact(Number.NaN)).toBe("—");
  });
});

describe("formatPercent", () => {
  it("默认无符号", () => {
    expect(formatPercent(12.345)).toBe("12.35%");
    expect(formatPercent(-3.1)).toBe("-3.10%");
  });

  it("withSign 正数加 +,负数不加(负号来自 toFixed)", () => {
    expect(formatPercent(12.345, 2, true)).toBe("+12.35%");
    expect(formatPercent(-3.1, 2, true)).toBe("-3.10%");
    expect(formatPercent(0, 2, true)).toBe("0.00%");
  });

  it("空值占位", () => {
    expect(formatPercent(null)).toBe("—");
  });
});

describe("formatPnL", () => {
  it("正数带 +,负数带 -(来自 formatNumber)", () => {
    expect(formatPnL(1234.56)).toBe("+1,234.56");
    expect(formatPnL(-320.1)).toBe("-320.10");
  });

  it("零无符号", () => {
    expect(formatPnL(0)).toBe("0.00");
  });

  it("空值占位", () => {
    expect(formatPnL(null)).toBe("—");
    expect(formatPnL(undefined)).toBe("—");
  });
});

describe("pnlColorClass", () => {
  it("盈利 → text-success", () => {
    expect(pnlColorClass(100)).toBe("text-success");
  });

  it("亏损 → text-danger", () => {
    expect(pnlColorClass(-50)).toBe("text-danger");
  });

  it("零 / 空值 → text-muted-foreground", () => {
    expect(pnlColorClass(0)).toBe("text-muted-foreground");
    expect(pnlColorClass(null)).toBe("text-muted-foreground");
    expect(pnlColorClass(Number.NaN)).toBe("text-muted-foreground");
  });
});

describe("maskKey", () => {
  it("长 key 截断中间,保留首尾", () => {
    expect(maskKey("sk-abcdef1234567890end")).toBe("sk-abc••••••0end");
  });

  it("短于 head+tail 返回原值(不脱敏过度)", () => {
    expect(maskKey("short")).toBe("short");
    expect(maskKey("abcdefg")).toBe("abcdefg"); // len 7 == head6+tail4? 7<10 → 原值
  });

  it("空值占位", () => {
    expect(maskKey(null)).toBe("—");
    expect(maskKey("")).toBe("—");
  });

  it("自定义 head/tail", () => {
    expect(maskKey("1234567890abcdef", 4, 4)).toBe("1234••••••cdef");
  });
});
