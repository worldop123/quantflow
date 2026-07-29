"""飞书机器人:全系统控制入口 + 通知发送通道。

子模块:
- ``bot_client``:封装飞书开放平台 API(发消息 / 发卡片 / 回复 / tenant_access_token)。
- ``binding``:open_id ↔ tenant_id / user_id 绑定管理。
- ``session``:多步引导会话状态机(如新增交易员分步采集)。
- ``command_router``:指令路由引擎(菜单 / 指令 / 自然语言兜底)。
- ``webhook``:飞书事件订阅回调处理。
- ``routes``:FastAPI 路由(webhook 回调入口 + 绑定接口)。
"""

from __future__ import annotations
