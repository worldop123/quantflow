#!/bin/sh
echo "=== Backend health ==="
curl -s -o /dev/null -w "HTTP %{http_code} in %{time_total}s\n" http://localhost:8000/health
echo ""
echo "=== DB pool state ==="
curl -s http://localhost:8000/health | python3 -c "import sys,json; d=json.load(sys.stdin); print(json.dumps(d, indent=2))" 2>/dev/null || echo "(no json body)"
echo ""
echo "=== Recent 5xx in last 2 min ==="
tail -300 /app/logs/app.log 2>/dev/null | grep -cE ' 5[0-9][0-9] ' || echo 0
