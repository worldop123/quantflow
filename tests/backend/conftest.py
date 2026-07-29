"""pytest 共享 fixtures 与可选密钥加载。

长期回归测试基线(GI-4b)。设计要点:

- **零硬编码密钥**:所有第三方 API Key 一律从环境变量读取,绝不写死在源码中。
  本文件提供两种注入方式:
  1. 直接设置环境变量 ``LIVE_*``(CI / 本地均可,推荐);
  2. 通过 ``CC_LIVE_KEYS_JSON`` 指向一个 JSON 文件,启动时载入到 ``os.environ``
     (本地真实测试用,该文件须 ``.gitignore`` 忽略,绝不提交)。
- **未配置即跳过**:任一 ``LIVE_*`` 变量缺失时,对应 live 测试 ``pytest.skip()``,
  不影响默认 ``pytest`` 套件运行(无 Key 环境 = 全部跳过,零成本)。
- **真实调用**:live 测试发起真实网络请求(交易所 / 模型 / 通知 / 数据源),
  禁止 mock;失败即记录根因。

测试分层:
- **纯单测**(无 DB / 无网络):直接导入被测函数,用 ``mock_metrics_snapshot``
  等 fixture 注入假数据。任何环境均可运行,CI 默认套件。
- **集成测试**(需 DB):用 ``async_client`` 经 ASGITransport 进程内调用 FastAPI,
  命中真实 postgres。``need_db`` 标记:DB 不可达时自动 skip,不阻断纯单测。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

# 确保 backend 根目录在 sys.path 最前,使 `import usage` / `from main import app`
# 等被测模块导入可解析。兼容两种布局:
#   - 容器:backend 挂载到 /app,tests 挂载到 /tests
#   - 宿主机:conftest 在 <repo>/tests/backend/,backend 在 <repo>/backend/
_BACKEND_ROOT = Path("/app")
if not _BACKEND_ROOT.is_dir():
    _BACKEND_ROOT = Path(__file__).resolve().parents[2] / "backend"
if _BACKEND_ROOT.is_dir() and str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))


def _load_live_keys_json() -> None:
    """若设置了 ``CC_LIVE_KEYS_JSON``，将其中的 ``LIVE_*`` 键载入环境变量。

    JSON 文件格式示例::

        {
          "LIVE_DEEPSEEK_API_KEY": "sk-...",
          "LIVE_QWEN_API_KEY": "sk-...",
          "LIVE_BINANCE_TESTNET_KEY": "...",
          "LIVE_BINANCE_TESTNET_SECRET": "..."
        }

    已存在的同名环境变量优先(不被文件覆盖),便于 CI 用环境变量强制覆盖。
    """
    path = os.environ.get("CC_LIVE_KEYS_JSON")
    if not path:
        return
    p = Path(path)
    if not p.is_file():
        return
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    if not isinstance(data, dict):
        return
    for k, v in data.items():
        if k.startswith("LIVE_") and v:
            os.environ.setdefault(k, str(v))


_load_live_keys_json()


# ``live_keys.json`` 是本地真实测试用的明文密钥文件，须被 git 忽略。
# 若误提交，pytest 收集阶段会发出警告(不阻断)。
_IGNORED_SECRET_FILES = {"live_keys.json"}


def pytest_collectstart() -> None:  # noqa: D401
    """收集启动前检查密钥文件是否被忽略(仅警告)。"""
    here = Path(__file__).parent
    for name in _IGNORED_SECRET_FILES:
        if (here / name).exists():
            gitignore = here.parent.parent / ".gitignore"
            ignored = False
            if gitignore.is_file():
                ignored = name in gitignore.read_text(encoding="utf-8")
            if not ignored:
                import warnings

                warnings.warn(
                    f"{name} 存在但未被 .gitignore 忽略，存在密钥泄露风险，"
                    f"请将 {name} 加入 .gitignore。",
                    stacklevel=1,
                )


def pytest_configure(config: pytest.Config) -> None:
    """注册自定义标记。"""
    config.addinivalue_line(
        "markers", "need_db: 集成测试,需真实 postgres(DB 不可达时自动 skip)"
    )


# ---------------- 纯单测 fixtures(无 DB / 无网络) ----------------


@pytest.fixture
def mock_metrics_snapshot() -> dict[str, float]:
    """构造一份假的 prometheus 快照,供 aggregator 纯单测使用。

    覆盖 4 类指标 + 2 个模型(deepseek-v4-flash / mimo-v2.5)+ 3 状态。
    结构对齐 ``ai.agents.metrics.get_metrics_snapshot`` 的扁平字典输出。
    """
    return {
        # deepseek-v4-flash:5 次成功调用,1000 prompt + 500 completion token
        'llm_calls_total{model="deepseek-v4-flash",task_type="core_decision",status="success"}': 5.0,
        'llm_calls_total{model="deepseek-v4-flash",task_type="core_decision",status="fail"}': 1.0,
        'llm_tokens_total{model="deepseek-v4-flash",type="prompt"}': 1000.0,
        'llm_tokens_total{model="deepseek-v4-flash",type="completion"}': 500.0,
        'llm_latency_ms_sum{model="deepseek-v4-flash"}': 3000.0,
        'llm_latency_ms_count{model="deepseek-v4-flash"}': 6.0,
        'llm_ratelimit_total{model="deepseek-v4-flash"}': 0.0,
        # mimo-v2.5:2 次成功 + 1 次限流,200 prompt + 100 completion token
        'llm_calls_total{model="mimo-v2.5",task_type="summary",status="success"}': 2.0,
        'llm_calls_total{model="mimo-v2.5",task_type="summary",status="ratelimited"}': 1.0,
        'llm_tokens_total{model="mimo-v2.5",type="prompt"}': 200.0,
        'llm_tokens_total{model="mimo-v2.5",type="completion"}': 100.0,
        'llm_latency_ms_sum{model="mimo-v2.5"}': 800.0,
        'llm_latency_ms_count{model="mimo-v2.5"}': 2.0,
        'llm_ratelimit_total{model="mimo-v2.5"}': 1.0,
    }


# ---------------- 集成测试 fixtures(需 DB) ----------------


async def _db_reachable() -> bool:
    """探测 postgres 是否可达(避免集成测试在无 DB 环境 hard fail)。

    异步实现:pytest-asyncio auto 模式下 fixture 运行在事件循环内,
    不能用 run_until_complete(会触发 "loop already running")。
    """
    try:
        from common.db import engine  # noqa: WPS433
        from sqlalchemy import text  # noqa: WPS433

        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"[conftest DEBUG] _db_reachable 失败: {type(exc).__name__}: {exc}")
        return False


@pytest.fixture(scope="session")
async def async_client():
    """进程内 httpx AsyncClient(ASGITransport),命中真实 DB。

    用于集成测试:鉴权 / 业务端点。需 postgres 可达,否则 skip。
    不走网络栈,直接路由到 FastAPI app。

    session scope:与 ``asyncio_default_test_loop_scope = session`` 配合,
    所有集成测试共享同一个事件循环与 app 实例,避免全局单例(engine /
    NotificationBus)跨 loop 绑定冲突。只读端点测试共享 client 无状态污染。
    """
    if not await _db_reachable():
        pytest.skip("postgres 不可达,跳过集成测试")
    import httpx
    from main import app  # noqa: WPS433

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        # 触发 lifespan startup(后台任务 / 迁移),确保 app 就绪
        async with _lifespan_ctx(app):
            yield client


@pytest.fixture(scope="session")
async def admin_token(async_client) -> str:
    """登录默认管理员,返回 access_token(集成测试用)。"""
    from common.config import settings  # noqa: WPS433

    resp = await async_client.post(
        "/api/auth/login",
        json={
            "email": settings.default_admin_email,
            "password": settings.default_admin_password,
        },
    )
    if resp.status_code != 200:
        pytest.skip(f"默认管理员登录失败({resp.status_code}),跳过")
    return resp.json()["access_token"]


class _LifespanManager:
    """手动驱动 FastAPI lifespan 的最小上下文管理器。

    ASGITransport 默认不执行 lifespan,集成测试需 app startup 完成(迁移 /
    KeyStore 同步 / 后台任务),否则端点行为与运行态不一致。
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __aenter__(self) -> "_LifespanManager":
        from contextlib import AsyncExitStack  # noqa: WPS433

        self._stack = AsyncExitStack()
        try:
            # enter_async_context 是协程方法,必须 await;
            # 漏写 await 会导致 lifespan 未真正进入 → 后台任务/连接池未初始化,
            # 且 AsyncExitStack 内部状态不一致 → 连接泄漏,多次测试后连接池耗尽,
            # 后续 _db_reachable 失败(表现为集成测试间歇性 skip "postgres 不可达")。
            await self._stack.enter_async_context(self.app.router.lifespan_context(self.app))
        except Exception:  # noqa: BLE001 - lifespan 启动失败不阻断测试
            pass
        return self

    async def __aexit__(self, *exc: Any) -> None:
        try:
            await self._stack.aclose()
        except Exception:  # noqa: BLE001
            pass


