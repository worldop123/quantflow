"use client";

/**
 * 开发者「上传插件」页面(设计系统 v2 "Mission Control" 重写)。
 *
 * 调用 POST /api/v1/plugins/upload(pluginsApi.uploadSubmission):
 * - 接受 .py 单文件 或 .zip 压缩包(≤10MB);
 * - 后端 AST 静态扫描提取 metadata = PluginMetadata(name=..., version=...);
 * - 落库 plugin_submissions(status=pending),返回 submission_id;
 * - developer 与 super_admin 均可上传(require_admin_or_developer)。
 *
 * 上传成功后展示 submission_id 与状态,提供「查看我的插件」跳转 /dev/plugins。
 *
 * 结构:PageShell → 成功结果 Section → 上传表单 Section(文件选择 + 说明 + 元数据示例)。
 */

import { useRef, useState } from "react";
import Link from "next/link";
import {
  Upload,
  RefreshCw,
  AlertCircle,
  CheckCircle2,
  FileCode2,
  ArrowLeft,
  PackageCheck,
} from "lucide-react";
import { useTranslations } from "next-intl";

import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { Label } from "@/components/ui/label";
import { DependencyCheckAlert } from "@/components/admin/dependency-check-alert";
import { pluginsApi, type PluginUploadResult } from "@/lib/api";
import { cn } from "@/lib/utils";
import { PageShell, Section } from "@/components/terminal";

const MAX_SIZE_BYTES = 10 * 1024 * 1024; // 10MB,与后端 MAX_UPLOAD_SIZE 对齐
// solo-017(2026-07-26):支持 .py 单文件 + .zip 压缩包(后端 ALLOWED_EXTS)
const ACCEPTED_EXTS = [".py", ".zip"];
const ACCEPT_ATTR = ".py,.zip";

