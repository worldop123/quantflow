"""应用生命周期管理:零停机滚动更新与优雅启停。

职责:
- **startup**:连接池 / 缓存 / 插件 / 后台任务初始化;耗时项放到后台任务,
  不阻塞主进程就绪(尽快通过 /ready 探针);
- **shutdown**:收到 SIGTERM / lifespan 退出时进入优雅关闭:
    1. 标记 ``is_shutting_down=True`` 拒绝新请求(供中间件 / 决策循环轮询);
    2. 等待在途订单 / 决策完成(通过注册的 inflight tracker),超时强退;
    3. 反向停止后台任务 → 关闭连接 → 关闭 Redis;
- **信号处理**:在主线程注册 SIGTERM / SIGINT,触发优雅关闭标志。

设计为可组合:``setup_lifecycle`` 返回 ``LifecycleManager`` 与 ASGI lifespan
上下文管理器。组件通过 ``register_shutdown_hook`` / ``track_inflight`` 参与
优雅关闭,无需侵入 FastAPI 应用结构。

向后兼容:``main.py`` 现有 lifespan 可继续直接使用;本模块提供更结构化的
关闭编排供其选用。
"""

from __future__ import annotations

import asyncio
import logging
import signal
import sys
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any, Awaitable, Callable

logger = logging.getLogger(__name__)

# 优雅关闭等待在途请求 / 订单的最长时间(秒);超时后强制退出
DEFAULT_SHUTDOWN_GRACE_SEC: float = 30.0
# 优雅关闭轮询 inflight 计数的间隔(秒)
_SHUTDOWN_POLL_SEC: float = 0.5

# Shutdown hook 类型:无参协程,异常被吞掉(不阻断后续 hook)
ShutdownHook = Callable[[], Awaitable[None]]
# Inflight tracker:返回当前在途(订单 / 决策)数量;<=0 表示可安全关闭
InflightTracker = Callable[[], int]


class LifecycleManager:
    """应用生命周期管理器(单例)。

    组件通过以下接口参与优雅关闭:
    - ``register_shutdown_hook(name, hook)``:注册关闭回调,按注册逆序执行;
    - ``track_inflight(name, tracker)``:注册在途计数器,关闭时等待其归零;
    - ``is_shutting_down``:属性,中间件 / 决策循环据此拒绝新请求。

    主线程在收到 SIGTERM 时调用 ``request_shutdown`` 触发关闭流程。
    """

    _instance: LifecycleManager | None = None

    def __init__(self) -> None:
        self._shutdown_hooks: list[tuple[str, ShutdownHook]] = []
        self._inflight_trackers: dict[str, InflightTracker] = {}
        self._shutting_down = False
        self._shutdown_event = asyncio.Event()
        self._signal_installed = False

    @classmethod
    def get_instance(cls) -> LifecycleManager:
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        cls._instance = None

    # ---- 状态查询 ----

    @property
    def is_shutting_down(self) -> bool:
        """是否正在优雅关闭(中间件据此拒绝新决策 / 下单)。"""
        return self._shutting_down

    def is_ready(self) -> bool:
        """就绪探针:未在关闭中即就绪(存活探针由进程本身保证)。"""
        return not self._shutting_down

    # ---- 注册接口 ----

    def register_shutdown_hook(self, name: str, hook: ShutdownHook) -> None:
        """注册关闭回调(后注册者先执行,LIFO)。

        hook 应为无参 async 函数;异常被吞掉并记录,不阻断后续 hook。
        """
        self._shutdown_hooks.append((name, hook))

    def track_inflight(self, name: str, tracker: InflightTracker) -> None:
        """注册在途计数器(如未完成订单数);关闭时等待全部归零或超时。"""
        self._inflight_trackers[name] = tracker

    # ---- 信号处理 ----

    def install_signal_handlers(self) -> None:
        """在主线程注册 SIGTERM / SIGINT 处理器(仅一次)。

        Windows 平台 asyncio 的信号支持有限,此处做平台兼容:
        - POSIX:add_signal_handler;
        - Windows:回退 signal.signal(SIGTERM/SIGBREAK),仅设置标志。
        重复调用幂等(已安装则跳过)。
        """
        if self._signal_installed:
            return
        self._signal_installed = True
        loop = asyncio.get_event_loop()
        # SIGTERM 是 K8s 滚动更新的标准信号;SIGINT 用于本地 Ctrl+C
        sigs = [signal.SIGTERM]
        if sys.platform != "win32":
            sigs.append(signal.SIGINT)
            for sig in sigs:
                try:
                    loop.add_signal_handler(sig, self.request_shutdown)
                except (NotImplementedError, RuntimeError) as exc:
                    logger.warning("[lifecycle] 注册信号 %s 失败: %s", sig, exc)
        else:
            # Windows:add_signal_handler 不可用,回退 signal.signal
            def _handler(signum: int, frame: Any) -> None:  # noqa: ARG001
                logger.info("[lifecycle] 收到信号 %s,触发优雅关闭", signum)
                self.request_shutdown()

            for sig in (signal.SIGTERM, signal.SIGINT):
                try:
                    signal.signal(sig, _handler)
                except (OSError, ValueError) as exc:
                    logger.warning("[lifecycle] 注册信号 %s 失败: %s", sig, exc)

    # ---- 关闭流程 ----

    def request_shutdown(self) -> None:
        """触发优雅关闭(信号 / 路由 / 显式调用均可)。

        幂等:重复调用安全(已标记则直接返回)。
        """
        if self._shutting_down:
            return
        self._shutting_down = True
        logger.warning("[lifecycle] 进入优雅关闭流程,拒绝新请求")
        try:
            self._shutdown_event.set()
        except RuntimeError:
            # 无事件循环场景(信号处理线程),仅设置标志即可
            pass

    async def wait_for_shutdown(self) -> None:
        """阻塞直到关闭被请求(供后台任务 / 主循环使用)。"""
        await self._shutdown_event.wait()

    async def graceful_shutdown(self, grace_sec: float = DEFAULT_SHUTDOWN_GRACE_SEC) -> None:
        """执行优雅关闭:等待在途归零 -> 执行 shutdown hooks。

        Args:
            grace_sec: 等待在途请求的最长秒数;超时后强制进入 hooks 执行。
        """
        logger.info("[lifecycle] 开始优雅关闭,grace=%.1fs", grace_sec)
        # 1) 等待在途(订单 / 决策)归零
        await self._drain_inflight(grace_sec)
        # 2) 执行 shutdown hooks(LIFO 逆序)
        for name, hook in reversed(self._shutdown_hooks):
            try:
                await asyncio.wait_for(hook(), timeout=grace_sec)
            except asyncio.TimeoutError:
                logger.warning("[lifecycle] shutdown hook %s 超时(%.1fs)", name, grace_sec)
            except Exception as exc:  # noqa: BLE001 - 单 hook 异常不阻断后续
                logger.warning("[lifecycle] shutdown hook %s 异常: %s", name, exc)
        logger.info("[lifecycle] 优雅关闭完成")

    async def _drain_inflight(self, grace_sec: float) -> None:
        """等待所有 inflight tracker 归零或超时。"""
        if not self._inflight_trackers:
            return
        deadline = asyncio.get_event_loop().time() + grace_sec
        while True:
            total = sum(max(0, t()) for t in self._inflight_trackers.values())
            if total <= 0:
                logger.info("[lifecycle] 在途请求已全部完成")
                return
            if asyncio.get_event_loop().time() >= deadline:
                logger.warning(
                    "[lifecycle] 等待在途超时(剩余 %d),强制进入关闭 hooks", total,
                )
                return
            logger.info("[lifecycle] 等待 %d 个在途请求完成...", total)
            await asyncio.sleep(_SHUTDOWN_POLL_SEC)


