#!/bin/sh
echo "=== error.log: tracebacks since 19:42 (current test run) ==="
awk '/^2026-07-28 19:4[2-9]|^2026-07-28 19:5[0-9]|^2026-07-28 20:0[0-9]/{p=1} p' /app/logs/error.log 2>/dev/null | grep -E 'Traceback|Error|Exception|QueuePool|TimeoutError|InterfaceError|asyncpg|another operation' | tail -50
echo ""
echo "=== app.log: 500 status lines since 19:42 ==="
awk '/^2026-07-28 19:4[2-9]|^2026-07-28 19:5[0-9]|^2026-07-28 20:0[0-9]/{p=1} p' /app/logs/app.log 2>/dev/null | grep -E ' 500 | 502 | 503 ' | grep -v coinglass | grep -v cloudfront | grep -v CloudFront | tail -30
echo ""
echo "=== Backend restart evidence (startup banner) ==="
grep -n '应用生命周期\|lifespan\|startup\|Startup\|迁移完成\|Starting server\|Application startup complete' /app/logs/app.log 2>/dev/null | tail -10
echo ""
echo "=== asyncpg / pool errors count ==="
grep -c 'QueuePool\|another operation\|asyncpg.exceptions\|TimeoutError\|InterfaceError' /app/logs/error.log 2>/dev/null
