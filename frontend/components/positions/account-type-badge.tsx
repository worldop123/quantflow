"use client";

/**
 * 账户类型徽章组件(solo-019 S-6, 2026-07-26)。
 *
 * 统一展示持仓/余额/订单条目的:
 * - 交易所徽章(如 BINANCE)
 * - 网络类型徽章(testnet=模拟盘橙色 / mainnet=真实盘绿色)
 * - 跳转交易所深链按钮(ExternalLink 图标,点击新窗口打开对应页面)
 *
 * 解决用户痛点:"系统显示有持仓,打开交易所看没有" —— 提供一键直达交易所
 * 对应持仓/余额页的链接,用户可立即验证数据真实性。
 *
 * 用法:
 * ```tsx
 * <AccountTypeBadge
 *   exchange={p.exchange}
 *   isTestnet={p.is_testnet}
 *   tradeType={p.trade_type}
 *   symbol={p.symbol}
 *   pageType="positions"
 * />
 * ```
 *
 * 设计:
 * - compact=true(默认):横向排列,适合表格单元格(桌面+移动)
 * - 外链按钮在未知交易所(exchange-deeplinks 返回 null)时自动隐藏
 * - testnet 徽章用 warning 色(橙色)突出,mainnet 用 success 色(绿色)
 *   让用户一眼区分"这是模拟盘数据"还是"真实盘数据"
 */

import { ExternalLink } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { useTranslations } from "next-intl";
import {
  getExchangePageUrl,
  isExchangeDeeplinkSupported,
} from "@/lib/exchange-deeplinks";
import { cn } from "@/lib/utils";

export interface AccountTypeBadgeProps {
  /** 交易所 ID(如 binance / okx / bybit)。 */
  exchange: string;
  /** 是否测试网(模拟盘)。 */
  isTestnet: boolean;
  /** 交易类型(影响持仓页选择:futures / spot / options)。 */
  tradeType?: string;
  /** 交易对(如 BTC/USDT,用于构造具体交易页)。 */
  symbol?: string;
  /** 跳转的页面类型:positions(持仓)/ balance(余额)/ orders(订单)。 */
  pageType?: "positions" | "balance" | "orders";
  /** 是否紧凑布局(隐藏交易所名,只显示网络徽章+外链)。默认 false。 */
  compact?: boolean;
  /** 额外 className。 */
  className?: string;
}

export function AccountTypeBadge({
  exchange,
  isTestnet,
  tradeType,
  symbol,
  pageType = "positions",
  compact = false,
  className,
}: AccountTypeBadgeProps) {
  const t = useTranslations("accountTypeBadge");

  // 生成深链 URL
  const url = getExchangePageUrl(pageType, {
    exchange,
    is_testnet: isTestnet,
    trade_type: tradeType,
    symbol,
  });
  const supported = isExchangeDeeplinkSupported(exchange);

  // 网络类型徽章颜色:模拟盘橙色突出,真实盘绿色
  const networkVariant = isTestnet ? "warning" : "success";
  const networkLabel = isTestnet ? t("testnet") : t("mainnet");

  return (
    <div className={cn("flex items-center gap-1.5 flex-wrap", className)}>
      {!compact && (
        <Badge variant="outline" className="font-mono uppercase text-[11px]">
          {exchange}
        </Badge>
      )}
      <Badge variant={networkVariant} className="text-[11px]">
        {networkLabel}
      </Badge>
      {supported && url && (
        <a
          href={url}
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex items-center text-muted-foreground hover:text-primary transition-colors"
          title={t("viewOnExchange", { exchange, network: networkLabel })}
          aria-label={`${t("viewOnExchange", { exchange, network: networkLabel })}`}
        >
          <ExternalLink className="h-3 w-3" />
        </a>
      )}
    </div>
  );
}
