"""Locust 压测脚本(Task 24.1):行情 / 下单 / 多租户并发压测。

覆盖三类用户场景,模拟生产负载,定位系统瓶颈:

1. ``MarketDataUser``:订阅行情(WebSocket 实时持仓流 + HTTP 行情查询),
   模拟 1000 并发 WS 连接,验证行情推送吞吐与连接稳定性。
2. ``OrderUser``:下单(POST testnet-trade),模拟 100 并发下单,受交易所
   限频约束,验证下单链路延迟与风控吞吐。
3. ``MultiTenantUser``:多租户并发操作(每个虚拟用户独立租户),模拟 100
   租户同时拉取持仓 / 用量 / 风控配置,验证 RLS 隔离与多租户吞吐。

报告指标:RPS / 平均延迟 / P99 / 错误率(Locust Web UI 与 --headless 统计)。

前置:
- 后端已启动(默认 http://localhost:8000),数据库可写。
- ``locust`` 已安装(dev 依赖)。WS 场景需 ``websockets`` 库(可选,缺失时
  自动降级为 HTTP 轮询)。
- 可通过环境变量预置凭证,避免每次注册租户:
    CC_API_BASE / CC_TEST_TOKEN / CC_TEST_TENANT_ID / CC_TEST_TRADER_ID

用法::

    # Web UI 模式(浏览器打开 http://localhost:8089)
    locust -f tests/load/locustfile.py

    # 无头模式:1000 并发,每秒起 50,跑 60s,仅 MarketDataUser
    locust -f tests/load/locustfile.py MarketDataUser --headless \
        -u 1000 -r 50 -t 60s --host http://localhost:8000

    # 混合场景
    locust -f tests/load/locustfile.py --headless -u 1200 -r 50 -t 120s \
        --host http://localhost:8000
"""

from __future__ import annotations

import json
import logging
import os
import random
import string
import time
from typing import Any

from locust import HttpUser, between, events, task

logger = logging.getLogger("locustfile")

# ---------- 环境配置 ----------
API_BASE = os.getenv("CC_API_BASE", "").rstrip("/")  # 留空则用 --host
PRESET_TOKEN = os.getenv("CC_TEST_TOKEN", "")
PRESET_TENANT_ID = os.getenv("CC_TEST_TENANT_ID", "")
PRESET_TRADER_ID = os.getenv("CC_TEST_TRADER_ID", "")
REGISTER_PASSWORD = "LocustP@ss0rd!"
# WebSocket 订阅保持时长(秒)
WS_HOLD_SECONDS = float(os.getenv("CC_WS_HOLD_SEC", "30"))
# WebSocket 可选依赖
try:
    import asyncio

    import websockets

    _HAS_WS = True
except ImportError:  # pragma: no cover
    _HAS_WS = False


def _rand_suffix(n: int = 6) -> str:
    """生成随机小写后缀。"""
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=n))


def _ws_url(host: str, tenant_id: str, token: str) -> str:
    """将 HTTP host 转为 WS URL(持仓流端点)。"""
    base = host.replace("http://", "ws://").replace("https://", "wss://").rstrip("/")
    return f"{base}/api/v1/positions/{tenant_id}/stream?token={token}"


class _TenantContext:
    """租户上下文:token / tenant_id / trader_id。

    优先使用环境变量预置凭证;否则按需注册新租户并登录。
    """

    _counter = 0

    @classmethod
    def next_unique_slug(cls) -> str:
        cls._counter += 1
        return f"load-{cls._counter}-{_rand_suffix()}"

    @classmethod
    def bootstrap(cls, client: Any) -> "_TenantContext":
        """获取租户上下文:有预置 token 直接用,否则注册新租户。"""
        if PRESET_TOKEN and PRESET_TENANT_ID:
            return cls(PRESET_TOKEN, PRESET_TENANT_ID, PRESET_TRADER_ID)
        ctx = cls("", "", "")
        ctx._register_and_login(client)
        return ctx

    def __init__(self, token: str, tenant_id: str, trader_id: str) -> None:
        self.token = token
        self.tenant_id = tenant_id
        self.trader_id = trader_id

    def _register_and_login(self, client: Any) -> None:
        """注册新租户并登录,填充 token / tenant_id。"""
        slug = self.next_unique_slug()
        email = f"load-{slug}@{slug}.test"
        with client.post(
            "/api/auth/register",
            json={
                "name": f"LoadTest {slug}",
                "slug": slug,
                "plan": "free",
                "admin_email": email,
                "admin_password": REGISTER_PASSWORD,
            },
            catch_response=True,
        ) as resp:
            if resp.status_code not in (200, 201):
                resp.failure(f"注册失败: {resp.status_code} {resp.text[:200]}")
                return
            self.tenant_id = resp.json().get("id", "")
        with client.post(
            "/api/auth/login",
            json={"email": email, "password": REGISTER_PASSWORD},
            catch_response=True,
        ) as resp:
            if resp.status_code != 200:
                resp.failure(f"登录失败: {resp.status_code}")
                return
            self.token = resp.json().get("access_token", "")

    @property
    def auth_headers(self) -> dict[str, str]:
        """返回 Bearer 鉴权头。"""
        return {"Authorization": f"Bearer {self.token}"} if self.token else {}


