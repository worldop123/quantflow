"use client";

/**
 * 策略聚合(设计系统 v2 "Mission Control" 重写,G5 重构)
 *
 * 功能保留(与旧版逐项对齐):
 * - getStrategies 加载 + 手动刷新
 * - 搜索框(id / name / category 模糊搜索,300ms 防抖)
 * - 类别筛选(从数据提取 unique category)+ 状态筛选(enabled / disabled / all)
 * - 统计:策略总数 / 筛选结果 / 已启用 / 使用交易员总数
 * - 详情 Dialog(点行展开):id / name / version / author / category / tags Badge,
 *   description 完整文本,config_schema / default_config JSON 美化,
 *   启用/禁用 Switch,复制 ID 按钮
 * - 空态(无数据 / 筛选无结果两种文案)/ 首次加载骨架
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { Boxes, Copy, Eye, RefreshCw, Search, Tag } from "lucide-react";

import {
  DataTable,
  KpiStrip,
  PageShell,
  Section,
  type ColumnDef,
} from "@/components/terminal";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { toast } from "@/components/ui/toast";
import { adminApi, type AdminStrategyItem } from "@/lib/api";
import { cn } from "@/lib/utils";

/* ----------------------------- 工具函数 ----------------------------- */

function getStrategyId(s: AdminStrategyItem): string {
  return s.id ?? s.strategy_plugin;
}

function getStrategyName(s: AdminStrategyItem): string {
  return s.name ?? s.strategy_plugin;
}

function prettyJson(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value !== "object") return String(value);
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

