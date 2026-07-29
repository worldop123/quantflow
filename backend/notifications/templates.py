"""中英文双语通知模板库。

每类事件含 zh/en 两套文案(标题 + 正文模板),正文以 ``str.format_map`` 渲染,
缺失字段以 "—" 兜底,确保模板永不因缺字段崩溃。

- ``render(event_type, lang, context) -> str``:渲染纯文本(站内信 / Telegram /
  邮件正文 / Webhook 文本)。
- ``render_card(event_type, lang, context) -> dict``:渲染飞书交互卡片 schema
  (header + elements),供 FeishuNotifier 直接发送。
- ``normalize_type(event_type) -> str``:将点分事件类型归一化为下划线形式
  (与 ``Notification.type`` 字段约定一致,如 ``trade_open``)。

支持的事件模板键:
    TRADE_OPEN / TRADE_CLOSE / TAKE_PROFIT / STOP_LOSS / TRADE_ERROR /
    TRADER_START / TRADER_STOP / TRADER_PAUSE / TRADER_ERROR / AI_DECISION /
    RISK_CIRCUIT_BREAK / MARGIN_CALL / LIQUIDATION_WARNING /
    GHOST_POSITION / EXCEPTION_RECOVERY / SYSTEM_STATUS

事件类型(emit_event 传入的点分串)到模板键的映射见 ``EVENT_TYPE_MAP``,
未命中的事件类型降级使用 SYSTEM_STATUS 模板。
"""

from __future__ import annotations

from typing import Any


class _SafeContext(dict[str, Any]):
    """渲染上下文:缺失键返回占位符 "—"," 避免模板因缺字段抛 KeyError。"""

    def __missing__(self, key: str) -> str:  # noqa: D401
        return "—"


# ---------------- 事件类型 → 模板键映射 ----------------

# 点分事件类型(emit_event 调用方使用)→ 模板键
EVENT_TYPE_MAP: dict[str, str] = {
    # 交易类
    "trade.open": "TRADE_OPEN",
    "trade.close": "TRADE_CLOSE",
    "trade.take_profit": "TAKE_PROFIT",
    "trade.tp": "TAKE_PROFIT",
    "trade.stop_loss": "STOP_LOSS",
    "trade.sl": "STOP_LOSS",
    "trade.error": "TRADE_ERROR",
    "position.loss_threshold": "STOP_LOSS",
    # 交易员生命周期类
    "trader.start": "TRADER_START",
    "trader.stop": "TRADER_STOP",
    "trader.pause": "TRADER_PAUSE",
    "trader.error": "TRADER_ERROR",
    # AI 决策类
    "ai.decision": "AI_DECISION",
    # 风控类
    "risk.circuit_breaker.trip": "RISK_CIRCUIT_BREAK",
    "risk.circuit_breaker.reset": "RISK_CIRCUIT_BREAK",
    "risk.order.denied": "RISK_CIRCUIT_BREAK",
    # 持仓告警类
    "position.margin_warning": "MARGIN_CALL",
    "position.liquidation_warning": "LIQUIDATION_WARNING",
    # solo-008:强平执行(持仓被交易所强平,从 DB 消失)
    "risk.liquidation_executed": "LIQUIDATION_EXECUTED",
    # 幽灵持仓类
    "ghost.untracked": "GHOST_POSITION",
    "ghost.closed_not_synced": "GHOST_POSITION",
    "ghost.mismatch": "GHOST_POSITION",
    "ghost.takeover": "GHOST_POSITION",
    # 异常自愈
    "exception.recovery": "EXCEPTION_RECOVERY",
    # 系统状态
    "system.status": "SYSTEM_STATUS",
    # 定期报告(QF-S5-2026)
    "system.report": "SYSTEM_REPORT",
    "system.report.hourly": "SYSTEM_REPORT",
    "system.report.daily": "SYSTEM_REPORT",
    "system.report.weekly": "SYSTEM_REPORT",
    "system.report.monthly": "SYSTEM_REPORT",
}

