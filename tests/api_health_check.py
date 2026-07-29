"""
api_health_check.py — 后端 API 端点健康检查(solo-002 S-1 增强)

批量测试所有核心 GET 端点,快速识别 4xx/5xx。
用法:py -3 tests/api_health_check.py
"""
from __future__ import annotations
import json
import subprocess
import sys
from pathlib import Path

# 登录获取 token
LOGIN_BODY = '{"email":"xloin888@163.com","password":"QuantFlow2026!"}'
result = subprocess.run(
    ["docker", "exec", "cc-backend", "curl", "-s", "-X", "POST",
     "http://localhost:8000/api/auth/login",
     "-H", "Content-Type: application/json",
     "-d", LOGIN_BODY],
    capture_output=True, text=True
)
token = json.loads(result.stdout).get("access_token", "")
if not token:
    print("[FATAL] login failed")
    sys.exit(1)
print(f"[ok] login token={token[:30]}...")

# 待测端点清单(按模块分组)
# solo-002 S-1 修正:基于 Explore 子 Agent 发现的前端实际调用路径
# 去掉重复/错误路径,合并到前端真实使用的路径
ENDPOINTS = [
    # 交易员
    ("GET", "/api/v1/traders", "交易员列表"),
    ("GET", "/api/v1/traders?status=running", "交易员列表(运行中)"),
    # 策略(前端用 /api/v1/admin/strategies,非 /api/v1/strategies)
    ("GET", "/api/v1/admin/strategies", "策略列表"),
    # 插件
    ("GET", "/api/v1/plugins", "插件列表"),
    ("GET", "/api/v1/plugins/submissions", "插件提交列表"),
    ("GET", "/api/v1/admin/plugins", "管理员插件列表"),
    # 持仓/余额(前端用 /api/v1/positions/balances,非 /api/v1/balance)
    ("GET", "/api/v1/positions", "持仓列表"),
    ("GET", "/api/v1/positions/balances", "余额"),
    # AI
    ("GET", "/api/v1/ai/decisions", "AI 决策列表"),
    ("GET", "/api/v1/ai/status", "AI 状态(待确认后端是否挂载)"),
    # 扫描器
    ("GET", "/api/v1/scanner/opportunities", "扫描器机会"),
    # 风控(前端用 /api/v1/risk/circuit-breaker/{tenantId},需路径参数,跳过)
    ("GET", "/api/v1/risk/profiles", "风控预设"),
    # 市场数据
    ("GET", "/api/v1/market/tickers", "市场行情"),
    # 热力图(前端用 /api/v1/positions/heatmap/trading,非 /api/v1/heatmap)
    ("GET", "/api/v1/positions/heatmap/trading", "持仓热力图"),
    # 新闻
    ("GET", "/api/v1/news", "新闻列表"),
    # 链上
    ("GET", "/api/v1/onchain/whales", "链上巨鲸"),
    # 回测(前端用 /api/v1/backtest/results,待确认后端是否挂载)
    ("GET", "/api/v1/backtest/results", "回测结果"),
    # 开发者
    ("GET", "/api/v1/dev/decisions", "开发者决策日志"),
    # 免费模型
    ("GET", "/api/v1/free-models", "免费模型状态"),
    # 通知(前端用 /api/v1/notifications/in-app,非 /api/v1/notifications)
    ("GET", "/api/v1/notifications/in-app", "应用内通知列表"),
    ("GET", "/api/v1/notifications/channels", "通知渠道"),
    # 管理
    ("GET", "/api/v1/admin/users", "用户管理"),
    ("GET", "/api/v1/admin/tenants", "租户管理"),
    ("GET", "/api/v1/admin/plans", "套餐管理"),
    # 审计日志(前端用 /api/v1/admin/audit-logs,非 /api/v1/admin/audit)
    ("GET", "/api/v1/admin/audit-logs", "审计日志"),
    # 对账(前端用 /api/v1/admin/reconciliation/overview,非 /api/v1/admin/reconciliation)
    ("GET", "/api/v1/admin/reconciliation/overview", "对账总览"),
    # 系统信息(前端用 /api/v1/admin/system-info,待确认后端是否挂载)
    ("GET", "/api/v1/admin/system-info", "系统信息"),
    # 账户(前端用 /api/user/*,非 /api/v1/account/*)
    ("GET", "/api/user/profile", "个人资料"),
    ("GET", "/api/user/usage", "使用量"),
    # API Key / KeyStore(前端用 /api/v1/admin/keys,非 /api/v1/api-keys 或 /api/v1/admin/keystore)
    ("GET", "/api/v1/admin/keys", "API Key 列表"),
]

results = []
ok_count = 0
fail_count = 0
for method, path, desc in ENDPOINTS:
    cmd = ["docker", "exec", "cc-backend", "curl", "-s", "-o", "/dev/null",
           "-w", "%{http_code}", "-X", method,
           f"http://localhost:8000{path}",
           "-H", f"Authorization: Bearer {token}"]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    code = r.stdout.strip() if r.stdout else "ERR"
    status = "OK" if code in ("200", "204") else "FAIL"
    if status == "OK":
        ok_count += 1
    else:
        fail_count += 1
    results.append({"method": method, "path": path, "desc": desc, "code": code, "status": status})
    marker = "✓" if status == "OK" else "✗"
    print(f"  {marker} [{code}] {method} {path}  ({desc})")

print(f"\n=== 汇总 ===\n总计: {len(results)} | OK: {ok_count} | FAIL: {fail_count}")

# 保存结果
out = Path("tests/audit-results/api-health.json")
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
print(f"结果已保存: {out}")
