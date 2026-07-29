"use client";

/**
 * 开发资源页(solo-20260728-002,设计系统 v2 "Mission Control")。
 *
 * 功能:
 * - 开发文档在线阅读:GET /api/v1/plugins/dev/docs(清单)+ /dev/docs/{filename}(Markdown 原文)
 * - 示例模板下载:GET /api/v1/plugins/dev/templates(清单)+ /dev/templates/{name}/download(zip)
 * - 4 步上架流程指引(下载模板 → 改逻辑 → 上传审核 → 市场启用)
 *
 * 布局:
 * - 桌面:左 3/5 文档阅读器(列表 + 内容),右 2/5 模板卡片 + 流程指引
 * - 移动:单列堆叠,文档列表为横向 chips,阅读区在下
 *
 * 技术点:
 * - zip 下载不能直接用 <a href>(后端仅认 Authorization Bearer,浏览器导航不带 token),
 *   故用 fetch + blob + objectURL 触发下载。
 * - Markdown 为内置轻量渲染器(无第三方依赖):支持 # 标题 / ```代码块 / `行内码`
 *   / **粗体** / - 与 1. 列表 / > 引用 / --- 分隔线 / [链接](url) / 段落。
 */

import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import Link from "next/link";
import {
  BookOpen,
  FileText,
  Download,
  RefreshCw,
  AlertCircle,
  Loader2,
  Package,
  Upload,
  ListOrdered,
  ArrowRight,
} from "lucide-react";
import { useTranslations } from "next-intl";

import { Button } from "@/components/ui/button";
import { pluginsApi, type DevDocItem, type DevTemplateItem } from "@/lib/api";
import { getAccessToken } from "@/lib/api/_core";
import { cn } from "@/lib/utils";
import { PageShell, Section, EmptyState } from "@/components/terminal";

/* ------------------------- 轻量 Markdown 渲染 ------------------------- */

