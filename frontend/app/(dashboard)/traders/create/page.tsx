"use client";

/**
 * 新建 AI 交易员页 — 设计系统 v2 "Mission Control" 重写版
 *
 * 结构:PageShell → Section(TraderForm 配置表单)
 * 数据逻辑(tradersApi.create + 创建后跳转列表)与旧版一致。
 */

import { useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import { ChevronLeft, AlertCircle, Loader2, Bot } from "lucide-react";

import { Button } from "@/components/ui/button";
import { TraderForm } from "@/components/traders/trader-form";
import { tradersApi, type TraderCreateInput, type Trader } from "@/lib/api";
import { PageShell, Section } from "@/components/terminal";

export default function CreateTraderPage() {
  const t = useTranslations("createTraderPage");
  const router = useRouter();
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleSubmit(values: TraderCreateInput): Promise<Trader | void> {
    setError(null);
    setSubmitting(true);
    try {
      const trader = await tradersApi.create(values);
      setSubmitting(false);
      return trader;
    } catch (err) {
      setError(err instanceof Error ? err.message : t("createFailed"));
      setSubmitting(false);
      return;
    }
  }

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<Bot className="h-5 w-5" />}
      actions={
        <Button variant="outline" size="sm" asChild>
          <Link href="/traders">
            <ChevronLeft className="h-4 w-4" />
            {t("backToList")}
          </Link>
        </Button>
      }
    >
      {error && (
        <div className="mb-4 flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger sm:mb-6">
          <AlertCircle className="h-4 w-4 shrink-0" />
          {error}
        </div>
      )}

      {submitting && (
        <div className="mb-4 flex items-center gap-2 rounded-md border border-primary/30 bg-primary/5 px-3 py-2 text-sm text-primary sm:mb-6">
          <Loader2 className="h-4 w-4 animate-spin" />
          {t("creating")}
        </div>
      )}

      {/* 配置表单(单列居中,避免宽屏拉伸) */}
      <div className="mx-auto w-full max-w-3xl">
        <Section title={t("panelTitle")} icon={<Bot className="h-4 w-4" />}>
          <TraderForm
            onSubmit={handleSubmit}
            onSubmitted={() => router.push("/traders")}
            submitting={submitting}
            submitLabel={t("submitLabel")}
            onCancel={() => router.push("/traders")}
          />
        </Section>
      </div>
    </PageShell>
  );
}
