"use client";

/**
 * 手动下单 Dialog(testnet-trade 全链路验证入口)。
 *
 * 触发 ``POST /api/v1/traders/{id}/testnet-trade``,构造 AgentDecision 走
 * AI 决策 -> 风控 -> 下单 -> 回报 -> 持仓 全链路(testnet 标志从交易员配置透传,
 * 执行逻辑与实盘一致;无 API Key 时后端返回 400 并在 toast 提示)。
 *
 * 字段对齐后端 ``TestnetTradeRequest``:
 *   action: buy / sell / close
 *   side:   long / short(现货统一 long;close 时 long->卖出平多,short->买入平空)
 *   amount: > 0;price 为空则市价;take_profit / stop_loss 可选(挂条件单)。
 */

import { useState, useEffect } from "react";
import { Loader2, Send } from "lucide-react";

import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
  DialogDescription,
  DialogFooter,
  DialogClose,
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
import { executionApi, type Trader } from "@/lib/api";
import { toast } from "@/components/ui/toast";

type Action = "buy" | "sell" | "close";
type Side = "long" | "short";

export function ManualTradeDialog({
  trader,
  open,
  onOpenChange,
  onSuccess,
}: {
  trader: Trader;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onSuccess?: () => void;
}) {
  const [action, setAction] = useState<Action>("buy");
  const [symbol, setSymbol] = useState<string>("");
  const [side, setSide] = useState<Side>("long");
  const [amount, setAmount] = useState<string>("");
  const [price, setPrice] = useState<string>("");
  const [takeProfit, setTakeProfit] = useState<string>("");
  const [stopLoss, setStopLoss] = useState<string>("");
  const [reason, setReason] = useState<string>("manual-trade");
  const [submitting, setSubmitting] = useState(false);

  // 打开时重置表单 + 默认选中第一个交易对
  useEffect(() => {
    if (!open) return;
    setAction("buy");
    setSymbol(trader.symbols[0] ?? "");
    setSide(trader.trade_type === "futures" ? "long" : "long");
    setAmount("");
    setPrice("");
    setTakeProfit("");
    setStopLoss("");
    setReason("manual-trade");
  }, [open, trader.symbols, trader.trade_type]);

  // 现货仅允许 long(后端统一处理,前端锁定避免误选)
  const sideLocked = trader.trade_type === "spot";

  async function handleSubmit() {
    const amt = parseFloat(amount);
    if (!Number.isFinite(amt) || amt <= 0) {
      toast.error("数量必须为正数");
      return;
    }
    if (!symbol) {
      toast.error("请选择交易对");
      return;
    }
    setSubmitting(true);
    try {
      const resp = await executionApi.testnetTrade(trader.id, {
        action,
        symbol,
        side,
        amount: amt,
        price: price.trim() ? parseFloat(price) : null,
        take_profit: takeProfit.trim() ? parseFloat(takeProfit) : null,
        stop_loss: stopLoss.trim() ? parseFloat(stopLoss) : null,
        reason: reason.trim() || "manual-trade",
      });
      const executed = resp?.executed === true;
      if (executed) {
        toast.success(
          `下单成功:${action} ${amt} ${symbol}@${resp?.avg_price ?? "市价"} (${resp?.status ?? ""})`,
        );
      } else {
        toast.info(`未成交:${(resp?.reason as string) ?? "决策未触发下单"}`);
      }
      onOpenChange(false);
      onSuccess?.();
    } catch (err) {
      const msg = err instanceof Error ? err.message : "下单失败";
      toast.error(msg);
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-md">
        <DialogHeader>
          <DialogTitle>手动下单 · {trader.name}</DialogTitle>
          <DialogDescription>
            {trader.exchange} · {trader.testnet ? "模拟盘" : "实盘"} ·
            验证 AI 决策 → 风控 → 下单 → 回报全链路
          </DialogDescription>
        </DialogHeader>

        <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
          <div className="col-span-1 space-y-1.5">
            <Label htmlFor="mt-action">操作</Label>
            <Select value={action} onValueChange={(v) => setAction(v as Action)}>
              <SelectTrigger id="mt-action">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="buy">买入开多</SelectItem>
                <SelectItem value="sell">卖出开空</SelectItem>
                <SelectItem value="close">平仓</SelectItem>
              </SelectContent>
            </Select>
          </div>

          <div className="col-span-1 space-y-1.5">
            <Label htmlFor="mt-symbol">交易对</Label>
            <Select value={symbol} onValueChange={setSymbol}>
              <SelectTrigger id="mt-symbol">
                <SelectValue placeholder="选择交易对" />
              </SelectTrigger>
              <SelectContent>
                {trader.symbols.map((s) => (
                  <SelectItem key={s} value={s}>
                    {s}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          <div className="col-span-1 space-y-1.5">
            <Label htmlFor="mt-side">方向</Label>
            <Select
              value={side}
              onValueChange={(v) => setSide(v as Side)}
              disabled={sideLocked}
            >
              <SelectTrigger id="mt-side">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="long">多(long)</SelectItem>
                <SelectItem value="short">空(short)</SelectItem>
              </SelectContent>
            </Select>
          </div>

          <div className="col-span-1 space-y-1.5">
            <Label htmlFor="mt-amount">数量 *</Label>
            <Input
              id="mt-amount"
              type="number"
              step="any"
              min="0"
              placeholder="0.00"
              value={amount}
              onChange={(e) => setAmount(e.target.value)}
            />
          </div>

          <div className="col-span-1 space-y-1.5">
            <Label htmlFor="mt-price">限价(空=市价)</Label>
            <Input
              id="mt-price"
              type="number"
              step="any"
              min="0"
              placeholder="留空市价"
              value={price}
              onChange={(e) => setPrice(e.target.value)}
            />
          </div>

          <div className="col-span-1 space-y-1.5">
            <Label htmlFor="mt-tp">止盈价(可选)</Label>
            <Input
              id="mt-tp"
              type="number"
              step="any"
              min="0"
              placeholder="挂条件单"
              value={takeProfit}
              onChange={(e) => setTakeProfit(e.target.value)}
            />
          </div>

          <div className="col-span-1 space-y-1.5">
            <Label htmlFor="mt-sl">止损价(可选)</Label>
            <Input
              id="mt-sl"
              type="number"
              step="any"
              min="0"
              placeholder="挂条件单"
              value={stopLoss}
              onChange={(e) => setStopLoss(e.target.value)}
            />
          </div>

          <div className="col-span-2 space-y-1.5">
            <Label htmlFor="mt-reason">备注</Label>
            <Input
              id="mt-reason"
              placeholder="manual-trade"
              value={reason}
              onChange={(e) => setReason(e.target.value)}
            />
          </div>
        </div>

        <DialogFooter>
          <DialogClose asChild>
            <Button variant="outline" disabled={submitting}>
              取消
            </Button>
          </DialogClose>
          <Button onClick={handleSubmit} disabled={submitting}>
            {submitting ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <Send className="h-4 w-4" />
            )}
            提交下单
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
