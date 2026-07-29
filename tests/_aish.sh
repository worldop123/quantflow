#!/bin/sh
echo "=== /ai and /settings related backend errors (20:30-20:40) ==="
awk '/^2026-07-28 20:3[0-9]|^2026-07-28 20:4[0-0]/{p=1} p' /app/logs/app.log 2>/dev/null | grep -iE 'ai/decisions|/api/v1/ai|/api/v1/settings| 500 | 400 |error|traceback' | grep -v coinglass | grep -v cloudfront | grep -v httpcore | grep -v latency | tail -30
echo ""
echo "=== error.log (20:30-20:40) ==="
awk '/^2026-07-28 20:3[0-9]|^2026-07-28 20:4[0-0]/{p=1} p' /app/logs/error.log 2>/dev/null | tail -20
