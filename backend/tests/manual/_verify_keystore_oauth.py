"""solo-018 S-4 调试:检查后端 /api/admin/keys 是否返回 feishu_oauth/dingtalk_oauth 条目。"""
import base64
import json
import os
import re
import subprocess
import sys
import tempfile

LOGIN_EMAIL = "xloin888@163.com"
LOGIN_PASSWORD = "QuantFlow2026!"


def docker_exec(cmd: str, timeout: int = 60) -> str:
    r = subprocess.run(
        ["docker", "exec", "cc-backend", "bash", "-c", cmd],
        capture_output=True, text=True, timeout=timeout,
    )
    if r.returncode != 0:
        raise RuntimeError(f"docker exec rc={r.returncode}: {r.stderr[:300]}")
    return r.stdout.strip()


# 1. 登录(captcha-aware)
cfg_raw = docker_exec("curl -s http://localhost:8000/api/auth/captcha/config --max-time 10")
cfg = json.loads(cfg_raw.splitlines()[0])
captcha_id, captcha_answer = "", ""
if cfg.get("login_captcha_enabled") or cfg.get("enabled"):
    for _ in range(3):
        cap_raw = docker_exec("curl -s http://localhost:8000/api/auth/captcha --max-time 10")
        try:
            cap = json.loads(cap_raw.splitlines()[0])
            captcha_id = cap.get("captcha_id", "")
            svg_b64 = cap.get("svg_base64", "")
            svg = base64.b64decode(svg_b64).decode("utf-8")
            m = re.search(r"<text[^>]*>([^<]+)</text>", svg)
            question = m.group(1).strip()
            q = question.replace("×", "*").replace("÷", "/").replace("=", "").replace("?", "").strip()
            captcha_answer = str(int(eval(q, {"__builtins__": {}}, {})))  # noqa: S307
            break
        except Exception as e:
            print(f"retry: {e}")
            continue

payload = json.dumps({
    "email": LOGIN_EMAIL, "password": LOGIN_PASSWORD,
    "captcha_id": captcha_id, "captcha_answer": captcha_answer,
})
with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False, encoding="utf-8") as f:
    f.write(payload)
    local_path = f.name
try:
    subprocess.run(["docker", "cp", local_path, "cc-backend:/tmp/_l.json"], capture_output=True, timeout=15)
    login_raw = docker_exec(
        "curl -s -X POST http://localhost:8000/api/auth/login "
        "-H 'Content-Type: application/json' -d @/tmp/_l.json --max-time 120"
    )
finally:
    os.unlink(local_path)

login_data = json.loads(login_raw.splitlines()[0])
token = login_data["access_token"]
print(f"login OK, token 前 20: {token[:20]}...")

# 2. 调 /api/v1/admin/keys(前端实际调用的端点)
keys_raw = docker_exec(
    f"curl -s -H 'Authorization: Bearer {token}' http://localhost:8000/api/v1/admin/keys --max-time 30"
)
print(f"\n[DEBUG] /api/admin/keys 原始响应前 800 字符:")
print(keys_raw[:800])
print(f"\n[DEBUG] 响应总长度: {len(keys_raw)} 字符")
try:
    keys_data = json.loads(keys_raw.splitlines()[0])
except Exception as e:
    print(f"parse failed: {e}")
    print(f"raw: {keys_raw[:500]}")
    sys.exit(1)

# 检查顶层结构
print(f"\n[DEBUG] 顶层 keys: {list(keys_data.keys()) if isinstance(keys_data, dict) else type(keys_data)}")

# 3. 检查 oauth 分类
categories = keys_data.get("categories", {})
print(f"\n=== 分类列表 ===")
for cat_name, cat_entries in categories.items():
    if isinstance(cat_entries, list):
        providers_set = set(e.get("provider", "") for e in cat_entries if isinstance(e, dict))
        print(f"  {cat_name}: {len(cat_entries)} entries, {len(providers_set)} providers")
        if cat_name == "oauth":
            print(f"    OAuth providers: {sorted(providers_set)}")
            for e in cat_entries:
                if isinstance(e, dict):
                    p = e.get("provider", "")
                    f = e.get("field_name", "")
                    if p in ("feishu_oauth", "dingtalk_oauth"):
                        print(f"    - {p}.{f}: masked={e.get('masked_value', '')[:20]}, enabled={e.get('enabled')}")
    else:
        print(f"  {cat_name}: non-list type {type(cat_entries)}")

# 4. 检查 feishu_oauth / dingtalk_oauth
oauth_entries = categories.get("oauth", [])
if not isinstance(oauth_entries, list):
    oauth_entries = []

feishu_entries = [e for e in oauth_entries if e.get("provider") == "feishu_oauth"]
dingtalk_entries = [e for e in oauth_entries if e.get("provider") == "dingtalk_oauth"]

if feishu_entries:
    print(f"\n[OK] feishu_oauth 存在于 OAuth 分类({len(feishu_entries)} 条)")
    for e in feishu_entries:
        print(f"     - field={e.get('field_name')}")
else:
    print(f"\n[FAIL] feishu_oauth 不存在于 OAuth 分类")

if dingtalk_entries:
    print(f"[OK] dingtalk_oauth 存在于 OAuth 分类({len(dingtalk_entries)} 条)")
    for e in dingtalk_entries:
        print(f"     - field={e.get('field_name')}")
else:
    print(f"[FAIL] dingtalk_oauth 不存在于 OAuth 分类")

# 5. 全量搜索(以防分类结构不同)
all_text = json.dumps(keys_data)
if "feishu_oauth" in all_text:
    print("\n[INFO] feishu_oauth 出现在响应中(某处)")
if "dingtalk_oauth" in all_text:
    print("[INFO] dingtalk_oauth 出现在响应中(某处)")
if "feishu" in all_text.lower():
    print("[INFO] 'feishu' 出现在响应中(某处)")
if "dingtalk" in all_text.lower():
    print("[INFO] 'dingtalk' 出现在响应中(某处)")