# 模板键 → 下划线形式(存入 Notification.type)
_TYPE_NORMALIZE: dict[str, str] = {
    "TRADE_OPEN": "trade_open",
    "TRADE_CLOSE": "trade_close",
    "TAKE_PROFIT": "take_profit",
    "STOP_LOSS": "stop_loss",
    "TRADE_ERROR": "trade_error",
    "TRADER_START": "trader_start",
    "TRADER_STOP": "trader_stop",
    "TRADER_PAUSE": "trader_pause",
    "TRADER_ERROR": "trader_error",
    "AI_DECISION": "ai_decision",
    "RISK_CIRCUIT_BREAK": "risk_circuit_break",
    "MARGIN_CALL": "margin_call",
    "LIQUIDATION_WARNING": "liquidation_warning",
    "LIQUIDATION_EXECUTED": "liquidation_executed",
    "GHOST_POSITION": "ghost_position",
    "EXCEPTION_RECOVERY": "exception_recovery",
    "SYSTEM_STATUS": "system_status",
    "SYSTEM_REPORT": "system_report",
}


# ---------------- 模板定义 ----------------
# 每个模板键含 zh / en,各含 title(标题)与 body(正文模板,format 占位符)。
# 正文字段覆盖:时间 / 交易员 / 交易所 / 交易类型 / 币种 / 方向 / 数量 / 价格 /
# 仓位占比 / 盈亏 / 止盈止损 / 原因 / 建议操作 等。

