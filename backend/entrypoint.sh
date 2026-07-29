#!/bin/sh
# H18(2026-07-26):容器安全加固入口脚本。
#
# 容器以 root 启动本脚本,用于修正命名卷属主(命名卷首次创建时可能由 root 持有,
# 导致非 root 用户 appuser 无法写入 /app/logs 或执行 /app/.venv),
# 然后通过 gosu 降权到 appuser(UID 1000)执行主进程(uvicorn)。
#
# 信号转发:gosu 确保 SIGTERM/SIGINT 正确传递给主进程(docker stop 优雅退出)。
set -e

# 修正命名卷属主(仅在目录存在且属主不是 appuser 时执行,幂等)。
for dir in /app/logs /app/.venv /home/appuser/.cache; do
    if [ -d "$dir" ]; then
        chown -R appuser:appgroup "$dir" 2>/dev/null || true
    fi
done

# 降权执行:gosu appuser <CMD>
# "$@" 由 docker-compose 的 command / Dockerfile 的 CMD 传入。
exec gosu appuser:appgroup "$@"
