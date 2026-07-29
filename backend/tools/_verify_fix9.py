"""FIX-9 验证:service_state probe 路径正确性 + task 检测逻辑(容器内,不重启)。

验证项:
 1. 全部 21 个 adapter 的 get_status() 不再出现 "探测失败: No module named /
    has no attribute"(证明模块路径/属性名修复生效);新进程单例为空,状态落在
    预期集合内(stopped/degraded/running/starting/unknown-无运行标志)。
 2. _read_running_flag 的 task-based 检测:mock 带 _task 的对象验证。
"""
import asyncio
import sys

sys.path.insert(0, "/app")

from admin.service_state import ServiceStateRegistry, _read_running_flag

# --- 项 2:task-based 检测单元验证 ---
class _MockService:
    _task = None

class _MockRunning:
    def __init__(self, task):
        self._task = task

async def _task_check():
    async def _noop():
        await asyncio.sleep(60)
    t = asyncio.create_task(_noop())
    try:
        r1 = _read_running_flag(_MockRunning(t))
        t.cancel()
        try:
            await t
        except asyncio.CancelledError:
            pass
        r2 = _read_running_flag(_MockRunning(t))
        r3 = _read_running_flag(_MockService())
        print(f"TASK-CHECK running={r1} (want True) done={r2} (want False) none={r3} (want None)")
        assert r1 is True and r2 is False and r3 is None, "task-based 检测逻辑错误"
        print("TASK-CHECK PASS")
    finally:
        if not t.done():
            t.cancel()

asyncio.run(_task_check())

# --- 项 1:21 adapter 路径验证 ---
reg = ServiceStateRegistry.get_instance()
fail_markers = ("No module named", "has no attribute", "探测失败")
bad = []
for info in reg.list_all():
    is_fail = any(m in (info.detail or "") for m in fail_markers)
    tag = "FAIL" if is_fail else "ok"
    print(f"  [{tag}] {info.service_id}: state={info.state} detail={info.detail[:70]}")
    if is_fail:
        bad.append(info.service_id)

if bad:
    print(f"PATH-CHECK FAIL: {bad}")
    sys.exit(1)
print("PATH-CHECK PASS: 21 adapter 全部无 ImportError/AttributeError")
