import socket, time, sys

# TCP connectivity to redis
for attempt in range(3):
    try:
        t0 = time.time()
        s = socket.create_connection(("redis", 6379), 3)
        print(f"TCP OK attempt={attempt} dt={time.time()-t0:.2f}s")
        s.close()
    except Exception as e:
        print(f"TCP FAIL attempt={attempt}: {type(e).__name__} {e}")

# Redis protocol ping with auth inline via redis lib (same as app)
try:
    import asyncio
    from redis.asyncio import Redis
    import os
    async def main():
        url = os.environ.get("REDIS_URL", "")
        r = Redis.from_url(url, socket_timeout=4, socket_connect_timeout=4)
        for i in range(3):
            try:
                t0 = time.time()
                pong = await r.ping()
                print(f"redis PING {i}: {pong} dt={time.time()-t0:.2f}s")
            except Exception as e:
                print(f"redis PING {i} FAIL: {type(e).__name__} {e}")
        await r.aclose()
    asyncio.run(main())
except Exception as e:
    print("redis lib test error:", e)