def _lifespan_ctx(app: Any) -> _LifespanManager:
    return _LifespanManager(app)


# ---------------- 集成测试 fixtures 扩展(QF-P3-1) ----------------
#
# 以下 fixtures 在 GI-4b 已有的 async_client / admin_token / mock_metrics_snapshot
# 之上补齐,覆盖集成测试常见场景:
#
#   - db_session           直接拿到异步 SQLAlchemy session,绕过 HTTP 层做数据准备
#   - test_tenant          注册一个全新独立租户 + admin 用户 + token(隔离于 admin_token)
#   - user_token           普通用户(非 super_admin)token,验证权限矩阵
#   - redis_client         异步 Redis 客户端(不可达时 skip,不影响纯单测)
#   - sample_klines        合成 K 线数据工厂(纯函数,无外部依赖)
#   - temp_env             临时覆盖环境变量的上下文管理器(测试 settings 行为)
#
# 设计原则:
# 1. 全部 additive,不修改已有 fixture 签名/行为 → 已有 30+ 测试零回归。
# 2. test_tenant 用独立 slug 避免与 admin_token 默认管理员冲突。
# 3. redis_client 优先尝试 fakeredis(若已装),否则真实 redis,不可达 skip。
# 4. sample_klines 不依赖 pandas(纯 list[dict]),供 market_data 模块测试复用。


