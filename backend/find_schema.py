import subprocess
r = subprocess.run(["grep", "-rln", "class TraderCreate", "/app/", "--include=*.py"], capture_output=True, text=True)
print(r.stdout)
print(r.stderr)
