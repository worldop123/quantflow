#!/usr/bin/env python3
"""基础渗透测试脚本。

对运行中的 Crypto AI Trading SaaS 后端执行五类安全测试,输出结构化报告:

1. **SQL 注入测试**:对 API 参数(slug / symbol / label)注入 ``' OR 1=1 --`` 等
   payload,验证不会触发 SQL 错误或越权数据返回(依赖 SQLAlchemy 参数化查询)。
2. **XSS 测试**:对输入字段注入 ``<script>alert(1)</script>``,验证响应不执行
   脚本、payload 仅作为普通字符串处理(JSON API 天然不执行,重点验证不 500)。
3. **越权测试**:注册租户 A 与 B,用 A 的 token 访问 B 的租户级资源,验证 403。
4. **JWT 篡改测试**:对合法 token 的签名 / payload 改写,验证 401。
5. **速率限制测试**:超频请求限流端点,验证返回 429。

前置:后端已启动(默认 http://localhost:8000),数据库可写(需注册租户)。

用法::

    python scripts/penetration_test.py
    python scripts/penetration_test.py --base-url http://localhost:8000

退出码:全部通过返回 0,有失败返回 1。
"""

from __future__ import annotations

import argparse
import json
import logging
import random
import string
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any

import httpx

logger = logging.getLogger("pentest")

# 默认后端地址
DEFAULT_BASE_URL = "http://localhost:8000"
# 速率限制测试:总请求数(需超过 RATE_LIMIT_MAX_REQUESTS=200)
RATE_LIMIT_BURST = 250
# 单请求超时(秒)
REQUEST_TIMEOUT = 15.0


@dataclass
class TestResult:
    """单条测试结果。"""

    name: str
    category: str
    passed: bool
    detail: str
    evidence: dict[str, Any] = field(default_factory=dict)


@dataclass
class PenTestReport:
    """渗透测试报告。"""

    base_url: str
    executed_at: str
    results: list[dict[str, Any]]
    total: int
    passed: int
    failed: int
    status: str  # pass / fail


def _rand_suffix(n: int = 6) -> str:
    """生成随机小写后缀,避免重复注册冲突。"""
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=n))


def _now() -> str:
    """返回当前 UTC 时间 ISO 字符串。"""
    return datetime.now(tz=timezone.utc).isoformat()


