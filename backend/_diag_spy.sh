#!/bin/sh
# sidecar 诊断:找 uvicorn 进程并 py-spy dump
for p in $(ls /proc | grep -E '^[0-9]+$'); do
  cmd=$(tr '\0' ' ' < /proc/$p/cmdline 2>/dev/null)
  case "$cmd" in
    *uvicorn*) echo "=== UVICORN PID=$p: $cmd"; /app/.venv/bin/py-spy dump --pid $p 2>&1 ;;
  esac
done
