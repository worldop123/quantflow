import json, subprocess
r = subprocess.run(["docker","inspect","cc-backend"], capture_output=True, text=True)
d = json.loads(r.stdout)[0]
st = d["State"]
print("=== cc-backend State (after 20:21 restart) ===")
print("Status:", st.get("Status"))
print("OOMKilled:", st.get("OOMKilled"))
print("ExitCode:", st.get("ExitCode"))
print("StartedAt:", st.get("StartedAt"))
print("FinishedAt:", st.get("FinishedAt"))
print()
print("=== mem_limit in compose ===")
print(d["HostConfig"].get("Memory"))
print()
# Check current memory usage
r2 = subprocess.run(["docker","stats","cc-backend","--no-stream","--format","{{.MemUsage}} / {{.MemPerc}}"], capture_output=True, text=True)
print("Current memory:", r2.stdout.strip())
