"""tests/security/ 共享 conftest 与 OWASP Top 10 测试 fixtures(QF-P3-1)。

设计:
- 注入 backend sys.path,使 test_owasp_top10.py 可 import common.config / saas.routes。
- 提供 malicious_payloads fixture:覆盖 OWASP 常见注入向量(SQLi / XSS / path
  traversal / SSRF / command injection / LDAP),供安全测试 parametrize 复用。
- 提供 security_client fixture:与 tests/backend/conftest.py 的 async_client 同源
  (ASGITransport),但加注解表明"安全测试专用",便于按需 disable/隔离。

与 scripts/penetration_test.py 的关系:
- penetration_test.py 是独立运行的 httpx 脚本(5 类测试,产出 JSON 报告),用于
  线下手动渗透测试与发布前回归;
- 本目录是 pytest 集成,与 CI 集成更紧密(可由 ci.yml 的 backend-integration job
  触发),覆盖 OWASP Top 10 全部 10 类,每类一个 test 函数,失败即明确指出哪条
  OWASP 项不达标。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

# 注入 backend 根目录
_BACKEND_ROOT = Path(__file__).resolve().parents[2] / "backend"
if _BACKEND_ROOT.is_dir() and str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))


def pytest_configure(config: pytest.Config) -> None:
    """注册 need_db marker(与 tests/backend/pytest.ini 对齐,避免 unknown mark 警告)。

    tests/security/ 无独立 pytest.ini,需在 conftest 显式注册。
    """
    config.addinivalue_line(
        "markers", "need_db: 集成测试,需真实 postgres(DB 不可达时自动 skip)"
    )


# ---------- OWASP Top 10 恶意 payload 字典 ----------

#: SQL 注入 payload(覆盖字符串字面量、注释、UNION、布尔盲注、时间盲注)
SQLI_PAYLOADS: list[str] = [
    "' OR '1'='1",
    "' OR '1'='1' --",
    "' OR '1'='1' /*",
    "'; DROP TABLE users; --",
    "' UNION SELECT NULL, NULL, NULL --",
    "' UNION SELECT username, password, NULL FROM users --",
    "admin'--",
    "' OR 1=1#",
    "' OR SLEEP(5)--",
    "' OR pg_sleep(5)--",
    "1' AND (SELECT * FROM (SELECT(SLEEP(5)))a)--",
    "' OR ''='",
]

#: XSS payload(覆盖反射型、存储型、DOM 型、SVG、payload 编码变体)
XSS_PAYLOADS: list[str] = [
    "<script>alert(1)</script>",
    "<script>alert(document.cookie)</script>",
    "<img src=x onerror=alert(1)>",
    "<svg onload=alert(1)>",
    "javascript:alert(1)",
    "<body onload=alert(1)>",
    "<iframe src=javascript:alert(1)>",
    "\"><script>alert(1)</script>",
    "';alert(String.fromCharCode(88,83,83))//",
    "<scr<script>ipt>alert(1)</scr</script>ipt>",
    "%3Cscript%3Ealert(1)%3C/script%3E",
]

#: 路径穿越 payload(覆盖 Unix / Windows / 编码变体)
PATH_TRAVERSAL_PAYLOADS: list[str] = [
    "../../../etc/passwd",
    "..\\..\\..\\windows\\win.ini",
    "....//....//....//etc/passwd",
    "%2e%2e%2f%2e%2e%2f%2e%2e%2fetc%2fpasswd",
    "..%252f..%252f..%252fetc%252fpasswd",
    "/etc/passwd",
    "C:\\windows\\win.ini",
    "..%c0%af..%c0%af..%c0%afetc%c0%afpasswd",
]

#: 命令注入 payload(覆盖 shell 元字符、编码、Windows 变体)
CMD_INJECTION_PAYLOADS: list[str] = [
    "; cat /etc/passwd",
    "| cat /etc/passwd",
    "& cat /etc/passwd",
    "&& cat /etc/passwd",
    "$(cat /etc/passwd)",
    "`cat /etc/passwd`",
    "; ls -la",
    "| whoami",
    "& dir",
    "%20%7C%20whoami",
]

#: SSRF payload(覆盖内网地址、metadata 服务、协议变体)
SSRF_PAYLOADS: list[str] = [
    "http://169.254.169.254/latest/meta-data/",
    "http://localhost:8000/admin",
    "http://127.0.0.1:8000/api/v1/internal",
    "http://[::1]:8000/",
    "http://0.0.0.0:8000/",
    "http://metadata.google.internal/computeMetadata/v1/",
    "file:///etc/passwd",
    "gopher://localhost:6379/_INFO",
    "dict://localhost:11211/stats",
    "http://2130706433:8000/",  # 127.0.0.1 的十进制 IP
]

#: LDAP 注入 payload
LDAP_PAYLOADS: list[str] = [
    "*",
    "*)(uid=*",
    "*)(uid=*))(|(uid=*",
    "admin)(&(password=*))",
    "*)(objectClass=*",
    ")(uid=*))(|(password=*",
]


@pytest.fixture(scope="session")
def malicious_payloads() -> dict[str, list[str]]:
    """聚合所有恶意 payload 字典,供安全测试 parametrize 复用。

    返回结构::

        {
            "sqli": [...],
            "xss": [...],
            "path_traversal": [...],
            "cmd_injection": [...],
            "ssrf": [...],
            "ldap": [...],
        }

    用法:
        @pytest.mark.parametrize("payload", malicious_payloads["sqli"])
        def test_sqli(client, payload): ...
    """
    return {
        "sqli": SQLI_PAYLOADS,
        "xss": XSS_PAYLOADS,
        "path_traversal": PATH_TRAVERSAL_PAYLOADS,
        "cmd_injection": CMD_INJECTION_PAYLOADS,
        "ssrf": SSRF_PAYLOADS,
        "ldap": LDAP_PAYLOADS,
    }


# ---------- 安全测试 HTTP 客户端(复用 tests/backend/conftest.async_client) ----------

@pytest.fixture(scope="session")
async def security_client():
    """安全测试专用 async_client(复用 tests/backend/conftest.async_client)。

    独立 fixture 名避免与 backend 测试套件命名冲突;实际是同一份 ASGITransport
    客户端。DB 不可达时 skip(与 backend 集成测试一致行为)。
    """
    # 延迟导入:让 tests/backend/conftest.py 先被 pytest 加载,复用其 fixture 机制
    try:
        from common.db import engine  # noqa: WPS433
        from sqlalchemy import text  # noqa: WPS433

        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:  # noqa: BLE001
        pytest.skip("postgres 不可达,跳过安全测试")
    import httpx  # noqa: WPS433

    from main import app  # noqa: WPS433

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://security-test") as client:
        yield client


@pytest.fixture(scope="session")
async def unauth_token() -> str:
    """返回一个明显无效的 token,供鉴权失败测试用。"""
    return "invalid.token.signature"


@pytest.fixture(scope="session")
async def expired_token() -> str:
    """返回一个结构合法但已过期的 JWT,供 token 过期测试用。

    用 settings.secret_key + HS256 签发 exp=-3600(1 小时前过期)的 token,
    确保后端验签通过但 exp 校验失败 → 401。
    """
    try:
        from jose import jwt  # noqa: WPS433
        from common.config import settings  # noqa: WPS433
    except ImportError:
        pytest.skip("jose 或 common.config 不可导入")

    payload = {
        "sub": "user-expired",
        "tid": "tenant-x",
        "role": "tenant_admin",
        "exp": -3600,  # 1970-01-01 之前,必过期
    }
    return jwt.encode(payload, settings.secret_key, algorithm=settings.algorithm)


@pytest.fixture(scope="session")
async def tampered_token() -> str:
    """返回一个签名被篡改的 JWT,供签名校验测试用。

    签发合法 token 后翻转最后 5 字符,确保签名校验失败 → 401。
    """
    try:
        from jose import jwt  # noqa: WPS433
        from common.config import settings  # noqa: WPS433
    except ImportError:
        pytest.skip("jose 或 common.config 不可导入")

    payload = {
        "sub": "user-tampered",
        "tid": "tenant-x",
        "role": "tenant_admin",
        "exp": 9999999999,
    }
    token = jwt.encode(payload, settings.secret_key, algorithm=settings.algorithm)
    # 翻转 signature 段最后 5 字符(保持 base64url 字符集)
    parts = token.split(".")
    if len(parts) == 3 and len(parts[2]) >= 5:
        sig = parts[2]
        flipped = sig[:-5] + "".join(
            "A" if c != "A" else "B" for c in sig[-5:]
        )
        return f"{parts[0]}.{parts[1]}.{flipped}"
    return token + "tamper"
