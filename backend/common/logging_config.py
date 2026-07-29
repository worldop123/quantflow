"""集中式日志配置:stdout + 文件双写,持久化到 backend_logs 卷。

设计:
- stdout(Docker json-file 驱动捕获,带轮转):开发实时可见 + `docker logs` 回溯
- 文件(RotatingFileHandler 持久化到 /app/logs/):容器重启后日志不丢,
  支持事后审计 / 交易追溯 / Bug 复盘。用户明确要求"所有数据持久化存储本地"。

日志文件(QF-P4-3):
- app.log      INFO+  全量应用日志(主文件,5MB×10 = 50MB 上限)
- error.log    ERROR+ 仅错误,便于快速定位问题(5MB×5 = 25MB 上限)
- audit.log    INFO+  仅审计中间件写操作(5MB×5 = 25MB 上限;audit logger 独立)
"""
from __future__ import annotations

import logging
import logging.config
import os
from pathlib import Path

# 日志目录:容器内 /app/logs(docker-compose 映射到 backend_logs 命名卷)。
# 本地非容器运行时回退到 ./logs(项目根)。
_LOG_DIR = Path(os.environ.get("LOG_DIR", "/app/logs" if Path("/app").exists() else "./logs"))
_LOG_DIR.mkdir(parents=True, exist_ok=True)

# 日志格式:时间(带时区) | 级别 | logger 名 | 消息
# 文件用详细格式(含模块:行号),stdout 用简洁格式(终端可读)。
_FILE_FMT = "%(asctime)s [%(levelname)-7s] %(name)-24s %(filename)s:%(lineno)d | %(message)s"
_STDOUT_FMT = "%(asctime)s [%(levelname)-7s] %(name)-24s | %(message)s"
_DATE_FMT = "%Y-%m-%d %H:%M:%S"


def get_logging_config(log_level: str = "INFO") -> dict:
    """返回 dictConfig 字典(stdout + 文件双写)。

    Args:
        log_level: 根 logger 级别(INFO / DEBUG / WARNING)。
                   APP_DEBUG=true 时由调用方传 DEBUG。
    """
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "file": {"format": _FILE_FMT, "datefmt": _DATE_FMT},
            "stdout": {"format": _STDOUT_FMT, "datefmt": _DATE_FMT},
        },
        "handlers": {
            # stdout:开发实时可见 + Docker json-file 捕获(带轮转,见 docker-compose logging.options)
            "stdout": {
                "class": "logging.StreamHandler",
                "level": log_level,
                "formatter": "stdout",
                "stream": "ext://sys.stdout",
            },
            # app.log:全量 INFO+ 日志(持久化到卷,容器重启不丢)
            "app_file": {
                "class": "logging.handlers.RotatingFileHandler",
                "level": log_level,
                "formatter": "file",
                "filename": str(_LOG_DIR / "app.log"),
                "maxBytes": 5 * 1024 * 1024,  # 5MB
                "backupCount": 10,  # 50MB 上限
                "encoding": "utf-8",
            },
            # error.log:仅 ERROR+(独立文件便于快速定位)
            "error_file": {
                "class": "logging.handlers.RotatingFileHandler",
                "level": "ERROR",
                "formatter": "file",
                "filename": str(_LOG_DIR / "error.log"),
                "maxBytes": 5 * 1024 * 1024,
                "backupCount": 5,  # 25MB 上限
                "encoding": "utf-8",
            },
            # audit.log:审计中间件写操作(独立 logger,不继承 root 避免重复)
            "audit_file": {
                "class": "logging.handlers.RotatingFileHandler",
                "level": "INFO",
                "formatter": "file",
                "filename": str(_LOG_DIR / "audit.log"),
                "maxBytes": 5 * 1024 * 1024,
                "backupCount": 5,  # 25MB 上限
                "encoding": "utf-8",
            },
        },
        "loggers": {
            # 审计 logger:写 audit.log + stdout(不向 root 传播,避免 app.log 重复)
            "audit": {
                "level": "INFO",
                "handlers": ["audit_file", "stdout"],
                "propagate": False,
            },
            # 第三方库降噪:uvicorn access 日志降级(避免每请求一行刷屏)
            "uvicorn.access": {"level": "WARNING"},
            "httpx": {"level": "WARNING"},
            "ccxt": {"level": "WARNING"},
            # QF-P4-4:web3 / urllib3 降噪:onchain_poller 拉链上数据时每秒打印 RPC 响应全文,
            # 一次 eth_getBlockByNumber 响应体可达 100KB+,10 个 RPC endpoint × 持续轮询导致
            # app.log 被链上数据淹没(实测 5MB 文件 5 秒写满,真正的应用日志被挤出)。
            # 降到 WARNING 仅保留连接失败 / 异常告警,正常运行无输出。
            "web3": {"level": "WARNING"},
            "urllib3": {"level": "WARNING"},
            # asyncio 调试输出降噪
            "asyncio": {"level": "WARNING"},
        },
        "root": {
            "level": log_level,
            "handlers": ["stdout", "app_file", "error_file"],
        },
    }


def setup_logging(log_level: str = "INFO") -> None:
    """应用集中式日志配置(stdout + 文件双写)。

    在 main.py 最早期(app = FastAPI 之前)调用一次。
    重复调用安全(dictConfig 覆盖式重置)。
    """
    config = get_logging_config(log_level)
    logging.config.dictConfig(config)
    logger = logging.getLogger(__name__)
    logger.info(
        "日志系统初始化:level=%s, dir=%s(stdout + app.log + error.log + audit.log 双写)",
        log_level,
        _LOG_DIR,
    )
