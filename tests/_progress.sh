#!/bin/sh
echo "=== Recent API calls (last 15, showing current test progress) ==="
tail -200 /app/logs/app.log 2>/dev/null | grep -oE '"(GET|POST|PUT|PATCH|DELETE) /api/[^ ]*' | tail -15
echo ""
echo "=== Login calls (which role is testing now) ==="
tail -500 /app/logs/app.log 2>/dev/null | grep -oE 'POST /api/auth/login' | wc -l
echo "logins in last 500 lines"
echo ""
echo "=== Backend uptime (container start) ==="
ps -o pid,etime,cmd -p 1 2>/dev/null || echo "(ps unavailable)"
echo ""
echo "=== Any 500 in last 200 lines ==="
tail -200 /app/logs/app.log 2>/dev/null | grep -cE ' 500 ' || echo 0
