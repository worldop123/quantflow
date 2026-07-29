#!/bin/sh
echo "=== /scanner related backend logs around 20:22 ==="
awk '/^2026-07-28 20:2[0-5]/{p=1} p' /app/logs/app.log 2>/dev/null | grep -iE 'scanner|opportunity| 500 | 400 |error|traceback' | grep -v coinglass | grep -v cloudfront | grep -v httpcore | tail -25
echo ""
echo "=== error.log around 20:22 ==="
awk '/^2026-07-28 20:2[0-5]/{p=1} p' /app/logs/error.log 2>/dev/null | tail -20
