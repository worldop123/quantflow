"""读取后端日志,过滤新实盘交易员活动 + 错误。"""
import re
from pathlib import Path

log = Path("/app/logs/app.log")
if not log.exists():
    print("NO app.log")
    raise SystemExit

keywords = ["ad6ff021", "73e71cda", "实盘现货", "实盘合约",
            "trader_engine", "TraderEngine", "start_trader", "decision_loop",
            "GhostPatrol", "ERROR", "Error", "exception", "Traceback",
            "insufficient", "permission", "InvalidKey", "apiKey",
            "orchestrator", "prepare_data", "agnes", "ERROR"]

pats = [re.compile(k, re.IGNORECASE) for k in keywords]
lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
matches = [l for l in lines[-3000:] if any(p.search(l) for p in pats)]
print(f"=== matched {len(matches)} lines (from last 3000) ===")
for l in matches[-60:]:
    print(l[:300])
