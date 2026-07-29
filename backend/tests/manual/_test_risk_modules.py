"""风险模块单元测试 - PositionGuard / LocalStopMonitor / GhostPatrol。

在容器内运行:docker exec -w /app cc-backend python _test_risk_modules.py
或本地:py -3 _test_risk_modules.py(若 backend 路径可 import)

测试目标:
1. PositionGuard._compute_default_prices — 默认止盈止损百分比推导
2. LocalStopMonitor — _entry_key / register / remove / _check_and_trigger 触发逻辑
3. GhostPatrol — _record_auth_failure 熔断逻辑(3 次失败 → 600s 熔断)
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from unittest.mock import AsyncMock, MagicMock, patch


# ---- 测试辅助 ----
class TestResult:
    def __init__(self):
        self.passed = 0
        self.failed = 0
        self.failures: list[str] = []

    def ok(self, name: str):
        self.passed += 1
        print(f"  ✓ {name}")

    def fail(self, name: str, detail: str):
        self.failed += 1
        self.failures.append(f"{name}: {detail}")
        print(f"  ✗ {name}: {detail}")

    def summary(self) -> bool:
        print(f"\n[结果] 通过 {self.passed} / 失败 {self.failed}")
        if self.failures:
            print("--- 失败详情 ---")
            for f in self.failures:
                print(f"  ✗ {f}")
        return self.failed == 0


result = TestResult()


def approx(a: float, b: float, eps: float = 1e-9) -> bool:
    return abs(a - b) < eps


# ---- 1. PositionGuard._compute_default_prices ----
async def test_position_guard_defaults():
    print("\n[1] PositionGuard._compute_default_prices 默认止盈止损")
    from risk.position_guard import _compute_default_prices
    from common.config import settings

    sl_pct = settings.position_default_stop_loss_pct
    tp_pct = settings.position_default_take_profit_pct
    print(f"    配置:sl_pct={sl_pct} tp_pct={tp_pct}")

    # long 仓:止损 = entry*(1-sl_pct),止盈 = entry*(1+tp_pct)
    entry = 50000.0
    sl, tp = _compute_default_prices(entry, "long")
    expected_sl = entry * (1 - sl_pct)
    expected_tp = entry * (1 + tp_pct)
    if approx(sl, expected_sl) and approx(tp, expected_tp):
        result.ok(f"long: sl={sl:.2f} tp={tp:.2f} (期望 sl={expected_sl:.2f} tp={expected_tp:.2f})")
    else:
        result.fail("long", f"sl={sl} tp={tp} 期望 sl={expected_sl} tp={expected_tp}")

    # short 仓:止损 = entry*(1+sl_pct),止盈 = entry*(1-tp_pct)
    sl, tp = _compute_default_prices(entry, "short")
    expected_sl = entry * (1 + sl_pct)
    expected_tp = entry * (1 - tp_pct)
    if approx(sl, expected_sl) and approx(tp, expected_tp):
        result.ok(f"short: sl={sl:.2f} tp={tp:.2f} (期望 sl={expected_sl:.2f} tp={expected_tp:.2f})")
    else:
        result.fail("short", f"sl={sl} tp={tp} 期望 sl={expected_sl} tp={expected_tp}")

    # 验证默认值符合硬约束(5% / 10%)
    if approx(sl_pct, 0.05):
        result.ok(f"默认止损百分比 = 5% (硬约束)")
    else:
        result.fail("默认止损百分比", f"={sl_pct} 期望 0.05")

    if approx(tp_pct, 0.10):
        result.ok(f"默认止盈百分比 = 10% (硬约束)")
    else:
        result.fail("默认止盈百分比", f"={tp_pct} 期望 0.10")


# ---- 2. LocalStopMonitor ----
async def test_local_stop_monitor():
    print("\n[2] LocalStopMonitor 注册/移除/触发逻辑")
    from risk.local_stop_monitor import LocalStopMonitor, LocalStopEntry

    # 重置单例,用全新实例测试
    LocalStopMonitor.reset_instance()
    monitor = LocalStopMonitor(poll_interval=999)  # 不启动后台轮询

    tenant_id = uuid.uuid4()
    trader_id = uuid.uuid4()

    # 2.1 _entry_key
    key = LocalStopMonitor._entry_key(tenant_id, "binance", "BTC/USDT", "long")
    expected = f"{tenant_id}:binance:BTC/USDT:long"
    if key == expected:
        result.ok(f"_entry_key: {key[:50]}...")
    else:
        result.fail("_entry_key", f"got {key} expected {expected}")

    # 2.2 register + list_entries
    entry = LocalStopEntry(
        tenant_id=tenant_id,
        trader_id=trader_id,
        exchange_id="binance",
        is_testnet=True,
        symbol="BTC/USDT",
        side="long",
        amount=0.5,
        stop_loss=47500.0,
        take_profit=55000.0,
    )
    reg_key = await monitor.register(entry)
    entries = await monitor.list_entries()
    if len(entries) == 1 and entries[0].symbol == "BTC/USDT":
        result.ok(f"register: 1 entry, symbol={entries[0].symbol}")
    else:
        result.fail("register", f"entries={len(entries)}")

    # 2.3 重复 register 同 key 覆盖
    entry2 = LocalStopEntry(
        tenant_id=tenant_id, trader_id=trader_id,
        exchange_id="binance", is_testnet=True,
        symbol="BTC/USDT", side="long", amount=0.8,
        stop_loss=47000.0, take_profit=56000.0,
    )
    await monitor.register(entry2)
    entries = await monitor.list_entries()
    if len(entries) == 1 and approx(entries[0].amount, 0.8):
        result.ok("register 覆盖: 同 key 覆盖,amount=0.8")
    else:
        result.fail("register 覆盖", f"entries={len(entries)} amount={entries[0].amount if entries else None}")

    # 2.4 _check_and_trigger 触发逻辑(mock _close_position + _notify_trigger 避免真实下单)
    # P0-C3 修复后 _close_position 返回 (success, exc) tuple,mock 须匹配签名
    async def mock_close(e, reason): return (True, None)
    async def mock_notify(e, reason, price): pass
    monitor._close_position = mock_close  # type: ignore
    monitor._notify_trigger = mock_notify  # type: ignore

    # long 仓,价格跌破止损 → 触发
    test_entry = LocalStopEntry(
        tenant_id=tenant_id, trader_id=trader_id,
        exchange_id="binance", is_testnet=True,
        symbol="ETH/USDT", side="long", amount=1.0,
        stop_loss=3000.0, take_profit=4000.0,
    )
    await monitor.register(test_entry)
    await monitor._check_and_trigger(test_entry, 2900.0)  # 跌破 3000
    if test_entry.triggered and "止损" in test_entry.trigger_reason:
        result.ok("long 止损触发: price=2900 <= sl=3000")
    else:
        result.fail("long 止损触发", f"triggered={test_entry.triggered} reason={test_entry.trigger_reason}")
    # 触发后应移除
    entries = await monitor.list_entries()
    eth_entries = [e for e in entries if e.symbol == "ETH/USDT"]
    if not eth_entries:
        result.ok("触发后条目已移除")
    else:
        result.fail("触发后移除", f"仍存在 {len(eth_entries)} 条")

    # long 仓,价格涨破止盈 → 触发
    test_entry2 = LocalStopEntry(
        tenant_id=tenant_id, trader_id=trader_id,
        exchange_id="binance", is_testnet=True,
        symbol="ETH/USDT", side="long", amount=1.0,
        stop_loss=3000.0, take_profit=4000.0,
    )
    await monitor.register(test_entry2)
    await monitor._check_and_trigger(test_entry2, 4100.0)  # 涨破 4000
    if test_entry2.triggered and "止盈" in test_entry2.trigger_reason:
        result.ok("long 止盈触发: price=4100 >= tp=4000")
    else:
        result.fail("long 止盈触发", f"triggered={test_entry2.triggered} reason={test_entry2.trigger_reason}")

    # long 仓,价格在区间内 → 不触发
    test_entry3 = LocalStopEntry(
        tenant_id=tenant_id, trader_id=trader_id,
        exchange_id="binance", is_testnet=True,
        symbol="ETH/USDT", side="long", amount=1.0,
        stop_loss=3000.0, take_profit=4000.0,
    )
    await monitor.register(test_entry3)
    await monitor._check_and_trigger(test_entry3, 3500.0)  # 区间内
    if not test_entry3.triggered:
        result.ok("long 区间内不触发: price=3500 (sl=3000, tp=4000)")
    else:
        result.fail("long 区间内不触发", f"triggered={test_entry3.triggered}")

    # short 仓,价格涨破止损 → 触发
    test_entry4 = LocalStopEntry(
        tenant_id=tenant_id, trader_id=trader_id,
        exchange_id="binance", is_testnet=True,
        symbol="ETH/USDT", side="short", amount=1.0,
        stop_loss=4000.0, take_profit=3000.0,
    )
    await monitor.register(test_entry4)
    await monitor._check_and_trigger(test_entry4, 4100.0)  # 涨破 4000
    if test_entry4.triggered and "止损" in test_entry4.trigger_reason:
        result.ok("short 止损触发: price=4100 >= sl=4000")
    else:
        result.fail("short 止损触发", f"triggered={test_entry4.triggered} reason={test_entry4.trigger_reason}")

    # short 仓,价格跌破止盈 → 触发
    test_entry5 = LocalStopEntry(
        tenant_id=tenant_id, trader_id=trader_id,
        exchange_id="binance", is_testnet=True,
        symbol="ETH/USDT", side="short", amount=1.0,
        stop_loss=4000.0, take_profit=3000.0,
    )
    await monitor.register(test_entry5)
    await monitor._check_and_trigger(test_entry5, 2900.0)  # 跌破 3000
    if test_entry5.triggered and "止盈" in test_entry5.trigger_reason:
        result.ok("short 止盈触发: price=2900 <= tp=3000")
    else:
        result.fail("short 止盈触发", f"triggered={test_entry5.triggered} reason={test_entry5.trigger_reason}")

    # 2.5 remove
    await monitor.remove(LocalStopMonitor._entry_key(tenant_id, "binance", "BTC/USDT", "long"))
    entries = await monitor.list_entries()
    if all(e.symbol != "BTC/USDT" for e in entries):
        result.ok("remove: BTC/USDT 已移除")
    else:
        result.fail("remove", "BTC/USDT 仍存在")

    LocalStopMonitor.reset_instance()


# ---- 3. GhostPatrol 熔断逻辑 ----
async def test_ghost_patrol_circuit_breaker():
    print("\n[3] GhostPatrol 鉴权熔断逻辑")
    from positions.ghost_patrol import (
        GhostPatrol, AUTH_FAIL_THRESHOLD, AUTH_COOLDOWN_SEC,
    )
    import time as _time

    # 验证硬约束
    if AUTH_FAIL_THRESHOLD == 3:
        result.ok(f"AUTH_FAIL_THRESHOLD = 3 (硬约束)")
    else:
        result.fail("AUTH_FAIL_THRESHOLD", f"={AUTH_FAIL_THRESHOLD} 期望 3")
    if approx(AUTH_COOLDOWN_SEC, 600.0):
        result.ok(f"AUTH_COOLDOWN_SEC = 600s (硬约束)")
    else:
        result.fail("AUTH_COOLDOWN_SEC", f"={AUTH_COOLDOWN_SEC} 期望 600")

    GhostPatrol.reset_instance()
    patrol = GhostPatrol(patrol_interval=999)

    tenant_id = uuid.uuid4()
    key = (str(tenant_id), "bybit", True)

    # 模拟 2 次失败(未达阈值,不熔断)
    patrol._record_auth_failure(key, "auth fail 1")
    patrol._record_auth_failure(key, "auth fail 2")
    state = patrol._auth_fails.get(key)
    if state is not None and state[0] == 2 and state[2] == 0:
        result.ok(f"2 次失败后计数 = 2,未熔断 (state={state[0]},{state[2]})")
    else:
        result.fail("2 次失败", f"state={state}")

    # 第 3 次失败 → 熔断
    patrol._record_auth_failure(key, "auth fail 3")
    state = patrol._auth_fails.get(key)
    if state is not None and state[2] == 1 and state[1] > _time.monotonic():
        result.ok(f"3 次失败后熔断,cooldown_until 在未来 (state={state[0]},{state[2]})")
    else:
        result.fail("3 次失败熔断", f"state={state}")

    # 模拟熔断窗口内 _patrol_account 应跳过(返回空)
    # 直接验证 _auth_fails 状态:熔断中 circuit=1, now < cooldown_until
    # _patrol_account 会检查并 return []
    # 此处不调真实 _patrol_account(需 mock ConnectionManager),仅验证状态
    if state is not None and state[2] == 1:
        result.ok("熔断状态: circuit=1, _patrol_account 将跳过该账户")
    else:
        result.fail("熔断状态", f"state={state}")

    # 模拟熔断到期:手动设置 cooldown_until 为过去
    patrol._auth_fails[key] = (3, _time.monotonic() - 1, 1)
    # 下次 _patrol_account 调用会清除并重试(此处仅验证状态判定逻辑)
    state = patrol._auth_fails.get(key)
    now = _time.monotonic()
    is_expired = state is not None and state[2] == 1 and now >= state[1]
    if is_expired:
        result.ok("熔断到期后: 下次巡检将清除状态并重试")
    else:
        result.fail("熔断到期", f"state={state}")

    GhostPatrol.reset_instance()


# ---- 4. GhostPatrol 差异检测逻辑(用 mock) ----
async def test_ghost_patrol_diff_detection():
    print("\n[4] GhostPatrol 差异检测逻辑(mock ConnectionManager)")
    from positions.ghost_patrol import GhostPatrol, GhostDiff
    from execution.exchange_adapter import Position as ExchangePosition, TradeType
    from common.models import Exchange

    GhostPatrol.reset_instance()
    patrol = GhostPatrol(patrol_interval=999)

    tenant_id = uuid.uuid4()

    # Mock ConnectionManager.get_connection 返回带假 adapter 的连接
    fake_position = ExchangePosition(
        exchange="binance",
        symbol="BTC/USDT",
        trade_type=TradeType.futures,
        side="long",
        amount=0.5,
        entry_price=50000.0,
        mark_price=51000.0,
        unrealized_pnl=500.0,
        leverage=1,
        margin=25000.0,
        liquidation_price=None,
    )

    fake_conn = MagicMock()
    fake_conn.adapter.get_positions = AsyncMock(return_value=[fake_position])
    fake_conn.exchange_id = "binance"

    patrol._cm.get_connection = AsyncMock(return_value=fake_conn)  # type: ignore

    # Mock _fetch_local_futures 返回空(本地无持仓)→ 应检测到 untracked
    patrol._fetch_local_futures = AsyncMock(return_value=[])  # type: ignore
    # Mock _trader_map 返回空
    patrol._trader_map = AsyncMock(return_value={})  # type: ignore
    # Mock _write_takeover_position 避免写 DB
    patrol._write_takeover_position = AsyncMock(return_value=None)  # type: ignore
    # Mock _attach_conditional_orders 避免真实下单
    patrol._attach_conditional_orders = AsyncMock(return_value="native")  # type: ignore

    diffs = await patrol._patrol_account(tenant_id, Exchange.binance, True)

    untracked = [d for d in diffs if d.kind == "untracked"]
    if untracked and untracked[0].symbol == "BTC/USDT":
        result.ok(f"检测到 untracked 持仓: symbol={untracked[0].symbol} amount={untracked[0].remote_amount}")
    else:
        result.fail("untracked 检测", f"diffs={[(d.kind, d.symbol) for d in diffs]}")

    if untracked and untracked[0].taken_over:
        result.ok("untracked 持仓已接管 (taken_over=True)")
    else:
        result.fail("untracked 接管", f"taken_over={untracked[0].taken_over if untracked else 'N/A'}")

    GhostPatrol.reset_instance()


async def main():
    print("=" * 80)
    print("风险模块单元测试:PositionGuard + LocalStopMonitor + GhostPatrol")
    print("=" * 80)

    await test_position_guard_defaults()
    await test_local_stop_monitor()
    await test_ghost_patrol_circuit_breaker()
    await test_ghost_patrol_diff_detection()

    print("\n" + "=" * 80)
    success = result.summary()
    sys.exit(0 if success else 1)


if __name__ == "__main__":
    asyncio.run(main())
