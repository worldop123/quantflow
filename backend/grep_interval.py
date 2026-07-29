import subprocess
r = subprocess.run(
    ["grep", "-n", "-E", r"decision_interval|interval|sleep|asyncio.sleep|_loop|decision_loop|run_decision|tick",
     "/app/ai/trader_engine.py"],
    capture_output=True, text=True,
)
print(r.stdout[:3500])
