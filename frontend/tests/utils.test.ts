/**
 * frontend/lib/utils.ts 单元测试(GI-4b)。
 *
 * cn() 是 shadcn/ui 类名合并约定:clsx 合并 + tailwind-merge 去重冲突。
 */
import { describe, it, expect } from "vitest";
import { cn } from "@/lib/utils";

describe("cn", () => {
  it("合并多个类名字符串", () => {
    expect(cn("px-2", "py-1")).toBe("px-2 py-1");
  });

  it("tailwind 冲突时后者覆盖前者", () => {
    // px-2 与 px-4 冲突,tailwind-merge 保留后者
    expect(cn("px-2", "px-4")).toBe("px-4");
  });

  it("条件 falsy 值被过滤", () => {
    expect(cn("base", false, null, undefined, "")).toBe("base");
  });

  it("对象条件语法(clsx)", () => {
    expect(cn("base", { active: true, hidden: false })).toBe("base active");
  });

  it("无参数返回空串", () => {
    expect(cn()).toBe("");
  });
});
