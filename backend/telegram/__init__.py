"""Telegram 机器人:全系统控制入口 + 通知发送通道(对等飞书机器人)。

子模块:
- ``bot_client``:封装 Telegram Bot API(sendMessage / InlineKeyboard / getUpdates /
  setWebhook / answerCallbackQuery)+ Markdown 构建器。
- ``binding``:chat_id ↔ tenant_id / user_id 绑定管理。
- ``session``:多步引导会话状态机(对等 feishu/session.py,_TRADER_STEPS 复用)。
- ``command_router``:指令路由引擎(复用 feishu/command_router 业务逻辑,Markdown 输出)。
- ``webhook``:Telegram Update 对象回调处理。
- ``routes``:FastAPI 路由(webhook 回调 + 绑定接口 + 长轮询控制)。
"""

from __future__ import annotations
