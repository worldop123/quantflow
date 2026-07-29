import subprocess
r = subprocess.run(
    ["grep", "-rln", "-E", r"make_decision|run_analysis|TraderEngine|trader_engine",
     "/app/", "--include=*.py"],
    capture_output=True, text=True,
)
print(r.stdout)