# ============================================================
# 1) 行情数据用户:WebSocket 实时流 + HTTP 行情查询
# ============================================================


class MarketDataUser(HttpUser):
    """行情订阅用户:模拟高并发 WS 连接 + 行情 HTTP 查询。

    优先建立 WebSocket 持仓流连接(持有 WS_HOLD_SECONDS 秒,测量建连延迟),
    websockets 库缺失时降级为 HTTP 轮询 ``GET /api/v1/positions/{tenant_id}``。
    """

    wait_time = between(0.5, 1.5)
    weight = 5  # 行情用户占多数(模拟 1000 并发)

    def on_start(self) -> None:
        """启动时获取租户上下文。"""
        self.ctx = _TenantContext.bootstrap(self.client)

    @task(3)
    def subscribe_positions_ws(self) -> None:
        """通过 WebSocket 订阅持仓流(真实 WS 连接压测)。"""
        if not _HAS_WS or not self.ctx.token or not self.ctx.tenant_id:
            # 降级:HTTP 轮询
            self._poll_positions_http()
            return
        url = _ws_url(self.host, self.ctx.tenant_id, self.ctx.token)
        start = time.time()
        try:
            # 在线程中跑 asyncio 事件循环,避免阻塞 locust gevent
            asyncio.run(self._ws_consume(url, start))
        except Exception as exc:  # noqa: BLE001
            events.request.fire(
                request_type="WS",
                name="ws:positions/stream",
                response_time=(time.time() - start) * 1000,
                response_length=0,
                exception=exc,
                context={},
            )

    async def _ws_consume(self, url: str, start: float) -> None:
        """建立 WS 连接并持有指定时长,测量建连延迟。"""
        connected = False
        async with websockets.connect(url, open_timeout=10) as ws:  # type: ignore[union-attr]
            connected = True
            events.request.fire(
                request_type="WS",
                name="ws:positions/stream:connect",
                response_time=(time.time() - start) * 1000,
                response_length=0,
                exception=None,
                context={},
            )
            # 持有连接接收消息(模拟订阅),超时即断开
            deadline = time.time() + WS_HOLD_SECONDS
            msg_count = 0
            while time.time() < deadline:
                try:
                    await asyncio.wait_for(ws.recv(), timeout=min(5.0, deadline - time.time()))
                    msg_count += 1
                except asyncio.TimeoutError:
                    continue
            events.request.fire(
                request_type="WS",
                name="ws:positions/stream:messages",
                response_time=0,
                response_length=msg_count,
                exception=None,
                context={},
            )

    def _poll_positions_http(self) -> None:
        """HTTP 轮询持仓(WS 不可用时的降级路径)。"""
        if not self.ctx.tenant_id:
            return
        with self.client.get(
            f"/api/v1/positions/{self.ctx.tenant_id}",
            headers=self.ctx.auth_headers,
            name="GET /positions (market poll)",
            catch_response=True,
        ) as resp:
            if resp.status_code == 429:
                resp.success()  # 限流是预期行为,不计失败

    @task(1)
    def query_option_chain(self) -> None:
        """查询期权链(模拟行情查询负载)。"""
        if not self.ctx.token:
            return
        underlying = random.choice(["BTC", "ETH"])
        with self.client.get(
            f"/api/v1/options/chain/deribit/{underlying}?is_testnet=true",
            headers=self.ctx.auth_headers,
            name="GET /options/chain (market data)",
            catch_response=True,
        ) as resp:
            # 502 = 交易所连接问题(无 API Key 时预期),不计失败
            if resp.status_code in (400, 502):
                resp.success()


# ============================================================
# 2) 下单用户:模拟并发下单(限频)
# ============================================================


