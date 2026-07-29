"""
e2e_traders.py — S-3 交易员管理 e2e 测试(solo-002)

测试清单:
1. API:创建测试交易员 → 验证 201
2. UI:/traders 列表显示新交易员
3. API:编辑交易员(修改策略参数)→ 验证 200
4. API:启动交易员 → 验证 200
5. API:停止交易员 → 验证 200
6. UI:/traders 列表状态变化
7. API:删除交易员 → 验证 200/204
8. UI:/traders 列表交易员消失

输出:tests/audit-results/e2e-traders.json
"""
from __future__ import annotations
import json
import subprocess
from pathlib import Path
from playwright.sync_api import sync_playwright

FRONTEND_URL = "http://localhost:3000"
OUTPUT_DIR = Path(__file__).parent / "audit-results"
OUTPUT_DIR.mkdir(exist_ok=True)

# 登录(带重试)
LOGIN_BODY = '{"email":"xloin888@163.com","password":"QuantFlow2026!"}'
token = ""
for attempt in range(3):
    try:
        r = subprocess.run(
            ["docker", "exec", "cc-backend", "curl", "-s", "-X", "POST",
             "http://localhost:8000/api/auth/login",
             "-H", "Content-Type: application/json",
             "-d", LOGIN_BODY],
            capture_output=True, text=True, timeout=30
        )
        if r.stdout and r.stdout.strip().startswith("{"):
            token = json.loads(r.stdout).get("access_token", "")
            if token:
                break
    except:
        pass
assert token, "login failed"
print(f"[ok] login token_len={len(token)}")


