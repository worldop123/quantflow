// QuantFlow 原生便携部署 PM2 配置(去 Docker,2026-07-29)
//
// 四进程全部前台运行由 PM2 托管:
//   qf-postgres  便携 PostgreSQL 16.10(端口 5433,数据 deploy/native/data/pgdata)
//   qf-redis     便携 Redis 7.4.5(端口 6380,数据 deploy/native/data/redis)
//   qf-backend   FastAPI/uvicorn(端口 8000,backend/.venv)
//   qf-frontend  Next.js standalone start(端口 3000)
//
// 持久化:pm2 save + pm2-windows-startup(写 HKCU Run 键,用户级无需管理员)。
// 启停:pm2 start|stop|restart deploy/native/ecosystem.config.js

const path = require("path");

const ROOT = path.resolve(__dirname, "..", ".."); // 项目根 c:\Users\xloin\Music\cc
const NATIVE = __dirname; // deploy\native
const PG_BIN = path.join(NATIVE, "runtime", "pgsql", "bin", "postgres.exe");
const PG_DATA = path.join(NATIVE, "data", "pgdata");
const REDIS_BIN = path.join(NATIVE, "runtime", "redis", "redis-server.exe");
// MSYS2 构建的 redis 需 cygdrive 格式配置路径
const REDIS_CONF = "/cygdrive/c/Users/xloin/Music/cc/deploy/native/runtime/redis/quantflow.conf";
const LOG_DIR = path.join(ROOT, "logs", "native");

module.exports = {
  apps: [
    {
      name: "qf-postgres",
      script: PG_BIN,
      args: ["-D", PG_DATA],
      exec_mode: "fork",
      instances: 1,
      autorestart: true,
      max_restarts: 10,
      restart_delay: 3000,
      out_file: path.join(LOG_DIR, "postgres.out.log"),
      error_file: path.join(LOG_DIR, "postgres.err.log"),
      merge_logs: true,
      time: true,
    },
    {
      name: "qf-redis",
      script: REDIS_BIN,
      args: [REDIS_CONF],
      exec_mode: "fork",
      instances: 1,
      autorestart: true,
      max_restarts: 10,
      restart_delay: 3000,
      out_file: path.join(LOG_DIR, "redis.out.log"),
      error_file: path.join(LOG_DIR, "redis.err.log"),
      merge_logs: true,
      time: true,
    },
    {
      name: "qf-backend",
      cwd: path.join(ROOT, "backend"),
      script: path.join(ROOT, "backend", ".venv", "Scripts", "python.exe"),
      args: "-m uvicorn main:app --host 0.0.0.0 --port 8000",
      interpreter: "none",
      exec_mode: "fork",
      instances: 1,
      autorestart: true,
      max_restarts: 10,
      restart_delay: 5000,
      max_memory_restart: "2500M",
      env: {
        // 2026-07-29:不能用 production —— config.py 校验器强制 production 必须
        // AUTH_COOKIE_SECURE=true,而用户走 LAN HTTP(http://192.168.1.6:3000),
        // Secure cookie 在非 HTTPS 下浏览器直接拒发 → 登录全挂。
        // 与原 Docker 部署保持一致(compose 默认 development)。
        APP_ENV: "development",
        APP_DEBUG: "false",
        PYTHONIOENCODING: "utf-8",
      },
      out_file: path.join(LOG_DIR, "backend.out.log"),
      error_file: path.join(LOG_DIR, "backend.err.log"),
      merge_logs: true,
      time: true,
    },
    {
      name: "qf-frontend",
      cwd: path.join(ROOT, "frontend"),
      script: path.join(ROOT, "frontend", "node_modules", "next", "dist", "bin", "next"),
      args: "start --port 3000",
      interpreter: "node",
      exec_mode: "fork",
      instances: 1,
      autorestart: true,
      max_restarts: 10,
      restart_delay: 3000,
      max_memory_restart: "1500M",
      env: {
        NODE_ENV: "production",
        BACKEND_URL: "http://127.0.0.1:8000",
      },
      out_file: path.join(LOG_DIR, "frontend.out.log"),
      error_file: path.join(LOG_DIR, "frontend.err.log"),
      merge_logs: true,
      time: true,
    },
  ],
};
