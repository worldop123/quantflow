"""审计前端 POST/PUT/DELETE/PATCH 端点对账。"""
import json, subprocess, re
from pathlib import Path

# 拉取 OpenAPI spec
r = subprocess.run(
    ['docker', 'exec', 'cc-backend', 'curl', '-s', 'http://localhost:8000/openapi.json', '--max-time', '20'],
    capture_output=True, text=True, timeout=60)
spec = json.loads(r.stdout)
write_methods = {}
for p, methods in spec.get('paths', {}).items():
    for m in methods:
        if m in ('post', 'put', 'delete', 'patch'):
            norm = re.sub(r'\{[^}]+\}', '{x}', p.rstrip('/'))
            write_methods.setdefault(m, set()).add(norm)

# 前端调用的 write 路径
FE = Path(r'c:\Users\xloin\Music\cc\frontend\lib\api')
fe_write = set()
for ts in FE.rglob('*.ts'):
    t = ts.read_text(encoding='utf-8', errors='ignore')
    # 匹配 api.post/put/patch/delete("path" 或 `path`)
    for m in re.finditer(r'api\.(post|put|patch|delete)(?:<[^>]*>)?\(\s*[`"\'](/api/[^`"\']+)', t):
        method = m.group(1)
        path = m.group(2)
        path = re.sub(r'\$\{[^}]*\}', '{x}', path)
        path = re.sub(r'\?.*$', '', path)
        norm = path.rstrip('/') or path
        fe_write.add((method, norm))

print(f'前端 write 调用数: {len(fe_write)}')
missing = []
for method, path in sorted(fe_write):
    backend_set = write_methods.get(method, set())
    if path not in backend_set and path.rstrip('/') not in backend_set:
        missing.append((method, path))

print(f'\n前端调用但后端缺失的 write 端点({len(missing)}):')
for m, p in missing:
    print(f'  {m.upper()} {p}')
