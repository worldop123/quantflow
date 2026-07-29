"""飞书长连接事件消费者(WebSocket 模式,无需公网 URL)。

工作原理:
1. 通过 lark-oapi SDK 的 ws.Client 建立 WebSocket 长连接到飞书服务器
2. 接收 im.message.receive_v1 事件
3. 转换为 webhook payload 格式,POST 到本地 /api/v1/feishu/webhook
4. 复用现有 FeishuWebhookHandler 处理逻辑(指令路由、绑定、回复)

使用场景:
- 本地开发无公网 URL 时,替代 webhook 模式接收飞书事件
- 类似 Telegram 的 poll 模式,但用的是 WebSocket

前置条件(用户需在飞书开放平台操作):
1. 登录 https://open.feishu.cn/app/{app_id}
2. 进入「事件订阅」
3. 选择「使用长连接接收事件」(而非 webhook)
4. 订阅事件:im.message.receive_v1
5. 权限:im:message(读取消息)
6. 群里把机器人加为成员

运行方式:
    docker exec -d cc-backend uv run python -m feishu.longlink_consumer

停止方式:
    docker exec cc-backend pkill -f longlink_consumer

参考文档:
- lark-oapi ws.Client: https://github.com/larksuite/oapi-sdk-python/blob/v1.7.1/README.md
- 飞书长连接模式: https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/reference/sdk/server-side-sdk/python--sdk/preparations-before-development/use-long-connection-to-receive-events
"""
from __future__ import annotations

import json
import logging
import sys
from pathlib import Path

import httpx

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s | %(message)s",
)
logger = logging.getLogger("feishu.longlink")

# 本地 webhook 端点(复用现有 handler)
LOCAL_WEBHOOK_URL = "http://127.0.0.1:8000/api/v1/feishu/webhook"


def forward_to_webhook_sync(payload: dict) -> None:
    """同步转发事件到本地 webhook handler。"""
    try:
        with httpx.Client(timeout=10) as client:
            resp = client.post(LOCAL_WEBHOOK_URL, json=payload)
            logger.info(
                "事件转发完成 event_type=%s status=%s body=%s",
                payload.get("header", {}).get("event_type", "?"),
                resp.status_code,
                resp.text[:200],
            )
    except Exception as e:
        logger.error("转发事件到 webhook 失败: %s", e)


def make_webhook_payload(event) -> dict:
    """将 lark-oapi 事件对象转换为 webhook payload 格式。

    飞书 webhook 模式的 payload schema(schema 2.0):
    {
        "schema": "2.0",
        "header": {
            "event_id": "...",
            "event_type": "im.message.receive_v1",
            "create_time": "...",
            "token": "...",
            "app_id": "...",
            "tenant_key": "...",
        },
        "event": {
            "sender": {...},
            "message": {...},
        }
    }
    """
    try:
        # 提取 header
        header_obj = getattr(event, "header", None)
        header = {}
        if header_obj:
            header = {
                "event_id": getattr(header_obj, "event_id", "") or "",
                "event_type": getattr(header_obj, "event_type", "") or "im.message.receive_v1",
                "create_time": str(getattr(header_obj, "create_time", "") or ""),
                "token": getattr(header_obj, "token", "") or "",
                "app_id": getattr(header_obj, "app_id", "") or "",
                "tenant_key": getattr(header_obj, "tenant_key", "") or "",
            }

        # 提取 event body(sender + message)
        event_obj = getattr(event, "event", None)
        event_data = {}
        if event_obj:
            # lark-oapi 对象通常有 model_dump() 或 __dict__
            if hasattr(event_obj, "model_dump"):
                event_data = event_obj.model_dump()
            elif hasattr(event_obj, "to_dict"):
                event_data = event_obj.to_dict()
            else:
                # 尝试 JSON 序列化
                try:
                    event_json = json.dumps(event_obj, default=lambda o: getattr(o, "__dict__", str(o)))
                    event_data = json.loads(event_json)
                except Exception:
                    event_data = {"raw": str(event_obj)}

        return {
            "schema": "2.0",
            "header": header,
            "event": event_data,
        }
    except Exception as e:
        logger.error("转换事件 payload 失败: %s", e)
        return {"error": str(e), "raw": str(event)[:500]}


def on_message_receive(event) -> None:
    """处理 im.message.receive_v1 事件(同步回调)。"""
    logger.info("收到飞书消息事件")
    payload = make_webhook_payload(event)
    logger.info("payload header: %s", payload.get("header", {}))
    logger.info("payload event keys: %s", list(payload.get("event", {}).keys()))
    forward_to_webhook_sync(payload)


def run_longlink_client():
    """启动飞书长连接客户端(阻塞调用,适合放在独立线程中)。

    供 main.py lifespan 和 __main__ 入口共用。
    """
    from common.config import settings

    if not settings.feishu_app_id or not settings.feishu_app_secret:
        logger.error("飞书 app_id/app_secret 未配置,无法启动长连接")
        return

    logger.info("=" * 80)
    logger.info("启动飞书长连接消费者")
    logger.info("app_id=%s", settings.feishu_app_id)
    logger.info("事件转发目标: %s", LOCAL_WEBHOOK_URL)
    logger.info("=" * 80)
    logger.info("⚠️ 前置条件:")
    logger.info("  1. 飞书开放平台 → 事件订阅 → 必须选择「使用长连接接收事件」")
    logger.info("  2. 已订阅 im.message.receive_v1 事件")
    logger.info("  3. 应用有 im:message 权限")
    logger.info("  4. 机器人已加为群成员")
    logger.info("=" * 80)

    try:
        import lark_oapi as lark
        from lark_oapi.ws import Client as WsClient
    except ImportError as e:
        logger.error("lark-oapi 未安装: %s", e)
        return

    # 构造事件 dispatcher
    dispatcher = (
        lark.EventDispatcherHandler.builder("", "")
        .register_p2_im_message_receive_v1(on_message_receive)
        .build()
    )

    # 创建 WebSocket 长连接客户端
    client = WsClient(
        app_id=settings.feishu_app_id,
        app_secret=settings.feishu_app_secret,
        event_handler=dispatcher,
        auto_reconnect=True,
    )

    logger.info("正在建立 WebSocket 长连接到飞书服务器...")

    # 启动长连接(阻塞,内部有自己的 event loop)
    client.start()


def main():
    """CLI 入口。"""
    run_longlink_client()


if __name__ == "__main__":
    main()
