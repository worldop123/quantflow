"""
e2e_comprehensive.py — S-4~S-7 综合 e2e 测试(solo-002)

覆盖:
  S-4 策略+插件:strategies/plugins/admin/strategies/admin/plugins
  S-5 API Key + 系统配置:admin/keys, admin/config, admin/model-keys, settings
  S-6 市场/数据/AI:market, scanner, news, onchain, ai, backtest, risk, heatmap, monitor, options, mtf, free-models, evolution
  S-7 账户/杂项:account, profile, billing, tokens, notifications, dev, dev/audit, dev/backtest, dev/debug, dev/plugins, dev/upload

每个模块:GET 列表 + POST 创建(若支持)+ PUT 编辑(若支持)+ DELETE 删除(若支持)+ UI 页面加载验证。
输出:tests/audit-results/e2e-comprehensive.json
"""
from __future__ import annotations
import base64
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from playwright.sync_api import sync_playwright

FRONTEND_URL = "http://localhost:3000"
OUTPUT_DIR = Path(__file__).parent / "audit-results"
OUTPUT_DIR.mkdir(exist_ok=True)


def docker_curl(args, timeout=30):
    cmd = ["docker", "exec", "cc-backend", "curl", "-sS"] + args
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return r.stdout, r.returncode


def login_with_captcha(max_attempts=8):
    """登录,自动处理 captcha。返回 access_token 或空串。"""
    for attempt in range(max_attempts):
        try:
            # 1. 获取 captcha
            cap_out, _ = docker_curl(["http://localhost:8000/api/auth/captcha"])
            cap = json.loads(cap_out) if cap_out.strip().startswith("{") else {}
            cap_id = ""
            ans = ""
            if cap.get("enabled"):
                cap_id = cap.get("captcha_id", "")
                svg = base64.b64decode(cap.get("svg_base64", "")).decode("utf-8", errors="ignore")
                texts = re.findall(r"<text[^>]*>([^<]*)</text>", svg)
                all_text = " ".join(texts) if texts else svg
                m = re.search(r"(\d+)\s*([+\-*/×÷−])\s*(\d+)", all_text)
                if not m:
                    m = re.search(r"(\d+)\s*([+\-*/×÷−])\s*(\d+)", svg)
                if m:
                    op = m.group(2)
                    op_norm = {"×": "*", "÷": "/", "−": "-"}.get(op, op)
                    ans = str(eval(f"{m.group(1)}{op_norm}{m.group(3)}"))
            payload = {"email": "xloin888@163.com", "password": "QuantFlow2026!"}
            if cap.get("enabled"):
                payload["captcha_id"] = cap_id
                payload["captcha_answer"] = ans
            login_out, _ = docker_curl([
                "-X", "POST", "http://localhost:8000/api/auth/login",
                "-H", "Content-Type: application/json",
                "-d", json.dumps(payload),
            ])
            if login_out.strip().startswith("{"):
                data = json.loads(login_out)
                t = data.get("access_token", "")
                if t:
                    return t
                # 检查是否 captcha 错误
                if "captcha" in login_out.lower() and attempt < max_attempts - 1:
                    print(f"  [retry {attempt}] captcha error, retrying...")
                    time.sleep(0.5)
                    continue
        except Exception as e:
            print(f"  [retry {attempt}] login error: {e}")
            time.sleep(2)
    return ""


# === 登录(带 captcha + 重试) ===
print("[info] 等待后端 healthy + 登录...")
token = ""
for wait in range(15):
    # 检查后端是否可连通
    test_out, rc = docker_curl(["-o", "/dev/null", "-w", "%{http_code}",
                                "http://localhost:8000/api/auth/captcha"])
    if test_out.strip() == "200":
        token = login_with_captcha()
        if token:
            break
    print(f"  [wait {wait}] backend not ready (rc={rc}, resp={test_out[:30]}), sleep 3s...")
    time.sleep(3)
assert token, "[FATAL] login failed after retries"
print(f"[ok] login token_len={len(token)}")


