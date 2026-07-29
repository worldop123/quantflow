"""交易所对账诊断脚本(solo-019 S-1)。

对比本地 DB(Position / Order 表)与交易所真实 API(fetch_positions / fetch_balance /
fetch_open_orders),量化漂移:phantom(本地有交易所无)与 missing(交易有本地无)。

用法(容器内):
    uv run python /app/tools/reconcile_audit.py
    uv run python /app/tools/reconcile_audit.py --tenant <tenant_id>  # 仅审计某租户

设计原则:
- 绝不 mock:所有交易所数据来自真实 ccxt 调用(经 ConnectionManager);
- 不修改任何状态:纯只读诊断,不标 closed、不撤单、不下单;
- 输出结构化对比表,便于人工判断 + 后续 S-3 自动对账循环复用对比逻辑。

来源参考:
- ccxt fetch_positions / fetch_balance / fetch_open_orders 统一 API
  https://docs.ccxt.com/#/?id=fetch-positions
- 长期回归脚本,保留在 backend/tools/(不删除)。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from common.db import AsyncSessionLocal
from common.models import ApiKey, Exchange, Order, Position, PositionStatus
from execution.connection_manager import get_connection_manager
from execution.exchange_adapter import (
    ExchangeAuthError,
    ExchangeError,
    TradeType,
)

# Order.status 在 DB 中是字符串列(非枚举,见 common/models.py:540),
# 业务枚举值定义在 execution.order_manager.OrderState,此处用字符串字面量避免循环导入。
_OPEN_ORDER_STATUSES: tuple[str, ...] = ("open", "partially_filled")

# Dust 阈值:交易所返回的极小余额(如 BTC 3.75e-09)视为 0(无持仓)。
# 否则本地 0.0003 vs 交易所 3.75e-09 会被误分类为 position_mismatch,
# 而非更准确的 phantom_position(本地有交易所实质无)。
# 1e-6 覆盖各所现货 dust 门槛(币安/OKX/Bybit dust 通常 < 1e-6)。
_DUST_THRESHOLD: float = 1e-6

logger = logging.getLogger("reconcile_audit")
logging.basicConfig(
    level=logging.WARNING,
    format="%(asctime)s [%(levelname)s] %(name)s | %(message)s",
)

# 稳定币不计为持仓(与 BalanceAggregator / PositionAggregator 一致)
_STABLECOIN_ASSETS = {
    "USDT", "USDC", "BUSD", "USD", "DAI", "TUSD", "FDUSD",
    "USDS", "SUSDS", "USDP", "GUSD", "PAX",
}


# ---------------- 数据结构 ----------------


@dataclass
class ExchangeState:
    """某交易所某账户(testnet/mainnet)的真实状态快照。"""

    exchange: str
    is_testnet: bool
    # 交易所真实持仓(symbols)
    remote_positions: list[dict[str, Any]] = field(default_factory=list)
    # 交易所真实余额(非稳定币资产)
    remote_balances: list[dict[str, Any]] = field(default_factory=list)
    # 交易所真实未成交订单
    remote_open_orders: list[dict[str, Any]] = field(default_factory=list)
    # 拉取错误(连接失败 / 鉴权失败 / 等);None 表示成功
    error: str | None = None
    # 拉取耗时(秒)
    elapsed_sec: float = 0.0


@dataclass
class LocalState:
    """本地 DB 的持仓/订单快照(同租户同交易所同 testnet)。"""

    positions: list[Position] = field(default_factory=list)
    orders: list[Order] = field(default_factory=list)


@dataclass
class DiffItem:
    """单条差异。"""

    kind: str  # phantom_position / missing_position / phantom_order / balance_mismatch
    exchange: str
    is_testnet: bool
    symbol: str
    side: str
    local_amount: float = 0.0
    remote_amount: float = 0.0
    detail: str = ""


@dataclass
class TenantReport:
    """单租户对账报告。"""

    tenant_id: str
    exchanges: list[dict[str, Any]] = field(default_factory=list)
    diffs: list[DiffItem] = field(default_factory=list)
    summary: dict[str, int] = field(default_factory=dict)


# ---------------- 拉取交易所真实状态 ----------------


async def fetch_exchange_state(
    tenant_id: uuid.UUID,
    exchange: Exchange,
    is_testnet: bool,
) -> ExchangeState:
    """拉取某交易所某账户的真实持仓/余额/未成交订单。"""
    import time

    cm = get_connection_manager()
    state = ExchangeState(exchange=exchange.value, is_testnet=is_testnet)
    t0 = time.perf_counter()

    try:
        conn = await cm.get_connection(tenant_id, exchange, is_testnet)
    except ExchangeAuthError as exc:
        state.error = f"鉴权失败: {exc}"
        state.elapsed_sec = time.perf_counter() - t0
        return state
    except ExchangeError as exc:
        state.error = f"连接失败: {exc}"
        state.elapsed_sec = time.perf_counter() - t0
        return state
    except Exception as exc:  # noqa: BLE001
        state.error = f"连接异常: {exc}"
        state.elapsed_sec = time.perf_counter() - t0
        return state

    adapter = conn.adapter
    ex_id = exchange.value

    # 1) 合约持仓(fetch_positions)
    try:
        positions = await adapter.get_positions(ex_id, TradeType.futures)
        for p in positions:
            state.remote_positions.append(
                {
                    "symbol": p.symbol,
                    "side": p.side or "flat",
                    "amount": float(p.amount or 0),
                    "entry_price": float(p.entry_price) if p.entry_price else None,
                    "unrealized_pnl": float(p.unrealized_pnl or 0),
                }
            )
    except ExchangeAuthError as exc:
        state.error = f"拉持仓鉴权失败: {exc}"
        state.elapsed_sec = time.perf_counter() - t0
        return state
    except ExchangeError as exc:
        state.remote_positions = []  # 降级为空
        logger.warning("拉取 %s 持仓失败(降级空): %s", ex_id, exc)
    except Exception as exc:  # noqa: BLE001
        logger.warning("拉取 %s 持仓异常(降级空): %s", ex_id, exc)

    # 2) 现货余额(作为 long 持仓)
    try:
        balances = await adapter.get_balance(ex_id, TradeType.spot)
        for b in balances:
            if b.total <= 0:
                continue
            asset = b.asset.upper()
            if asset in _STABLECOIN_ASSETS:
                continue
            state.remote_balances.append(
                {
                    "asset": b.asset,
                    "symbol": f"{b.asset}/USDT",
                    "amount": float(b.total),
                    "free": float(b.free),
                    "used": float(b.used),
                }
            )
    except ExchangeError as exc:
        logger.warning("拉取 %s 现货余额失败(降级空): %s", ex_id, exc)
    except Exception as exc:  # noqa: BLE001
        logger.warning("拉取 %s 现货余额异常(降级空): %s", ex_id, exc)

    # 3) 未成交订单(走 adapter 统一方法,返回 list[OrderResponse])
    # 不直接调裸 ccxt,与 PositionAggregator 路径保持一致,确保 testnet/代理/限流统一。
    try:
        open_orders = await adapter.get_open_orders(ex_id, None)
        for o in open_orders:
            raw = o.raw or {}
            state.remote_open_orders.append(
                {
                    "id": str(o.order_id or o.client_order_id or ""),
                    "symbol": o.symbol or raw.get("symbol", ""),
                    "side": raw.get("side", ""),
                    "type": raw.get("type", ""),
                    "amount": float(raw.get("amount", 0)),
                    "filled": float(o.filled_amount or 0),
                    "price": float(raw["price"]) if raw.get("price") else o.avg_price,
                    "status": o.status,
                }
            )
    except ExchangeAuthError as exc:
        # 鉴权失败已在前置 get_positions 阶段返回;此处兜底记录
        logger.warning("拉取 %s 未成交订单鉴权失败(降级空): %s", ex_id, exc)
    except ExchangeError as exc:
        logger.warning("拉取 %s 未成交订单失败(降级空): %s", ex_id, exc)
    except Exception as exc:  # noqa: BLE001
        logger.warning("拉取 %s 未成交订单异常(降级空): %s", ex_id, exc)

    state.elapsed_sec = time.perf_counter() - t0
    return state


# ---------------- 拉取本地 DB 状态 ----------------


async def fetch_local_state(
    tenant_id: uuid.UUID,
    exchange: Exchange,
    is_testnet: bool,
) -> LocalState:
    """拉取本地 DB 的 Position + Order(同租户同交易所同 testnet 的 open 行)。"""
    local = LocalState()
    async with AsyncSessionLocal() as session:
        # 本地 open 持仓
        pos_result = await session.execute(
            select(Position).where(
                Position.tenant_id == tenant_id,
                Position.exchange == exchange,
                Position.status == PositionStatus.open,
            )
        )
        local.positions = list(pos_result.scalars().all())

        # 本地未终结订单(open / partially_filled)—— Order.status 是字符串列
        order_result = await session.execute(
            select(Order).where(
                Order.tenant_id == tenant_id,
                Order.exchange == exchange,
                Order.status.in_(_OPEN_ORDER_STATUSES),
            )
        )
        local.orders = list(order_result.scalars().all())
    return local


# ---------------- 对比 ----------------


def _norm_symbol(s: str) -> str:
    """归一化 symbol:BTC/USDT:USDT -> BTC/USDT;统一大写。"""
    if not s:
        return ""
    base = s.split(":")[0]
    return base.upper()


def _norm_side(s: str | None) -> str:
    if not s:
        return "flat"
    v = s.lower()
    if v in ("long", "short", "flat"):
        return v
    # buy -> long, sell -> short(订单侧转持仓侧)
    if v == "buy":
        return "long"
    if v == "sell":
        return "short"
    return "flat"


def compare_state(
    exchange: str,
    is_testnet: bool,
    remote: ExchangeState,
    local: LocalState,
) -> list[DiffItem]:
    """对比单所单账户,返回差异列表。"""
    diffs: list[DiffItem] = []
    if remote.error is not None:
        # 拉取失败,无法对比(不算漂移,但需标记)
        return diffs

    # ---- 持仓对比(合约 + 现货) ----
    # 交易所持仓按 (symbol, side) 索引
    remote_pos_map: dict[tuple[str, str], float] = {}
    for p in remote.remote_positions:
        sym = _norm_symbol(p["symbol"])
        side = _norm_side(p["side"])
        remote_pos_map[(sym, side)] = remote_pos_map.get((sym, side), 0.0) + float(
            p["amount"]
        )
    # 现货余额作为 long 持仓
    for b in remote.remote_balances:
        sym = _norm_symbol(b["symbol"])
        remote_pos_map[(sym, "long")] = remote_pos_map.get((sym, "long"), 0.0) + float(
            b["amount"]
        )

    # 本地持仓按 (symbol, side) 索引
    local_pos_map: dict[tuple[str, str], float] = {}
    for p in local.positions:
        sym = _norm_symbol(p.symbol)
        side = _norm_side(p.side)
        local_pos_map[(sym, side)] = local_pos_map.get((sym, side), 0.0) + float(
            p.amount or 0
        )

    all_keys = set(remote_pos_map) | set(local_pos_map)
    for key in all_keys:
        sym, side = key
        local_amt = local_pos_map.get(key, 0.0)
        remote_amt = remote_pos_map.get(key, 0.0)
        # 2026-07-26 FIX:dust 归零 —— 交易所返回的极小余额(粉尘,如 BTC 3.75e-09)
        # 实质是"几乎为 0",应视为无持仓。否则本地 0.0003 vs 交易所 3.75e-09 会被
        # 误分类为 position_mismatch,而非更准确的 phantom_position(本地有交易所实质无)。
        # 阈值 1e-6:覆盖各所 dust 门槛(币安/OKX/Bybit 现货 dust 通常 < 1e-6)。
        if abs(local_amt) < _DUST_THRESHOLD:
            local_amt = 0.0
        if abs(remote_amt) < _DUST_THRESHOLD:
            remote_amt = 0.0
        # 差异 > 1e-8 才算漂移(避免浮点噪声)
        if abs(local_amt - remote_amt) < 1e-8:
            continue
        if local_amt > 0 and remote_amt <= 0:
            # phantom:本地有,交易所无
            diffs.append(
                DiffItem(
                    kind="phantom_position",
                    exchange=exchange,
                    is_testnet=is_testnet,
                    symbol=sym,
                    side=side,
                    local_amount=local_amt,
                    remote_amount=remote_amt,
                    detail="本地有持仓但交易所无 → phantom",
                )
            )
        elif local_amt <= 0 and remote_amt > 0:
            # missing:交易所有,本地无
            diffs.append(
                DiffItem(
                    kind="missing_position",
                    exchange=exchange,
                    is_testnet=is_testnet,
                    symbol=sym,
                    side=side,
                    local_amount=local_amt,
                    remote_amount=remote_amt,
                    detail="交易所有持仓但本地无 → missing(外部开仓?)",
                )
            )
        else:
            # 数量不一致
            diffs.append(
                DiffItem(
                    kind="position_mismatch",
                    exchange=exchange,
                    is_testnet=is_testnet,
                    symbol=sym,
                    side=side,
                    local_amount=local_amt,
                    remote_amount=remote_amt,
                    detail=f"数量不一致:本地 {local_amt} vs 交易所 {remote_amt}",
                )
            )

    # ---- 未成交订单对比 ----
    local_order_ids = {str(o.client_order_id or o.id) for o in local.orders}
    remote_order_ids = {str(o["id"]) for o in remote.remote_open_orders if o["id"]}
    # 交易所有的订单本地无
    for o in remote.remote_open_orders:
        oid = str(o["id"]) if o["id"] else ""
        if oid and oid not in local_order_ids:
            diffs.append(
                DiffItem(
                    kind="missing_order",
                    exchange=exchange,
                    is_testnet=is_testnet,
                    symbol=o["symbol"],
                    side=o["side"],
                    remote_amount=float(o["amount"]),
                    detail=f"交易所有未成交订单但本地无:oid={oid}",
                )
            )
    # 本地有的订单交易所无(可能已成交/撤销但本地未更新)
    for o in local.orders:
        oid = str(o.client_order_id or o.id)
        if oid and oid not in remote_order_ids:
            diffs.append(
                DiffItem(
                    kind="phantom_order",
                    exchange=exchange,
                    is_testnet=is_testnet,
                    symbol=o.symbol,
                    side=o.side,
                    local_amount=float(o.amount or 0),
                    detail=f"本地有未成交订单但交易所无(可能已成交/撤销未同步):oid={oid}",
                )
            )

    return diffs


# ---------------- 主流程 ----------------


async def audit_tenant(tenant_id: uuid.UUID) -> TenantReport:
    """审计单租户所有交易所账户。"""
    report = TenantReport(tenant_id=str(tenant_id))

    # 枚举所有 (exchange, is_testnet) 组合
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(ApiKey.exchange, ApiKey.is_testnet)
            .where(ApiKey.tenant_id == tenant_id)
            .distinct()
        )
        accounts = [(row[0], row[1]) for row in result.all()]

    if not accounts:
        print(f"  [warn] 租户 {tenant_id} 无已托管 ApiKey,跳过")
        report.summary = {"accounts": 0}
        return report

    print(f"\n=== 审计租户 {tenant_id}({len(accounts)} 个交易所账户)===")

    for exchange, is_testnet in accounts:
        ex_id = exchange.value
        tag = "testnet" if is_testnet else "mainnet"
        print(f"\n--- {ex_id} ({tag}) ---")

        remote = await fetch_exchange_state(tenant_id, exchange, is_testnet)
        if remote.error:
            print(f"  [ERROR] 拉取交易所失败({remote.elapsed_sec:.2f}s): {remote.error}")
            report.exchanges.append(
                {
                    "exchange": ex_id,
                    "is_testnet": is_testnet,
                    "error": remote.error,
                    "remote_positions": 0,
                    "remote_balances": 0,
                    "remote_open_orders": 0,
                    "local_open_positions": 0,
                    "local_open_orders": 0,
                    "diffs": 0,
                }
            )
            continue

        local = await fetch_local_state(tenant_id, exchange, is_testnet)
        diffs = compare_state(ex_id, is_testnet, remote, local)

        print(f"  交易所真实:持仓 {len(remote.remote_positions)} + 余额 {len(remote.remote_balances)} + 未成交订单 {len(remote.remote_open_orders)}(耗时 {remote.elapsed_sec:.2f}s)")
        print(f"  本地 DB  :open 持仓 {len(local.positions)} + open 订单 {len(local.orders)}")
        print(f"  差异     :{len(diffs)} 条")

        if diffs:
            for d in diffs:
                icon = "👻" if "phantom" in d.kind else ("❓" if "missing" in d.kind else "⚠️")
                print(f"    {icon} [{d.kind}] {d.symbol} {d.side}: {d.detail}")

        report.diffs.extend(diffs)
        report.exchanges.append(
            {
                "exchange": ex_id,
                "is_testnet": is_testnet,
                "error": None,
                "remote_positions": len(remote.remote_positions),
                "remote_balances": len(remote.remote_balances),
                "remote_open_orders": len(remote.remote_open_orders),
                "local_open_positions": len(local.positions),
                "local_open_orders": len(local.orders),
                "diffs": len(diffs),
            }
        )

    # 汇总
    summary: dict[str, int] = {
        "accounts": len(accounts),
        "phantom_position": sum(1 for d in report.diffs if d.kind == "phantom_position"),
        "missing_position": sum(1 for d in report.diffs if d.kind == "missing_position"),
        "position_mismatch": sum(1 for d in report.diffs if d.kind == "position_mismatch"),
        "phantom_order": sum(1 for d in report.diffs if d.kind == "phantom_order"),
        "missing_order": sum(1 for d in report.diffs if d.kind == "missing_order"),
        "total_diffs": len(report.diffs),
        "errored_accounts": sum(1 for e in report.exchanges if e["error"]),
    }
    report.summary = summary
    return report


async def main() -> int:
    parser = argparse.ArgumentParser(description="交易所对账诊断")
    parser.add_argument("--tenant", help="仅审计指定 tenant_id(默认全部 super_admin 租户)")
    args = parser.parse_args()

    cm = get_connection_manager()
    try:
        return await _main_impl(args)
    finally:
        # 2026-07-26 FIX:脚本退出前必须关闭所有 ccxt 连接,否则大量 "Unclosed connector"
        # 警告刷屏 + aiohttp 连接句柄泄漏(诊断脚本独立运行不复用主服务连接池)。
        await cm.close_all()


async def _main_impl(args: argparse.Namespace) -> int:
    """``main`` 的实际实现(分离以包裹 close_all 兜底)。"""
    # 确定审计哪些租户:有持仓/订单的租户
    async with AsyncSessionLocal() as session:
        if args.tenant:
            tenant_ids = [uuid.UUID(args.tenant)]
        else:
            # 取所有有 ApiKey 的租户(去重)
            result = await session.execute(
                select(ApiKey.tenant_id).distinct()
            )
            tenant_ids = [row[0] for row in result.all()]

    if not tenant_ids:
        print("[audit] 无任何租户有 ApiKey 配置,无可审计内容")
        return 0

    print(f"[audit] 将审计 {len(tenant_ids)} 个租户")
    all_reports: list[TenantReport] = []
    for tid in tenant_ids:
        rep = await audit_tenant(tid)
        all_reports.append(rep)

    # 汇总打印
    print("\n" + "=" * 72)
    print("=== 全局汇总 ===")
    print("=" * 72)
    total_phantom = 0
    total_missing = 0
    total_mismatch = 0
    total_phantom_order = 0
    total_missing_order = 0
    total_errors = 0
    for rep in all_reports:
        s = rep.summary
        print(
            f"租户 {rep.tenant_id[:8]}...: "
            f"👻phantom_pos={s.get('phantom_position', 0)} "
            f"❓missing_pos={s.get('missing_position', 0)} "
            f"⚠️mismatch={s.get('position_mismatch', 0)} "
            f"👻phantom_ord={s.get('phantom_order', 0)} "
            f"❓missing_ord={s.get('missing_order', 0)} "
            f"❌errors={s.get('errored_accounts', 0)}"
        )
        total_phantom += s.get("phantom_position", 0)
        total_missing += s.get("missing_position", 0)
        total_mismatch += s.get("position_mismatch", 0)
        total_phantom_order += s.get("phantom_order", 0)
        total_missing_order += s.get("missing_order", 0)
        total_errors += s.get("errored_accounts", 0)

    print("-" * 72)
    print(
        f"总计:phantom 持仓={total_phantom}, missing 持仓={total_missing}, "
        f"数量不一致={total_mismatch}, phantom 订单={total_phantom_order}, "
        f"missing 订单={total_missing_order}, 拉取失败账户={total_errors}"
    )
    print("=" * 72)

    if total_phantom > 0:
        print(f"\n⚠️  发现 {total_phantom} 个 phantom 持仓(本地有交易所无)—— 这就是用户报告的'系统显示但交易所没有'!")
    if total_missing > 0:
        print(f"\n⚠️  发现 {total_missing} 个 missing 持仓(交易所有本地无)—— 外部开仓或本地同步丢失!")
    if total_errors > 0:
        print(f"\n❌  {total_errors} 个账户拉取交易所失败 —— 鉴权失败/连接异常,需检查 API Key!")

    # 输出 JSON 详情到 stdout(便于后续脚本解析)
    report_json = {
        "generated_at": datetime.now(tz=timezone.utc).isoformat(),
        "tenants": [
            {
                "tenant_id": r.tenant_id,
                "summary": r.summary,
                "exchanges": r.exchanges,
                "diffs": [asdict(d) for d in r.diffs],
            }
            for r in all_reports
        ],
        "totals": {
            "phantom_position": total_phantom,
            "missing_position": total_missing,
            "position_mismatch": total_mismatch,
            "phantom_order": total_phantom_order,
            "missing_order": total_missing_order,
            "errored_accounts": total_errors,
        },
    }
    # 写到文件供后续分析
    out_path = "/tmp/reconcile_audit_report.json"
    try:
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(report_json, f, ensure_ascii=False, indent=2, default=str)
        print(f"\n[audit] JSON 详情已写入 {out_path}")
    except Exception as exc:  # noqa: BLE001
        print(f"[audit] 写 JSON 失败: {exc}")

    # 退出码:有 phantom/missing/mismatch 返回 1(便于 CI 检测)
    return 1 if (total_phantom + total_missing + total_mismatch) > 0 else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