TEMPLATES: dict[str, dict[str, dict[str, str]]] = {
    "TRADE_OPEN": {
        "zh": {
            "title": "【开仓】{trader_name} 买入 {symbol}",
            "body": (
                "时间:{timestamp}\n"
                "交易员:{trader_name}\n"
                "交易所:{exchange} · {trade_type}\n"
                "币种:{symbol} · 方向:{side}\n"
                "数量:{amount} · 价格:{price}\n"
                "杠杆:{leverage}x · 保证金:{margin}\n"
                "入场时间:{entry_time}\n"
                "订单ID:{order_id}\n"
                "仓位占比:{position_pct}\n"
                "止盈:{take_profit} · 止损:{stop_loss}\n"
                "理由:{reason}\n"
                "建议操作:关注持仓与止盈止损执行情况"
            ),
        },
        "en": {
            "title": "[OPEN] {trader_name} bought {symbol}",
            "body": (
                "Time: {timestamp}\n"
                "Trader: {trader_name}\n"
                "Exchange: {exchange} · {trade_type}\n"
                "Symbol: {symbol} · Side: {side}\n"
                "Amount: {amount} · Price: {price}\n"
                "Leverage: {leverage}x · Margin: {margin}\n"
                "Entry time: {entry_time}\n"
                "Order ID: {order_id}\n"
                "Position ratio: {position_pct}\n"
                "TP: {take_profit} · SL: {stop_loss}\n"
                "Reason: {reason}\n"
                "Suggested action: monitor position and TP/SL execution"
            ),
        },
    },
    "TRADE_CLOSE": {
        "zh": {
            "title": "【平仓】{trader_name} 平仓 {symbol}",
            "body": (
                "时间:{timestamp}\n"
                "交易员:{trader_name}\n"
                "交易所:{exchange} · {trade_type}\n"
                "币种:{symbol} · 方向:{side}\n"
                "数量:{amount} · 平仓价格:{price}\n"
                "入场价:{entry_price} · 杠杆:{leverage}x\n"
                "持仓时长:{holding_duration}\n"
                "已实现盈亏:{realized_pnl}\n"
                "盈亏率:{pnl_pct}%\n"
                "手续费:{fee} {fee_currency}\n"
                "净盈利:{net_pnl}\n"
                "平仓理由:{reason}\n"
                "建议操作:复盘本次交易绩效"
            ),
        },
        "en": {
            "title": "[CLOSE] {trader_name} closed {symbol}",
            "body": (
                "Time: {timestamp}\n"
                "Trader: {trader_name}\n"
                "Exchange: {exchange} · {trade_type}\n"
                "Symbol: {symbol} · Side: {side}\n"
                "Amount: {amount} · Close price: {price}\n"
                "Entry price: {entry_price} · Leverage: {leverage}x\n"
                "Holding duration: {holding_duration}\n"
                "Realized PnL: {realized_pnl}\n"
                "PnL ratio: {pnl_pct}%\n"
                "Fee: {fee} {fee_currency}\n"
                "Net PnL: {net_pnl}\n"
                "Close reason: {reason}\n"
                "Suggested action: review this trade performance"
            ),
        },
    },
    "TAKE_PROFIT": {
        "zh": {
            "title": "【止盈】{trader_name} {symbol} 触发止盈",
            "body": (
                "时间:{timestamp}\n"
                "交易员:{trader_name}\n"
                "交易所:{exchange} · 币种:{symbol}\n"
                "方向:{side} · 数量:{amount}\n"
                "入场价:{entry_price} · 杠杆:{leverage}x\n"
                "持仓时长:{holding_duration}\n"
                "止盈价:{take_profit} · 成交价:{price}\n"
                "已实现盈亏:{realized_pnl}\n"
                "盈亏率:{pnl_pct}%\n"
                "仓位占比:{position_pct}\n"
                "理由:{reason}\n"
                "建议操作:确认止盈成交,评估是否重新进场"
            ),
        },
        "en": {
            "title": "[TAKE PROFIT] {trader_name} {symbol} TP triggered",
            "body": (
                "Time: {timestamp}\n"
                "Trader: {trader_name}\n"
                "Exchange: {exchange} · Symbol: {symbol}\n"
                "Side: {side} · Amount: {amount}\n"
                "Entry price: {entry_price} · Leverage: {leverage}x\n"
                "Holding duration: {holding_duration}\n"
                "TP price: {take_profit} · Fill price: {price}\n"
                "Realized PnL: {realized_pnl}\n"
                "PnL ratio: {pnl_pct}%\n"
                "Position ratio: {position_pct}\n"
                "Reason: {reason}\n"
                "Suggested action: confirm TP fill, evaluate re-entry"
            ),
        },
    },
    "STOP_LOSS": {
        "zh": {
            "title": "【止损】{trader_name} {symbol} 触发止损",
            "body": (
                "时间:{timestamp}\n"
                "交易员:{trader_name}\n"
                "交易所:{exchange} · 币种:{symbol}\n"
                "方向:{side} · 数量:{amount}\n"
                "入场价:{entry_price} · 杠杆:{leverage}x\n"
                "持仓时长:{holding_duration}\n"
                "止损价:{stop_loss} · 成交价:{price}\n"
                "已实现盈亏:{realized_pnl}\n"
                "未实现盈亏:{unrealized_pnl}\n"
                "亏损比例:{loss_ratio}%\n"
                "盈亏率:{pnl_pct}%\n"
                "理由:{reason}\n"
                "建议操作:确认止损成交,检查是否需调整风控参数"
            ),
        },
        "en": {
            "title": "[STOP LOSS] {trader_name} {symbol} SL triggered",
            "body": (
                "Time: {timestamp}\n"
                "Trader: {trader_name}\n"
                "Exchange: {exchange} · Symbol: {symbol}\n"
                "Side: {side} · Amount: {amount}\n"
                "Entry price: {entry_price} · Leverage: {leverage}x\n"
                "Holding duration: {holding_duration}\n"
                "SL price: {stop_loss} · Fill price: {price}\n"
                "Realized PnL: {realized_pnl}\n"
                "Unrealized PnL: {unrealized_pnl}\n"
                "Loss ratio: {loss_ratio}%\n"
                "PnL ratio: {pnl_pct}%\n"
                "Reason: {reason}\n"
                "Suggested action: confirm SL fill, check risk params"
            ),
        },
    },
    "TRADER_START": {
        "zh": {
            "title": "🚀 交易员 {trader_name} 已启动",
            "body": (
                "时间:{timestamp}\n"
                "交易对:{symbols}\n"
                "策略:{strategy}\n"
                "交易所:{exchange}\n"
                "建议操作:关注交易员运行状态"
            ),
        },
        "en": {
            "title": "🚀 Trader {trader_name} started",
            "body": (
                "Time: {timestamp}\n"
                "Symbols: {symbols}\n"
                "Strategy: {strategy}\n"
                "Exchange: {exchange}\n"
                "Suggested action: monitor trader running status"
            ),
        },
    },
    "TRADER_STOP": {
        "zh": {
            "title": "🛑 交易员 {trader_name} 已停止",
            "body": (
                "时间:{timestamp}\n"
                "交易对:{symbols}\n"
                "交易所:{exchange}\n"
                "停止原因:{reason}\n"
                "建议操作:确认持仓状态,必要时手动处理"
            ),
        },
        "en": {
            "title": "🛑 Trader {trader_name} stopped",
            "body": (
                "Time: {timestamp}\n"
                "Symbols: {symbols}\n"
                "Exchange: {exchange}\n"
                "Stop reason: {reason}\n"
                "Suggested action: confirm position status, handle manually if needed"
            ),
        },
    },
    "TRADER_PAUSE": {
        "zh": {
            "title": "⏸ 交易员 {trader_name} 已暂停",
            "body": (
                "时间:{timestamp}\n"
                "交易对:{symbols}\n"
                "交易所:{exchange}\n"
                "建议操作:如需恢复请手动 resume"
            ),
        },
        "en": {
            "title": "⏸ Trader {trader_name} paused",
            "body": (
                "Time: {timestamp}\n"
                "Symbols: {symbols}\n"
                "Exchange: {exchange}\n"
                "Suggested action: resume manually if needed"
            ),
        },
    },
    "TRADER_ERROR": {
        "zh": {
            "title": "⚠️ 交易员 {trader_name} 发生错误",
            "body": (
                "时间:{timestamp}\n"
                "交易对:{symbols}\n"
                "交易所:{exchange}\n"
                "错误信息:{error_message}\n"
                "建议操作:排查错误原因,必要时重启交易员"
            ),
        },
        "en": {
            "title": "⚠️ Trader {trader_name} error",
            "body": (
                "Time: {timestamp}\n"
                "Symbols: {symbols}\n"
                "Exchange: {exchange}\n"
                "Error: {error_message}\n"
                "Suggested action: investigate and restart trader if needed"
            ),
        },
    },
    "AI_DECISION": {
        "zh": {
            "title": "🧠 AI 决策",
            "body": (
                "时间:{timestamp}\n"
                "交易员:{trader_name}\n"
                "交易对:{symbol}\n"
                "信号:{signal}\n"
                "置信度:{confidence}\n"
                "理由:{reason}\n"
                "建议操作:关注后续成交与持仓变化"
            ),
        },
        "en": {
            "title": "🧠 AI Decision",
            "body": (
                "Time: {timestamp}\n"
                "Trader: {trader_name}\n"
                "Symbol: {symbol}\n"
                "Signal: {signal}\n"
                "Confidence: {confidence}\n"
                "Reason: {reason}\n"
                "Suggested action: monitor subsequent fills and positions"
            ),
        },
    },
    "TRADE_ERROR": {
        "zh": {
            "title": "❌ 交易错误",
            "body": (
                "时间:{timestamp}\n"
                "交易员:{trader_name}\n"
                "交易所:{exchange}\n"
                "交易对:{symbol} · 方向:{side}\n"
                "数量:{amount}\n"
                "错误信息:{error_message}\n"
                "错误码:{error_code}\n"
                "建议操作:核查错误原因,必要时重试或人工介入"
            ),
        },
        "en": {
            "title": "❌ Trade Error",
            "body": (
                "Time: {timestamp}\n"
                "Trader: {trader_name}\n"
                "Exchange: {exchange}\n"
                "Symbol: {symbol} · Side: {side}\n"
                "Amount: {amount}\n"
                "Error: {error_message}\n"
                "Error code: {error_code}\n"
                "Suggested action: investigate, retry or intervene manually if needed"
            ),
        },
    },
    "RISK_CIRCUIT_BREAK": {
        "zh": {
            "title": "【熔断】风控熔断已触发",
            "body": (
                "时间:{timestamp}\n"
                "租户:{tenant_id}\n"
                "触发原因:{reason}\n"
                "冷却时间:{cooldown_sec} 秒\n"
                "当前回撤:{current_drawdown}\n"
                "回撤阈值:{drawdown_threshold}\n"
                "影响范围:该租户已停止新开仓\n"
                "建议操作:检查持仓与风控配置,必要时手动减仓"
            ),
        },
        "en": {
            "title": "[CIRCUIT BREAK] Risk circuit breaker tripped",
            "body": (
                "Time: {timestamp}\n"
                "Tenant: {tenant_id}\n"
                "Trigger reason: {reason}\n"
                "Cooldown: {cooldown_sec} seconds\n"
                "Current drawdown: {current_drawdown}\n"
                "Drawdown threshold: {drawdown_threshold}\n"
                "Impact: new opening disabled for this tenant\n"
                "Suggested action: check positions and risk config, reduce if needed"
            ),
        },
    },
    "MARGIN_CALL": {
        "zh": {
            "title": "【保证金告警】{symbol} 保证金率过低",
            "body": (
                "时间:{timestamp}\n"
                "交易所:{exchange} · 币种:{symbol}\n"
                "方向:{side}\n"
                "当前保证金率:{margin_rate}\n"
                "保证金占用:{margin}\n"
                "持仓名义价值:{notional}\n"
                "建议操作:及时追加保证金或减仓,避免强平"
            ),
        },
        "en": {
            "title": "[MARGIN CALL] {symbol} margin rate low",
            "body": (
                "Time: {timestamp}\n"
                "Exchange: {exchange} · Symbol: {symbol}\n"
                "Side: {side}\n"
                "Current margin rate: {margin_rate}\n"
                "Margin used: {margin}\n"
                "Position notional: {notional}\n"
                "Suggested action: add margin or reduce position to avoid liquidation"
            ),
        },
    },
    "LIQUIDATION_WARNING": {
        "zh": {
            "title": "【强平预警】{symbol} 临近强平",
            "body": (
                "时间:{timestamp}\n"
                "交易所:{exchange} · 币种:{symbol}\n"
                "方向:{side}\n"
                "标记价:{current_price}\n"
                "强平价:{liquidation_price}\n"
                "距离强平:{distance_pct}%\n"
                "建议操作:立即追加保证金或主动平仓,避免被强平"
            ),
        },
        "en": {
            "title": "[LIQUIDATION WARNING] {symbol} near liquidation",
            "body": (
                "Time: {timestamp}\n"
                "Exchange: {exchange} · Symbol: {symbol}\n"
                "Side: {side}\n"
                "Mark price: {current_price}\n"
                "Liquidation price: {liquidation_price}\n"
                "Distance to liquidation: {distance_pct}%\n"
                "Suggested action: add margin or close position immediately"
            ),
        },
    },
    "LIQUIDATION_EXECUTED": {
        "zh": {
            "title": "【强平】{symbol} 已被交易所强平",
            "body": (
                "时间:{timestamp}\n"
                "交易所:{exchange} · 币种:{symbol}\n"
                "方向:{side} · 数量:{amount}\n"
                "入场价:{entry_price} · 强平价:{liquidation_price}\n"
                "标记价:{current_price}\n"
                "已实现盈亏:{realized_pnl}\n"
                "亏损比例:{loss_ratio}%\n"
                "杠杆:{leverage}x · 保证金:{margin}\n"
                "建议操作:确认强平记录,检查是否需补充保证金或调整杠杆"
            ),
        },
        "en": {
            "title": "[LIQUIDATION] {symbol} liquidated by exchange",
            "body": (
                "Time: {timestamp}\n"
                "Exchange: {exchange} · Symbol: {symbol}\n"
                "Side: {side} · Amount: {amount}\n"
                "Entry price: {entry_price} · Liquidation price: {liquidation_price}\n"
                "Mark price: {current_price}\n"
                "Realized PnL: {realized_pnl}\n"
                "Loss ratio: {loss_ratio}%\n"
                "Leverage: {leverage}x · Margin: {margin}\n"
                "Suggested action: confirm liquidation record, check margin/leverage"
            ),
        },
    },
    "GHOST_POSITION": {
        "zh": {
            "title": "【幽灵持仓】检测到持仓不一致",
            "body": (
                "时间:{timestamp}\n"
                "交易所:{exchange} · 币种:{symbol}\n"
                "方向:{side} · 数量:{amount}\n"
                "开仓价:{entry_price}\n"
                "差异类型:{ghost_type}\n"
                "是否已接管:{taken_over}\n"
                "是否补挂条件单:{conditional}\n"
                "建议操作:核实交易所真实持仓,确认本地记录已同步"
            ),
        },
        "en": {
            "title": "[GHOST POSITION] position mismatch detected",
            "body": (
                "Time: {timestamp}\n"
                "Exchange: {exchange} · Symbol: {symbol}\n"
                "Side: {side} · Amount: {amount}\n"
                "Entry price: {entry_price}\n"
                "Mismatch type: {ghost_type}\n"
                "Taken over: {taken_over}\n"
                "Conditional order placed: {conditional}\n"
                "Suggested action: verify exchange position, confirm local sync"
            ),
        },
    },
    "EXCEPTION_RECOVERY": {
        "zh": {
            "title": "【异常自愈】系统已自动恢复",
            "body": (
                "时间:{timestamp}\n"
                "组件:{component}\n"
                "异常类型:{exception_type}\n"
                "异常原因:{reason}\n"
                "恢复动作:{recovery_action}\n"
                "是否恢复成功:{recovered}\n"
                "建议操作:如频繁自愈请排查根因"
            ),
        },
        "en": {
            "title": "[EXCEPTION RECOVERY] system auto-recovered",
            "body": (
                "Time: {timestamp}\n"
                "Component: {component}\n"
                "Exception type: {exception_type}\n"
                "Reason: {reason}\n"
                "Recovery action: {recovery_action}\n"
                "Recovered: {recovered}\n"
                "Suggested action: investigate root cause if frequent"
            ),
        },
    },
    "SYSTEM_STATUS": {
        "zh": {
            "title": "【系统状态】{title}",
            "body": (
                "时间:{timestamp}\n"
                "状态:{status}\n"
                "详情:{detail}\n"
                "建议操作:{suggestion}"
            ),
        },
        "en": {
            "title": "[SYSTEM STATUS] {title}",
            "body": (
                "Time: {timestamp}\n"
                "Status: {status}\n"
                "Detail: {detail}\n"
                "Suggested action: {suggestion}"
            ),
        },
    },
    "SYSTEM_REPORT": {
        "zh": {
            "title": "{title}",
            "body": "{body}",
        },
        "en": {
            "title": "{title}",
            "body": "{body}",
        },
    },
}


