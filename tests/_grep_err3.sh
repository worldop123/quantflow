#!/bin/sh
echo "=== Last 80 lines of error.log (most recent exceptions) ==="
tail -80 /app/logs/error.log 2>/dev/null
echo ""
echo "=== Crashing signal: look for uvicorn worker exit / signal ==="
docker logs cc-backend 2>&1 | tail -5 || echo "(cannot docker logs from inside)"
