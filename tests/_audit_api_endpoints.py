"""前后端 API 对账 v2:从运行中后端的 /openapi.json 提取真实路由,与前端 lib/api 调用对比。"""
import json
import re
import subprocess
from pathlib import Path

FRONTEND_API = Path(r"c:\Users\xloin\Music\cc\frontend\lib\api")

# 1) 后端真实路由(OpenAPI)
r = subprocess.run(
    ["docker", "exec", "cc-backend", "curl", "-s", "http://localhost:8000/openapi.json", "--max-time", "20"],
    capture_output=True, text=True, timeout=60)
spec = json.loads(r.stdout)
backend_paths = set()
for p in spec.get("paths", {}):
    norm = re.sub(r"\{[^}]+\}", "{x}", p.rstrip("/"))
    backend_paths.add(norm)

# 2) 前端调用路径(支持模板字符串,参数归一)
fe_re = re.compile(r'api\.(?:get|post|put|patch|delete)(?:<[^>]*>)?\(\s*[`"\'](/api/[^`"\']+|/health)')
fe_paths = {}
for ts in FRONTEND_API.rglob("*.ts"):
    text = ts.read_text(encoding="utf-8", errors="ignore")
    for m in fe_re.finditer(text):
        p = m.group(1)
        p = re.sub(r"\$\{[^}]*\}", "{x}", p)
        p = re.sub(r"\?.*$", "", p)
        norm = p.rstrip("/") or p
        fe_paths.setdefault(norm, []).append(ts.name)

print(f"后端真实路由数: {len(backend_paths)},前端调用路径数: {len(fe_paths)}")
print("\n=== 前端调用但后端缺失 ===")
missing = 0
for p, files in sorted(fe_paths.items()):
    norm = re.sub(r"\{[^}]+\}", "{x}", p)
    if norm not in backend_paths:
        # 尝试尾斜杠变体
        if norm + "/" in backend_paths or norm.rstrip("/") in backend_paths:
            continue
        missing += 1
        print(f"  {p}   <- {sorted(set(files))[:2]}")
print(f"\n缺失总数: {missing}")