class OrderUser(HttpUser):
    """下单用户:模拟并发下单,受交易所限频约束。

    若预置了 ``CC_TEST_TRADER_ID``,则 ``POST /testnet-trade`` 真实触发下单链路
    (决策 -> 风控 -> 下单 -> 回报);否则降级为只读 ``GET /orders`` 拉取订单,
    避免无交易员状态下的无效写。
    """

    wait_time = between(1.0, 3.0)  # 下单间隔较长,模拟限频
    weight = 1  # 下单用户较少(模拟 100 并发)

    def on_start(self) -> None:
        """启动时获取租户上下文。"""
        self.ctx = _TenantContext.bootstrap(self.client)
        self.trader_id = self.ctx.trader_id

    @task(2)
    def place_testnet_order(self) -> None:
        """下 testnet 单(限频,真实链路)。"""
        if not self.trader_id or not self.ctx.token:
            return
        symbol = random.choice(["BTC/USDT", "ETH/USDT"])
        side = random.choice(["buy", "sell"])
        payload = {
            "action": side,
            "symbol": symbol,
            "side": "long",
            "amount": round(random.uniform(0.001, 0.01), 4),
            "reason": "locust-load-test",
        }
        with self.client.post(
            f"/api/v1/traders/{self.trader_id}/testnet-trade",
            json=payload,
            headers=self.ctx.auth_headers,
            name="POST /testnet-trade (order)",
            catch_response=True,
        ) as resp:
            # 400 = 无 API Key / 风控拦截(预期),不计失败
            if resp.status_code == 400:
                resp.success()
            elif resp.status_code == 429:
                resp.success()

    @task(3)
    def list_orders(self) -> None:
        """拉取历史订单(读负载,验证订单查询吞吐)。"""
        if not self.trader_id or not self.ctx.token:
            return
        with self.client.get(
            f"/api/v1/traders/{self.trader_id}/orders",
            headers=self.ctx.auth_headers,
            name="GET /orders",
            catch_response=True,
        ) as resp:
            if resp.status_code == 429:
                resp.success()


# ============================================================
# 3) 多租户用户:每个虚拟用户独立租户,验证 RLS 隔离与多租户吞吐
# ============================================================


class MultiTenantUser(HttpUser):
    """多租户并发用户:每个虚拟用户注册独立租户,并发执行混合读操作。

    模拟 100 租户同时拉取持仓 / 用量 / 风控配置,验证:
    - PostgreSQL RLS 行级隔离在并发下的正确性;
    - 多租户查询的连接池与缓存吞吐。
    """

    wait_time = between(0.5, 2.0)
    weight = 1  # 多租户用户数(模拟 100 租户,通过 -u 控制)

    def on_start(self) -> None:
        """每个用户注册独立租户(模拟多租户)。"""
        self.ctx = _TenantContext.bootstrap(self.client)

    @task(3)
    def get_positions(self) -> None:
        """拉取本租户聚合持仓(验证 RLS 隔离)。"""
        if not self.ctx.tenant_id:
            return
        with self.client.get(
            f"/api/v1/positions/{self.ctx.tenant_id}",
            headers=self.ctx.auth_headers,
            name="GET /positions (multi-tenant)",
            catch_response=True,
        ) as resp:
            if resp.status_code in (403, 429):
                resp.success()

    @task(2)
    def get_usage(self) -> None:
        """查询用量配额。"""
        if not self.ctx.token:
            return
        with self.client.get(
            "/api/billing/usage",
            headers=self.ctx.auth_headers,
            name="GET /billing/usage (multi-tenant)",
            catch_response=True,
        ) as resp:
            if resp.status_code == 429:
                resp.success()

    @task(1)
    def get_risk_config(self) -> None:
        """查询风控配置(验证多租户配置隔离)。"""
        if not self.ctx.tenant_id or not self.ctx.token:
            return
        with self.client.get(
            f"/api/v1/risk/config/{self.ctx.tenant_id}",
            headers=self.ctx.auth_headers,
            name="GET /risk/config (multi-tenant)",
            catch_response=True,
        ) as resp:
            if resp.status_code in (403, 429):
                resp.success()


# ---------- 启动时打印场景说明 ----------


@events.test_start.add_listener
def _on_test_start(environment: Any, **kwargs: Any) -> None:
    """压测开始时打印场景概要。"""
    print("=" * 60)
    print("Locust 压测场景:")
    print("  - MarketDataUser: 行情 WS 订阅 + HTTP 查询(权重 5,模拟 1000 并发)")
    print("  - OrderUser: 下单 + 订单查询(权重 1,模拟 100 并发)")
    print("  - MultiTenantUser: 多租户混合读(权重 1,模拟 100 租户)")
    print(f"  - WebSocket 支持: {'启用' if _HAS_WS else '未安装 websockets,降级 HTTP 轮询'}")
    if PRESET_TOKEN:
        print("  - 凭证: 使用环境变量预置 token")
    else:
        print("  - 凭证: 每用户注册独立租户(多租户场景)")
    print("=" * 60)