export default function DevUploadPage() {
  const t = useTranslations("devUploadPage");
  const inputRef = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [notes, setNotes] = useState("");
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<PluginUploadResult | null>(null);

  function handleFileChange(e: React.ChangeEvent<HTMLInputElement>) {
    setError(null);
    setResult(null);
    const f = e.target.files?.[0];
    if (!f) {
      setFile(null);
      return;
    }
    const lower = f.name.toLowerCase();
    const isAccepted = ACCEPTED_EXTS.some((ext) => lower.endsWith(ext));
    if (!isAccepted) {
      setError(t("errorInvalidType"));
      setFile(null);
      if (inputRef.current) inputRef.current.value = "";
      return;
    }
    if (f.size > MAX_SIZE_BYTES) {
      setError(
        t("errorTooLarge", { size: (f.size / 1024 / 1024).toFixed(2) }),
      );
      setFile(null);
      if (inputRef.current) inputRef.current.value = "";
      return;
    }
    setFile(f);
  }

  async function handleUpload() {
    if (!file) {
      setError(t("errorNoFile"));
      return;
    }
    setUploading(true);
    setError(null);
    setResult(null);
    try {
      const res = await pluginsApi.uploadSubmission(file, notes);
      setResult(res);
      // 清空表单,允许继续上传下一个
      setFile(null);
      setNotes("");
      if (inputRef.current) inputRef.current.value = "";
    } catch (err) {
      const msg =
        err instanceof Error ? err.message : t("uploadFailedFallback");
      setError(msg);
    } finally {
      setUploading(false);
    }
  }

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<Upload className="h-5 w-5" />}
      actions={
        <Button variant="outline" size="sm" asChild>
          <Link href="/dev/plugins">
            <ArrowLeft className="h-4 w-4" />
            {t("viewMyPlugins")}
          </Link>
        </Button>
      }
    >
      {error && (
        <div className="mb-4 flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger sm:mb-6">
          <AlertCircle className="h-4 w-4 shrink-0" />
          <span className="break-all">{error}</span>
        </div>
      )}

      {/* 上传成功结果 */}
      {result && (
        <Section
          title={t("successTitle")}
          subtitle={t("successDesc", {
            name: result.name,
            version: result.version,
            status: result.status,
          })}
          icon={<CheckCircle2 className="h-4 w-4 text-success" />}
        >
          <div className="space-y-3">
            {/* 关键字段:定义列表行(非卡片网格) */}
            <dl className="grid grid-cols-1 gap-x-6 gap-y-2 sm:grid-cols-2">
              <div className="flex items-baseline justify-between gap-3 border-b border-border/60 pb-2">
                <dt className="shrink-0 text-xs text-muted-foreground">
                  {t("fieldName")}
                </dt>
                <dd className="truncate font-mono text-sm font-medium text-foreground">
                  {result.name} v{result.version}
                  <span className="ml-2 text-xs text-muted-foreground">
                    {result.type || "—"}
                  </span>
                </dd>
              </div>
              <div className="flex items-baseline justify-between gap-3 border-b border-border/60 pb-2">
                <dt className="shrink-0 text-xs text-muted-foreground">
                  {t("fieldSubmissionId")}
                </dt>
                <dd
                  className="truncate font-mono text-sm text-foreground"
                  title={result.submission_id}
                >
                  {result.submission_id}
                </dd>
              </div>
              <div className="flex items-baseline justify-between gap-3 border-b border-border/60 pb-2">
                <dt className="shrink-0 text-xs text-muted-foreground">
                  {t("fieldSize")}
                </dt>
                <dd className="font-mono text-sm tabular-nums text-foreground">
                  {(result.size_bytes / 1024).toFixed(1)} KB
                </dd>
              </div>
              <div className="flex items-baseline justify-between gap-3 border-b border-border/60 pb-2">
                <dt className="shrink-0 text-xs text-muted-foreground">
                  {t("fieldSha256")}
                </dt>
                <dd
                  className="truncate font-mono text-sm text-foreground"
                  title={result.file_sha256}
                >
                  {result.file_sha256}
                </dd>
              </div>
            </dl>
            {/* 依赖检查结果(Phase 4.3) */}
            {result.dependency_check && (
              <DependencyCheckAlert check={result.dependency_check} compact />
            )}
            <div className="text-xs">
              <Link
                href="/dev/plugins"
                className="inline-flex items-center gap-1 text-primary hover:underline"
              >
                <ArrowLeft className="h-3 w-3" />
                {t("viewSubmissions")}
              </Link>
            </div>
          </div>
        </Section>
      )}

      {/* 上传表单 */}
      <Section
        title={t("formTitle")}
        subtitle={t("formDesc")}
        icon={<PackageCheck className="h-4 w-4" />}
      >
        <div className="space-y-4">
          {/* 文件选择区 */}
          <div className="space-y-2">
            <Label htmlFor="plugin-file">{t("fileLabel")}</Label>
            <div
              className={cn(
                "flex cursor-pointer flex-col items-center justify-center gap-2 rounded-md border-2 border-dashed border-border px-4 py-8 text-center transition-colors",
                "hover:border-primary/50 hover:bg-accent/30",
                file && "border-primary/60 bg-accent/20",
              )}
              onClick={() => inputRef.current?.click()}
              onKeyDown={(e) => {
                if (e.key === "Enter" || e.key === " ") {
                  e.preventDefault();
                  inputRef.current?.click();
                }
              }}
              role="button"
              tabIndex={0}
            >
              <input
                ref={inputRef}
                id="plugin-file"
                type="file"
                accept={ACCEPT_ATTR}
                onChange={handleFileChange}
                className="hidden"
                disabled={uploading}
              />
              {file ? (
                <>
                  <FileCode2 className="h-6 w-6 text-primary" />
                  <div className="text-sm font-medium text-foreground">
                    {file.name}
                    {file.name.toLowerCase().endsWith(".zip") && (
                      <span className="ml-2 rounded bg-primary/10 px-1.5 py-0.5 text-[11px] text-primary">
                        {t("zipBadge")}
                      </span>
                    )}
                  </div>
                  <div className="font-mono text-xs tabular-nums text-muted-foreground">
                    {(file.size / 1024).toFixed(1)} KB
                  </div>
                </>
              ) : (
                <>
                  <Upload className="h-6 w-6 text-muted-foreground" />
                  <div className="text-sm text-muted-foreground">
                    {t("dropHint")}
                  </div>
                  <div className="text-[11px] text-muted-foreground/70">
                    {t("zipLimits")}
                  </div>
                </>
              )}
            </div>
          </div>

          {/* 提交说明 */}
          <div className="space-y-2">
            <Label htmlFor="notes">{t("notesLabel")}</Label>
            <Textarea
              id="notes"
              placeholder={t("notesPlaceholder")}
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
              rows={3}
              disabled={uploading}
            />
          </div>

          {/* 上传按钮 */}
          <div className="flex items-center justify-end gap-2">
            <Button onClick={handleUpload} disabled={!file || uploading}>
              {uploading ? (
                <>
                  <RefreshCw className="h-4 w-4 animate-spin" />
                  {t("uploading")}
                </>
              ) : (
                <>
                  <Upload className="h-4 w-4" />
                  {t("submit")}
                </>
              )}
            </Button>
          </div>

          {/* 元数据声明提示(等宽暗色面板) */}
          <div className="rounded-md border border-border bg-muted/30 px-3 py-2 text-xs text-muted-foreground">
            <div className="mb-1 font-medium text-foreground">
              {t("metadataTitle")}
            </div>
            <pre className="overflow-x-auto font-mono text-xs leading-relaxed">
{`# 插件文件顶层必须声明(.py 单文件 或 zip 内主模块):
from plugins.base import PluginMetadata, PluginType

metadata = PluginMetadata(
    name="my_plugin",           # 必填:全局唯一插件名
    version="1.0.0",            # 必填:语义化版本
    type=PluginType.strategy,   # 必填:插件类型
    description="插件描述",
    author="作者",
    config_schema={...},         # 可选:配置表单 schema
    ui_manifest=[                # 可选(solo-017):自定义 UI 视图声明
        {"name": "signals", "title": "信号列表",
         "type": "table", "slot": "tab",
         "data_endpoint": "/api/v1/plugins/my_plugin/signals",
         "refresh_sec": 10, "columns": [...]},
    ],
)`}
            </pre>
          </div>
        </div>
      </Section>
    </PageShell>
  );
}
