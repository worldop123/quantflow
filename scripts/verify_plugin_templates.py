"""验证 scripts/plugin-templates/ 下所有示例插件可正确导入并实例化。

校验项:
1. 语法正确(ast.parse);
2. H13 沙箱预检通过(与后端 _validate_plugin_safety 对齐);
3. 模块可导入(sys.path 注入模板目录后 import);
4. 含一个 PluginBase 子类且有 metadata;
5. metadata 字段完整(name/version/type);
6. 实例化成功(无 __init__ 异常);
7. initialize + start + stop 生命周期方法可调用(用空 config)。

退出码:0 全部通过;1 有失败。
"""
from __future__ import annotations

import ast
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = ROOT / "scripts" / "plugin-templates"

# 后端 sys.path(本地开发:ROOT/backend;容器内:/app)
BACKEND_DIR = ROOT / "backend"
if not BACKEND_DIR.is_dir():
    BACKEND_DIR = Path("/app")
sys.path.insert(0, str(BACKEND_DIR))


# ---- H13 沙箱预检(与 backend/plugins/manager.py + scripts/pack-plugin-templates.py 对齐) ----
FORBIDDEN_IMPORTS: frozenset[str] = frozenset({
    "subprocess", "ctypes", "pty", "multiprocessing",
    "pickle", "marshal", "shelve",
})
FORBIDDEN_BUILTINS: frozenset[str] = frozenset({
    "exec", "eval", "compile", "__import__", "breakpoint",
})
FORBIDDEN_OS_FUNCS: frozenset[str] = frozenset({
    "system", "popen", "execv", "execve", "execvp", "execvpe",
    "spawnl", "spawnle", "spawnlp", "spawnlpe", "spawnv", "spawnve",
    "spawnvp", "spawnvpe", "fork", "kill", "killpg",
    "remove", "unlink", "rmdir", "removedirs", "rename", "renames",
})
FORBIDDEN_DUNDERS: frozenset[str] = frozenset({
    "__builtins__", "__globals__", "__code__", "__subclasses__",
    "__bases__", "__mro__", "__class__",
})


class _SafetyChecker(ast.NodeVisitor):
    def __init__(self) -> None:
        self.violations: list[str] = []

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            top = alias.name.split(".")[0]
            if top in FORBIDDEN_IMPORTS:
                self.violations.append(
                    f"line {node.lineno}: 禁止导入模块 '{alias.name}'"
                )
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.module:
            top = node.module.split(".")[0]
            if top in FORBIDDEN_IMPORTS:
                self.violations.append(
                    f"line {node.lineno}: 禁止从模块 '{node.module}' 导入"
                )
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        if isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_BUILTINS:
            self.violations.append(
                f"line {node.lineno}: 禁止调用内置函数 '{node.func.id}'"
            )
        elif isinstance(node.func, ast.Attribute):
            if (
                isinstance(node.func.value, ast.Name)
                and node.func.value.id == "os"
                and node.func.attr in FORBIDDEN_OS_FUNCS
            ):
                self.violations.append(
                    f"line {node.lineno}: 禁止调用 os.{node.func.attr}(...)"
                )
            if node.func.attr in FORBIDDEN_DUNDERS:
                self.violations.append(
                    f"line {node.lineno}: 禁止访问 dunder 属性 '{node.func.attr}'"
                )
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if node.attr in FORBIDDEN_DUNDERS:
            self.violations.append(
                f"line {node.lineno}: 禁止访问 dunder 属性 '{node.attr}'"
            )
        self.generic_visit(node)


def validate_safety(source: str, filename: str = "<verify>") -> tuple[bool, list[str]]:
    try:
        tree = ast.parse(source, filename=filename)
    except SyntaxError as exc:
        return False, [f"{filename}: 语法错误: {exc}"]
    checker = _SafetyChecker()
    checker.visit(tree)
    return len(checker.violations) == 0, checker.violations


