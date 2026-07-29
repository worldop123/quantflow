import subprocess
r = subprocess.run(
    ["grep", "-n", "-E", r"lifespan|startup|resume|auto_start|start_trader|_load_running|on_startup|create_task",
     "/app/main.py"],
    capture_output=True, text=True,
)
print("=== main.py ===")
print(r.stdout[:3000])
r2 = subprocess.run(
    ["grep", "-n", "-E", r"def start|async def start|resume|_load|on_startup|auto|running",
     "/app/ai/trader_engine.py"],
    capture_output=True, text=True,
)
print("=== trader_engine.py ===")
print(r2.stdout[:3000])