export default function AdminStrategiesPage() {
  const t = useTranslations("adminStrategiesPage");
  const tc = useTranslations("common");

  const [items, setItems] = useState<AdminStrategyItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [searchInput, setSearchInput] = useState("");
  const [searchTerm, setSearchTerm] = useState("");
  const debounceRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const [categoryFilter, setCategoryFilter] = useState<string>("all");
  const [statusFilter, setStatusFilter] = useState<string>("all");

  const [detailTarget, setDetailTarget] = useState<AdminStrategyItem | null>(null);
  const [acting, setActing] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const resp = await adminApi.getStrategies();
      setItems(resp.items ?? []);
    } catch (e) {
      setError(e instanceof Error ? e.message : t("loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    void load();
  }, [load]);

  // 防抖搜索(300ms)
  useEffect(() => {
    if (debounceRef.current) clearTimeout(debounceRef.current);
    debounceRef.current = setTimeout(() => {
      setSearchTerm(searchInput.trim());
    }, 300);
    return () => {
      if (debounceRef.current) clearTimeout(debounceRef.current);
    };
  }, [searchInput]);

  const categories = useMemo(() => {
    const set = new Set<string>();
    for (const s of items) {
      if (s.category) set.add(s.category);
    }
    return Array.from(set).sort();
  }, [items]);

  const filtered = useMemo(() => {
    const term = searchTerm.toLowerCase();
    return items.filter((s) => {
      if (term) {
        const id = (s.id ?? "").toLowerCase();
        const name = (s.name ?? s.strategy_plugin ?? "").toLowerCase();
        const cat = (s.category ?? "").toLowerCase();
        if (!id.includes(term) && !name.includes(term) && !cat.includes(term)) {
          return false;
        }
      }
      if (categoryFilter !== "all" && s.category !== categoryFilter) {
        return false;
      }
      if (statusFilter !== "all") {
        const enabled = s.enabled ?? true;
        if (statusFilter === "enabled" && !enabled) return false;
        if (statusFilter === "disabled" && enabled) return false;
      }
      return true;
    });
  }, [items, searchTerm, categoryFilter, statusFilter]);

  const totalTraders = items.reduce((s, i) => s + (i.trader_count ?? 0), 0);
  const enabledCount = filtered.filter((s) => s.enabled ?? true).length;

  const toggleEnabled = async (s: AdminStrategyItem) => {
    const id = getStrategyId(s);
    const next = !(s.enabled ?? true);
    setActing(true);
    try {
      if (next) {
        await adminApi.enableStrategy(id);
      } else {
        await adminApi.disableStrategy(id);
      }
      toast.success(next ? t("toast.enabled", { name: getStrategyName(s) }) : t("toast.disabled", { name: getStrategyName(s) }));
      await load();
    } catch (e) {
      toast.error(t("toast.failed", { msg: e instanceof Error ? e.message : String(e) }));
    } finally {
      setActing(false);
    }
  };

  const copyId = async (s: AdminStrategyItem) => {
    const id = getStrategyId(s);
    try {
      await navigator.clipboard.writeText(id);
      toast.success(t("toast.copied", { id }));
    } catch {
      toast.error(t("toast.copyFailed"));
    }
  };

  const columns: ColumnDef<AdminStrategyItem>[] = [
    {
      key: "strategy",
      header: t("table.strategy"),
      render: (s) => {
        const name = getStrategyName(s);
        return (
          <div className="flex min-w-0 items-center gap-2">
            <Boxes className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
            <div className="min-w-0">
              <div className="truncate font-mono text-sm text-foreground" title={name}>
                {name}
              </div>
              {s.id && s.id !== name ? (
                <div className="truncate text-[11px] text-muted-foreground">ID: {s.id}</div>
              ) : null}
            </div>
          </div>
        );
      },
      className: "max-w-[240px]",
    },
    {
      key: "category",
      header: t("table.category"),
      render: (s) =>
        s.category ? (
          <Badge variant="outline" className="text-[11px]">
            {s.category}
          </Badge>
        ) : (
          <span className="text-xs text-muted-foreground">—</span>
        ),
    },
    {
      key: "status",
      header: tc("status"),
      render: (s) => {
        const enabled = s.enabled ?? true;
        return (
          <Badge variant={enabled ? "success" : "muted"} className="whitespace-nowrap text-[11px]">
            {enabled ? t("enabledShort") : t("disabledShort")}
          </Badge>
        );
      },
    },
    {
      key: "traders",
      header: t("table.traders"),
      align: "right",
      render: (s) => s.trader_count,
    },
    {
      key: "share",
      header: t("table.share"),
      align: "right",
      hideOnMobile: true,
      render: (s) => (
        <Badge variant="muted" className="text-[11px]">
          {totalTraders > 0 ? `${((s.trader_count / totalTraders) * 100).toFixed(1)}%` : "—"}
        </Badge>
      ),
    },
    {
      key: "actions",
      header: tc("actions"),
      align: "right",
      render: () => (
        <Button variant="ghost" size="sm" className="h-7 gap-1 px-2 text-[11px]">
          <Eye className="h-3 w-3" />
          {t("table.detail")}
        </Button>
      ),
    },
  ];

  return (
    <PageShell
      title={t("title")}
      description={t("description")}
      icon={<Boxes className="h-5 w-5" />}
      actions={
        <Button variant="outline" size="sm" onClick={() => void load()} disabled={loading && items.length === 0}>
          <RefreshCw className={cn("h-4 w-4", loading && items.length === 0 && "animate-spin")} />
          {tc("refresh")}
        </Button>
      }
    >
      {/* KPI 指标带 */}
      <KpiStrip
        items={[
          { label: t("kpi.total"), value: items.length },
          { label: t("kpi.filtered"), value: filtered.length },
          { label: t("kpi.enabled"), value: enabledCount, tone: "up" },
          { label: t("kpi.traders"), value: totalTraders },
        ]}
      />

      {/* 错误提示 */}
      {error ? (
        <div className="mb-4 flex items-center gap-2 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger">
          {error}
        </div>
      ) : null}

      {/* 工具栏:搜索 + 类别 + 状态 */}
      <Section variant="bare" className="mb-4">
        <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
          <div className="relative min-w-0 flex-1">
            <Search className="absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
            <Input
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
              placeholder={t("searchPlaceholder")}
              className="pl-8"
            />
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Select value={categoryFilter} onValueChange={setCategoryFilter}>
              <SelectTrigger className="h-9 w-[160px]">
                <SelectValue placeholder={t("table.category")} />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">{t("filterAllCategories")}</SelectItem>
                {categories.map((c) => (
                  <SelectItem key={c} value={c}>
                    {c}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <Select value={statusFilter} onValueChange={setStatusFilter}>
              <SelectTrigger className="h-9 w-[140px]">
                <SelectValue placeholder={tc("status")} />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">{t("filterAllStatus")}</SelectItem>
                <SelectItem value="enabled">{t("statusEnabled")}</SelectItem>
                <SelectItem value="disabled">{t("statusDisabled")}</SelectItem>
              </SelectContent>
            </Select>
          </div>
        </div>
      </Section>

      {/* 策略表格 */}
      <Section title={t("table.title")} icon={<Boxes className="h-4 w-4" />} padded={false}>
        <DataTable
          columns={columns}
          rows={filtered}
          rowKey={(s) => getStrategyId(s)}
          loading={loading && items.length === 0}
          emptyTitle={items.length === 0 ? t("table.empty") : t("table.emptyFilter")}
          onRowClick={(s) => setDetailTarget(s)}
        />
      </Section>

      {/* 策略详情 Dialog:点行展开 */}
      <Dialog open={detailTarget !== null} onOpenChange={(o) => !o && setDetailTarget(null)}>
        <DialogContent className="max-h-[90vh] max-w-2xl overflow-y-auto">
          <DialogHeader>
            <DialogTitle className="flex flex-wrap items-center gap-2 pr-8">
              <Boxes className="h-4 w-4 text-primary" />
              <span className="truncate">
                {detailTarget ? getStrategyName(detailTarget) : ""}
              </span>
              {detailTarget ? (
                (detailTarget.enabled ?? true) ? (
                  <Badge variant="success" className="text-[11px]">
                    {t("enabledShort")}
                  </Badge>
                ) : (
                  <Badge variant="muted" className="text-[11px]">
                    {t("disabledShort")}
                  </Badge>
                )
              ) : null}
            </DialogTitle>
            <DialogDescription>
              {t("detail.subtitle", { count: detailTarget?.trader_count ?? 0 })}
            </DialogDescription>
          </DialogHeader>

          {detailTarget ? (
            <div className="space-y-4 py-2">
              {/* 元信息(全部 Badge) */}
              <section className="space-y-2">
                <div className="flex items-center gap-1.5 text-xs font-medium text-foreground">
                  <Tag className="h-3.5 w-3.5 text-primary" />
                  {t("detail.meta")}
                </div>
                <div className="flex flex-wrap gap-1.5">
                  <Badge variant="outline" className="text-[11px]">
                    ID: {getStrategyId(detailTarget)}
                  </Badge>
                  {detailTarget.version ? (
                    <Badge variant="outline" className="text-[11px]">
                      v{detailTarget.version}
                    </Badge>
                  ) : null}
                  {detailTarget.author ? (
                    <Badge variant="info" className="text-[11px]">
                      {t("detail.authorPrefix")} {detailTarget.author}
                    </Badge>
                  ) : null}
                  {detailTarget.category ? (
                    <Badge variant="info" className="text-[11px]">
                      {detailTarget.category}
                    </Badge>
                  ) : null}
                  {Array.isArray(detailTarget.tags)
                    ? detailTarget.tags.map((tag) => (
                        <Badge key={tag} variant="muted" className="text-[11px]">
                          #{tag}
                        </Badge>
                      ))
                    : null}
                </div>
              </section>

              {/* 描述完整文本 */}
              {detailTarget.description ? (
                <section className="space-y-1.5">
                  <div className="text-xs font-medium text-foreground">{t("detail.description")}</div>
                  <p className="whitespace-pre-wrap text-sm text-foreground/90">
                    {detailTarget.description}
                  </p>
                </section>
              ) : null}

              {/* config_schema(JSON 美化) */}
              {detailTarget.config_schema ? (
                <section className="space-y-1.5">
                  <div className="text-xs font-medium text-foreground">Config Schema</div>
                  <pre className="max-h-60 overflow-auto rounded-md border border-border bg-muted/20 p-3 font-mono text-[11px] leading-relaxed">
                    {prettyJson(detailTarget.config_schema)}
                  </pre>
                </section>
              ) : null}

              {/* default_config(JSON 美化) */}
              {detailTarget.default_config ? (
                <section className="space-y-1.5">
                  <div className="text-xs font-medium text-foreground">Default Config</div>
                  <pre className="max-h-60 overflow-auto rounded-md border border-border bg-muted/20 p-3 font-mono text-[11px] leading-relaxed">
                    {prettyJson(detailTarget.default_config)}
                  </pre>
                </section>
              ) : null}

              {/* 启用/禁用 Switch + 复制 ID 按钮 */}
              <section className="flex flex-wrap items-center gap-3 border-t border-border pt-3">
                <div className="flex items-center gap-2">
                  <Switch
                    checked={detailTarget.enabled ?? true}
                    disabled={acting}
                    onCheckedChange={() => {
                      if (detailTarget) void toggleEnabled(detailTarget);
                    }}
                  />
                  <span className="text-xs text-muted-foreground">
                    {acting
                      ? t("detail.processing")
                      : (detailTarget.enabled ?? true)
                        ? t("statusEnabled")
                        : t("statusDisabled")}
                  </span>
                </div>
                <Button
                  variant="outline"
                  size="sm"
                  className="h-8 gap-1 text-xs"
                  onClick={() => void copyId(detailTarget)}
                >
                  <Copy className="h-3 w-3" />
                  {t("detail.copyId")}
                </Button>
              </section>
            </div>
          ) : null}

          <DialogFooter>
            <Button variant="outline" onClick={() => setDetailTarget(null)}>
              {tc("close")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </PageShell>
  );
}