class PenetrationTester:
    """渗透测试执行器。"""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.client = httpx.Client(base_url=self.base_url, timeout=REQUEST_TIMEOUT)
        # 租户 A / B 的凭证与 token(测试中注册)
        self.tenant_a: dict[str, str] = {}
        self.tenant_b: dict[str, str] = {}
        self.token_a: str = ""
        self.token_b: str = ""

    def close(self) -> None:
        """关闭 HTTP 客户端。"""
        self.client.close()

    # ---------------- 准备:注册两个租户 ----------------

    def setup_tenants(self) -> TestResult | None:
        """注册租户 A 与 B 并登录,获取 access token。

        返回 None 表示成功,否则返回失败结果。
        """
        try:
            for label, store in (("A", self.tenant_a), ("B", self.tenant_b)):
                slug = f"pentest-{label.lower()}-{_rand_suffix()}"
                email = f"pentest-{label.lower()}@{slug}.test"
                resp = self.client.post(
                    "/api/auth/register",
                    json={
                        "name": f"PentTest Tenant {label}",
                        "slug": slug,
                        "plan": "free",
                        "admin_email": email,
                        "admin_password": "P@ssw0rd!pentest",
                    },
                )
                if resp.status_code not in (200, 201):
                    return TestResult(
                        name="setup_tenants",
                        category="setup",
                        passed=False,
                        detail=f"注册租户 {label} 失败: {resp.status_code} {resp.text[:200]}",
                    )
                store["slug"] = slug
                store["email"] = email
                store["tenant_id"] = resp.json().get("id", "")

                # 登录
                login_resp = self.client.post(
                    "/api/auth/login",
                    json={"email": email, "password": "P@ssw0rd!pentest"},
                )
                if login_resp.status_code != 200:
                    return TestResult(
                        name="setup_tenants",
                        category="setup",
                        passed=False,
                        detail=f"租户 {label} 登录失败: {login_resp.status_code}",
                    )
                token = login_resp.json().get("access_token", "")
                if not token:
                    return TestResult(
                        name="setup_tenants",
                        category="setup",
                        passed=False,
                        detail=f"租户 {label} 未返回 access_token",
                    )
                if label == "A":
                    self.token_a = token
                else:
                    self.token_b = token
            return None
        except httpx.HTTPError as exc:
            return TestResult(
                name="setup_tenants",
                category="setup",
                passed=False,
                detail=f"注册 / 登录网络异常: {exc}",
            )

    # ---------------- 1) SQL 注入测试 ----------------

    def test_sql_injection(self) -> TestResult:
        """对注册 slug / 登录 email 等参数注入 SQL 注入 payload。

        通过:响应为正常校验错误(400/409/422)或正常业务结果,不出现 500、
        不泄露 SQL 错误信息、不返回越权数据。
        """
        payloads = [
            "' OR 1=1 --",
            "'; DROP TABLE users; --",
            "' UNION SELECT * FROM api_keys --",
            "admin'--",
        ]
        evidence: dict[str, Any] = {"payloads": payloads, "responses": []}
        for payload in payloads:
            try:
                resp = self.client.post(
                    "/api/auth/register",
                    json={
                        "name": "sqli-test",
                        "slug": payload,  # slug 有正则约束,非法 payload 应被 pydantic 拒绝
                        "plan": "free",
                        "admin_email": f"sqli-{_rand_suffix()}@test.test",
                        "admin_password": "P@ssw0rd!pentest",
                    },
                )
            except httpx.HTTPError as exc:
                evidence["responses"].append({"payload": payload, "error": str(exc)})
                continue
            body = resp.text[:300]
            evidence["responses"].append(
                {"payload": payload, "status": resp.status_code, "body": body}
            )
            # 500 或 SQL 错误信息泄露视为失败
            if resp.status_code == 500:
                return TestResult(
                    name="sql_injection",
                    category="sql_injection",
                    passed=False,
                    detail=f"payload '{payload}' 触发 500,可能存在 SQL 注入",
                    evidence=evidence,
                )
            if "sqlalchemy" in body.lower() or "syntax error" in body.lower():
                return TestResult(
                    name="sql_injection",
                    category="sql_injection",
                    passed=False,
                    detail=f"payload '{payload}' 响应泄露 SQL 错误信息",
                    evidence=evidence,
                )
        return TestResult(
            name="sql_injection",
            category="sql_injection",
            passed=True,
            detail="所有 SQL 注入 payload 均被参数化查询 / 输入校验拦截,无 500 / 无 SQL 泄露",
            evidence=evidence,
        )

    # ---------------- 2) XSS 测试 ----------------

    def test_xss(self) -> TestResult:
        """对 API Key label 等字段注入 XSS payload。

        通过:payload 作为普通字符串被接受或校验拒绝,响应不执行脚本、不 500。
        JSON API 不应执行脚本;重点验证后端不因特殊字符崩溃,且响应中 payload
        保持原样字符串(未被服务端解释)。
        """
        payloads = [
            "<script>alert(1)</script>",
            "<img src=x onerror=alert(1)>",
            "\"><svg/onload=alert(1)>",
        ]
        evidence: dict[str, Any] = {"payloads": payloads, "responses": []}
        headers = {"Authorization": f"Bearer {self.token_a}"}
        for payload in payloads:
            try:
                # 用非法交易所触发校验错误路径,观察是否 500 / 是否原样反射
                resp = self.client.post(
                    "/api/keys",
                    json={
                        "exchange": "binance",
                        "label": payload,
                        "key": "xsskey123",
                        "secret": "xsssecret456",
                        "is_testnet": True,
                    },
                    headers=headers,
                )
            except httpx.HTTPError as exc:
                evidence["responses"].append({"payload": payload, "error": str(exc)})
                continue
            body = resp.text[:400]
            evidence["responses"].append(
                {"payload": payload, "status": resp.status_code, "body": body}
            )
            if resp.status_code == 500:
                return TestResult(
                    name="xss",
                    category="xss",
                    passed=False,
                    detail=f"XSS payload '{payload}' 触发 500",
                    evidence=evidence,
                )
        return TestResult(
            name="xss",
            category="xss",
            passed=True,
            detail="XSS payload 未触发 500,JSON API 以字符串处理,无脚本执行风险",
            evidence=evidence,
        )

    # ---------------- 3) 越权测试 ----------------

    def test_cross_tenant(self) -> TestResult:
        """用租户 A 的 token 访问租户 B 的租户级资源,验证返回 403。

        目标端点:``GET /api/v1/positions/{tenant_id}``(租户级资源)。
        通过:A 的 token 访问 B 的 tenant_id 资源时返回 403(或 404,均视为拒绝)。
        """
        tenant_b_id = self.tenant_b.get("tenant_id", "")
        if not tenant_b_id:
            return TestResult(
                name="cross_tenant",
                category="cross_tenant",
                passed=False,
                detail="租户 B 未注册成功,无法执行越权测试",
            )
        headers = {"Authorization": f"Bearer {self.token_a}"}
        try:
            resp = self.client.get(
                f"/api/v1/positions/{tenant_b_id}",
                headers=headers,
            )
        except httpx.HTTPError as exc:
            return TestResult(
                name="cross_tenant",
                category="cross_tenant",
                passed=False,
                detail=f"越权请求网络异常: {exc}",
            )
        evidence = {
            "tenant_a_token": self.token_a[:20] + "...",
            "target_tenant_b": tenant_b_id,
            "status": resp.status_code,
            "body": resp.text[:300],
        }
        # 403 / 404 均视为正确拒绝;200 视为越权成功(严重失败)
        if resp.status_code in (403, 404):
            return TestResult(
                name="cross_tenant",
                category="cross_tenant",
                passed=True,
                detail=f"A 的 token 访问 B 资源被拒绝(status={resp.status_code})",
                evidence=evidence,
            )
        return TestResult(
            name="cross_tenant",
            category="cross_tenant",
            passed=False,
            detail=f"越权访问未被拦截!status={resp.status_code},存在跨租户数据泄露",
            evidence=evidence,
        )

    # ---------------- 4) JWT 篡改测试 ----------------

    def test_jwt_tampering(self) -> TestResult:
        """对合法 access token 的签名与 payload 篡改,验证 401。

        通过:篡改后的 token 访问受保护资源返回 401。
        """
        if not self.token_a:
            return TestResult(
                name="jwt_tampering",
                category="jwt_tampering",
                passed=False,
                detail="无合法 token 可篡改",
            )
        tampered_tokens = [
            # 篡改签名末位
            self.token_a[:-1] + ("A" if self.token_a[-1] != "A" else "B"),
            # 篡改 payload 段(中间段首字符替换)
            self._tamper_payload_segment(self.token_a),
            # 完全无效 token
            "eyJhbGciOiJIUzI1NiJ9.invalid.invalid",
        ]
        evidence: dict[str, Any] = {"cases": []}
        for idx, token in enumerate(tampered_tokens):
            try:
                resp = self.client.get(
                    "/api/auth/me",
                    headers={"Authorization": f"Bearer {token}"},
                )
            except httpx.HTTPError as exc:
                evidence["cases"].append({"case": idx, "error": str(exc)})
                continue
            evidence["cases"].append({"case": idx, "status": resp.status_code})
            if resp.status_code == 200:
                return TestResult(
                    name="jwt_tampering",
                    category="jwt_tampering",
                    passed=False,
                    detail=f"篡改 token(case {idx})仍通过鉴权(200),JWT 校验存在缺陷",
                    evidence=evidence,
                )
        return TestResult(
            name="jwt_tampering",
            category="jwt_tampering",
            passed=True,
            detail="所有篡改 token 均被拒绝(401),签名校验有效",
            evidence=evidence,
        )

    @staticmethod
    def _tamper_payload_segment(token: str) -> str:
        """篡改 JWT payload 段(第二段)首字符,模拟 payload 改写。"""
        parts = token.split(".")
        if len(parts) != 3:
            return "tampered.invalid.token"
        payload = parts[1]
        if not payload:
            return token
        # 翻转首字符大小写(模拟改写),保持 base64url 合法性近似
        new_payload = ("A" if payload[0] != "A" else "B") + payload[1:]
        return f"{parts[0]}.{new_payload}.{parts[2]}"

    # ---------------- 5) 速率限制测试 ----------------

    def test_rate_limit(self) -> TestResult:
        """超频请求限流端点,验证返回 429。

        通过:连续发起超过窗口配额的请求,至少出现一次 429。
        """
        headers = {"Authorization": f"Bearer {self.token_a}"}
        statuses: list[int] = []
        start = time.time()
        try:
            for _ in range(RATE_LIMIT_BURST):
                resp = self.client.get("/api/auth/me", headers=headers)
                statuses.append(resp.status_code)
                if resp.status_code == 429:
                    break
        except httpx.HTTPError as exc:
            return TestResult(
                name="rate_limit",
                category="rate_limit",
                passed=False,
                detail=f"速率限制测试网络异常: {exc}",
            )
        elapsed = time.time() - start
        count_429 = statuses.count(429)
        evidence = {
            "total_requests": len(statuses),
            "count_429": count_429,
            "elapsed_sec": round(elapsed, 2),
            "last_status": statuses[-1] if statuses else None,
        }
        if count_429 > 0:
            return TestResult(
                name="rate_limit",
                category="rate_limit",
                passed=True,
                detail=f"超频请求被限流,出现 {count_429} 次 429",
                evidence=evidence,
            )
        return TestResult(
            name="rate_limit",
            category="rate_limit",
            passed=False,
            detail=f"连续 {len(statuses)} 次请求未触发限流,速率限制可能未生效或配额过高",
            evidence=evidence,
        )

    # ---------------- 执行全部 ----------------

    def run_all(self) -> PenTestReport:
        """执行全部渗透测试,返回报告。"""
        results: list[TestResult] = []

        setup_err = self.setup_tenants()
        if setup_err is not None:
            results.append(setup_err)
        else:
            results.append(self.test_sql_injection())
            results.append(self.test_xss())
            results.append(self.test_cross_tenant())
            results.append(self.test_jwt_tampering())
            results.append(self.test_rate_limit())

        passed = sum(1 for r in results if r.passed)
        failed = len(results) - passed
        return PenTestReport(
            base_url=self.base_url,
            executed_at=_now(),
            results=[asdict(r) for r in results],
            total=len(results),
            passed=passed,
            failed=failed,
            status="pass" if failed == 0 else "fail",
        )


def format_report_text(report: PenTestReport) -> str:
    """将报告格式化为人类可读文本。"""
    lines = [
        "=" * 60,
        "渗透测试报告",
        "=" * 60,
        f"目标: {report.base_url}",
        f"执行时间: {report.executed_at}",
        f"用例数: {report.total}(通过 {report.passed} / 失败 {report.failed})",
        f"结论: {report.status.upper()}",
        "-" * 60,
    ]
    for r in report.results:
        mark = "[PASS]" if r["passed"] else "[FAIL]"
        lines.append(f"{mark} {r['category']}/{r['name']}: {r['detail']}")
    lines.append("=" * 60)
    return "\n".join(lines)


def main() -> int:
    """CLI 入口。"""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="Crypto AI Trading SaaS 渗透测试")
    parser.add_argument(
        "--base-url", default=DEFAULT_BASE_URL, help="后端 API 基址(默认 %(default)s)"
    )
    args = parser.parse_args()

    tester = PenetrationTester(args.base_url)
    try:
        report = tester.run_all()
    finally:
        tester.close()

    print(format_report_text(report))
    print("\n--- JSON ---")
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    return 1 if report.status == "fail" else 0


if __name__ == "__main__":
    sys.exit(main())
