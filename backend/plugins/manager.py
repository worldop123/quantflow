"""插件管理器:注册、加载、卸载、热加载。

核心职责:
- ``register(plugin_class)``:仅注册类(不实例化),收集元数据;
- ``load_all()``:扫描 entry_points + 内置注册表,按依赖拓扑排序后实例化并初始化;
- ``get_plugins(type)`` / ``get_plugin(name)``:按类型 / 名称查询已加载插件;
- ``unload(name)`` / ``reload(name)``:卸载与热加载,支持运行期更换插件实现;
- ``hot_reload(plugin_path)`` / ``hot_unload(plugin_id)``:新增,
  从指定文件路径动态导入插件类并加载 / 卸载(无需重启服务);
- ``watch_plugin_dir()``:新增,后台轮询插件目录,自动热加载新文件
  (watchdog 不可用时降级为轮询)。

隔离与容错:
- 单个插件初始化 / 启动失败不影响其他插件(try/except + 日志);
- 依赖缺失时跳过该插件并记录(而非抛出),保证系统可降级启动;
- 依赖拓扑排序使用 Kahn 算法,存在环时按注册顺序兜底加载并告警;
- 热加载失败时隔离降级(不影响核心系统),仅记录日志与 ``_errors``。

线程 / 协程安全:管理器内部状态由 ``asyncio.Lock`` 保护,所有写操作串行化。
"""

from __future__ import annotations

import ast
import asyncio
import importlib
import importlib.util
import logging
import sys
import threading
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

from plugins.base import (
    PluginBase,
    PluginMetadata,
    PluginState,
    PluginType,
)

logger = logging.getLogger(__name__)

# 默认插件目录(热加载监听用):backend/plugins/builtin 与外部 plugins/external
_DEFAULT_PLUGIN_DIRS: tuple[str, ...] = (
    "plugins/builtin",
    "plugins/external",
)
# 目录轮询间隔(秒)
_WATCH_POLL_INTERVAL_SEC: float = 5.0

# H13(2026-07-26):热加载插件沙箱 —— 禁止导入的模块(可直接执行系统命令 / 加载原生库)
_FORBIDDEN_IMPORTS: frozenset[str] = frozenset({
    "subprocess",  # 执行任意系统命令
    "ctypes",      # 加载原生库,绕过 Python 沙箱
    "pty",         # 伪终端,可执行 shell
    "multiprocessing",  # 跨进程执行(可绕过沙箱)
    "pickle",      # 反序列化 RCE
    "marshal",     # 反序列化
    "shelve",      # 基于 pickle
})

# H13:禁止调用的内置函数(可执行任意代码 / 访问内部)
_FORBIDDEN_BUILTINS: frozenset[str] = frozenset({
    "exec", "eval", "compile", "__import__", "breakpoint",
})

# H13:禁止的 os 模块危险函数(os.system / os.popen / os.exec* / os.spawn* / os.remove 等)
_FORBIDDEN_OS_FUNCS: frozenset[str] = frozenset({
    "system", "popen", "execv", "execve", "execvp", "execvpe",
    "spawnl", "spawnle", "spawnlp", "spawnlpe", "spawnv", "spawnve",
    "spawnvp", "spawnvpe", "fork", "kill", "killpg",
    "remove", "unlink", "rmdir", "removedirs", "rename", "renames",
})

# H13:禁止访问的 dunder 属性(可逃逸沙箱 / 篡改内部)
_FORBIDDEN_DUNDERS: frozenset[str] = frozenset({
    "__builtins__", "__globals__", "__code__", "__subclasses__",
    "__bases__", "__mro__", "__class__",
})


class _HotReloadSafetyChecker(ast.NodeVisitor):
    """H13:AST 扫描热加载插件源码,拦截危险节点。

    检测模式:
    1. ``import subprocess`` / ``from subprocess import ...`` 等禁止模块;
    2. ``eval(...)`` / ``exec(...)`` / ``__import__(...)`` 等禁止内置;
    3. ``os.system(...)`` / ``os.popen(...)`` 等 os 危险函数;
    4. ``obj.__subclasses__`` / ``obj.__globals__`` 等逃逸 dunder。

    命中任一模式时 ``violations`` 列表记录原因,调用方据此拒绝加载。
    """

    def __init__(self) -> None:
        self.violations: list[str] = []

    def visit_Import(self, node: ast.Import) -> Any:
        for alias in node.names:
            top_module = alias.name.split(".")[0]
            if top_module in _FORBIDDEN_IMPORTS:
                self.violations.append(
                    f"line {node.lineno}: 禁止导入模块 '{alias.name}'"
                )
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> Any:
        if node.module:
            top_module = node.module.split(".")[0]
            if top_module in _FORBIDDEN_IMPORTS:
                self.violations.append(
                    f"line {node.lineno}: 禁止从模块 '{node.module}' 导入"
                )
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> Any:
        # 检测禁止的内置函数:eval(...) / exec(...) / __import__(...)
        if isinstance(node.func, ast.Name):
            if node.func.id in _FORBIDDEN_BUILTINS:
                self.violations.append(
                    f"line {node.lineno}: 禁止调用内置函数 '{node.func.id}'"
                )
        # 检测 os.<dangerous>(...) 与 __import__(...)
        elif isinstance(node.func, ast.Attribute):
            # os.system / os.popen / os.exec* 等
            if (
                isinstance(node.func.value, ast.Name)
                and node.func.value.id == "os"
                and node.func.attr in _FORBIDDEN_OS_FUNCS
            ):
                self.violations.append(
                    f"line {node.lineno}: 禁止调用 os.{node.func.attr}(...)"
                )
            # 任意对象的 __subclasses__ / __globals__ / __code__ 等逃逸 dunder
            if node.func.attr in _FORBIDDEN_DUNDERS:
                self.violations.append(
                    f"line {node.lineno}: 禁止访问 dunder 属性 '{node.func.attr}'"
                )
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> Any:
        # 检测属性访问逃逸:obj.__subclasses__ / obj.__globals__ 等
        if node.attr in _FORBIDDEN_DUNDERS:
            self.violations.append(
                f"line {node.lineno}: 禁止访问 dunder 属性 '{node.attr}'"
            )
        self.generic_visit(node)


