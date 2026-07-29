"use client";

/**
 * 轻量级全局 Toast(无 Provider 嵌套,无外部依赖)。
 *
 * 设计:
 * - 模块级单例 store(listeners 集合 + items 数组),任意位置 import `toast` 即可调用。
 * - `<Toaster/>` 组件在 dashboard layout 挂载一次,订阅 store 渲染右上角堆叠。
 * - 自动消失(3.5s),支持 success / error / info 三态。
 *
 * 用法:
 *   import { toast } from "@/components/ui/toast";
 *   toast.success("启动成功");
 *   toast.error("下单失败:余额不足");
 *   toast.info("正在刷新持仓…");
 *
 * 布局挂载(仅一次):
 *   import { Toaster } from "@/components/ui/toast";
 *   <Toaster />
 *
 * 选择自实现而非 @radix-ui/react-toast:后者需 Provider 包裹 + 状态提升,
 * 对全局命令式调用(toast.success)支持不友好;此处方案更轻、API 更直观。
 */

import { useEffect, useState } from "react";
import { CheckCircle2, XCircle, Info, X } from "lucide-react";

type ToastType = "success" | "error" | "info";

interface ToastItem {
  id: number;
  msg: string;
  type: ToastType;
}

const AUTO_DISMISS_MS = 3500;

// 模块级单例:跨组件共享,无需 React Context
let _seq = 0;
let _items: ToastItem[] = [];
const _listeners = new Set<(items: ToastItem[]) => void>();

function emit(next: ToastItem[]) {
  _items = next;
  _listeners.forEach((fn) => fn(next));
}

function push(msg: string, type: ToastType) {
  const item: ToastItem = { id: ++_seq, msg, type };
  emit([..._items, item]);
  // 自动消失:超时后从列表移除
  window.setTimeout(() => {
    emit(_items.filter((i) => i.id !== item.id));
  }, AUTO_DISMISS_MS);
}

function dismiss(id: number) {
  emit(_items.filter((i) => i.id !== id));
}

/** 命令式 toast API,任意客户端组件均可调用。 */
export const toast = {
  success: (msg: string) => push(msg, "success"),
  error: (msg: string) => push(msg, "error"),
  info: (msg: string) => push(msg, "info"),
};

const ICONS: Record<ToastType, typeof CheckCircle2> = {
  success: CheckCircle2,
  error: XCircle,
  info: Info,
};

const TONE: Record<ToastType, string> = {
  success: "border-success/40 bg-success/10 text-success",
  error: "border-danger/40 bg-danger/10 text-danger",
  info: "border-primary/40 bg-primary/10 text-primary",
};

/** 全局 Toaster:在布局挂载一次,订阅 store 渲染右上角堆叠。 */
export function Toaster() {
  const [list, setList] = useState<ToastItem[]>(_items);

  useEffect(() => {
    const fn = (next: ToastItem[]) => setList(next);
    _listeners.add(fn);
    return () => {
      _listeners.delete(fn);
    };
  }, []);

  if (list.length === 0) return null;

  return (
    <div
      role="region"
      aria-label="通知"
      className="pointer-events-none fixed right-4 top-4 z-[100] flex w-full max-w-sm flex-col gap-2"
    >
      {list.map((item) => {
        const Icon = ICONS[item.type];
        return (
          <div
            key={item.id}
            role={item.type === "error" ? "alert" : "status"}
            className={`pointer-events-auto flex items-start gap-2.5 rounded-md border px-3.5 py-2.5 text-sm shadow-lg backdrop-blur-sm animate-in slide-in-from-top-2 fade-in-20 duration-200 ${TONE[item.type]}`}
          >
            <Icon className="mt-0.5 h-4 w-4 shrink-0" />
            <span className="flex-1 break-words leading-snug">{item.msg}</span>
            <button
              type="button"
              onClick={() => dismiss(item.id)}
              aria-label="关闭"
              className="shrink-0 rounded p-0.5 opacity-60 transition hover:opacity-100"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        );
      })}
    </div>
  );
}
