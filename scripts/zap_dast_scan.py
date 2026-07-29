#!/usr/bin/env python3
"""OWASP ZAP DAST 自动化扫描脚本(QF-P3-6,2026-07-26)。

对运行中的 Crypto AI Trading SaaS 前端 + 后端执行 DAST(Dynamic Application Security
Testing)扫描,自动发现 SQL 注入 / XSS / 路径穿越 / 命令注入等 OWASP Top 10 漏洞。

工作流 WorkFlow
---------------
1. **检测 ZAP 可用性**:优先 ``zap.sh``(本地安装),回退到 Docker 镜像
   ``owasp/zap2docker-stable``;两者都不可用时打印安装指引并 ``exit 1``。
2. **启动 ZAP daemon**:ZAP 在指定端口(默认 8090)以 ``-daemon`` 模式启动,
   暴露 HTTP REST API(``http://127.0.0.1:8090``)。
3. **访问 + 爬取(Access + Spider)**:对前端(默认 ``http://localhost:3000``)
   与后端 API(默认 ``http://localhost:8000/api/v1``)各发一次 access + spider。
4. **主动扫描(Active Scan)**:对每个 target 跑 SQLi / XSS / 路径穿越 / 命令注入等
   主动扫描;扫描时长由 ``--duration`` 控制(默认 5min,达时即停止)。
5. **导出报告**:HTML + JSON 双格式,落盘到 ``tests/security/reports/``。
6. **关闭 ZAP**:优雅 shutdown daemon(若用 Docker 容器,容器一并 stop)。

依赖 Dependencies
------------------
- ``httpx``(已在 backend/pyproject.toml)用于与 ZAP HTTP REST API 通信。
- ZAP 二进制或 Docker 镜像(运行时检测;无需在 import 时安装)。
- 不依赖 ``python-owasp-zap-v2.4`` —— 直接调 ZAP HTTP REST API,避免额外依赖。

用法 Usage
----------
::

    # 默认:扫描前端 3000 + 后端 8000/api/v1,5min,报告到 tests/security/reports/
    python scripts/zap_dast_scan.py

    # 自定义 target + 扫描时长 + 报告目录
    python scripts/zap_dast_scan.py --target http://localhost:3000 --target http://localhost:8000/api/v1 \\
        --duration 600 --report-dir tests/security/reports

    # 用 Docker 镜像(本地未装 zap.sh 时自动回退)
    python scripts/zap_dast_scan.py --use-docker

退出码 Exit Code
----------------
- 0:扫描完成(无论发现多少漏洞;漏洞在报告中查阅)
- 1:ZAP 不可用 / 启动失败 / 网络异常 / 报告落盘失败

参考 Reference
-------------
- ZAP 官方:https://www.zaproxy.org/
- ZAP Docker 镜像:https://hub.docker.com/r/owasp/zap2docker-stable
- ZAP API 文档:https://www.zaproxy.org/docs/api/
- 风格参考:``scripts/penetration_test.py``
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# httpx 是 backend 已有依赖;若脚本独立运行(无 venv)也尽量优雅降级。
try:
    import httpx
except ImportError:  # pragma: no cover
    httpx = None  # type: ignore[assignment]

logger = logging.getLogger("zap_dast")

# ---------------- 常量 ----------------

DEFAULT_TARGETS: list[str] = [
    "http://localhost:3000",  # 前端(Next.js)
    "http://localhost:8000/api/v1",  # 后端 API(FastAPI)
]
DEFAULT_ZAP_PORT = 8090
DEFAULT_DURATION_SEC = 5 * 60  # 5 分钟
DEFAULT_REPORT_DIR = "tests/security/reports"
DEFAULT_ZAP_API_KEY = ""  # 本地 daemon 默认无 api key(CI 中按需配置)
ZAP_DOCKER_IMAGE = "owasp/zap2docker-stable"
# 单次 ZAP API 调用 HTTP 超时(秒)
ZAP_API_TIMEOUT = 30.0
# 启动 ZAP daemon 后等待 API 就绪的最长时间(秒)
ZAP_STARTUP_TIMEOUT = 60
# Spider / ascan 轮询间隔(秒)
POLL_INTERVAL = 5


# ---------------- 数据类 ----------------


@dataclass
class ScanTarget:
    """单次扫描目标的结果记录。"""

    url: str
    spider_status: str = "pending"  # pending / running / finished / failed
    ascan_status: str = "pending"
    alerts_count: int = 0
    high_risk_count: int = 0
    error: str = ""


@dataclass
class ZapReport:
    """整体扫描报告。"""

    executed_at: str
    targets: list[dict[str, Any]]
    duration_sec: int
    zap_mode: str  # "local_binary" / "docker"
    zap_port: int
    html_report_path: str = ""
    json_report_path: str = ""
    total_alerts: int = 0
    total_high_risk: int = 0
    status: str = "ok"  # ok / fail


# ---------------- ZAP 可用性检测 ----------------


def detect_zap_backend(use_docker: bool = False) -> tuple[str, str]:
    """检测 ZAP 可用方式,返回 ``(mode, executable_or_image)``。

    mode:
        - ``"local_binary"``:本地 zap.sh 在 PATH 中
        - ``"docker"``:Docker 可用且镜像存在 / 可拉取

    Args:
        use_docker:强制使用 Docker(即使本地有 zap.sh)

    Returns:
        ``(mode, value)`` 元组。mode 为 ``"local_binary"`` 时 value 为 zap.sh 路径;
        mode 为 ``"docker"`` 时 value 为镜像名。

    Raises:
        RuntimeError:ZAP 与 Docker 均不可用。
    """
    if not use_docker:
        zap_sh = shutil.which("zap.sh") or shutil.which("zap")
        if zap_sh:
            logger.info("检测到本地 zap.sh:%s", zap_sh)
            return "local_binary", zap_sh
        # macOS ZAP 默认安装路径兜底
        mac_zap = "/Applications/OWASP ZAP.app/Contents/MacOS/zap.sh"
        if os.path.exists(mac_zap):
            logger.info("检测到 macOS ZAP 安装:%s", mac_zap)
            return "local_binary", mac_zap

    # 检测 Docker
    docker_bin = shutil.which("docker")
    if not docker_bin:
        raise RuntimeError(
            "ZAP 不可用:既未找到 zap.sh / zap 本地二进制,也未找到 docker。\n"
            "请安装 OWASP ZAP:\n"
            "  - 本地安装(任选其一):\n"
            "    * Linux: https://www.zaproxy.org/download/\n"
            "    * macOS: brew install --cask zap\n"
            "    * Windows: https://www.zaproxy.org/download/\n"
            "  - 或安装 Docker 后用镜像 owasp/zap2docker-stable:\n"
            "      docker pull owasp/zap2docker-stable\n"
            "  - CI/CD 已在 .github/workflows/security-dast.yml 用 docker image,无需本地安装。\n"
            "脚本不会在容器内执行 ZAP(容器无 ZAP),需在宿主或 CI runner 上运行。"
        )
    logger.info("检测到 docker:%s,将用镜像 %s", docker_bin, ZAP_DOCKER_IMAGE)
    # 主动拉取镜像(若已存在 docker 会快速返回)
    logger.info("拉取 ZAP Docker 镜像(若已存在则秒过)...")
    pull = subprocess.run(
        ["docker", "pull", ZAP_DOCKER_IMAGE],
        capture_output=True,
        text=True,
        timeout=300,
    )
    if pull.returncode != 0:
        logger.warning(
            "docker pull 失败(继续尝试,可能镜像已在本地缓存): %s",
            pull.stderr[:300],
        )
    return "docker", ZAP_DOCKER_IMAGE


# ---------------- ZAP daemon 启停 ----------------


class ZapDaemon:
    """ZAP daemon 进程与 API 句柄封装。"""

    def __init__(self, mode: str, executable_or_image: str, port: int, api_key: str) -> None:
        self.mode = mode
        self.executable_or_image = executable_or_image
        self.port = port
        self.api_key = api_key
        self.base_url = f"http://127.0.0.1:{port}"
        self.process: subprocess.Popen | None = None
        self.container_name: str = ""
        self.client = httpx.Client(base_url=self.base_url, timeout=ZAP_API_TIMEOUT) if httpx else None

    # ---- 启动 ----

    def start(self) -> None:
        """启动 ZAP daemon 并等待 API 就绪。"""
        if self.mode == "local_binary":
            self._start_local()
        else:
            self._start_docker()
        self._wait_for_api_ready()

    def _start_local(self) -> None:
        """启动本地 zap.sh -daemon。"""
        # -port:ZAP daemon 监听端口
        # -host:绑 127.0.0.1(安全:不暴露到外网)
        # -config api.addrs:允许本机 API 调用
        cmd = [
            self.executable_or_image,
            "-daemon",
            "-port", str(self.port),
            "-host", "127.0.0.1",
            "-config", "api.addrs=127.0.0.1",
            "-config", "api.disablekey=true" if not self.api_key else f"api.key={self.api_key}",
            "-config", "checker.autoscan=false",  # 不自动跑 ascan,我们手动控制
            "-nostdout",
        ]
        logger.info("启动本地 ZAP daemon: %s", " ".join(cmd))
        # stdout/stderr 落到日志文件(便于排查启动失败)
        log_dir = Path("tests/security/reports/zap-logs")
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = log_dir / f"zap-daemon-{int(time.time())}.log"
        self.process = subprocess.Popen(
            cmd,
            stdout=open(log_file, "w"),
            stderr=subprocess.STDOUT,
            start_new_session=True,  # 新会话,避免 Ctrl+C 传到 ZAP
        )
        logger.info("ZAP daemon PID=%d,日志:%s", self.process.pid, log_file)

    def _start_docker(self) -> None:
        """用 Docker 镜像启动 ZAP daemon 容器。"""
        self.container_name = f"cc-zap-dast-{int(time.time())}"
        # -port:容器内 ZAP 监听 8080(owasp/zap2docker-stable 默认)
        # -host:绑 0.0.0.0(容器内,端口映射后仅宿主可访问)
        cmd = [
            "docker", "run", "--rm", "-d",
            "--name", self.container_name,
            "-p", f"{self.port}:8080",
            "-e", f"ZAP_API_KEY={self.api_key}" if self.api_key else "ZAP_API_DISABLE_KEY=true",
            self.executable_or_image,
            "zap.sh", "-daemon", "-port", "8080", "-host", "0.0.0.0",
            "-config", "api.addrs=0.0.0.0",
            "-config", "api.disablekey=true" if not self.api_key else f"api.key={self.api_key}",
            "-config", "checker.autoscan=false",
        ]
        logger.info("启动 ZAP Docker 容器: %s", " ".join(cmd))
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if result.returncode != 0:
            raise RuntimeError(
                f"docker run ZAP 容器失败(exit={result.returncode}):\n"
                f"  stdout: {result.stdout[:300]}\n"
                f"  stderr: {result.stderr[:300]}"
            )
        logger.info("ZAP 容器已启动:name=%s,端口映射 127.0.0.1:%d→8080", self.container_name, self.port)

    def _wait_for_api_ready(self) -> None:
        """轮询 ZAP API 直到 /JSON/core/view/version 返回 200。"""
        if self.client is None:
            raise RuntimeError("httpx 未安装,无法与 ZAP API 通信")
        deadline = time.time() + ZAP_STARTUP_TIMEOUT
        last_err = ""
        while time.time() < deadline:
            try:
                resp = self.client.get("/JSON/core/view/version/")
                if resp.status_code == 200:
                    data = resp.json()
                    version = data.get("version", "unknown")
                    logger.info("ZAP API 就绪:version=%s", version)
                    return
            except Exception as exc:  # noqa: BLE001
                last_err = str(exc)
            time.sleep(2)
        raise RuntimeError(
            f"ZAP daemon 启动后 {ZAP_STARTUP_TIMEOUT}s 内 API 仍未就绪(最后错误:{last_err})"
        )

    # ---- API 调用 ----

    def _api_get(self, path: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        """调 ZAP JSON API GET,返回解析后的 JSON。失败抛 RuntimeError。"""
        if self.client is None:
            raise RuntimeError("httpx 未安装")
        params = dict(params or {})
        if self.api_key:
            params.setdefault("apikey", self.api_key)
        try:
            resp = self.client.get(path, params=params)
            resp.raise_for_status()
            return resp.json()
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"ZAP API GET {path} 失败: {exc}") from exc

    def access_url(self, url: str) -> None:
        """访问目标 URL(建立 session + 触发 ZAP 代理记录)。"""
        logger.info("[access] %s", url)
        self._api_get("/JSON/core/action/accessUrl/", {"url": url})

    def spider(self, url: str) -> str:
        """对 URL 启动 spider,返回 scan ID。"""
        logger.info("[spider] %s", url)
        data = self._api_get("/JSON/spider/action/scan/", {"url": url})
        scan_id = str(data.get("scan", "") or data.get("scanId", ""))
        if not scan_id:
            raise RuntimeError(f"spider 启动失败: {data}")
        return scan_id

    def spider_status(self, scan_id: str) -> int:
        """查询 spider 进度百分比(0-100)。"""
        data = self._api_get("/JSON/spider/view/status/", {"scanId": scan_id})
        return int(data.get("status", 0))

    def ascan(self, url: str) -> str:
        """对 URL 启动 active scan,返回 scan ID。"""
        logger.info("[ascan] %s", url)
        data = self._api_get("/JSON/ascan/action/scan/", {"url": url})
        scan_id = str(data.get("scan", "") or data.get("scanId", ""))
        if not scan_id:
            raise RuntimeError(f"ascan 启动失败: {data}")
        return scan_id

    def ascan_status(self, scan_id: str) -> int:
        """查询 ascan 进度百分比(0-100)。"""
        data = self._api_get("/JSON/ascan/view/status/", {"scanId": scan_id})
        return int(data.get("status", 0))

    def stop_spider(self, scan_id: str) -> None:
        """停止 spider。"""
        try:
            self._api_get("/JSON/spider/action/stop/", {"scanId": scan_id})
        except RuntimeError as exc:
            logger.warning("stop spider 失败(忽略): %s", exc)

    def stop_ascan(self, scan_id: str) -> None:
        """停止 ascan。"""
        try:
            self._api_get("/JSON/ascan/action/stop/", {"scanId": scan_id})
        except RuntimeError as exc:
            logger.warning("stop ascan 失败(忽略): %s", exc)

    def alerts_count(self, base_url: str) -> tuple[int, int]:
        """查询 base_url 下的告警总数与高风险(High)数量。"""
        data = self._api_get("/JSON/core/view/alerts/", {"baseurl": base_url, "start": "0", "count": "10000"})
        alerts = data.get("alerts", [])
        total = len(alerts)
        high = sum(1 for a in alerts if str(a.get("risk", "")).lower() == "high")
        return total, high

    def write_html_report(self, path: Path) -> None:
        """导出 HTML 报告到 path。"""
        logger.info("导出 HTML 报告: %s", path)
        if self.client is None:
            raise RuntimeError("httpx 未安装")
        params = {}
        if self.api_key:
            params["apikey"] = self.api_key
        # ZAP 的 report HTML 模板叫 "traditional-html"
        resp = self.client.get(
            "/OTHER/core/other/reportgen/",
            params={"template": "traditional-html", **params},
        )
        if resp.status_code != 200:
            # 老版本端点兜底
            resp = self.client.get("/core/other/htmlreport/", params=params)
            if resp.status_code != 200:
                raise RuntimeError(f"导出 HTML 报告失败: HTTP {resp.status_code}")
        path.write_bytes(resp.content)

    def write_json_report(self, path: Path) -> None:
        """导出 JSON 报告(Mode=minimal)到 path。"""
        logger.info("导出 JSON 报告: %s", path)
        if self.client is None:
            raise RuntimeError("httpx 未安装")
        params = {}
        if self.api_key:
            params["apikey"] = self.api_key
        resp = self.client.get(
            "/OTHER/core/other/reportgen/",
            params={"template": "traditional-json", **params},
        )
        if resp.status_code != 200:
            # 老版本端点兜底
            resp = self.client.get("/core/other/jsonreport/", params=params)
            if resp.status_code != 200:
                raise RuntimeError(f"导出 JSON 报告失败: HTTP {resp.status_code}")
        path.write_bytes(resp.content)

    # ---- 关闭 ----

    def shutdown(self) -> None:
        """关闭 ZAP daemon(本地进程或 Docker 容器)。"""
        if self.mode == "docker" and self.container_name:
            logger.info("停止 ZAP Docker 容器: %s", self.container_name)
            subprocess.run(
                ["docker", "stop", self.container_name],
                capture_output=True,
                text=True,
                timeout=30,
            )
            return
        # 本地:调 ZAP API shutdown,再 SIGTERM 兜底
        try:
            self._api_get("/JSON/core/action/shutdown/")
            logger.info("已通过 API 请求 ZAP shutdown")
        except RuntimeError as exc:
            logger.warning("API shutdown 失败(尝试 SIGTERM): %s", exc)
        if self.process is not None:
            try:
                self.process.terminate()
                self.process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.process.kill()
        if self.client is not None:
            self.client.close()


# ---------------- 扫描主流程 ----------------


def scan_target(zap: ZapDaemon, url: str, duration_per_target: int) -> ScanTarget:
    """对单个 target 执行 spider + ascan,返回 ScanTarget。"""
    result = ScanTarget(url=url)
    try:
        # 1. access(建立 session)
        zap.access_url(url)
        time.sleep(2)

        # 2. spider(爬取站点结构)
        spider_id = zap.spider(url)
        result.spider_status = "running"
        spider_deadline = time.time() + min(duration_per_target // 2, 180)  # spider 最多占用一半时长
        while time.time() < spider_deadline:
            status = zap.spider_status(spider_id)
            if status >= 100:
                break
            time.sleep(POLL_INTERVAL)
        result.spider_status = "finished" if zap.spider_status(spider_id) >= 100 else "stopped"

        # 3. active scan(SQLi / XSS / 路径穿越 / 命令注入等)
        ascan_id = zap.ascan(url)
        result.ascan_status = "running"
        ascan_deadline = time.time() + duration_per_target
        while time.time() < ascan_deadline:
            status = zap.ascan_status(ascan_id)
            if status >= 100:
                break
            time.sleep(POLL_INTERVAL)
        final_status = zap.ascan_status(ascan_id)
        if final_status >= 100:
            result.ascan_status = "finished"
        else:
            # 达 duration 仍未完成,主动停止(避免占用下一个 target 的时间)
            zap.stop_ascan(ascan_id)
            result.ascan_status = "stopped"

        # 4. 查询告警
        total, high = zap.alerts_count(url)
        result.alerts_count = total
        result.high_risk_count = high
        logger.info(
            "[done] %s —— spider=%s ascan=%s alerts=%d (high=%d)",
            url, result.spider_status, result.ascan_status, total, high,
        )
    except Exception as exc:  # noqa: BLE001
        result.error = str(exc)
        result.spider_status = "failed"
        result.ascan_status = "failed"
        logger.error("[fail] %s —— %s", url, exc)
    return result


def run_dast(
    targets: list[str],
    duration_sec: int,
    report_dir: str,
    zap_port: int,
    use_docker: bool,
    zap_api_key: str,
) -> ZapReport:
    """执行 DAST 全流程并落盘报告。"""
    report_path_root = Path(report_dir)
    report_path_root.mkdir(parents=True, exist_ok=True)

    # 1. 检测 ZAP
    mode, exec_or_image = detect_zap_backend(use_docker=use_docker)

    # 2. 启动 daemon
    zap = ZapDaemon(mode=mode, executable_or_image=exec_or_image, port=zap_port, api_key=zap_api_key)
    zap.start()

    results: list[ScanTarget] = []
    overall_start = time.time()
    try:
        # 3. 逐 target 扫描(duration 平均分给每个 target)
        per_target = max(duration_sec // max(len(targets), 1), 60)
        for url in targets:
            results.append(scan_target(zap, url, per_target))

        # 4. 导出报告
        timestamp = datetime.now(tz=timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        html_path = report_path_root / f"zap-report-{timestamp}.html"
        json_path = report_path_root / f"zap-report-{timestamp}.json"
        zap.write_html_report(html_path)
        zap.write_json_report(json_path)

        total_alerts = sum(r.alerts_count for r in results)
        total_high = sum(r.high_risk_count for r in results)
        return ZapReport(
            executed_at=datetime.now(tz=timezone.utc).isoformat(),
            targets=[asdict(r) for r in results],
            duration_sec=int(time.time() - overall_start),
            zap_mode=mode,
            zap_port=zap_port,
            html_report_path=str(html_path),
            json_report_path=str(json_path),
            total_alerts=total_alerts,
            total_high_risk=total_high,
            status="ok",
        )
    finally:
        zap.shutdown()


def format_report_text(report: ZapReport) -> str:
    """将报告格式化为人类可读文本(用于 stdout)。"""
    lines = [
        "=" * 60,
        "OWASP ZAP DAST 扫描报告",
        "=" * 60,
        f"执行时间: {report.executed_at}",
        f"ZAP 模式: {report.zap_mode}(port={report.zap_port})",
        f"扫描时长: {report.duration_sec}s",
        f"目标数: {len(report.targets)}",
        f"告警总数: {report.total_alerts}(其中 High 风险: {report.total_high_risk})",
        f"HTML 报告: {report.html_report_path}",
        f"JSON 报告: {report.json_report_path}",
        f"结论: {report.status.upper()}",
        "-" * 60,
    ]
    for t in report.targets:
        mark = "[OK]" if not t.get("error") else "[FAIL]"
        lines.append(
            f"{mark} {t['url']} —— spider={t['spider_status']} "
            f"ascan={t['ascan_status']} alerts={t['alerts_count']}(high={t['high_risk_count']})"
        )
        if t.get("error"):
            lines.append(f"    error: {t['error']}")
    lines.append("=" * 60)
    lines.append(
        "请打开 HTML 报告查看完整漏洞清单与修复建议;"
        "高风险漏洞应在生产发布前修复或确认误报。"
    )
    return "\n".join(lines)


def main() -> int:
    """CLI 入口。"""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    parser = argparse.ArgumentParser(
        description="OWASP ZAP DAST 自动化扫描(Crypto AI Trading SaaS)"
    )
    parser.add_argument(
        "--target", "-t",
        action="append",
        default=None,
        help=f"扫描目标 URL(可多次指定;默认:{', '.join(DEFAULT_TARGETS)})",
    )
    parser.add_argument(
        "--duration",
        type=int,
        default=DEFAULT_DURATION_SEC,
        help=f"扫描总时长(秒,默认 {DEFAULT_DURATION_SEC} = 5min;按 target 平均分配)",
    )
    parser.add_argument(
        "--report-dir",
        default=DEFAULT_REPORT_DIR,
        help=f"报告输出目录(默认 {DEFAULT_REPORT_DIR})",
    )
    parser.add_argument(
        "--zap-port",
        type=int,
        default=DEFAULT_ZAP_PORT,
        help=f"ZAP daemon 监听端口(默认 {DEFAULT_ZAP_PORT})",
    )
    parser.add_argument(
        "--use-docker",
        action="store_true",
        help="强制用 Docker 镜像 owasp/zap2docker-stable(即使本地装了 zap.sh)",
    )
    parser.add_argument(
        "--zap-api-key",
        default=DEFAULT_ZAP_API_KEY,
        help="ZAP API key(本地 daemon 默认空;CI 中可设)",
    )
    args = parser.parse_args()

    if httpx is None:
        print(
            "ERROR: httpx 未安装。请在 backend venv 中运行:\n"
            "  cd backend && uv sync\n"
            "或 pip install httpx",
            file=sys.stderr,
        )
        return 1

    targets = args.target if args.target else list(DEFAULT_TARGETS)
    if args.duration < 60:
        print("ERROR: --duration 不能小于 60 秒(DAST 需要至少 1 分钟)", file=sys.stderr)
        return 1

    try:
        report = run_dast(
            targets=targets,
            duration_sec=args.duration,
            report_dir=args.report_dir,
            zap_port=args.zap_port,
            use_docker=args.use_docker,
            zap_api_key=args.zap_api_key,
        )
    except (RuntimeError, KeyboardInterrupt) as exc:
        print(f"ERROR: DAST 扫描失败: {exc}", file=sys.stderr)
        return 1

    print(format_report_text(report))
    print("\n--- JSON ---")
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    # DAST 不以漏洞数为失败标准(可能误报);扫描完成即返回 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