/** 渲染行内元素:**粗体**、`行内码`、[链接](url)。 */
function renderInline(text: string, keyPrefix: string): ReactNode[] {
  // 按 token 切分:链接 > 粗体 > 行内码(顺序即优先级)
  const pattern = /(\[[^\]]+\]\([^)]+\)|\*\*[^*]+\*\*|`[^`]+`)/g;
  const parts = text.split(pattern);
  return parts.map((part, i) => {
    const key = `${keyPrefix}-${i}`;
    if (!part) return null;
    const link = part.match(/^\[([^\]]+)\]\(([^)]+)\)$/);
    if (link) {
      const href = link[2];
      const external = /^https?:\/\//.test(href);
      return external ? (
        <a
          key={key}
          href={href}
          target="_blank"
          rel="noreferrer"
          className="text-primary underline decoration-primary/40 underline-offset-2 hover:decoration-primary"
        >
          {link[1]}
        </a>
      ) : (
        <span key={key} className="text-primary">
          {link[1]}
        </span>
      );
    }
    if (part.startsWith("**") && part.endsWith("**")) {
      return (
        <strong key={key} className="font-semibold text-foreground">
          {part.slice(2, -2)}
        </strong>
      );
    }
    if (part.startsWith("`") && part.endsWith("`")) {
      return (
        <code
          key={key}
          className="rounded border border-border/60 bg-surface-3 px-1 py-0.5 font-mono text-[0.85em] text-primary"
        >
          {part.slice(1, -1)}
        </code>
      );
    }
    return <span key={key}>{part}</span>;
  });
}

/** 轻量 Markdown → React 渲染器(块级)。 */
function MarkdownView({ content }: { content: string }) {
  const blocks = useMemo(() => {
    const lines = content.split("\n");
    const out: ReactNode[] = [];
    let i = 0;
    let key = 0;

    while (i < lines.length) {
      const line = lines[i];

      // 代码块 ```
      if (line.trimStart().startsWith("```")) {
        const lang = line.trim().slice(3).trim();
        const buf: string[] = [];
        i++;
        while (i < lines.length && !lines[i].trimStart().startsWith("```")) {
          buf.push(lines[i]);
          i++;
        }
        i++; // 跳过收尾 ```
        out.push(
          <pre
            key={key++}
            className="my-3 overflow-x-auto rounded-md border border-border/60 bg-surface-3 p-3 font-mono text-xs leading-relaxed text-foreground/90"
          >
            {lang ? (
              <div className="mb-1.5 text-[10px] uppercase tracking-wider text-muted-foreground/70">
                {lang}
              </div>
            ) : null}
            <code>{buf.join("\n")}</code>
          </pre>,
        );
        continue;
      }

      // 分隔线
      if (/^\s*---+\s*$/.test(line)) {
        out.push(<hr key={key++} className="my-4 border-border/60" />);
        i++;
        continue;
      }

      // 标题
      const heading = line.match(/^(#{1,4})\s+(.*)$/);
      if (heading) {
        const level = heading[1].length;
        const cls =
          level === 1
            ? "mb-3 mt-1 text-lg font-semibold text-foreground"
            : level === 2
              ? "mb-2.5 mt-5 border-b border-border/40 pb-1.5 text-base font-semibold text-foreground"
              : level === 3
                ? "mb-2 mt-4 text-sm font-semibold text-foreground"
                : "mb-1.5 mt-3 text-sm font-medium text-foreground";
        out.push(
          <div key={key++} className={cls}>
            {renderInline(heading[2], `h${key}`)}
          </div>,
        );
        i++;
        continue;
      }

      // 引用
      if (line.trimStart().startsWith(">")) {
        const buf: string[] = [];
        while (i < lines.length && lines[i].trimStart().startsWith(">")) {
          buf.push(lines[i].trimStart().replace(/^>\s?/, ""));
          i++;
        }
        out.push(
          <blockquote
            key={key++}
            className="my-3 rounded-r-md border-l-2 border-primary/50 bg-primary/5 px-3 py-2 text-xs leading-relaxed text-muted-foreground"
          >
            {buf.map((b, j) => (
              <p key={j} className={j > 0 ? "mt-1" : undefined}>
                {renderInline(b, `q${key}-${j}`)}
              </p>
            ))}
          </blockquote>,
        );
        continue;
      }

      // 无序列表
      if (/^\s*[-*]\s+/.test(line)) {
        const items: string[] = [];
        while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
          items.push(lines[i].replace(/^\s*[-*]\s+/, ""));
          i++;
        }
        out.push(
          <ul key={key++} className="my-2 space-y-1 pl-1">
            {items.map((item, j) => (
              <li key={j} className="flex gap-2 text-sm leading-relaxed text-foreground/85">
                <span className="mt-[9px] h-1 w-1 shrink-0 rounded-full bg-primary/70" />
                <span className="min-w-0">{renderInline(item, `ul${key}-${j}`)}</span>
              </li>
            ))}
          </ul>,
        );
        continue;
      }

      // 有序列表
      if (/^\s*\d+\.\s+/.test(line)) {
        const items: string[] = [];
        while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
          items.push(lines[i].replace(/^\s*\d+\.\s+/, ""));
          i++;
        }
        out.push(
          <ol key={key++} className="my-2 space-y-1">
            {items.map((item, j) => (
              <li key={j} className="flex gap-2.5 text-sm leading-relaxed text-foreground/85">
                <span className="shrink-0 font-mono text-xs tabular-nums text-primary">
                  {j + 1}.
                </span>
                <span className="min-w-0">{renderInline(item, `ol${key}-${j}`)}</span>
              </li>
            ))}
          </ol>,
        );
        continue;
      }

      // 空行
      if (!line.trim()) {
        i++;
        continue;
      }

      // 普通段落(合并连续行)
      const buf: string[] = [line];
      i++;
      while (
        i < lines.length &&
        lines[i].trim() &&
        !/^(#{1,4}\s|```|>|\s*[-*]\s|\s*\d+\.\s|\s*---+\s*$)/.test(lines[i])
      ) {
        buf.push(lines[i]);
        i++;
      }
      out.push(
        <p key={key++} className="my-2 text-sm leading-relaxed text-foreground/85">
          {renderInline(buf.join(" "), `p${key}`)}
        </p>,
      );
    }
    return out;
  }, [content]);

  return <div className="min-w-0">{blocks}</div>;
}

/* ----------------------------- 页面 ----------------------------- */