# ---------------- ASGI lifespan 集成 ----------------


def setup_lifecycle(
    app: Any = None,  # noqa: ARG001 - 保留以对齐调用方签名(app 可选)
    *,
    install_signals: bool = True,
    grace_sec: float = DEFAULT_SHUTDOWN_GRACE_SEC,
) -> LifecycleManager:
    """初始化生命周期管理并安装信号处理器。

    返回 ``LifecycleManager`` 单例。组件应在应用启动前调用本函数,并通过
   返回的 manager 注册 shutdown hook / inflight tracker。

    本函数不接管 FastAPI lifespan(保持 ``main.py`` 现有 lifespan 不变),
    仅确保信号处理与关闭标志就位。``main.py`` 的 lifespan 退出分支可调用
    ``manager.graceful_shutdown()`` 完成在途等待。

    Args:
        app: FastAPI 应用(保留参数,当前未直接使用;预留扩展)。
        install_signals: 是否安装 SIGTERM/SIGINT 处理器(默认 True)。
        grace_sec: 优雅关闭等待秒数(存入 manager 供后续使用)。
    """
    manager = LifecycleManager.get_instance()
    if install_signals:
        manager.install_signal_handlers()
    # grace_sec 通过 graceful_shutdown(grace_sec) 调用时传入,此处仅记录默认值
    manager._default_grace_sec = grace_sec  # type: ignore[attr-defined]
    return manager


@asynccontextmanager
async def lifespan_context(app: Any = None) -> AsyncGenerator[None, None]:  # noqa: ARG001
    """独立的 ASGI lifespan 上下文管理器(可选使用)。

    若 ``main.py`` 希望委托给本模块管理生命周期,可::

        from common.lifecycle import lifespan_context
        app = FastAPI(lifespan=lifespan_context)

    当前 ``main.py`` 已有自定义 lifespan,本上下文管理器作为备选 / 参考实现,
    语义等价:进入时安装信号,退出时执行优雅关闭。
    """
    manager = setup_lifecycle()
    try:
        yield
    finally:
        grace = getattr(manager, "_default_grace_sec", DEFAULT_SHUTDOWN_GRACE_SEC)
        await manager.graceful_shutdown(grace_sec=grace)


def get_lifecycle_manager() -> LifecycleManager:
    """返回全局 LifecycleManager 单例。"""
    return LifecycleManager.get_instance()


__all__ = [
    "LifecycleManager",
    "setup_lifecycle",
    "lifespan_context",
    "get_lifecycle_manager",
    "DEFAULT_SHUTDOWN_GRACE_SEC",
]
