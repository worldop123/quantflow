import json, subprocess
# Backend container state
r = subprocess.run(["docker","inspect","cc-backend"], capture_output=True, text=True)
d = json.loads(r.stdout)[0]
st = d["State"]
print("=== cc-backend State ===")
print("Status:", st.get("Status"))
print("Running:", st.get("Running"))
print("Restarting:", st.get("Restarting"))
print("RestartCount:", st.get("RestartCount"))
print("ExitCode (last):", st.get("ExitCode"))
print("Error:", st.get("Error"))
print("OOMKilled:", st.get("OOMKilled"))
print("StartedAt:", st.get("StartedAt"))
print("FinishedAt:", st.get("FinishedAt"))
print()
print("=== RestartPolicy ===")
print(d["HostConfig"].get("RestartPolicy"))
print()
print("=== Health (last 3) ===")
for h in (d.get("State",{}).get("Health",{}) or {}).get("Log",[])[-3:]:
    print(h.get("ExitCode"), h.get("Output","")[:120].replace("\n","|"))
