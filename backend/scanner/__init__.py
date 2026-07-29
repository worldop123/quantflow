"""机会扫描子模块:全交易所全币种 7x24 机会扫描 + 命中信号自动触发 AI 交易员。

核心组件:
- ``ArbitrageDetector``:跨所套利检测(同币种跨所价差,扣手续费 + 滑点后正收益);
- ``OpportunityScanner``:订阅行情总线,对全交易所全币种实时计算 4 类信号
  (趋势 / 套利 / 做市 / 期权波动率),信号去重(同币种同类型冷却 15min),
  落库为 ``Opportunity``;
- ``OpportunityDispatcher``:命中信号自动匹配对应 AI 交易员并触发即时决策,
  无匹配时通知用户(日志 + 通知占位),记录 ``OpportunityLog``。

本包仅定义信号类型常量与 ``RawOpportunity`` 数据类,供各检测器与扫描器复用,
**不在 ``__init__`` 中导入子模块**,以避免 ``arb_detector`` / 
``opportunity_scanner`` 之间的循环导入。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# ---------------- 信号类型常量 ----------------

# 趋势信号:均线多头 / 空头排列、突破、RSI 背离
TREND_SIGNAL: str = "TREND_SIGNAL"
# 跨所套利信号:同币种跨所价差扣手续费后正收益
ARB_SIGNAL: str = "ARB_SIGNAL"
# 做市信号:价差大、波动适中
MAKING_SIGNAL: str = "MAKING_SIGNAL"
# 期权波动率信号:IV 异常高 / 低、期限结构倒挂
VOL_SIGNAL: str = "VOL_SIGNAL"

ALL_SIGNAL_TYPES: tuple[str, ...] = (
    TREND_SIGNAL,
    ARB_SIGNAL,
    MAKING_SIGNAL,
    VOL_SIGNAL,
)

# 2026-07-27 修复:报价币种白名单 + 解析工具(供各检测器复用,避免循环导入)。
# 此前扫描器对所有 ticker 一视同仁,导致 EUR/USD/USDC/TRY/BTC 等报价的小币种
# (如 MENGO/EUR、BIO/EUR、DOGE/USDC)因盘口价差大被误判为信号,触发交易员
# 对低流动性、不可对冲的币对下单。现仅保留 USDT 报价(覆盖现货 BTC/USDT 与
# 合约 BTC/USDT:USDT)。
ALLOWED_QUOTE_CURRENCIES: tuple[str, ...] = ("USDT",)


def parse_quote_currency(symbol: str) -> str | None:
    """从 ccxt unified symbol 解析报价币种。

    支持格式:
    - 现货:``BTC/USDT`` -> ``USDT``
    - 合约:``BTC/USDT:USDT`` -> ``USDT``(取 ``/`` 与 ``:`` 之间的部分)
    - 无 ``/`` 的异常 symbol 返回 None。
    """
    if not symbol or "/" not in symbol:
        return None
    base_quote = symbol.split("/", 1)[1]
    # 合约 symbol 形如 "USDT:USDT",取 settlement 前的 market quote
    if ":" in base_quote:
        base_quote = base_quote.split(":", 1)[0]
    return base_quote or None


def is_allowed_quote(symbol: str) -> bool:
    """判断 symbol 的报价币种是否在白名单(默认仅 USDT)。"""
    quote = parse_quote_currency(symbol)
    return quote in ALLOWED_QUOTE_CURRENCIES


@dataclass
class RawOpportunity:
    """检测器产出的原始机会(尚未落库)。

    由各检测器(``ArbitrageDetector`` / 趋势 / 做市 / 波动率)产出,
    ``OpportunityScanner`` 汇总后做冷却去重,再持久化为 ``Opportunity`` ORM。

    Attributes:
        signal_type: 信号类型(见上述常量)。
        symbol: 交易对(ccxt 统一符号,如 ``BTC/USDT``)。
        exchange: 交易所 id;跨所套利为 ``None``(实际买卖所写入 detail)。
        side: 方向(long / short / arb)。
        score: 评分 [0, 100],综合置信度 / 价差 / 波动等。
        confidence: 置信度 [0, 1]。
        detail: 机会详情(买/卖交易所、价差、指标值等)。
        reason: 人类可读原因(落库审计 / 通知用)。
    """

    signal_type: str
    symbol: str
    exchange: str | None
    side: str
    score: float
    confidence: float
    detail: dict[str, Any] = field(default_factory=dict)
    reason: str = ""


__all__ = [
    "TREND_SIGNAL",
    "ARB_SIGNAL",
    "MAKING_SIGNAL",
    "VOL_SIGNAL",
    "ALL_SIGNAL_TYPES",
    "RawOpportunity",
    "ALLOWED_QUOTE_CURRENCIES",
    "parse_quote_currency",
    "is_allowed_quote",
]
