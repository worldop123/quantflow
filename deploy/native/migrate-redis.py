"""切换前迁移 Docker Redis 持久配置到原生 Redis(2026-07-29)。

复制键(市场缓存等瞬态数据不迁移,启动后自动重建):
- keystore:entries          (hash)  API Key 存储
- admin:service-toggles     (hash)  IM 机器人启停开关
- admin:config:*            (string) 后台编辑过的系统/模型/交易所/风控/IM 配置

用法: backend/.venv python deploy/native/migrate-redis.py
前置: Docker Redis(6379) 与原生 Redis(6380) 都在运行。
"""

from __future__ import annotations

import redis

PASSWORD = "23a01009b08859d7b43f24c1e60976c3506ee0d856ccaedb"

SRC = redis.Redis(host="127.0.0.1", port=6379, password=PASSWORD, db=0)
DST = redis.Redis(host="127.0.0.1", port=6380, password=PASSWORD, db=0)

HASH_KEYS = ["keystore:entries", "admin:service-toggles"]
STRING_KEYS = [
    "admin:config:models",
    "admin:config:exchanges",
    "admin:config:system",
    "admin:config:risk_rules",
    "admin:config:telegram",
    "admin:config:im",
    "admin:config:template_overrides",
]


def main() -> None:
    migrated, skipped = 0, 0
    for key in HASH_KEYS:
        data = SRC.hgetall(key)
        if not data:
            print(f"[skip] {key}: 源无数据")
            skipped += 1
            continue
        DST.hset(key, mapping=data)
        print(f"[ok] {key}: {len(data)} 字段")
        migrated += 1
    for key in STRING_KEYS:
        val = SRC.get(key)
        if val is None:
            print(f"[skip] {key}: 源无数据")
            skipped += 1
            continue
        DST.set(key, val)
        print(f"[ok] {key}: {len(val)} 字节")
        migrated += 1
    print(f"完成:迁移 {migrated} 键,跳过 {skipped} 键")


if __name__ == "__main__":
    main()
