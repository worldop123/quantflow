import subprocess
r = subprocess.run(
    ["grep", "-rln", "-E", r"run_analysis|DecisionOrchestrator|orchestrator\.run|Orchestrator\(",
     "/app/execution/", "/app/ai/", "--include=*.py"],
    capture_output=True, text=True,
)
print("STDOUT:\n", r.stdout)
print("STDERR:\n", r.stderr)
print("RC:", r.returncode)
