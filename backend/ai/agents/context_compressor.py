"""决策上下文压缩(token 优化)。

对送入 DeepSeek 的上下文做紧凑化处理,减少 prompt token 占用:
- ``compress_klines``:K 线只保留 ``[ts, o, h, l, c, v]`` 紧凑数组,取最近 n 根;
- ``compress_indicators``:技术指标只保留最新值与趋势方向,不传全序列;
- ``summarize_historical_decisions``:历史决策结构化摘要(复用
  ``crypto_context.historical_decisions_summary``);
- ``preprocess_long_text``:长文本(新闻 / 社媒原文)超长时优先用免费模型
  (``AUX_SUMMARY``)预摘要后再送 DeepSeek;免费模型不可用时降级为本地截断。
  **绝不调 DeepSeek 做摘要**。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from ai.agents.crypto_context import Kline, historical_decisions_summary

if TYPE_CHECKING:  # 仅用于类型注解,避免运行时循环导入
    from ai.agents.model_router import ModelRouter

logger = logging.getLogger(__name__)


def compress_klines(klines: list[Any], n: int = 30) -> list[list[float]]:
    """K 线压缩为 ``[ts, o, h, l, c, v]`` 紧凑数组,取最近 n 根。

    入参可为 ``Kline`` 列表、``[ts,o,h,l,c,v]`` 列表(已紧凑)或字典列表。
    """
    if not klines:
        return []
    compact: list[list[float]] = []
    for k in klines:
        if isinstance(k, Kline):
            compact.append([k.open_time, k.open, k.high, k.low, k.close, k.volume])
        elif isinstance(k, (list, tuple)):
            # 已是数组,保留前 6 个字段
            compact.append([float(x) for x in k[:6]])
        elif isinstance(k, dict):
            compact.append(
                [
                    k.get("open_time") or k.get("ts") or 0,
                    float(k.get("open", 0)),
                    float(k.get("high", 0)),
                    float(k.get("low", 0)),
                    float(k.get("close", 0)),
                    float(k.get("volume", 0)),
                ]
            )
    return compact[-n:]


def compress_indicators(indicators: dict[str, Any]) -> dict[str, Any]:
    """技术指标压缩:只保留最新值与趋势方向,不传全序列。

    输入来自 ``crypto_context.compute_technical_indicators``(本身已为最新值快照),
    本函数进一步剔除 None 字段并补充趋势方向标签(RSI 区间 / MACD 多空 / 量能相对均值)。
    """
    if not indicators:
        return {}
    out: dict[str, Any] = {}
    price_last = indicators.get("price_last")
    if price_last is not None:
        out["price_last"] = price_last

    ma = indicators.get("ma") or {}
    if isinstance(ma, dict):
        out["ma"] = {k: v for k, v in ma.items() if v is not None}

    rsi = indicators.get("rsi14")
    if rsi is not None:
        out["rsi14"] = rsi
        out["rsi_zone"] = (
            "overbought" if rsi >= 70 else "oversold" if rsi <= 30 else "neutral"
        )

    atr = indicators.get("atr14")
    if atr is not None:
        out["atr14"] = atr

    macd = indicators.get("macd") or {}
    if isinstance(macd, dict) and macd.get("hist") is not None:
        out["macd"] = {
            "dif": macd.get("dif"),
            "dea": macd.get("dea"),
            "hist": macd.get("hist"),
            "trend": "bullish" if (macd.get("hist") or 0) > 0 else "bearish",
        }

    boll = indicators.get("boll") or {}
    if isinstance(boll, dict) and boll.get("mid") is not None:
        out["boll"] = {
            "mid": boll.get("mid"),
            "upper": boll.get("upper"),
            "lower": boll.get("lower"),
        }

    vol_last = indicators.get("volume_last")
    if vol_last is not None:
        out["volume_last"] = vol_last
    vol_ma = indicators.get("volume_ma20")
    if vol_ma is not None:
        out["volume_ma20"] = vol_ma
        if vol_last is not None and vol_ma:
            out["volume_trend"] = "above_avg" if vol_last > vol_ma else "below_avg"
    return out


def summarize_historical_decisions(
    decisions: list[Any], limit: int = 5
) -> list[dict[str, Any]]:
    """历史决策结构化摘要(复用 ``crypto_context.historical_decisions_summary``)。"""
    return historical_decisions_summary(decisions, limit=limit)


async def preprocess_long_text(
    text: str,
    max_chars: int = 2000,
    router: "ModelRouter | None" = None,
) -> str:
    """长文本预处理:超长时优先用免费模型预摘要,不可用时本地截断。

    **绝不调 DeepSeek 做摘要**——仅路由到 ``AUX_SUMMARY`` 免费模型。
    返回处理后的文本(≤ ``max_chars`` 量级)。

    Args:
        text: 原始长文本(新闻 / 社媒原文)。
        max_chars: 超过该长度才触发预摘要 / 截断。
        router: ``ModelRouter`` 单例;为 None 时直接本地截断。
    """
    if not text:
        return ""
    if len(text) <= max_chars:
        return text

    # 尝试用免费模型预摘要(绝不调 DeepSeek)
    if router is not None:
        from ai.agents.model_router import TaskType  # 延迟导入避免循环

        messages = [
            {
                "role": "system",
                "content": (
                    "你是文本摘要助手。将用户给出的长文本压缩为不超过 800 字的要点摘要,"
                    "保留关键事实、数字、观点与情绪倾向,不要添加臆测。"
                ),
            },
            {"role": "user", "content": text},
        ]
        try:
            resp = await router.call(TaskType.AUX_SUMMARY, messages, temperature=0.3)
        except Exception as exc:  # noqa: BLE001 - 免费模型异常时降级本地截断
            logger.debug("[compressor] 免费模型摘要异常,本地截断: %s", exc)
            resp = None
        if resp is not None and resp.content:
            return resp.content[:max_chars]

    # 免费模型不可用:本地截断
    return text[:max_chars] + "...[截断]"


__all__ = [
    "compress_klines",
    "compress_indicators",
    "summarize_historical_decisions",
    "preprocess_long_text",
]
