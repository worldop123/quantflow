"use client";

import { ShieldX, ArrowLeft } from "lucide-react";
import Link from "next/link";
import { useTranslations } from "next-intl";

import { Button } from "@/components/ui/button";

/** 403 无权限占位页(用于 admin 子页面权限拦截)。
 * 默认文案从 i18n(forbidden 命名空间)读取;调用方可通过 props 覆盖标题/描述。 */
export function Forbidden({
  title,
  description,
}: {
  title?: string;
  description?: string;
}) {
  const t = useTranslations("forbidden");
  const resolvedTitle = title ?? t("title");
  const resolvedDesc = description ?? t("description");

  return (
    <div className="flex min-h-[60vh] flex-col items-center justify-center gap-4 px-4 text-center">
      <div className="flex h-16 w-16 items-center justify-center rounded-full bg-danger/10">
        <ShieldX className="h-8 w-8 text-danger" />
      </div>
      <div className="space-y-1.5">
        <h2 className="text-xl font-semibold tracking-tight">{resolvedTitle}</h2>
        <p className="max-w-md text-sm text-muted-foreground">{resolvedDesc}</p>
      </div>
      <Button asChild variant="outline" size="sm">
        <Link href="/">
          <ArrowLeft className="h-4 w-4" />
          {t("back")}
        </Link>
      </Button>
    </div>
  );
}
