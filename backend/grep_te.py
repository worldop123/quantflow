import subprocess
r = subprocess.run(
    ["grep", "-n", "-E", r"make_decision|run_analysis|TradingAgentsPlugin|MultiAgentOrchestrator|ai_engine|plugin|_decide|decision_loop",
     "/app/ai/trader_engine.py"],
    capture_output=True, text=True,
)
print(r.stdout[:5000])
print("RC", r.returncode)