def _validate_plugin_safety(source: str) -> tuple[bool, list[str]]:
    """H13:校验插件源码安全性,返回 (safe, violations)。

    safe=False 时 violations 含所有违规原因(调用方应拒绝加载)。
    AST 解析失败(语法错误)返回 (False, [parse_error])。
    """
    try:
        tree = ast.parse(source, filename="<hot_reload>")
    except SyntaxError as exc:
        return False, [f"语法错误: {exc}"]
    checker = _HotReloadSafetyChecker()
    checker.visit(tree)
    return len(checker.violations) == 0, checker.violations


class PluginManager:
    """插件管理器单例。

    单例语义:全系统共享一个插件管理器,避免重复加载与状态不一致。
    通过 ``get_instance()`` 获取(惰性创建),``reset_instance()`` 重置(测试用)。
    """

    _instance: PluginManager | None = None

    def __init__(self) -> None:
        # 已注册的插件类(未实例化):name -> type[PluginBase]
        self._registry: dict[str, type[PluginBase]] = {}
        # 已加载(实例化 + 初始化)的插件:name -> PluginBase
        self._instances: dict[str, PluginBase] = {}
        # 加载失败的插件:name -> 异常信息(用于诊断与 reload 重试)
        self._errors: dict[str, str] = {}
        # 写操作串行锁
        self._lock = asyncio.Lock()
        # 是否已执行 load_all(避免重复扫描 entry_points)
        self._loaded: bool = False
        # ---- 热加载相关 ----
        # 已热加载的模块(模块路径 -> module 对象),便于 hot_unload 时清理 sys.modules
        self._hot_modules: dict[str, Any] = {}
        # 已热加载的插件名 -> 模块路径(便于 hot_unload 反查)
        self._hot_plugin_paths: dict[str, str] = {}
        # 目录监听线程与停止标志
        self._watch_thread: threading.Thread | None = None
        self._watch_stop: threading.Event = threading.Event()
        # 上次扫描时各路径的 mtime(用于增量检测)
        self._watch_mtimes: dict[str, float] = {}
        # 主事件循环引用(监听线程提交热加载任务用,watch_plugin_dir 时捕获)
        self._watch_loop: asyncio.AbstractEventLoop | None = None
        # solo-017(2026-07-26):zip 目录热加载专用映射
        # _hot_dir_modules:插件名 -> 该目录模式加载产生的全部 sys.modules 模块名列表
        # (hot_unload 时一并清理,避免 utils / helpers 等辅助模块残留在 sys.modules)
        self._hot_dir_modules: dict[str, list[str]] = {}
        # _hot_paths_added:插件名 -> 该插件目录模式加入 sys.path 的路径字符串
        # (hot_unload 时移除,避免 sys.path 膨胀;仅记录本管理器添加的,不动其他)
        self._hot_paths_added: dict[str, str] = {}

    # ---- 单例 ----

    @classmethod
    def get_instance(cls) -> PluginManager:
        """返回(惰性创建)全局单例。"""
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        """重置单例(主要用于测试 / 应用重启)。"""
        cls._instance = None

    # ---- 注册(类级别,不实例化) ----

    def register(self, plugin_class: type[PluginBase]) -> bool:
        """注册插件类。

        仅校验元数据并存入注册表,不实例化。重复注册同名插件以最新为准(便于热替换),
        并记录 warning 提示冲突(同名 / 同 ID 视为冲突,后者覆盖前者)。

        Returns:
            True 表示注册成功;False 表示元数据缺失,已跳过。
        """
        meta = self._get_metadata(plugin_class)
        if meta is None:
            logger.warning("插件类 %s 未定义 metadata,跳过注册", plugin_class.__name__)
            return False
        existing = self._registry.get(meta.name)
        if existing is not None and existing is not plugin_class:
            logger.warning(
                "插件名冲突:%s 已注册为 %s,将被 %s 覆盖(以最新为准)",
                meta.name,
                existing.__name__,
                plugin_class.__name__,
            )
        self._registry[meta.name] = plugin_class
        logger.debug("已注册插件类: %s (%s)", meta.name, plugin_class.__name__)
        return True

    @staticmethod
    def _get_metadata(plugin_class: type[PluginBase]) -> PluginMetadata | None:
        """安全读取插件类的 metadata(类属性,可能未定义)。"""
        meta = getattr(plugin_class, "metadata", None)
        if isinstance(meta, PluginMetadata):
            return meta
        return None

    # ---- 加载 ----

    async def load_all(self, configs: dict[str, dict[str, Any]] | None = None) -> None:
        """加载所有已注册插件 + entry_points 发现的外部插件。

        流程:
        1. 首次调用时注册内置插件(registry.register_builtins)并扫描 entry_points;
        2. 按依赖关系拓扑排序;
        3. 依次实例化、initialize、start(失败隔离,不影响其他);
        4. 标记 ``_loaded``,后续重复调用幂等(仅补载新增)。

        Args:
            configs: 插件名 -> 配置字典;未提供的插件使用空配置。
        """
        async with self._lock:
            if not self._loaded:
                # 1) 注册内置插件(从 plugins.registry 导入,避免循环导入)
                from plugins.registry import register_builtins

                register_builtins(self)
                # 2) 扫描 entry_points(外部插件,失败容错)
                self._scan_entry_points()
                self._loaded = True

            configs = configs or {}
            # 3) 拓扑排序
            order = self._topo_sort()
            # 4) 依次加载(已加载的跳过)
            for name in order:
                if name in self._instances:
                    continue
                await self._load_one_unlocked(name, configs.get(name, {}))

    def _scan_entry_points(self) -> None:
        """扫描 ``cc.plugins`` entry_points,注册外部插件类。

        不同 Python 版本入口点 API 不同,统一容错处理;扫描失败不影响内置插件。
        """
        try:
            try:
                # Python 3.10+
                from importlib.metadata import entry_points

                eps = entry_points(group="cc.plugins")
            except TypeError:  # pragma: no cover - 老版签名兼容
                from importlib.metadata import entry_points

                eps = entry_points().get("cc.plugins", [])  # type: ignore[attr-defined]

            for ep in eps:
                try:
                    plugin_class = ep.load()
                except Exception as exc:  # noqa: BLE001 - 外部插件加载失败不应阻断
                    logger.warning("加载 entry_point %s 失败: %s", ep.name, exc)
                    continue
                if not (isinstance(plugin_class, type) and issubclass(plugin_class, PluginBase)):
                    logger.warning(
                        "entry_point %s 不是 PluginBase 子类,跳过", ep.name
                    )
                    continue
                self.register(plugin_class)
        except Exception as exc:  # noqa: BLE001 - entry_points 机制异常不影响主流程
            logger.debug("扫描 entry_points 跳过: %s", exc)

    def _topo_sort(self) -> list[str]:
        """按依赖关系对已注册插件做拓扑排序(Kahn 算法)。

        - 依赖缺失的插件仍参与排序(忽略缺失依赖);
        - 检测到环时,剩余节点按注册顺序追加并告警。
        """
        names = list(self._registry.keys())
        # 邻接:依赖 -> 依赖它的节点
        graph: dict[str, list[str]] = defaultdict(list)
        in_degree: dict[str, int] = {n: 0 for n in names}

        for name in names:
            meta = self._get_metadata(self._registry[name])
            if meta is None:
                continue
            for dep in meta.dependencies:
                if dep not in self._registry:
                    logger.warning(
                        "插件 %s 依赖的 %s 未注册,将忽略该依赖", name, dep
                    )
                    continue
                graph[dep].append(name)
                in_degree[name] += 1

        # 入度为 0 的节点入队(按注册顺序保持稳定)
        queue: deque[str] = deque([n for n in names if in_degree[n] == 0])
        order: list[str] = []
        while queue:
            node = queue.popleft()
            order.append(node)
            for nxt in graph[node]:
                in_degree[nxt] -= 1
                if in_degree[nxt] == 0:
                    queue.append(nxt)

        if len(order) != len(names):
            # 存在环:剩余节点按注册顺序追加(尽力加载)
            cyclic = [n for n in names if n not in order]
            logger.warning("检测到插件依赖环,按注册顺序追加: %s", cyclic)
            order.extend(cyclic)
        return order

    async def _load_one_unlocked(self, name: str, config: dict[str, Any]) -> bool:
        """加载单个插件(调用前需持有锁)。

        Returns:
            True 表示加载并启动成功;False 表示失败(已记录到 ``_errors``)。
        """
        plugin_class = self._registry.get(name)
        if plugin_class is None:
            logger.warning("插件 %s 未注册,无法加载", name)
            return False

        try:
            instance = plugin_class()
        except Exception as exc:  # noqa: BLE001
            self._errors[name] = f"实例化失败: {exc}"
            logger.exception("插件 %s 实例化失败: %s", name, exc)
            return False

        try:
            instance._set_state(PluginState.initializing)
            await instance.initialize(config)
            await instance.start()
            instance._set_state(PluginState.running)
        except Exception as exc:  # noqa: BLE001
            instance._set_state(PluginState.error)
            self._errors[name] = f"初始化/启动失败: {exc}"
            logger.exception("插件 %s 初始化/启动失败: %s", name, exc)
            # 尽力清理已建立的资源
            try:
                await instance.stop()
            except Exception:  # noqa: BLE001
                pass
            return False

        self._instances[name] = instance
        self._errors.pop(name, None)
        logger.info("插件 %s 已加载(version=%s)", name, instance.metadata.version)
        return True

    # ---- 查询 ----

    def get_plugins(self, type: PluginType | None = None) -> list[PluginBase]:
        """按类型获取已加载插件;``type=None`` 返回全部。"""
        plugins = list(self._instances.values())
        if type is None:
            return plugins
        return [p for p in plugins if p.metadata.type == type]

    def get_plugin(self, name: str) -> PluginBase | None:
        """按名获取已加载插件;未加载返回 None。"""
        return self._instances.get(name)

    def list_registered(self) -> list[str]:
        """列出所有已注册插件名(含未加载)。"""
        return list(self._registry.keys())

    def get_registered_metadata(self) -> dict[str, PluginMetadata]:
        """返回所有已注册插件的元数据(name -> PluginMetadata)。

        用于插件上传时的依赖检查(缺失 / 循环依赖检测),无需实例化或加锁:
        ``_registry`` 是 name -> type 的映射,元数据通过类属性读取(只读)。
        未定义 metadata 的插件(理论上 register 时已过滤)不会出现在结果中。
        """
        result: dict[str, PluginMetadata] = {}
        for name, plugin_class in self._registry.items():
            meta = self._get_metadata(plugin_class)
            if meta is not None:
                result[name] = meta
        return result

    def load_error(self, name: str) -> str | None:
        """返回某插件的加载错误信息;无错误返回 None。"""
        return self._errors.get(name)

    def get_plugin_class(self, name: str) -> type[PluginBase] | None:
        """返回已注册的插件类(不实例化)。

        用于需要独立实例的场景(如每个 AI 交易员加载独立的策略插件实例,
        以隔离策略内部状态)。未注册返回 None。
        """
        return self._registry.get(name)

    async def create_instance(
        self, name: str, config: dict[str, Any]
    ) -> PluginBase | None:
        """创建并初始化一个全新的插件实例(独立于共享单例)。

        用于需要多实例隔离的场景(如每交易员独立策略实例)。失败返回 None。
        """
        plugin_class = self._registry.get(name)
        if plugin_class is None:
            return None
        try:
            instance = plugin_class()
            await instance.initialize(config)
            await instance.start()
            return instance
        except Exception as exc:  # noqa: BLE001
            logger.exception("创建插件 %s 独立实例失败: %s", name, exc)
            return None

    # ---- 卸载 / 热加载 ----

    async def unload(self, name: str) -> bool:
        """卸载插件:调用 stop 释放资源并从实例表移除。

        依赖该插件的其他插件不会自动卸载(避免级联失效),由调用方决定。
        """
        async with self._lock:
            instance = self._instances.pop(name, None)
            if instance is None:
                return False
            try:
                await instance.stop()
            except Exception as exc:  # noqa: BLE001
                logger.warning("插件 %s stop 异常: %s", name, exc)
            instance._set_state(PluginState.stopped)
            logger.info("插件 %s 已卸载", name)
            return True

    async def reload(self, name: str, config: dict[str, Any] | None = None) -> bool:
        """热加载:先卸载(若已加载)再重新加载。

        用于运行期更换插件实现或刷新配置。若插件类已更新(同 name 新版本),
        需先 ``register`` 新类再 ``reload``。
        """
        async with self._lock:
            # 1) 卸载已加载实例
            old = self._instances.pop(name, None)
            if old is not None:
                try:
                    await old.stop()
                except Exception as exc:  # noqa: BLE001
                    logger.warning("reload 时 stop 旧实例异常: %s", exc)
                old._set_state(PluginState.stopped)
            # 2) 重新加载(使用最新注册的类)
            ok = await self._load_one_unlocked(name, config or {})
            return ok

    # ---- 热加载 / 卸载 / 目录监听 ----

    async def hot_reload(
        self, plugin_path: str, config: dict[str, Any] | None = None
    ) -> str | None:
        """从指定文件路径动态导入插件类并加载(无需重启服务)。

        流程:
        1. 用 ``importlib.util.spec_from_file_location`` 从文件路径加载模块
           (避免依赖 sys.path,支持任意路径的外部插件文件);
        2. 扫描模块中所有 ``PluginBase`` 子类,取首个有 metadata 的类注册;
        3. 调用 ``_load_one_unlocked`` 实例化 + 初始化 + 启动;
        4. 失败时隔离降级(不抛出,仅记录 ``_errors`` 与日志),返回 None。

        Args:
            plugin_path: 插件文件路径(``*.py``),相对路径以 CWD 为基准。
            config: 注入配置;为 None 时使用空配置。

        Returns:
            成功时返回插件名(name);失败返回 None。
        """
        path = Path(plugin_path).resolve()
        if not path.is_file():
            logger.warning("热加载失败:文件不存在 %s", path)
            return None
        if path.suffix != ".py":
            logger.warning("热加载失败:非 Python 文件 %s", path)
            return None

        # H13(2026-07-26):exec_module 前用 AST 扫描源码,拦截危险代码防 RCE。
        # 原实现直接 ``spec.loader.exec_module`` 执行任意 Python,任何能上传插件的
        # tenant_admin 都可 ``import os; os.system(...)`` 获服务器控制权。
        # 此处拦截:禁止导入 subprocess/ctypes/pickle 等、禁止 eval/exec/__import__、
        # 禁止 os.system/os.popen 等、禁止 __subclasses__/__globals__ 逃逸。
        try:
            source = path.read_text(encoding="utf-8")
        except Exception as exc:  # noqa: BLE001
            logger.warning("热加载失败:读取源码失败 %s: %s", path, exc)
            return None
        safe, violations = _validate_plugin_safety(source)
        if not safe:
            violation_msg = "; ".join(violations)
            logger.warning(
                "热加载插件 %s 被 H13 沙箱拦截(危险代码):%s",
                path, violation_msg,
            )
            self._errors[str(path)] = f"H13 沙箱拦截: {violation_msg}"
            return None

        # 模块名:用文件 stem + mtime 后缀,避免与已加载模块重名
        module_name = f"_hot_plugin_{path.stem}_{int(path.stat().st_mtime)}"
        try:
            spec = importlib.util.spec_from_file_location(module_name, str(path))
            if spec is None or spec.loader is None:
                logger.warning("热加载失败:无法创建模块 spec %s", path)
                return None
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            # H13:exec_module 已经过 AST 预检,仍记录 critical 告警便于审计
            logger.info("H13 沙箱预检通过,执行热加载模块: %s", path)
            spec.loader.exec_module(module)
        except Exception as exc:  # noqa: BLE001 - 热加载失败隔离
            logger.exception("热加载模块 %s 失败(已隔离): %s", path, exc)
            self._errors[str(path)] = f"模块加载失败: {exc}"
            sys.modules.pop(module_name, None)
            return None

        # 扫描模块中的 PluginBase 子类(取首个有 metadata 的)
        plugin_class: type[PluginBase] | None = None
        for attr in vars(module).values():
            if not (isinstance(attr, type) and issubclass(attr, PluginBase)):
                continue
            if attr is PluginBase:
                continue
            if self._get_metadata(attr) is not None:
                plugin_class = attr
                break
        if plugin_class is None:
            logger.warning("热加载失败:文件 %s 未找到 PluginBase 子类", path)
            self._errors[str(path)] = "未找到 PluginBase 子类"
            sys.modules.pop(module_name, None)
            return None

        meta = self._get_metadata(plugin_class)
        assert meta is not None  # 上面已校验

        async with self._lock:
            # 注册(含冲突检测)并记录热加载映射
            self.register(plugin_class)
            self._hot_modules[module_name] = module
            self._hot_plugin_paths[meta.name] = str(path)
            # 若该插件已加载(旧实例),先卸载
            old = self._instances.pop(meta.name, None)
            if old is not None:
                try:
                    await old.stop()
                except Exception as exc:  # noqa: BLE001
                    logger.warning("hot_reload 时 stop 旧实例异常: %s", exc)
                old._set_state(PluginState.stopped)
            ok = await self._load_one_unlocked(meta.name, config or {})
            if not ok:
                logger.warning("热加载插件 %s 初始化失败(已隔离)", meta.name)
                return None
            logger.info("热加载插件成功: %s (from %s)", meta.name, path)
            return meta.name

    async def hot_reload_directory(
        self, plugin_dir: str, config: dict[str, Any] | None = None
    ) -> str | None:
        """solo-017:从指定目录动态导入插件类并加载(无需重启服务)。

        用于 zip 压缩包解压后的多文件插件加载。与 ``hot_reload`` 的区别:
        - ``hot_reload`` 处理单 ``.py`` 文件,用 ``spec_from_file_location`` 加载;
        - ``hot_reload_directory`` 处理目录(含多个 .py),将目录加入 ``sys.path``
          使主模块的相对 import(如 ``from utils import helper``)也能工作,
          然后逐个加载 .py 找含 ``PluginMetadata`` 的主模块。

        流程:
        1. 校验目录存在且非空;
        2. 对目录内所有 ``.py`` 文件做 H13 安全预检(任一不通过则拒绝加载);
        3. 将目录加入 ``sys.path``(若不在),记录是否由本次添加(便于 hot_unload 清理);
        4. 遍历 .py 文件,用 ``importlib.util`` 加载每个模块,记录到 sys.modules;
        5. 扫描已加载模块找含 ``metadata`` 的 ``PluginBase`` 子类(取首个);
        6. 注册并实例化、初始化、启动(失败隔离);
        7. 失败时回滚 sys.path 与已加载模块,避免污染。

        Args:
            plugin_dir: 解压后的插件目录路径(包含 main_module + 依赖 .py)。
            config: 注入配置;为 None 时使用空配置。

        Returns:
            成功时返回插件名(name);失败返回 None。
        """
        dir_path = Path(plugin_dir).resolve()
        if not dir_path.is_dir():
            logger.warning("热加载目录失败:目录不存在 %s", dir_path)
            return None

        # 扫描所有 .py 文件(递归,允许子目录如 templates/ 但只 import .py)
        py_files = sorted(dir_path.rglob("*.py"))
        if not py_files:
            logger.warning("热加载目录失败:目录内无 .py 文件 %s", dir_path)
            self._errors[str(dir_path)] = "目录内未找到任何 .py 文件"
            return None

        # 1. H13 安全预检:目录内所有 .py 都要检查(因为都会被 exec_module)
        for py_file in py_files:
            try:
                source = py_file.read_text(encoding="utf-8")
            except Exception as exc:  # noqa: BLE001
                logger.warning("读取 %s 失败: %s", py_file, exc)
                self._errors[str(dir_path)] = f"读取 {py_file.name} 失败: {exc}"
                return None
            safe, violations = _validate_plugin_safety(source)
            if not safe:
                violation_msg = "; ".join(violations)
                logger.warning(
                    "热加载目录 %s 内 %s 被 H13 沙箱拦截(危险代码):%s",
                    dir_path, py_file.name, violation_msg,
                )
                self._errors[str(dir_path)] = (
                    f"H13 沙箱拦截({py_file.name}): {violation_msg}"
                )
                return None

        # 2. 将目录加入 sys.path(使主模块的 `from utils import helper` 工作)
        dir_str = str(dir_path)
        path_added = False
        if dir_str not in sys.path:
            sys.path.insert(0, dir_str)
            path_added = True
            logger.debug("热加载目录:已加入 sys.path %s", dir_str)

        # 3. 遍历 .py 加载每个模块,扫描含 metadata 的 PluginBase 子类
        plugin_class: type[PluginBase] | None = None
        main_module_name = ""
        loaded_modules: list[str] = []
        # 用目录名 + mtime 后缀做命名空间,避免与已加载模块重名
        namespace = f"_hot_plugindir_{dir_path.name}_{int(dir_path.stat().st_mtime)}"

        try:
            for py_file in py_files:
                # 用相对路径 stem 做模块名(去重):如 utils.py → _hot_plugindir_xxx_utils
                rel = py_file.relative_to(dir_path)
                stem = "_".join(rel.with_suffix("").parts) or "main"
                module_name = f"{namespace}_{stem}"
                if module_name in sys.modules:
                    # 同名已存在(可能目录被重复加载),跳过
                    continue
                try:
                    spec = importlib.util.spec_from_file_location(module_name, str(py_file))
                    if spec is None or spec.loader is None:
                        logger.debug("无法创建模块 spec,跳过: %s", py_file)
                        continue
                    module = importlib.util.module_from_spec(spec)
                    sys.modules[module_name] = module
                    # H13 已预检,执行模块
                    spec.loader.exec_module(module)
                    loaded_modules.append(module_name)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "加载目录模块 %s 失败(跳过): %s", py_file, exc,
                    )
                    sys.modules.pop(module_name, None)
                    continue

                # 扫描该模块的 PluginBase 子类(取首个有 metadata 的)
                if plugin_class is None:
                    for attr in vars(module).values():
                        if not (isinstance(attr, type) and issubclass(attr, PluginBase)):
                            continue
                        if attr is PluginBase:
                            continue
                        if self._get_metadata(attr) is not None:
                            plugin_class = attr
                            main_module_name = module_name
                            break
        except Exception as exc:  # noqa: BLE001 - 目录加载失败隔离
            logger.exception("热加载目录 %s 失败(已隔离): %s", dir_path, exc)
            self._errors[str(dir_path)] = f"目录加载失败: {exc}"
            # 清理已加载模块 + sys.path
            for mod_name in loaded_modules:
                sys.modules.pop(mod_name, None)
            if path_added and dir_str in sys.path:
                sys.path.remove(dir_str)
            return None

        if plugin_class is None:
            logger.warning(
                "热加载目录失败:目录 %s 内未找到含 metadata 的 PluginBase 子类",
                dir_path,
            )
            self._errors[str(dir_path)] = "未找到含 metadata 的 PluginBase 子类"
            for mod_name in loaded_modules:
                sys.modules.pop(mod_name, None)
            if path_added and dir_str in sys.path:
                sys.path.remove(dir_str)
            return None

        meta = self._get_metadata(plugin_class)
        assert meta is not None  # 上面已校验

        async with self._lock:
            # 注册(含冲突检测)
            self.register(plugin_class)
            # 记录主模块到 _hot_modules(便于通用查询)
            self._hot_modules[main_module_name] = sys.modules[main_module_name]
            # 目录路径作为 hot_unload 的反查 key(与单文件模式统一用 _hot_plugin_paths)
            self._hot_plugin_paths[meta.name] = str(dir_path)
            # solo-017 专用:记录全部加载的模块名 + 是否加了 sys.path
            self._hot_dir_modules[meta.name] = loaded_modules
            if path_added:
                self._hot_paths_added[meta.name] = dir_str

            # 卸载旧实例(若存在)
            old = self._instances.pop(meta.name, None)
            if old is not None:
                try:
                    await old.stop()
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "hot_reload_directory 时 stop 旧实例异常: %s", exc,
                    )
                old._set_state(PluginState.stopped)
            ok = await self._load_one_unlocked(meta.name, config or {})
            if not ok:
                logger.warning("热加载目录插件 %s 初始化失败(已隔离)", meta.name)
                # 清理已加载状态(避免下次 reload 时冲突)
                self._hot_dir_modules.pop(meta.name, None)
                self._hot_paths_added.pop(meta.name, None)
                self._hot_plugin_paths.pop(meta.name, None)
                self._hot_modules.pop(main_module_name, None)
                sys.modules.pop(main_module_name, None)
                for mod_name in loaded_modules:
                    if mod_name != main_module_name:
                        sys.modules.pop(mod_name, None)
                if path_added and dir_str in sys.path:
                    sys.path.remove(dir_str)
                return None
            logger.info(
                "热加载目录插件成功: %s (from %s, %d 个模块)",
                meta.name, dir_path, len(loaded_modules),
            )
            return meta.name

    async def hot_unload(self, plugin_id: str) -> bool:
        """卸载热加载的插件:清理注册 + 停止 worker + 移除 sys.modules。

        与 ``unload`` 的区别:``unload`` 仅停止实例但保留注册类(便于 enable 重载);
        ``hot_unload`` 额外清理注册类与已加载模块,完全移除插件(适用于 DELETE 卸载)。

        Args:
            plugin_id: 插件名(metadata.name)。

        Returns:
            True 表示找到并卸载;False 表示插件不存在。
        """
        async with self._lock:
            # 1) 停止并移除实例
            instance = self._instances.pop(plugin_id, None)
            if instance is not None:
                try:
                    await instance.stop()
                except Exception as exc:  # noqa: BLE001
                    logger.warning("hot_unload 时 stop 异常: %s", exc)
                instance._set_state(PluginState.stopped)
            # 2) 移除注册类
            removed_class = self._registry.pop(plugin_id, None)
            # 3) 清理热加载模块(sys.modules 与映射)
            module_path = self._hot_plugin_paths.pop(plugin_id, None)
            if module_path is not None:
                # 反查模块名(可能多个插件共享一个模块,这里按模块路径清理)
                mods_to_remove = [
                    name
                    for name, mod in list(self._hot_modules.items())
                    if getattr(mod, "__file__", None) == module_path
                ]
                for name in mods_to_remove:
                    self._hot_modules.pop(name, None)
                    sys.modules.pop(name, None)
            # solo-017(2026-07-26):zip 目录模式清理 —— 一次性清理该插件目录加载
            # 产生的全部模块(含 utils / helpers 等辅助模块)+ 移除 sys.path 项。
            # _hot_dir_modules 是 list[module_name],按名直接 pop sys.modules。
            extra_mods = self._hot_dir_modules.pop(plugin_id, None)
            if extra_mods:
                for mod_name in extra_mods:
                    self._hot_modules.pop(mod_name, None)
                    sys.modules.pop(mod_name, None)
                logger.debug(
                    "hot_unload 目录模式清理:%s 已移除 %d 个辅助模块",
                    plugin_id, len(extra_mods),
                )
            added_path = self._hot_paths_added.pop(plugin_id, None)
            if added_path and added_path in sys.path:
                try:
                    sys.path.remove(added_path)
                    logger.debug("hot_unload:已从 sys.path 移除 %s", added_path)
                except ValueError:  # noqa: BLE001 - 并发被其他流程移除
                    pass
            self._errors.pop(plugin_id, None)
            if instance is None and removed_class is None:
                logger.warning("hot_unload:插件 %s 不存在", plugin_id)
                return False
            logger.info("热卸载插件成功: %s", plugin_id)
            return True

    def watch_plugin_dir(
        self,
        plugin_dirs: list[str] | None = None,
        *,
        interval_sec: float = _WATCH_POLL_INTERVAL_SEC,
    ) -> None:
        """启动后台线程监控插件目录,自动热加载新增 / 修改的 ``*.py`` 文件。

        实现策略:
        - 优先尝试使用 ``watchdog``(若已安装);
        - 不可用时降级为定时轮询(比对文件 mtime);
        - 监听线程为 daemon,不阻断进程退出;新增 / 修改文件通过
          ``asyncio.run_coroutine_threadsafe`` 提交到主事件循环热加载。

        Args:
            plugin_dirs: 监听的目录列表(相对 CWD);默认 ``_DEFAULT_PLUGIN_DIRS``。
            interval_sec: 轮询间隔(秒),仅轮询模式生效。
        """
        if self._watch_thread is not None and self._watch_thread.is_alive():
            logger.warning("插件目录监听线程已在运行,跳过重复启动")
            return

        # 捕获主事件循环引用(供监听线程安全提交热加载任务)
        try:
            self._watch_loop = asyncio.get_running_loop()
        except RuntimeError:
            # 调用方不在事件循环中(罕见,如同步 CLI),尝试获取已有 loop
            try:
                self._watch_loop = asyncio.get_event_loop()
            except RuntimeError:
                self._watch_loop = None

        dirs = plugin_dirs or list(_DEFAULT_PLUGIN_DIRS)
        # 解析为绝对路径,过滤不存在的目录
        abs_dirs: list[Path] = []
        for d in dirs:
            p = Path(d).resolve()
            if p.is_dir():
                abs_dirs.append(p)
            else:
                logger.debug("插件目录 %s 不存在,跳过监听", p)

        self._watch_stop.clear()
        self._watch_mtimes.clear()

        # 尝试 watchdog
        if self._try_start_watchdog(abs_dirs):
            logger.info("插件目录监听已启动(watchdog): %s", [str(d) for d in abs_dirs])
            return

        # 降级为轮询
        self._watch_thread = threading.Thread(
            target=self._poll_loop,
            args=(abs_dirs, interval_sec),
            name="plugin-dir-watcher",
            daemon=True,
        )
        self._watch_thread.start()
        logger.info(
            "插件目录监听已启动(轮询,间隔 %.1fs): %s",
            interval_sec,
            [str(d) for d in abs_dirs],
        )

    def stop_watching(self) -> None:
        """停止插件目录监听线程 / watchdog observer。"""
        self._watch_stop.set()
        watcher = self._watch_thread
        if watcher is None:
            return
        # watchdog Observer 有 stop() 方法,Thread 没有
        stop_method = getattr(watcher, "stop", None)
        if callable(stop_method):
            try:
                stop_method()
            except Exception as exc:  # noqa: BLE001
                logger.warning("停止插件目录监听异常: %s", exc)
        try:
            watcher.join(timeout=2.0)
        except Exception:  # noqa: BLE001 - join 失败不抛
            pass
        self._watch_thread = None
        self._watch_loop = None

    def _try_start_watchdog(self, dirs: list[Path]) -> bool:
        """尝试用 watchdog 启动监听;不可用返回 False 以降级为轮询。"""
        try:
            from watchdog.events import FileSystemEventHandler  # noqa: F401
            from watchdog.observers import Observer  # noqa: F401
        except Exception:  # noqa: BLE001 - watchdog 未安装或导入失败
            return False

        try:
            from watchdog.events import FileSystemEvent, FileSystemEventHandler
            from watchdog.observers import Observer

            manager = self

            class _PluginFileHandler(FileSystemEventHandler):
                """watchdog 事件处理器:仅关注 .py 文件的创建 / 修改。"""

                def on_created(self, event: FileSystemEvent) -> None:
                    if event.is_directory or not str(event.src_path).endswith(".py"):
                        return
                    manager._schedule_hot_reload(event.src_path)

                def on_modified(self, event: FileSystemEvent) -> None:
                    if event.is_directory or not str(event.src_path).endswith(".py"):
                        return
                    manager._schedule_hot_reload(event.src_path)

            observer = Observer()
            handler = _PluginFileHandler()
            for d in dirs:
                observer.schedule(handler, str(d), recursive=True)
            observer.daemon = True
            observer.start()
            # 将 observer 挂到 _watch_thread 字段以复用 stop_watching 语义
            self._watch_thread = observer  # type: ignore[assignment]
            return True
        except Exception as exc:  # noqa: BLE001 - watchdog 启动失败降级
            logger.warning("watchdog 启动失败,降级为轮询: %s", exc)
            return False

    def _poll_loop(self, dirs: list[Path], interval_sec: float) -> None:
        """轮询插件目录,检测新增 / 修改的 .py 文件。"""
        while not self._watch_stop.wait(interval_sec):
            try:
                for d in dirs:
                    if not d.is_dir():
                        continue
                    for py_file in d.rglob("*.py"):
                        self._check_mtime_change(py_file)
            except Exception as exc:  # noqa: BLE001 - 轮询单次失败不退出
                logger.warning("插件目录轮询异常(将重试): %s", exc)

    def _check_mtime_change(self, path: Path) -> None:
        """比对文件 mtime,变化时调度热加载。"""
        try:
            mtime = path.stat().st_mtime
        except OSError:
            return
        key = str(path)
        last = self._watch_mtimes.get(key)
        if last is None or mtime > last:
            self._watch_mtimes[key] = mtime
            # last is None 表示首次扫描,跳过(避免启动时全量重载)
            if last is not None:
                self._schedule_hot_reload(key)

    def _schedule_hot_reload(self, plugin_path: str) -> None:
        """将热加载任务提交到主事件循环(线程安全)。

        若无运行中的事件循环(如测试环境),降级为同步日志记录。
        """
        loop = self._watch_loop
        if loop is None or not loop.is_running():
            logger.info(
                "检测到插件文件变化,但事件循环不可用,跳过热加载: %s",
                plugin_path,
            )
            return
        asyncio.run_coroutine_threadsafe(
            self._hot_reload_safe(plugin_path), loop
        )

    async def _hot_reload_safe(self, plugin_path: str) -> None:
        """热加载的异常隔离包装(任何异常不抛出,仅日志)。"""
        try:
            await self.hot_reload(plugin_path)
        except Exception as exc:  # noqa: BLE001 - 隔离降级
            logger.exception("热加载 %s 失败(已隔离,不影响核心系统): %s", plugin_path, exc)

    # ---- 全局生命周期 ----

    async def stop_all(self) -> None:
        """停止所有已加载插件(应用停机时调用)。"""
        # 停止插件目录监听(避免停机期间触发热加载)
        self.stop_watching()
        async with self._lock:
            names = list(self._instances.keys())
            for name in names:
                instance = self._instances.pop(name, None)
                if instance is None:
                    continue
                try:
                    await instance.stop()
                except Exception as exc:  # noqa: BLE001
                    logger.warning("插件 %s stop 异常: %s", name, exc)
                instance._set_state(PluginState.stopped)
            logger.info("已停止全部插件(%d 个)", len(names))


def get_plugin_manager() -> PluginManager:
    """返回全局 PluginManager 单例。"""
    return PluginManager.get_instance()


__all__ = ["PluginManager", "get_plugin_manager"]