def _resolve_key(event_type: str) -> str:
    """解析事件类型到模板键,未命中降级 SYSTEM_STATUS。"""
    return EVENT_TYPE_MAP.get(event_type, "SYSTEM_STATUS")


def normalize_type(event_type: str) -> str:
    """将点分事件类型归一化为下划线形式(存入 Notification.type)。

    如 ``risk.circuit_breaker.trip`` → ``risk_circuit_break``(经模板键映射),
    未映射的事件类型直接将点替换为下划线。
    """
    key = _resolve_key(event_type)
    return _TYPE_NORMALIZE.get(key, event_type.replace(".", "_"))


# 2026-07-27(solo-003 S-2):事件类型 → 订阅类别映射。
# 与 routes.py ``_NOTIFICATION_EVENT_CATALOG`` 的 6 个类别键对齐,
# 供 event_bus 分发前按用户 NotificationPreference.event_types 过滤。
# 规则:按点分前缀归族,未命中默认 "system.error"(系统异常,默认订阅,不漏关键告警)。
_EVENT_CATEGORY_PREFIX: tuple[tuple[str, str], ...] = (
    ("trader.", "trader.start"),
    ("trade.", "position.open"),
    ("position.open", "position.open"),
    ("position.close", "position.open"),
    ("position.", "risk.alert"),  # margin_warning / liquidation_warning / loss_threshold
    ("risk.", "risk.alert"),
    ("ghost.", "risk.alert"),
    ("system.report.daily", "report.daily"),
    ("system.report.weekly", "report.weekly"),
    ("system.report", "report.daily"),
    ("system.", "system.error"),
    ("exception.", "system.error"),
    ("ai.", "system.error"),
)


