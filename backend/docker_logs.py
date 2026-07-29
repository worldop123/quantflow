"""读取 docker logs stdout,过滤交易员引擎/worker 启动 + 错误。"""
import subprocess
r = subprocess.run(
    ["docker", "logs", "cc-backend", "--since", "10m"],
    capture_output=True, text=True,
)
out = r.stdout + "\n" + r.stderr
keywords = ["worker 循环启动", "trader_engine", "TraderEngine", "start_trader",
            "resume", "auto", "lifespan", "startup", "启动", "恢复",
            "ERROR", "Traceback", "exception", "Exception",
            "ad6ff021", "73e71cda", "Monitor-OKX", "循环", "tick",
            "connection_manager", "ExchangeError", "Key"]
lines = out.splitlines()
import re
pats = [re.compile(k, re.IGNORECASE) for k in keywords]
matches = [l for l in lines if any(p.search(l) for p in pats)]
print(f"=== {len(matches)} matching lines of {len(lines)} total ===")
for l in matches[-50:]:
    print(l[:300])
