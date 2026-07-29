"""验证 LocalStopMonitor / GhostPatrol / PositionMonitor 三大监控链路状态。

读取:
1. LocalStopMonitor 内存中的监控条目数量与明细
2. GhostPatrol 巡检日志(最近 5 分钟)
3. PositionMonitor 状态(若存在)
4. DB 中 open 持仓的 protection_mode 分布

输出 JSON 报告。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from datetime import datetime, timedelta, timezone

# 设置日志
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("diag_verify_monitors")


async def main() -> None:
    report: dict = {
        "timestamp": datetime.now(tz=timezone.utc).isoformat(),
        "monitors": {},
    }

    # 1. LocalStopMonitor
    try:
        from risk.local_stop_monitor import LocalStopMonitor

        monitor = LocalStopMonitor.get_instance()
        entries = await monitor.list_entries()
        report["monitors"]["local_stop_monitor"] = {
            "available": True,
            "running": monitor._task is not None and not monitor._task.done(),
            "poll_interval_sec": monitor._poll_interval,
            "entries_count": len(entries),
            "entries": [
                {
                    "tenant_id": str(e.tenant_id),
                    "trader_id": str(e.trader_id) if e.trader_id else None,
                    "exchange_id": e.exchange_id,
                    "symbol": e.symbol,
                    "side": e.side,
                    "amount": float(e.amount),
                    "stop_loss": float(e.stop_loss) if e.stop_loss else None,
                    "take_profit": float(e.take_profit) if e.take_profit else None,
                    "is_testnet": e.is_testnet,
                    "triggered": e.triggered,
                    "trigger_reason": e.trigger_reason,
                    "close_attempts": e.close_attempts,
                }
                for e in entries
            ],
        }
    except Exception as exc:  # noqa: BLE001
        report["monitors"]["local_stop_monitor"] = {"available": False, "error": str(exc)}
        logger.exception("LocalStopMonitor 验证失败: %s", exc)

    # 2. GhostPatrol
    try:
        from positions.ghost_patrol import GhostPatrol

        patrol = GhostPatrol.get_instance()
        report["monitors"]["ghost_patrol"] = {
            "available": True,
            "running": patrol._task is not None and not patrol._task.done(),
            "poll_interval_sec": getattr(patrol, "_poll_interval", None),
        }
    except Exception as exc:  # noqa: BLE001
        report["monitors"]["ghost_patrol"] = {"available": False, "error": str(exc)}
        logger.exception("GhostPatrol 验证失败: %s", exc)

    # 3. PositionMonitor (若存在)
    try:
        from positions.position_monitor import PositionMonitor  # type: ignore

        pm = PositionMonitor.get_instance()
        report["monitors"]["position_monitor"] = {
            "available": True,
            "running": getattr(pm, "_task", None) is not None
            and not getattr(pm, "_task", None).done(),
        }
    except ImportError:
        report["monitors"]["position_monitor"] = {
            "available": False,
            "error": "module not found",
        }
    except Exception as exc:  # noqa: BLE001
        report["monitors"]["position_monitor"] = {"available": False, "error": str(exc)}
        logger.exception("PositionMonitor 验证失败: %s", exc)

    # 4. DB 持仓保护状态
    try:
        from common.db import AsyncSessionLocal
        from common.models import Position, PositionStatus
        from sqlalchemy import select, func

        async with AsyncSessionLocal() as session:
            total_q = await session.execute(
                select(func.count()).select_from(Position).where(
                    Position.status == PositionStatus.open
                )
            )
            total = int(total_q.scalar() or 0)

            prot_q = await session.execute(
                select(Position.protection_mode, func.count())
                .where(Position.status == PositionStatus.open)
                .group_by(Position.protection_mode)
            )
            prot_dist = {row[0] or "NULL": int(row[1]) for row in prot_q}

            no_prot_q = await session.execute(
                select(func.count()).select_from(Position).where(
                    Position.status == PositionStatus.open,
                    (Position.stop_loss_price.is_(None))
                    | (Position.take_profit_price.is_(None)),
                )
            )
            no_prot = int(no_prot_q.scalar() or 0)

        report["positions"] = {
            "open_total": total,
            "protection_mode_distribution": prot_dist,
            "missing_sl_or_tp": no_prot,
            "all_have_sl_tp": no_prot == 0,
        }
    except Exception as exc:  # noqa: BLE001
        report["positions"] = {"error": str(exc)}
        logger.exception("DB 持仓查询失败: %s", exc)

    print(json.dumps(report, indent=2, ensure_ascii=False, default=str))


if __name__ == "__main__":
    asyncio.run(main())