def category_for_event(event_type: str) -> str:
    """返回事件类型所属的订阅类别键(供订阅矩阵过滤)。

    与前端 /notifications 页面订阅矩阵、后端 ``/events/catalog`` 的类别键一致:
    ``trader.start`` / ``position.open`` / ``risk.alert`` / ``report.daily`` /
    ``report.weekly`` / ``system.error``。未识别前缀归入 ``system.error``
    (默认订阅,保证未知关键事件不因矩阵漏配而静默丢失)。
    """
    for prefix, category in _EVENT_CATEGORY_PREFIX:
        if event_type.startswith(prefix):
            return category
    return "system.error"


def render(event_type: str, lang: str, context: dict[str, Any]) -> str:
    """渲染纯文本通知(标题 + 正文)。

    Args:
        event_type: 点分事件类型(如 ``trade.open``)。
        lang: ``"zh"`` / ``"en"``,其他值按英文处理。
        context: 模板占位符上下文,缺失字段以 "—" 兜底。

    Returns:
        形如 ``"【标题】...\n正文..."`` 的多行字符串。
    """
    key = _resolve_key(event_type)
    tpl = TEMPLATES[key]
    lang_key = "zh" if lang == "zh" else "en"
    block = tpl[lang_key]
    safe = _SafeContext(context)
    title = block["title"].format_map(safe)
    body = block["body"].format_map(safe)
    return f"{title}\n{body}"


