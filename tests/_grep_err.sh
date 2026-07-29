#!/bin/sh
echo "=== HTTP 500 access log entries (admin/dev) ==="
grep -E ' (500) ' /app/logs/app.log 2>/dev/null | grep -E '/api/v1/(admin|dev|plugins|ai|strategies|evolution)' | tail -40
echo ""
echo "=== Recent tracebacks in error.log (last 30) ==="
grep -c 'Traceback' /app/logs/error.log 2>/dev/null
echo ""
echo "=== app.log size and last 500-status lines ==="
ls -la /app/logs/ 2>/dev/null
grep ' 500 ' /app/logs/app.log 2>/dev/null | tail -20