def verify_one(template_dir: Path) -> tuple[bool, list[str]]:
    """验证单个模板目录,返回 (ok, messages)。"""
    msgs: list[str] = []
    py_files = sorted(template_dir.rglob("*.py"))
    if not py_files:
        return False, [f"{template_dir.name}: 无 .py 文件"]

    # 找入口模块(含 metadata 的 PluginBase 子类)
    main_py = template_dir / "main.py"
    if not main_py.is_file():
        return False, [f"{template_dir.name}: 缺少 main.py 入口模块"]

    # 1. 语法 + 沙箱预检
    for py in py_files:
        source = py.read_text(encoding="utf-8")
        ok, violations = validate_safety(source, str(py))
        if not ok:
            msgs.extend(f"  沙箱拦截({py.name}): {v}" for v in violations)
            return False, msgs
    msgs.append(f"  ✓ 沙箱预检通过({len(py_files)} 个 .py)")

    # 2. 加载模块到 sys.path(模拟 hot_reload_directory)
    template_str = str(template_dir)
    if template_str not in sys.path:
        sys.path.insert(0, template_str)

    # 3. import main 模块
    module_name = f"_verify_{template_dir.name}"
    spec = importlib.util.spec_from_file_location(module_name, str(main_py))
    if spec is None or spec.loader is None:
        return False, msgs + [f"  ✗ 无法创建模块 spec: {main_py}"]
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        return False, msgs + [f"  ✗ 模块导入失败: {exc}"]
    msgs.append(f"  ✓ 模块导入成功")

    # 4. 找含 metadata 的 PluginBase 子类
    from plugins.base import PluginBase, PluginMetadata  # noqa
    plugin_class = None
    for attr_name in dir(module):
        attr = getattr(module, attr_name)
        if not (isinstance(attr, type) and issubclass(attr, PluginBase)):
            continue
        if attr is PluginBase:
            continue
        meta = getattr(attr, "metadata", None)
        if isinstance(meta, PluginMetadata):
            plugin_class = attr
            break
    if plugin_class is None:
        return False, msgs + ["  ✗ 未找到含 metadata 的 PluginBase 子类"]
    msgs.append(f"  ✓ 找到插件类: {plugin_class.__name__}")

    # 5. metadata 字段校验
    meta = plugin_class.metadata
    if not meta.name or not meta.version or not meta.type:
        return False, msgs + [f"  ✗ metadata 字段不完整: name/version/type"]
    if meta.type not in ("connector", "strategy", "ai_engine", "risk_rule",
                         "data_source", "notifier", "data_cleaner", "indicator",
                         "backtest_engine", "optimizer", "theme", "ui_component"):
        return False, msgs + [f"  ✗ metadata.type 非法: {meta.type}"]
    msgs.append(f"  ✓ metadata 完整: name={meta.name} version={meta.version} type={meta.type.value}")

    # 6. 实例化
    try:
        instance = plugin_class()
    except Exception as exc:
        return False, msgs + [f"  ✗ 实例化失败: {exc}"]
    msgs.append(f"  ✓ 实例化成功: state={instance.state.value}")

    # 7. 生命周期
    import asyncio
    async def run_lifecycle() -> None:
        await instance.initialize({})
        await instance.start()
        healthy = await instance.health_check()
        if not healthy:
            raise RuntimeError(f"health_check 返回 False(state={instance.state.value})")
        await instance.stop()
    try:
        asyncio.run(run_lifecycle())
    except Exception as exc:
        return False, msgs + [f"  ✗ 生命周期调用失败: {exc}"]
    msgs.append(f"  ✓ 生命周期通过(initialize→start→health_check→stop)")

    return True, msgs


def main() -> int:
    if not TEMPLATES_DIR.is_dir():
        print(f"ERROR: 模板目录不存在: {TEMPLATES_DIR}", file=sys.stderr)
        return 1

    templates = sorted(d for d in TEMPLATES_DIR.iterdir() if d.is_dir())
    if not templates:
        print(f"ERROR: 无模板目录: {TEMPLATES_DIR}", file=sys.stderr)
        return 1

    all_ok = True
    for tpl in templates:
        print(f"\n=== {tpl.name} ===")
        ok, msgs = verify_one(tpl)
        for m in msgs:
            print(m)
        if ok:
            print(f"PASS: {tpl.name}")
        else:
            print(f"FAIL: {tpl.name}")
            all_ok = False

    print("\n" + "=" * 60)
    print(f"总计: {len(templates)} 个模板,{'全部通过' if all_ok else '有失败'}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