export default function DevResourcesPage() {
  const t = useTranslations("devResourcesPage");

  const [docs, setDocs] = useState<DevDocItem[]>([]);
  const [templates, setTemplates] = useState<DevTemplateItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [docsError, setDocsError] = useState(false);
  const [tplError, setTplError] = useState(false);

  const [activeDoc, setActiveDoc] = useState<string | null>(null);
  const [docContent, setDocContent] = useState<string>("");
  const [docTitle, setDocTitle] = useState<string>("");
  const [docLoading, setDocLoading] = useState(false);
  const [docContentError, setDocContentError] = useState(false);

  const [downloading, setDownloading] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setDocsError(false);
    setTplError(false);
    const [docsR, tplR] = await Promise.allSettled([
      pluginsApi.listDevDocs(),
      pluginsApi.listDevTemplates(),
    ]);
    if (docsR.status === "fulfilled") {
      setDocs(docsR.value);
      // 默认选中第一篇文档
      setActiveDoc((cur) => cur ?? docsR.value[0]?.filename ?? null);
    } else {
      setDocsError(true);
    }
    if (tplR.status === "fulfilled") {
      setTemplates(tplR.value);
    } else {
      setTplError(true);
    }
    setLoading(false);
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  // 选中文档变化 → 拉取 Markdown 原文
  useEffect(() => {
    if (!activeDoc) return;
    let alive = true;
    setDocLoading(true);
    setDocContentError(false);
    pluginsApi
      .getDevDoc(activeDoc)
      .then((d) => {
        if (!alive) return;
        setDocContent(d.content);
        setDocTitle(d.title);
      })
      .catch(() => {
        if (!alive) return;
        setDocContentError(true);
        setDocContent("");
      })
      .finally(() => {
        if (alive) setDocLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [activeDoc]);

  /** zip 下载:fetch 带 Bearer → blob → objectURL 触发(后端不认 cookie/导航)。 */
  const downloadTemplate = useCallback(async (name: string) => {
    setDownloading(name);
    try {
      const token = getAccessToken();
      const res = await fetch(pluginsApi.devTemplateDownloadUrl(name), {
        headers: token ? { Authorization: `Bearer ${token}` } : undefined,
        credentials: "include",
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `${name}.zip`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch {
      // 下载失败静默降级:提示由按钮态恢复,不阻断页面
    } finally {
      setDownloading(null);
    }
  }, []);

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<BookOpen className="h-5 w-5" />}
      actions={
        <Button variant="outline" size="sm" onClick={load} disabled={loading}>
          <RefreshCw className={cn("h-4 w-4", loading && "animate-spin")} />
          {t("refresh")}
        </Button>
      }
    >
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-5 lg:gap-6">
        {/* ---------------- 左:文档阅读器(3/5) ---------------- */}
        <div className="min-w-0 lg:col-span-3">
          <Section
            title={t("docsTitle")}
            subtitle={t("docsDesc", { count: docs.length })}
            icon={<FileText className="h-4 w-4" />}
            padded={false}
            className="mb-0"
          >
            {docsError ? (
              <div className="flex items-center gap-2 px-4 py-6 text-sm text-destructive">
                <AlertCircle className="h-4 w-4 shrink-0" />
                {t("docLoadFailed")}
              </div>
            ) : loading ? (
              <div className="flex items-center justify-center py-10">
                <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
              </div>
            ) : docs.length === 0 ? (
              <EmptyState title={t("docEmpty")} />
            ) : (
              <div className="flex min-h-[420px] flex-col sm:flex-row">
                {/* 文档列表:移动端横向 chips,桌面左侧竖排 */}
                <div
                  className={cn(
                    "flex shrink-0 gap-1.5 overflow-x-auto border-b border-border/60 p-3",
                    "sm:w-48 sm:flex-col sm:overflow-visible sm:border-b-0 sm:border-r sm:p-2",
                  )}
                >
                  {docs.map((doc) => (
                    <button
                      key={doc.filename}
                      type="button"
                      onClick={() => setActiveDoc(doc.filename)}
                      className={cn(
                        "flex shrink-0 items-center gap-2 rounded-md px-3 py-2 text-left text-xs transition-colors",
                        activeDoc === doc.filename
                          ? "bg-primary/10 font-medium text-primary"
                          : "text-muted-foreground hover:bg-accent/50 hover:text-foreground",
                      )}
                    >
                      <FileText className="h-3.5 w-3.5 shrink-0" />
                      <span className="whitespace-nowrap sm:whitespace-normal">
                        {doc.title}
                      </span>
                    </button>
                  ))}
                </div>
                {/* 阅读区 */}
                <div className="min-w-0 flex-1 p-4 sm:p-5">
                  {docLoading ? (
                    <div className="flex items-center justify-center py-16">
                      <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
                    </div>
                  ) : docContentError ? (
                    <div className="flex items-center gap-2 py-10 text-sm text-destructive">
                      <AlertCircle className="h-4 w-4 shrink-0" />
                      {t("docContentFailed")}
                    </div>
                  ) : docContent ? (
                    <>
                      <div className="mb-3 flex items-center gap-2 text-[11px] text-muted-foreground">
                        <span className="rounded border border-primary/30 bg-primary/5 px-1.5 py-0.5 text-primary">
                          {t("reading")}
                        </span>
                        {docTitle}
                      </div>
                      <MarkdownView content={docContent} />
                    </>
                  ) : (
                    <div className="py-10 text-center text-sm text-muted-foreground">
                      {t("selectDoc")}
                    </div>
                  )}
                </div>
              </div>
            )}
          </Section>
        </div>

        {/* ---------------- 右:模板 + 流程(2/5) ---------------- */}
        <div className="min-w-0 lg:col-span-2">
          {/* 示例模板 */}
          <Section
            title={t("templatesTitle")}
            subtitle={t("templatesDesc")}
            icon={<Package className="h-4 w-4" />}
            padded={false}
          >
            {tplError ? (
              <div className="flex items-center gap-2 px-4 py-6 text-sm text-destructive">
                <AlertCircle className="h-4 w-4 shrink-0" />
                {t("templateLoadFailed")}
              </div>
            ) : loading ? (
              <div className="flex items-center justify-center py-8">
                <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
              </div>
            ) : templates.length === 0 ? (
              <EmptyState title={t("templateEmpty")} />
            ) : (
              <ul className="divide-y divide-border/60">
                {templates.map((tpl) => (
                  <li key={tpl.name} className="px-4 py-3.5">
                    <div className="flex items-start justify-between gap-3">
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="font-mono text-sm font-medium text-foreground">
                            {tpl.name}
                          </span>
                          <span className="rounded border border-border/60 bg-surface-3 px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground">
                            {t("files", { count: tpl.files.length })}
                          </span>
                        </div>
                        {tpl.readme_excerpt ? (
                          <p className="mt-1.5 line-clamp-3 text-xs leading-relaxed text-muted-foreground">
                            {tpl.readme_excerpt.replace(/^#+\s*/gm, "").trim()}
                          </p>
                        ) : null}
                        {/* 文件清单 */}
                        <div className="mt-2 flex flex-wrap gap-1">
                          {tpl.files.map((f) => (
                            <span
                              key={f}
                              className="rounded bg-surface-3 px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground/80"
                            >
                              {f}
                            </span>
                          ))}
                        </div>
                      </div>
                      <Button
                        size="sm"
                        variant="outline"
                        className="shrink-0"
                        disabled={downloading !== null}
                        onClick={() => downloadTemplate(tpl.name)}
                      >
                        {downloading === tpl.name ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <Download className="h-3.5 w-3.5" />
                        )}
                        {t("download")}
                      </Button>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </Section>

          {/* 4 步流程 */}
          <Section
            title={t("stepsTitle")}
            icon={<ListOrdered className="h-4 w-4" />}
          >
            <ol className="space-y-2.5">
              {(["s1", "s2", "s3", "s4"] as const).map((k, idx) => (
                <li key={k} className="flex gap-3">
                  <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full border border-primary/40 bg-primary/10 font-mono text-[11px] font-semibold text-primary">
                    {idx + 1}
                  </span>
                  <span className="min-w-0 pt-0.5 text-xs leading-relaxed text-foreground/85">
                    {t(`steps.${k}`)}
                  </span>
                </li>
              ))}
            </ol>
            <div className="mt-4 border-t border-border/60 pt-3">
              <Link
                href="/dev/upload"
                className="group inline-flex items-center gap-1.5 text-xs font-medium text-primary hover:underline"
              >
                <Upload className="h-3.5 w-3.5" />
                {t("steps.s3").split("」")[0].replace("前往「", "")}
                <ArrowRight className="h-3 w-3 transition-transform group-hover:translate-x-0.5" />
              </Link>
            </div>
          </Section>
        </div>
      </div>
    </PageShell>
  );
}
