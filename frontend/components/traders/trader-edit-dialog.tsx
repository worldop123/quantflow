"use client";

/**
 * 交易员编辑对话框(solo-016 S-2)。
 *
 * 后端 PUT /api/v1/traders/{id} 已存在(trader_routes.py L436),前端此前无编辑入口。
 * 本组件提供可变字段编辑:name / risk_level / capital_usd / 止盈止损 / 三模型选择器。
 * 核心字段(exchange / trade_type / strategy_plugin)不可改,不在表单中展示。
 */

import { useEffect, useState } from "react";
import { useTranslations } from "next-intl";
import { Loader2, Save } from "lucide-react";

import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
  DialogFooter,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { toast } from "@/components/ui/toast";
import { tradersApi, type Trader, type TraderUpdateInput } from "@/lib/api";

interface TraderEditDialogProps {
  trader: Trader | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onSuccess: () => void;
}

export function TraderEditDialog({
  trader,
  open,
  onOpenChange,
  onSuccess,
}: TraderEditDialogProps) {
  const t = useTranslations("tradersPage");
  const [saving, setSaving] = useState(false);
  const [form, setForm] = useState<TraderUpdateInput>({});

  // 打开时用 trader 当前值填充表单
  useEffect(() => {
    if (trader) {
      setForm({
        name: trader.name,
        risk_level: trader.risk_level,
        capital_usd: trader.capital_usd,
        take_profit_pct: trader.take_profit_pct,
        stop_loss_pct: trader.stop_loss_pct,
        decision_model: trader.decision_model || trader.llm_model,
        analysis_model: trader.analysis_model || trader.llm_model,
        evolution_model: trader.evolution_model || trader.llm_model,
      });
    }
  }, [trader]);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!trader) return;
    setSaving(true);
    try {
      await tradersApi.update(trader.id, form);
      toast.success(t("editSuccess", { name: trader.name }));
      onOpenChange(false);
      onSuccess();
    } catch (err) {
      const msg = err instanceof Error ? err.message : t("editFailed");
      toast.error(msg);
    } finally {
      setSaving(false);
    }
  }

  if (!trader) return null;

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>{t("editTitle")}</DialogTitle>
          <DialogDescription>{t("editDescription")}</DialogDescription>
        </DialogHeader>
        <form onSubmit={handleSubmit} className="space-y-4">
          {/* 名称 */}
          <div className="space-y-1.5">
            <Label className="text-xs">{t("table.name")}</Label>
            <Input
              value={form.name ?? ""}
              onChange={(e) => setForm((f) => ({ ...f, name: e.target.value }))}
              required
              maxLength={128}
            />
          </div>

          {/* 风险等级 */}
          <div className="space-y-1.5">
            <Label className="text-xs">{t("table.riskLevel")}</Label>
            <Select
              value={form.risk_level ?? "medium"}
              onValueChange={(v) =>
                setForm((f) => ({ ...f, risk_level: v as Trader["risk_level"] }))
              }
            >
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="low">{t("riskLevel.low")}</SelectItem>
                <SelectItem value="medium">{t("riskLevel.medium")}</SelectItem>
                <SelectItem value="high">{t("riskLevel.high")}</SelectItem>
                <SelectItem value="extreme">{t("riskLevel.extreme")}</SelectItem>
              </SelectContent>
            </Select>
          </div>

          {/* 资金 */}
          <div className="space-y-1.5">
            <Label className="text-xs">{t("table.capital")} (USD)</Label>
            <Input
              type="number"
              min={0}
              step={100}
              value={form.capital_usd ?? 0}
              onChange={(e) =>
                setForm((f) => ({ ...f, capital_usd: Number(e.target.value) }))
              }
              required
            />
          </div>

          {/* 止盈止损 */}
          <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
            <div className="space-y-1.5">
              <Label className="text-xs">{t("takeProfit")} (%)</Label>
              <Input
                type="number"
                min={0}
                step={0.1}
                value={form.take_profit_pct ?? ""}
                onChange={(e) =>
                  setForm((f) => ({
                    ...f,
                    take_profit_pct: e.target.value
                      ? Number(e.target.value)
                      : undefined,
                  }))
                }
                placeholder="10"
              />
            </div>
            <div className="space-y-1.5">
              <Label className="text-xs">{t("stopLoss")} (%)</Label>
              <Input
                type="number"
                min={0}
                step={0.1}
                value={form.stop_loss_pct ?? ""}
                onChange={(e) =>
                  setForm((f) => ({
                    ...f,
                    stop_loss_pct: e.target.value
                      ? Number(e.target.value)
                      : undefined,
                  }))
                }
                placeholder="5"
              />
            </div>
          </div>

          {/* 模型选择器 */}
          <div className="space-y-1.5">
            <Label className="text-xs">{t("table.aiModel")}</Label>
            <Input
              value={form.decision_model ?? ""}
              onChange={(e) =>
                setForm((f) => ({
                  ...f,
                  decision_model: e.target.value,
                  analysis_model: e.target.value,
                  evolution_model: e.target.value,
                }))
              }
              placeholder="deepseek-v4-flash"
              className="font-mono text-xs"
            />
            <p className="text-[11px] text-muted-foreground">
              {t("editModelHint")}
            </p>
          </div>

          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              onClick={() => onOpenChange(false)}
              disabled={saving}
            >
              {t("cancel")}
            </Button>
            <Button type="submit" disabled={saving}>
              {saving ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Save className="h-4 w-4" />
              )}
              {t("save")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
