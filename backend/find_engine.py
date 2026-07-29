import subprocess
# Find what the trader engine calls for AI decisions
r = subprocess.run(
    ["grep", "-rn", "-E", r"make_decision|run_analysis|ai_engine_plugin|AIEnginePlugin|get_ai_plugin|load_plugin",
     "/app/execution/", "--include=*.py"],
    capture_output=True, text=True,
)
print("=== execution layer ===")
print(r.stdout[:4000])
