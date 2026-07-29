"""把 scripts/plugin-templates/<name>/ 打包为 backend/plugins/external/<name>.zip。

用法:
    # 打包全部示例
    python scripts/pack-plugin-templates.py --all

    # 打包单个示例
    python scripts/pack-plugin-templates.py --name ema_crossover_strategy

    # 自定义输出目录
    python scripts/pack-plugin-templates.py --all --output /tmp/my_plugins

设计:
- 纯标准库(zipfile + pathlib + argparse),无第三方依赖;
- 打包前对每个 .py 文件做 H13 沙箱预检(与后端 _validate_plugin_safety 对齐),
  避免生成会被后端拒绝的 zip 包;
- 打包后打印 zip 内文件清单 + 大小,便于核对;
- 输出目录默认 backend/plugins/external/(不存在自动创建)。
"""
from __future__ import annotations

import argparse
import ast
import logging
import sys
import zipfile
from pathlib import Path

logger = logging.getLogger("pack-plugin-templates")
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

# 项目根目录(scripts/ 的上一级)
ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = ROOT / "scripts" / "plugin-templates"
DEFAULT_OUTPUT = ROOT / "backend" / "plugins" / "external"

# H13 沙箱禁止清单(与 backend/plugins/manager.py 的 _FORBIDDEN_* 对齐)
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
    """H13 沙箱预检:与后端 _HotReloadSafetyChecker 对齐。

    打包前预检可避免生成会被后端拒绝的 zip 包,提升开发体验。
    """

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


def validate_safety(source: str, filename: str) -> tuple[bool, list[str]]:
    """校验源码安全性,返回 (safe, violations)。"""
    try:
        tree = ast.parse(source, filename=filename)
    except SyntaxError as exc:
        return False, [f"{filename}: 语法错误: {exc}"]
    checker = _SafetyChecker()
    checker.visit(tree)
    return len(checker.violations) == 0, checker.violations


def pack_one(template_dir: Path, output_dir: Path) -> Path | None:
    """把 template_dir 打包为 output_dir/<template_dir.name>.zip。

    Returns:
        生成的 zip 路径;失败返回 None。
    """
    if not template_dir.is_dir():
        logger.error("模板目录不存在: %s", template_dir)
        return None

    py_files = sorted(template_dir.rglob("*.py"))
    if not py_files:
        logger.error("模板目录内无 .py 文件: %s", template_dir)
        return None

    # 1. H13 沙箱预检每个 .py
    all_ok = True
    for py_file in py_files:
        source = py_file.read_text(encoding="utf-8")
        ok, violations = validate_safety(source, str(py_file))
        if not ok:
            all_ok = False
            logger.error("%s 沙箱预检失败:", py_file.relative_to(ROOT))
            for v in violations:
                logger.error("  %s", v)
    if not all_ok:
        logger.error("沙箱预检未通过,跳过打包: %s", template_dir.name)
        return None

    # 2. 确保输出目录存在
    output_dir.mkdir(parents=True, exist_ok=True)
    zip_path = output_dir / f"{template_dir.name}.zip"

    # 3. 打包(保留相对路径,zip 根为模板目录内容)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in sorted(template_dir.rglob("*")):
            if f.is_dir():
                continue
            if "__pycache__" in f.parts:
                continue
            if f.suffix == ".pyc":
                continue
            arcname = f.relative_to(template_dir)
            zf.write(f, arcname)

    # 4. 打印清单
    logger.info("已打包: %s", zip_path.relative_to(ROOT))
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            logger.info("  %s (%d bytes)", info.filename, info.file_size)
    logger.info("  共 %d 个文件,zip 大小 %d bytes",
                len(zipfile.ZipFile(zip_path).namelist()), zip_path.stat().st_size)
    return zip_path


def list_templates() -> list[Path]:
    """列出 scripts/plugin-templates/ 下所有模板目录。"""
    if not TEMPLATES_DIR.is_dir():
        return []
    return sorted(d for d in TEMPLATES_DIR.iterdir() if d.is_dir())


def main() -> int:
    parser = argparse.ArgumentParser(
        description="把 scripts/plugin-templates/<name>/ 打包为 zip",
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--all", action="store_true", help="打包全部模板")
    group.add_argument("--name", help="指定单个模板名(如 ema_crossover_strategy)")
    parser.add_argument(
        "--output", type=Path, default=DEFAULT_OUTPUT,
        help=f"输出目录(默认 {DEFAULT_OUTPUT})",
    )
    args = parser.parse_args()

    if args.all:
        templates = list_templates()
        if not templates:
            logger.error("未找到任何模板目录: %s", TEMPLATES_DIR)
            return 1
    else:
        target = TEMPLATES_DIR / args.name
        if not target.is_dir():
            logger.error("模板目录不存在: %s", target)
            return 1
        templates = [target]

    success = 0
    failed = 0
    for tpl in templates:
        logger.info("=" * 60)
        logger.info("打包模板: %s", tpl.name)
        result = pack_one(tpl, args.output)
        if result is not None:
            success += 1
        else:
            failed += 1

    logger.info("=" * 60)
    logger.info("完成: %d 成功 / %d 失败 / 共 %d", success, failed, len(templates))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