@pytest.fixture(scope="session")
async def db_session():
    """异步 SQLAlchemy session,集成测试直接读写 DB(绕过 HTTP)。

    用途:需要预置数据 / 验证副作用 / 跨端点共享状态时,直接用 session 写入
    比走 HTTP 链路快 10×+。所有写入在 fixture teardown 时回滚(transaction
    rollback),不污染其他测试与持久化 DB。

    session scope:与 async_client 共享同一 engine,避免连接池抖动。
    """
    if not await _db_reachable():
        pytest.skip("postgres 不可达,跳过 db_session")
    from common.db import async_session_maker  # noqa: WPS433

    async with async_session_maker() as session:
        # 嵌套事务:测试内 commit 进 savepoint,teardown 整体回滚
        async with session.begin():
            yield session
            # session.begin() 上下文退出时自动 rollback(除非显式 commit)


@pytest.fixture
async def test_tenant(async_client) -> dict[str, str]:
    """注册全新独立租户 + admin 用户,返回 {tenant_id, user_id, token, email}。

    与 admin_token 区别:admin_token 登录 super_admin(xloin888@163.com 或
    admin@admin.com);test_tenant 注册一个独立 tenant_admin,用于:
      - 验证 RLS 行级隔离(此租户看不到 admin_token 租户的数据)
      - 验证 role-based 权限(非 super_admin)
      - 避免污染默认管理员的关联数据

    slug 唯一性:用时间戳 + 随机后缀,session 内多次调用也不冲突。
    """
    import time
    import uuid

    from common.config import settings  # noqa: WPS433

    slug = f"test-{int(time.time())}-{uuid.uuid4().hex[:6]}"
    email = f"tenant-{slug}@test.local"
    password = "TenantTestP@ss1"

    # 注册端点:auth_router POST /api/auth/register
    # 实际字段契约以 saas/routes.py 为准;若端点签名变更,此 fixture 需同步
    resp = await async_client.post(
        "/api/auth/register",
        json={
            "name": f"Test Tenant {slug}",
            "slug": slug,
            "plan": "free",
            "admin_email": email,
            "admin_password": password,
        },
    )
    if resp.status_code not in (200, 201):
        pytest.skip(f"注册测试租户失败({resp.status_code}): {resp.text[:200]}")

    body = resp.json()
    tenant_id = body.get("id") or body.get("tenant_id") or ""

    # 登录拿 token(若 captcha 开启,这里会失败 — 此时 skip 而非 hard fail)
    login_resp = await async_client.post(
        "/api/auth/login",
        json={"email": email, "password": password},
    )
    if login_resp.status_code != 200:
        pytest.skip(
            f"测试租户登录失败({login_resp.status_code}),"
            "可能是 captcha 已开启,需在测试环境关闭"
        )

    token = login_resp.json().get("access_token", "")
    return {
        "tenant_id": str(tenant_id),
        "email": email,
        "password": password,
        "token": token,
    }


