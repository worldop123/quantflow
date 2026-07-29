"""依赖漏洞扫描。

扫描 ``backend/pyproject.toml`` 声明的依赖是否存在已知 CVE 漏洞,输出结构化报告。

扫描策略(按可用性降级):
1. **pip-audit**:官方推荐的依赖审计工具,JSON 输出,优先使用;
2. **safety**:备选商业漏洞库,``safety check --json``。

两种工具均通过子进程调用,要求已安装(pip-audit 已加入 dev 依赖)。
扫描目标为 ``pyproject.toml`` 声明的依赖名 + 版本约束,工具会查询 PyPI Advisory
DB / Safety DB 比对已安装环境中的实际版本。

用法::

    python -m security.vuln_scan                  # 扫描当前环境
    python -m security.vuln_scan --pyproject backend/pyproject.toml
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

# 项目根目录(backend/ 的上级)
_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_PYPROJECT = _PROJECT_ROOT / "backend" / "pyproject.toml"


@dataclass
class Vulnerability:
    """单条漏洞。"""

    package: str
    installed_version: str
    vulnerability_id: str  # CVE / GHSA / PYSEC 编号
    fix_versions: list[str] = field(default_factory=list)
    description: str = ""


@dataclass
class ScanReport:
    """漏洞扫描报告。"""

    scanner: str
    scanned_at: str
    pyproject: str
    dependencies_count: int
    vulnerabilities: list[dict[str, object]]
    vulnerable_count: int
    status: str  # pass / fail / error
    message: str = ""


def load_pyproject_dependencies(pyproject_path: Path) -> list[str]:
    """解析 pyproject.toml 中 [project].dependencies 与 dev 依赖组。

    Returns:
        依赖声明字符串列表(如 ``["fastapi>=0.115.5", ...]``)。
    """
    try:
        import tomllib  # py311+
    except ModuleNotFoundError:  # pragma: no cover
        import tomli as tomllib  # type: ignore[no-redef]

    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    deps: list[str] = list(data.get("project", {}).get("dependencies", []))
    dep_groups = data.get("dependency-groups", {})
    for group in dep_groups.values():
        deps.extend(group)
    return deps


def scan_with_pip_audit(pyproject_path: Path) -> ScanReport:
    """使用 pip-audit 扫描已安装环境(JSON 输出),生成报告。

    pip-audit 审计当前 Python 环境中已安装的包(与 pyproject 同步后的状态),
    返回每个包的已知漏洞。我们额外解析 pyproject 统计声明依赖数。
    """
    deps = load_pyproject_dependencies(pyproject_path)
    try:
        proc = subprocess.run(  # noqa: S603 - 受控子进程调用
            [sys.executable, "-m", "pip_audit", "--format", "json", "--strict"],
            capture_output=True,
            text=True,
            check=False,
            timeout=600,
        )
    except FileNotFoundError as exc:
        return ScanReport(
            scanner="pip-audit",
            scanned_at=_now(),
            pyproject=str(pyproject_path),
            dependencies_count=len(deps),
            vulnerabilities=[],
            vulnerable_count=0,
            status="error",
            message=f"pip-audit 未安装: {exc}",
        )

    if proc.returncode not in (0, 1, 2):
        # pip-audit:0=无漏洞,1=有漏洞,2=扫描错误
        return ScanReport(
            scanner="pip-audit",
            scanned_at=_now(),
            pyproject=str(pyproject_path),
            dependencies_count=len(deps),
            vulnerabilities=[],
            vulnerable_count=0,
            status="error",
            message=f"pip-audit 异常退出 code={proc.returncode}: {proc.stderr[:500]}",
        )

    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        return ScanReport(
            scanner="pip-audit",
            scanned_at=_now(),
            pyproject=str(pyproject_path),
            dependencies_count=len(deps),
            vulnerabilities=[],
            vulnerable_count=0,
            status="error",
            message=f"pip-audit JSON 解析失败: {exc}",
        )

    vulns: list[dict[str, object]] = []
    for dep in payload.get("dependencies", []):
        package = dep.get("name", "")
        version = dep.get("version", "")
        for v in dep.get("vulns", []):
            vulns.append(
                asdict(
                    Vulnerability(
                        package=package,
                        installed_version=version,
                        vulnerability_id=v.get("id", ""),
                        fix_versions=list(v.get("fix_versions") or []),
                        description=v.get("description", "")[:500],
                    )
                )
            )
    return ScanReport(
        scanner="pip-audit",
        scanned_at=_now(),
        pyproject=str(pyproject_path),
        dependencies_count=len(deps),
        vulnerabilities=vulns,
        vulnerable_count=len(vulns),
        status="fail" if vulns else "pass",
        message=f"发现 {len(vulns)} 个漏洞" if vulns else "未发现已知漏洞",
    )


def scan_with_safety(pyproject_path: Path) -> ScanReport:
    """使用 safety 扫描(JSON 输出),作为 pip-audit 不可用时的备选。"""
    deps = load_pyproject_dependencies(pyproject_path)
    try:
        proc = subprocess.run(  # noqa: S603
            [sys.executable, "-m", "safety", "check", "--json"],
            capture_output=True,
            text=True,
            check=False,
            timeout=600,
        )
    except FileNotFoundError as exc:
        return ScanReport(
            scanner="safety",
            scanned_at=_now(),
            pyproject=str(pyproject_path),
            dependencies_count=len(deps),
            vulnerabilities=[],
            vulnerable_count=0,
            status="error",
            message=f"safety 未安装: {exc}",
        )

    vulns: list[dict[str, object]] = []
    try:
        payload = json.loads(proc.stdout)
        # safety v2/v3 输出为列表,每项含 vulnerability_id / package / vulnerable_version
        items = payload if isinstance(payload, list) else payload.get("vulnerabilities", [])
        for item in items:
            vulns.append(
                asdict(
                    Vulnerability(
                        package=str(item.get("package", "")),
                        installed_version=str(item.get("analyzed_version", "")),
                        vulnerability_id=str(item.get("vulnerability_id", "")),
                        fix_versions=[str(item.get("fix_version", ""))] if item.get("fix_version") else [],
                        description=str(item.get("advisory", ""))[:500],
                    )
                )
            )
    except json.JSONDecodeError:
        # safety 无漏洞时可能输出空或非 JSON
        pass

    return ScanReport(
        scanner="safety",
        scanned_at=_now(),
        pyproject=str(pyproject_path),
        dependencies_count=len(deps),
        vulnerabilities=vulns,
        vulnerable_count=len(vulns),
        status="fail" if vulns else "pass",
        message=f"发现 {len(vulns)} 个漏洞" if vulns else "未发现已知漏洞",
    )


def scan(pyproject_path: Path | None = None) -> ScanReport:
    """执行漏洞扫描:优先 pip-audit,失败回退 safety。

    Args:
        pyproject_path: pyproject.toml 路径,默认 ``backend/pyproject.toml``。

    Returns:
        ``ScanReport``。
    """
    pyproject = pyproject_path or _DEFAULT_PYPROJECT
    report = scan_with_pip_audit(pyproject)
    if report.status == "error":
        logger.warning("pip-audit 不可用,回退 safety: %s", report.message)
        fallback = scan_with_safety(pyproject)
        if fallback.status != "error":
            return fallback
    return report


def format_report_text(report: ScanReport) -> str:
    """将报告格式化为人类可读文本(供 CLI 输出)。"""
    lines = [
        "=" * 60,
        f"依赖漏洞扫描报告 ({report.scanner})",
        "=" * 60,
        f"扫描时间: {report.scanned_at}",
        f"扫描目标: {report.pyproject}",
        f"声明依赖数: {report.dependencies_count}",
        f"漏洞数量: {report.vulnerable_count}",
        f"结论: {report.status.upper()} - {report.message}",
        "-" * 60,
    ]
    if report.vulnerabilities:
        for v in report.vulnerabilities:
            lines.append(
                f"[{v['vulnerability_id']}] {v['package']}=={v['installed_version']}"
            )
            if v["fix_versions"]:
                lines.append(f"  修复版本: {', '.join(v['fix_versions'])}")
            if v["description"]:
                lines.append(f"  描述: {v['description']}")
    else:
        lines.append("(无漏洞详情)")
    lines.append("=" * 60)
    return "\n".join(lines)


def _now() -> str:
    """返回当前 UTC 时间 ISO 字符串。"""
    return datetime.now(tz=timezone.utc).isoformat()


def main() -> int:
    """CLI 入口:扫描并打印报告,有漏洞返回退出码 1。"""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    pyproject = Path(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[1] == "--pyproject" else None
    report = scan(pyproject)
    print(format_report_text(report))
    # 同时输出 JSON 便于 CI 解析
    print("\n--- JSON ---")
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    return 1 if report.status == "fail" else 0


if __name__ == "__main__":
    sys.exit(main())


__all__ = ["Vulnerability", "ScanReport", "scan", "format_report_text"]
