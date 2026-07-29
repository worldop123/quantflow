"""诊断脚本:检查 TraderEngine 内存中 worker 状态 + 任务是否存活。

排查:DB 显示 running,但无新决策产生。检查 worker 协程是否真正在跑。
"""
from __future__ import annotations

import asyncio
import logging

logging.basicConfig(level=logging.INFO)


async def main() -> None:
    from ai.trader_engine import TraderEngine

    engine = TraderEngine.get_instance()
    workers = engine._workers  # 直接访问内存 dict
    print(f"=== TraderEngine 内存中 worker 数量: {len(workers)} ===")
    for tid, w in workers.items():
        task = w.task
        print(f"\n--- trader {tid} ---")
        print(f"  name            : {w.trader.name}")
        print(f"  symbols         : {w.trader.symbols}")
        print(f"  decision_interval: {w.decision_interval}s")
        print(f"  paused          : {not w.pause_event.is_set()}")
        print(f"  strategy        : {type(w.strategy).__name__ if w.strategy else None}")
        print(f"  ai_engine       : {type(w.ai_engine).__name__ if w.ai_engine else None}")
        print(f"  effective_symbols: {w.effective_symbols}")
        print(f"  timeframes      : {w.timeframes}")
        print(f"  task            : {task}")
        if task is not None:
            print(f"  task.done()     : {task.done()}")
            print(f"  task.cancelled(): {task.cancelled()}")
            if task.done():
                exc = task.exception()
                print(f"  task.exception(): {exc!r}")
                if exc:
                    import traceback
                    print("  traceback:")
                    print("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))
            else:
                # 任务正在运行,检查最近一次决策时间
                print(f"  task is RUNNING (not done)")

    # 额外:检查正在运行的 asyncio 任务
    print("\n=== 当前所有 asyncio 任务 (trader 相关) ===")
    current = asyncio.current_task()
    for t in asyncio.all_tasks():
        if t is current:
            continue
        name = t.get_name()
        if "trader" in name.lower() or "worker" in name.lower():
            print(f"  {name}: done={t.done()} cancelled={t.cancelled()}")


if __name__ == "__main__":
    asyncio.run(main())