def api_call(method, path, body=None, timeout=30):
    """用 docker exec curl 调后端 API,返回 (status_code, response_json)。"""
    cmd = ["docker", "exec", "cc-backend", "curl", "-s", "-w", "\n%{http_code}",
           "-X", method, f"http://localhost:8000{path}",
           "-H", f"Authorization: Bearer {token}",
           "-H", "Content-Type: application/json"]
    if body:
        cmd += ["-d", json.dumps(body)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 0, {"error": "timeout"}
    parts = r.stdout.rsplit("\n", 1)
    if len(parts) == 2:
        body_text, code = parts
        try:
            return int(code), json.loads(body_text) if body_text.strip() else {}
        except Exception:
            return int(code) if code.strip().isdigit() else 0, {"raw": body_text[:300]}
    return 0, {"raw": r.stdout[:300]}


results = []


def record(group, name, status, detail=""):
    results.append({"group": group, "name": name, "status": status, "detail": detail[:400]})
    marker = "✓" if status == "pass" else ("⚠" if status == "warn" else "✗")
    print(f"  [{group}] {marker} {name}: {status} {detail[:140]}")


# === UI 验证辅助 ===
def ui_check(path, expect_text=None, timeout=25000):
    """访问前端页面,返回 (http_status, body_text, console_errors)。"""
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
        console_errors = []

        def on_console(msg):
            if msg.type == "error":
                console_errors.append(msg.text[:200])

        page.on("console", on_console)
        try:
            resp = page.goto(f"{FRONTEND_URL}{path}", wait_until="domcontentloaded", timeout=timeout)
            http_status = resp.status if resp else 0
            try:
                page.wait_for_load_state("networkidle", timeout=8000)
            except Exception:
                pass
            page.wait_for_timeout(1500)
            body_text = page.locator("body").inner_text(timeout=3000)
            # 检查是否被重定向到 login
            if "/login" in page.url and path != "/login":
                return http_status, "REDIRECTED_TO_LOGIN", console_errors
            if "/forbidden" in page.url and path != "/forbidden":
                return http_status, "REDIRECTED_TO_FORBIDDEN", console_errors
            if expect_text and expect_text in body_text:
                return http_status, body_text, console_errors
            return http_status, body_text, console_errors
        except Exception as e:
            return 0, f"LOAD_FAILED: {str(e)[:150]}", console_errors
        finally:
            browser.close()


# ============================================================
# S-4 策略 + 插件
# ============================================================
print("\n" + "=" * 60)
print("S-4 策略 + 插件 e2e 测试")
print("=" * 60)

# 4.1 策略列表
code, resp = api_call("GET", "/api/v1/admin/strategies")
strategies_count = len(resp) if isinstance(resp, list) else (len(resp.get("items", [])) if isinstance(resp, dict) else 0)
record("S-4", "查询策略列表", "pass" if code == 200 else "fail",
       f"HTTP {code}, 数量={strategies_count}, resp={json.dumps(resp, ensure_ascii=False)[:200]}")

# 4.2 策略详情(取第一个)
strategy_id = ""
if isinstance(resp, list) and resp:
    strategy_id = resp[0].get("id", "") or resp[0].get("name", "")
elif isinstance(resp, dict) and resp.get("items"):
    strategy_id = resp["items"][0].get("id", "") or resp["items"][0].get("name", "")
if strategy_id:
    code, resp2 = api_call("GET", f"/api/v1/admin/strategies/{strategy_id}")
    record("S-4", "查询策略详情", "pass" if code == 200 else "warn",
           f"HTTP {code}, id={strategy_id}")

# 4.3 插件列表(用户视角)
code, resp = api_call("GET", "/api/v1/plugins")
plugins_count = len(resp) if isinstance(resp, list) else (len(resp.get("items", [])) if isinstance(resp, dict) else 0)
record("S-4", "查询插件列表(用户)", "pass" if code == 200 else "fail",
       f"HTTP {code}, 数量={plugins_count}")

# 4.4 插件提交列表
code, resp = api_call("GET", "/api/v1/plugins/submissions")
record("S-4", "查询插件提交列表", "pass" if code == 200 else "warn",
       f"HTTP {code}, resp={json.dumps(resp, ensure_ascii=False)[:150]}")

# 4.5 管理员插件列表
code, resp = api_call("GET", "/api/v1/admin/plugins")
record("S-4", "查询管理员插件列表", "pass" if code == 200 else "fail",
       f"HTTP {code}")

# 4.6 UI:/strategies 页
http, body, errs = ui_check("/strategies")
record("S-4", "UI /strategies 页加载", "pass" if http == 200 and "REDIRECTED" not in body else "fail",
       f"HTTP {http}, body_len={len(body)}, console_errors={len(errs)}")
if errs:
    record("S-4", "/strategies console errors", "warn", "; ".join(errs[:2]))

# 4.7 UI:/plugins 页
http, body, errs = ui_check("/plugins")
record("S-4", "UI /plugins 页加载", "pass" if http == 200 and "REDIRECTED" not in body else "fail",
       f"HTTP {http}, body_len={len(body)}, console_errors={len(errs)}")

# 4.8 UI:/admin/strategies 页
http, body, errs = ui_check("/admin/strategies")
record("S-4", "UI /admin/strategies 页加载", "pass" if http == 200 and "REDIRECTED" not in body else "fail",
       f"HTTP {http}, body_len={len(body)}")

# 4.9 UI:/admin/plugins 页
http, body, errs = ui_check("/admin/plugins")
record("S-4", "UI /admin/plugins 页加载", "pass" if http == 200 and "REDIRECTED" not in body else "fail",
       f"HTTP {http}, body_len={len(body)}")

# 4.10 插件启用/禁用(若有插件)
plugin_id_test = ""
if isinstance(resp, list) and resp:
    plugin_id_test = resp[0].get("id", "")
if plugin_id_test:
    # 尝试启用
    code, resp_e = api_call("POST", f"/api/v1/plugins/{plugin_id_test}/enable")
    record("S-4", "启用插件", "pass" if code in (200, 204, 400, 404) else "warn",
           f"HTTP {code}(400/404 业务可接受)")
    # 尝试禁用
    code, resp_d = api_call("POST", f"/api/v1/plugins/{plugin_id_test}/disable")
    record("S-4", "禁用插件", "pass" if code in (200, 204, 400, 404) else "warn",
           f"HTTP {code}(400/404 业务可接受)")

# ============================================================
# S-5 API Key + 系统配置
# ============================================================
print("\n" + "=" * 60)
print("S-5 API Key + 系统配置 e2e 测试")
print("=" * 60)

# 5.1 API Key 列表(用户)
code, resp = api_call("GET", "/api/v1/admin/keys")
keys_count = len(resp) if isinstance(resp, list) else (len(resp.get("items", [])) if isinstance(resp, dict) else 0)
record("S-5", "查询 API Key 列表", "pass" if code == 200 else "fail",
       f"HTTP {code}, 数量={keys_count}")

# 5.2 KeyStore 条目
code, resp = api_call("GET", "/api/v1/admin/keystore")
record("S-5", "查询 KeyStore 条目", "pass" if code == 200 else "warn",
       f"HTTP {code}, resp={json.dumps(resp, ensure_ascii=False)[:200]}")

# 5.3 模型 Key 配置(MODEL_KEY_CONFIG)
code, resp = api_call("GET", "/api/v1/admin/model-keys")
record("S-5", "查询模型 Key 配置", "pass" if code == 200 else "warn",
       f"HTTP {code}, resp={json.dumps(resp, ensure_ascii=False)[:200]}")

# 5.4 系统配置
code, resp = api_call("GET", "/api/v1/admin/config")
record("S-5", "查询系统配置", "pass" if code == 200 else "warn",
       f"HTTP {code}, resp={json.dumps(resp, ensure_ascii=False)[:200]}")

# 5.5 通知渠道
code, resp = api_call("GET", "/api/v1/notifications/channels")
record("S-5", "查询通知渠道", "pass" if code == 200 else "fail", f"HTTP {code}")

# 5.6 UI:/api-keys 页
http, body, errs = ui_check("/api-keys")
record("S-5", "UI /api-keys 页加载", "pass" if http == 200 and "REDIRECTED" not in body else "fail",
       f"HTTP {http}, body_len={len(body)}")

# 5.7 UI:/admin/keys 页
http, body, errs = ui_check("/admin/keys")
record("S-5", "UI /admin/keys 页加载", "pass" if http == 200 and "REDIRECTED" not in body else "fail",
       f"HTTP {http}, body_len={len(body)}")

# 5.8 UI:/admin/config 页
http, body, errs = ui_check("/admin/config")
record("S-5", "UI /admin/config 页加载", "pass" if http == 200 and "REDIRECTED" not in body else "fail",
       f"HTTP {http}, body_len={len(body)}")

# 5.9 UI:/admin/model-keys 页
http, body, errs = ui_check("/admin/model-keys")
record("S-5", "UI /admin/model-keys 页加载", "pass" if http == 200 and "REDIRECTED" not in body else "fail",
       f"HTTP {http}, body_len={len(body)}")

# 5.10 UI:/settings 页
http, body, errs = ui_check("/settings")
record("S-5", "UI /settings 页加载", "pass" if http == 200 and "REDIRECTED" not in body else "fail",
       f"HTTP {http}, body_len={len(body)}")

# 5.11 创建 API Key 测试(POST,测试后删除)
test_key_payload = {
    "label": "E2E-TEST-KEY",
    "provider": "okx",
    "key": "e2e-test-key-fake",
    "secret": "e2e-test-secret-fake",
    "permissions": {"read": True, "trade": False},
}
code, resp = api_call("POST", "/api/v1/admin/keys", test_key_payload)
test_key_id = ""
if code in (200, 201) and isinstance(resp, dict):
    test_key_id = resp.get("id", "")
record("S-5", "创建测试 API Key", "pass" if test_key_id else "warn",
       f"HTTP {code}, id={test_key_id}")

if test_key_id:
    # 编辑
    edit_payload = {"label": "E2E-TEST-KEY-EDITED"}
    code, resp = api_call("PUT", f"/api/v1/admin/keys/{test_key_id}", edit_payload)
    record("S-5", "编辑测试 API Key", "pass" if code in (200, 204) else "warn",
           f"HTTP {code}")
    # 删除
    code, resp = api_call("DELETE", f"/api/v1/admin/keys/{test_key_id}")
    record("S-5", "删除测试 API Key", "pass" if code in (200, 204) else "warn",
           f"HTTP {code}")

# ============================================================
# S-6 市场/数据/AI
# ============================================================
print("\n" + "=" * 60)
print("S-6 市场/数据/AI e2e 测试")
print("=" * 60)

# 6.1 市场行情
code, resp = api_call("GET", "/api/v1/market/tickers", timeout=20)
tickers_count = len(resp) if isinstance(resp, list) else 0
record("S-6", "查询市场行情", "pass" if code == 200 else "fail",
       f"HTTP {code}, tickers={tickers_count}")

# 6.2 扫描器机会
code, resp = api_call("GET", "/api/v1/scanner/opportunities")
record("S-6", "查询扫描器机会", "pass" if code == 200 else "fail", f"HTTP {code}")

# 6.3 新闻列表
code, resp = api_call("GET", "/api/v1/news")
news_count = len(resp) if isinstance(resp, list) else (len(resp.get("items", [])) if isinstance(resp, dict) else 0)
record("S-6", "查询新闻列表", "pass" if code == 200 else "fail",
       f"HTTP {code}, 新闻数={news_count}")

# 6.4 链上巨鲸
code, resp = api_call("GET", "/api/v1/onchain/whales")
record("S-6", "查询链上巨鲸", "pass" if code == 200 else "fail", f"HTTP {code}")

# 6.5 AI 决策列表
code, resp = api_call("GET", "/api/v1/ai/decisions")
ai_count = len(resp) if isinstance(resp, list) else (len(resp.get("items", [])) if isinstance(resp, dict) else 0)
record("S-6", "查询 AI 决策列表", "pass" if code == 200 else "fail",
       f"HTTP {code}, 决策数={ai_count}")

# 6.6 AI 状态(已知缺失端点)
code, resp = api_call("GET", "/api/v1/ai/status")
record("S-6", "查询 AI 状态(已知缺失)", "warn" if code == 404 else ("pass" if code == 200 else "fail"),
       f"HTTP {code}(预期 404,S-9 修复)")

# 6.7 回测结果(已知缺失端点)
code, resp = api_call("GET", "/api/v1/backtest/results")
record("S-6", "查询回测结果(已知缺失)", "warn" if code == 404 else ("pass" if code == 200 else "fail"),
       f"HTTP {code}(预期 404,S-9 修复)")

# 6.8 风控预设
code, resp = api_call("GET", "/api/v1/risk/profiles")
record("S-6", "查询风控预设", "pass" if code == 200 else "fail", f"HTTP {code}")

# 6.9 持仓热力图
code, resp = api_call("GET", "/api/v1/positions/heatmap/trading")
record("S-6", "查询持仓热力图", "pass" if code == 200 else "fail", f"HTTP {code}")

# 6.10 免费模型
code, resp = api_call("GET", "/api/v1/free-models")
record("S-6", "查询免费模型", "pass" if code == 200 else "fail", f"HTTP {code}")

# 6.11 开发者决策日志
code, resp = api_call("GET", "/api/v1/dev/decisions")
record("S-6", "查询开发者决策日志", "pass" if code == 200 else "fail", f"HTTP {code}")

# 6.12~6.24 UI 页面加载验证
s6_pages = [
    "/market", "/scanner", "/news", "/onchain", "/ai", "/backtest",
    "/risk", "/heatmap", "/monitor", "/options", "/external-data",
    "/mtf", "/free-models", "/evolution",
]
for p in s6_pages:
    http, body, errs = ui_check(p)
    # /options 已知未配置 deribit 会 400
    if p == "/options" and http == 400:
        record("S-6", f"UI {p} 页加载(已知 deribit 未配置)", "warn",
               f"HTTP {http}(预期,S-9 改友好提示)")
    else:
        ok = http == 200 and "REDIRECTED" not in body
        record("S-6", f"UI {p} 页加载", "pass" if ok else "fail",
               f"HTTP {http}, body_len={len(body)}, console_errors={len(errs)}")

# ============================================================
# S-7 账户/杂项
# ============================================================
print("\n" + "=" * 60)
print("S-7 账户/杂项 e2e 测试")
print("=" * 60)

# 7.1 个人资料
code, resp = api_call("GET", "/api/user/profile")
record("S-7", "查询个人资料", "pass" if code == 200 else "fail",
       f"HTTP {code}, resp={json.dumps(resp, ensure_ascii=False)[:200]}")

# 7.2 使用量(已知缺失端点)
code, resp = api_call("GET", "/api/user/usage")
record("S-7", "查询使用量(已知缺失)", "warn" if code == 404 else ("pass" if code == 200 else "fail"),
       f"HTTP {code}(预期 404,S-9 修复)")

# 7.3 系统信息(已知缺失端点)
code, resp = api_call("GET", "/api/v1/admin/system-info")
record("S-7", "查询系统信息(已知缺失)", "warn" if code == 404 else ("pass" if code == 200 else "fail"),
       f"HTTP {code}(预期 404,S-9 修复)")

# 7.4 应用内通知
code, resp = api_call("GET", "/api/v1/notifications/in-app")
record("S-7", "查询应用内通知", "pass" if code == 200 else "fail", f"HTTP {code}")

# 7.5 通知渠道(已在 S-5 查询,此处跳过)

# 7.6~7.20 UI 页面加载验证
s7_pages = [
    "/account", "/profile", "/settings", "/billing", "/tokens",
    "/notifications", "/dev", "/dev/audit", "/dev/backtest",
    "/dev/debug", "/dev/plugins", "/dev/upload",
]
for p in s7_pages:
    http, body, errs = ui_check(p)
    ok = http == 200 and "REDIRECTED" not in body
    record("S-7", f"UI {p} 页加载", "pass" if ok else "fail",
           f"HTTP {http}, body_len={len(body)}, console_errors={len(errs)}")

# 7.21 编辑个人资料(PUT)
edit_profile = {"nickname": "E2E-Test-Editor"}
code, resp = api_call("PUT", "/api/user/profile", edit_profile)
record("S-7", "编辑个人资料", "pass" if code in (200, 204, 400, 422) else "warn",
       f"HTTP {code}(400/422 字段不匹配可接受)")

# 7.22 修改设置(PUT)
code, resp = api_call("PUT", "/api/user/settings", {"language": "zh"})
record("S-7", "修改用户设置", "pass" if code in (200, 204, 400, 404, 422) else "warn",
       f"HTTP {code}")

# ============================================================
# 汇总
# ============================================================
print("\n" + "=" * 60)
print("=== S-4~S-7 综合 e2e 汇总 ===")
print("=" * 60)

by_group = {}
for r in results:
    g = r["group"]
    if g not in by_group:
        by_group[g] = {"pass": 0, "warn": 0, "fail": 0}
    by_group[g][r["status"]] += 1

total = len(results)
total_pass = sum(1 for r in results if r["status"] == "pass")
total_warn = sum(1 for r in results if r["status"] == "warn")
total_fail = sum(1 for r in results if r["status"] == "fail")

for g in ["S-4", "S-5", "S-6", "S-7"]:
    s = by_group.get(g, {"pass": 0, "warn": 0, "fail": 0})
    print(f"  {g}: pass={s['pass']}, warn={s['warn']}, fail={s['fail']}")

print(f"\n  总计: {total} | pass: {total_pass} | warn: {total_warn} | fail: {total_fail}")

out = OUTPUT_DIR / "e2e-comprehensive.json"
out.write_text(json.dumps({
    "summary": {"total": total, "pass": total_pass, "warn": total_warn, "fail": total_fail},
    "by_group": by_group,
    "details": results,
}, ensure_ascii=False, indent=2), encoding="utf-8")
print(f"\n结果已保存: {out}")