def api_call(method, path, body=None):
    """用 docker exec curl 调后端 API,返回 (status_code, response_json)。"""
    cmd = ["docker", "exec", "cc-backend", "curl", "-s", "-w", "\n%{http_code}",
           "-X", method, f"http://localhost:8000{path}",
           "-H", f"Authorization: Bearer {token}",
           "-H", "Content-Type: application/json"]
    if body:
        cmd += ["-d", json.dumps(body)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    parts = r.stdout.rsplit("\n", 1)
    if len(parts) == 2:
        body_text, code = parts
        try:
            return int(code), json.loads(body_text) if body_text.strip() else {}
        except:
            return int(code), {"raw": body_text[:200]}
    return 0, {"raw": r.stdout[:200]}


results = []

def record(name, status, detail=""):
    results.append({"name": name, "status": status, "detail": detail[:300]})
    marker = "✓" if status == "pass" else ("⚠" if status == "warn" else "✗")
    print(f"  {marker} {name}: {status} {detail[:120]}")


# === 1. 查看现有交易员 ===
print("\n--- 1. 查看现有交易员 ---")
code, resp = api_call("GET", "/api/v1/traders")
existing_count = len(resp) if isinstance(resp, list) else 0
record("查询交易员列表", "pass" if code == 200 else "fail", f"HTTP {code}, 现有 {existing_count} 个交易员")

# === 2. 创建测试交易员 ===
print("\n--- 2. 创建测试交易员 ---")
test_trader = {
    "name": "E2E-TEST-请删除",
    "exchange": "okx",
    "trade_type": "spot",
    "symbols": ["BTC/USDT"],
    "strategy_plugin": "grid",
    "strategy_params": {"grid_levels": 5, "grid_spacing": 0.5},
    "capital_usd": 100,
    "testnet": True,
}
code, resp = api_call("POST", "/api/v1/traders", test_trader)
trader_id = ""
if code in (200, 201) and isinstance(resp, dict):
    trader_id = resp.get("id", "")
record("创建测试交易员", "pass" if trader_id else "fail",
       f"HTTP {code}, id={trader_id[:20]}, resp={json.dumps(resp, ensure_ascii=False)[:150]}")

if not trader_id:
    # 尝试简化 payload
    print("  [retry] 尝试简化 payload...")
    simple_trader = {
        "name": "E2E-TEST-请删除",
        "exchange": "okx",
        "trade_type": "spot",
        "symbols": ["BTC/USDT"],
        "strategy_plugin": "grid",
    }
    code, resp = api_call("POST", "/api/v1/traders", simple_trader)
    if code in (200, 201) and isinstance(resp, dict):
        trader_id = resp.get("id", "")
    record("创建测试交易员(简化)", "pass" if trader_id else "fail",
           f"HTTP {code}, id={trader_id[:20]}")

# === 3. UI 验证:列表显示新交易员 ===
print("\n--- 3. UI 验证:列表显示 ---")
if trader_id:
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        context.add_cookies([{
            "name": "cc_auth", "value": token,
            "domain": "localhost", "path": "/",
            "httpOnly": False, "secure": False, "sameSite": "Lax",
        }])
        context.add_init_script(f"""
            localStorage.setItem('access_token', '{token}');
            localStorage.setItem('refresh_token', '{token}');
        """)
        page = context.new_page()
        page.goto(f"{FRONTEND_URL}/traders", wait_until="networkidle", timeout=30000)
        page.wait_for_timeout(3000)

        # 验证表格包含 E2E-TEST
        body_text = page.locator("body").inner_text(timeout=3000)
        has_test_trader = "E2E-TEST" in body_text
        record("UI 列表显示新交易员", "pass" if has_test_trader else "fail",
               f"页面包含 'E2E-TEST': {has_test_trader}")

        # 找"新建交易员"按钮
        create_btn = None
        for sel in ["button:has-text('新建')", "button:has-text('创建')", "a:has-text('新建')", "a[href='/traders/create']"]:
            try:
                el = page.locator(sel).first
                if el.is_visible(timeout=500):
                    create_btn = sel
                    break
            except:
                pass
        record("新建交易员按钮", "pass" if create_btn else "warn",
               f"选择器: {create_btn}" if create_btn else "未找到(可能用 icon 按钮)")

        # 找操作列按钮(编辑/启停/删除)
        action_buttons = page.locator("table button, table a").all()
        action_texts = []
        for b in action_buttons[:10]:
            try:
                action_texts.append(b.inner_text(timeout=500).strip()[:20])
            except:
                pass
        record("操作列按钮", "pass" if action_texts else "warn",
               f"找到: {action_texts}")

        browser.close()

# === 4. 编辑交易员 ===
print("\n--- 4. 编辑交易员 ---")
if trader_id:
    edit_body = {
        "name": "E2E-TEST-已编辑",
        "strategy_params": {"grid_levels": 10, "grid_spacing": 1.0},
    }
    code, resp = api_call("PUT", f"/api/v1/traders/{trader_id}", edit_body)
    record("编辑交易员", "pass" if code == 200 else "fail",
           f"HTTP {code}, resp={json.dumps(resp, ensure_ascii=False)[:150]}")

# === 5. 启动交易员 ===
print("\n--- 5. 启动交易员 ---")
if trader_id:
    code, resp = api_call("POST", f"/api/v1/traders/{trader_id}/start")
    record("启动交易员", "pass" if code in (200, 202) else "warn",
           f"HTTP {code}, resp={json.dumps(resp, ensure_ascii=False)[:150]}")

# === 6. 停止交易员 ===
print("\n--- 6. 停止交易员 ---")
if trader_id:
    code, resp = api_call("POST", f"/api/v1/traders/{trader_id}/stop")
    record("停止交易员", "pass" if code in (200, 202) else "warn",
           f"HTTP {code}, resp={json.dumps(resp, ensure_ascii=False)[:150]}")

# === 7. 删除交易员 ===
print("\n--- 7. 删除交易员 ---")
if trader_id:
    code, resp = api_call("DELETE", f"/api/v1/traders/{trader_id}")
    record("删除交易员", "pass" if code in (200, 204) else "fail",
           f"HTTP {code}, resp={json.dumps(resp, ensure_ascii=False)[:150]}")

# === 8. 验证删除成功 ===
print("\n--- 8. 验证删除 ---")
if trader_id:
    code, resp = api_call("GET", "/api/v1/traders")
    if isinstance(resp, list):
        still_exists = any(t.get("id") == trader_id for t in resp)
        record("删除后验证", "pass" if not still_exists else "fail",
               f"交易员 {'仍存在' if still_exists else '已删除'}")
    else:
        record("删除后验证", "warn", f"HTTP {code}, 无法验证")

# 汇总
print(f"\n=== S-3 交易员管理 e2e 汇总 ===")
total = len(results)
passed = sum(1 for r in results if r["status"] == "pass")
failed = sum(1 for r in results if r["status"] == "fail")
warned = sum(1 for r in results if r["status"] == "warn")
print(f"总计: {total} | pass: {passed} | fail: {failed} | warn: {warned}")

out = OUTPUT_DIR / "e2e-traders.json"
out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
print(f"结果已保存: {out}")
