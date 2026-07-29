import json
with open(r"c:\Users\xloin\Music\cc\.trae\knowledge-base\solo-tasks\20260728-002-3role-full-e2e-feature\e2e_report.json", encoding="utf-8") as f:
    rep = json.load(f)
print("=== SUMMARY ===")
print(f"finished: {rep.get('finished')}")
print(f"total_fail_pages: {rep.get('total_fail_pages')}")
print()
for role, data in rep["roles"].items():
    fails = [r for r in data["results"] if r["status"] == "FAIL"]
    print(f"=== {role}: {data['pass']}/{data['total']} PASS ===")
    for r in fails:
        print(f"  FAIL {r['page']}: {r['issues']}")
    print()