def render_title(event_type: str, lang: str, context: dict[str, Any]) -> str:
    """仅渲染标题(站内信 title 字段)。"""
    key = _resolve_key(event_type)
    tpl = TEMPLATES[key]
    lang_key = "zh" if lang == "zh" else "en"
    return tpl[lang_key]["title"].format_map(_SafeContext(context))


def render_template(
    event_type: str, context: dict[str, Any], lang: str = "zh"
) -> str:
    """渲染通知模板(向后兼容入口,等价于 ``render(event_type, lang, context)``)。

    Args:
        event_type: 点分事件类型(如 ``trader.start``)。
        context: 模板占位符上下文,缺失字段以 "—" 兜底。
        lang: ``"zh"`` / ``"en"``,默认 ``"zh"``。

    Returns:
        形如 ``"标题\\n正文"`` 的多行字符串。
    """
    return render(event_type, lang, context)


def render_card(event_type: str, lang: str, context: dict[str, Any]) -> dict[str, Any]:
    """渲染飞书交互卡片 schema(header + elements)。

    产出与 ``feishu.bot_client._wrap_card`` 兼容的 dict,可直接作为消息 API 的
    interactive content 或群 webhook 的 card 体。

    Args:
        event_type: 点分事件类型。
        lang: ``"zh"`` / ``"en"``。
        context: 模板占位符上下文。

    Returns:
        ``{"config":..., "header":..., "elements":[...]}`` 飞书卡片 schema。
    """
    key = _resolve_key(event_type)
    tpl = TEMPLATES[key]
    lang_key = "zh" if lang == "zh" else "en"
    block = tpl[lang_key]
    safe = _SafeContext(context)
    title = block["title"].format_map(safe)
    body = block["body"].format_map(safe)

    # 按事件严重度选卡片头颜色:风控/强平/幽灵/异常/交易错误=红色,止盈=绿色,其余=蓝色
    red_keys = {
        "RISK_CIRCUIT_BREAK", "MARGIN_CALL", "LIQUIDATION_WARNING",
        "GHOST_POSITION", "EXCEPTION_RECOVERY", "STOP_LOSS",
        "TRADER_ERROR", "TRADE_ERROR",
    }
    green_keys = {"TAKE_PROFIT"}
    template = "red" if key in red_keys else ("green" if key in green_keys else "blue")

    # 将正文按行拆为 markdown 元素,每行一段,提升可读性
    elements: list[dict[str, Any]] = [
        {"tag": "markdown", "content": f"**{title}**\n"},
        {"tag": "markdown", "content": body},
    ]
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": title},
            "template": template,
        },
        "elements": elements,
    }


__all__ = [
    "TEMPLATES",
    "EVENT_TYPE_MAP",
    "render",
    "render_title",
    "render_template",
    "render_card",
    "normalize_type",
]
