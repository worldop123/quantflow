"""读取 error.log 最近内容。"""
from pathlib import Path
for name in ["/app/logs/error.log", "/app/logs/app.log"]:
    p = Path(name)
    if not p.exists():
        print(f"{name}: NOT FOUND")
        continue
    lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    print(f"=== {name} ({len(lines)} lines) last 25 ===")
    for l in lines[-25:]:
        print(l[:280])
