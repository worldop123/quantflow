#!/bin/sh
# 连续 20 次(每 1.5s)采样 PG 连接状态,验证是否存在尖峰
for i in $(seq 1 20); do
  echo "--- T$i $(date +%H:%M:%S) ---"
  psql -U cc -d cc -t -c "SELECT state||':'||count(*) FROM pg_stat_activity WHERE datname='cc' GROUP BY state ORDER BY 1;" | tr '\n' ' '
  echo ""
  sleep 1.5
done
psql -U cc -d cc -t -c "SHOW max_connections;"