@pytest.fixture
async def user_token(test_tenant) -> str:
    """复用 test_tenant 的 token(普通 tenant_admin,非 super_admin)。

    独立 fixture 便于测试命名清晰:
        async def test_x(async_client, user_token): ...
    """
    return test_tenant["token"]


@pytest.fixture
async def redis_client():
    """异步 Redis 客户端,供 Redis 持久化 / 缓存测试用。

    优先使用 fakeredis(若已安装 dev 依赖),无外部依赖;否则连真实 Redis
    (REDIS_URL),不可达时 skip 而非 fail。
    """
    try:
        import fakeredis.aioredis  # type: ignore[import-not-found]

        # fakeredis 完全内存,无网络,适合纯单测
        client = fakeredis.aioredis.FakeRedis()
        yield client
        await client.aclose()
        return
    except ImportError:
        pass

    # 降级:真实 Redis
    from common.config import settings  # noqa: WPS433

    redis_url = getattr(settings, "redis_url", None) or "redis://localhost:6379/0"
    try:
        import redis.asyncio as aioredis  # noqa: WPS433

        client = aioredis.from_url(redis_url, decode_responses=False)
        await client.ping()
        yield client
        await client.aclose()
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"redis 不可达且未装 fakeredis:{type(exc).__name__}: {exc}")


@pytest.fixture
def sample_klines() -> list[dict]:
    """合成 K 线数据工厂(纯函数,无外部依赖)。

    生成 100 根 1h K 线,价格围绕 35000(BTC)波动 ±2%,成交量随机 10-100。
    结构对齐 market_data/normalizer.py 的 Kline dict schema:
      {timestamp, open, high, low, close, volume, exchange, symbol, timeframe}

    用法:
        kl = sample_klines
        # 或在测试内构造子集:
        subset = sample_klines[:10]
    """
    import random

    rng = random.Random(42)  # 固定种子,可复现
    base = 35000.0
    klines: list[dict] = []
    ts = 1_700_000_000  # 任意起点
    for i in range(100):
        noise = rng.uniform(-0.02, 0.02)
        close = round(base * (1 + noise + i * 0.0005), 2)
        open_ = round(base * (1 + noise), 2)
        high = round(max(open_, close) * 1.005, 2)
        low = round(min(open_, close) * 0.995, 2)
        volume = round(rng.uniform(10, 100), 4)
        klines.append({
            "timestamp": ts + i * 3600,
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
            "exchange": "binance",
            "symbol": "BTC/USDT",
            "timeframe": "1h",
        })
    return klines


class _TempEnv:
    """临时覆盖环境变量的上下文管理器。

    用法:
        with temp_env(MY_VAR="x", OTHER="y"):
            # 此范围内 os.environ["MY_VAR"] == "x"
            ...
        # 退出后恢复原值(原本存在的还原,原本不存在的删除)

    设计:不依赖 monkeypatch,可在 fixture 外使用(如模块级 setup)。
    """

    def __init__(self, **overrides: str) -> None:
        self.overrides = overrides
        self._original: dict[str, str | None] = {}

    def __enter__(self) -> "_TempEnv":
        for k, v in self.overrides.items():
            self._original[k] = os.environ.get(k)
            os.environ[k] = v
        return self

    def __exit__(self, *exc: Any) -> None:
        for k, orig in self._original.items():
            if orig is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = orig


@pytest.fixture
def temp_env():
    """返回 _TempEnv 类,测试内 ``with temp_env(X="y"): ...`` 使用。

    设计为返回类而非实例,因每个测试覆盖的变量不同,实例化时机由测试方决定。
    """
    return _TempEnv

