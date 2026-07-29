"use client";

/**
 * /ai/decisions 列表页(solo-20260728-002 补缺口)。
 *
 * 背景:决策详情页为 /ai/decisions/[id],但列表页缺失,直接访问 /ai/decisions 404。
 * 决策列表已实现为 /ai 页的 history Tab,故本页做 301 语义的重定向到
 * /ai?tab=history(深链直达历史决策),避免重复维护两份列表代码。
 */

import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { Loader2 } from "lucide-react";

export default function AiDecisionsListRedirect() {
  const router = useRouter();
  useEffect(() => {
    router.replace("/ai?tab=history");
  }, [router]);
  return (
    <div className="flex min-h-[40vh] items-center justify-center text-muted-foreground">
      <Loader2 className="h-5 w-5 animate-spin" />
    </div>
  );
}
