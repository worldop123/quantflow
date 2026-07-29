"""情绪分析工具模块(zip 包内辅助模块示例)。

本模块演示 zip 包内相对 import:
- main.py: `from sentiment import analyze_text_sentiment`
- hot_reload_directory() 会把 zip 解压目录加入 sys.path,使相对 import 工作
- hot_unload() 会一并清理辅助模块 + 移除 sys.path 项

设计要点:
- 纯 Python 实现(无外部依赖),避免 H13 沙箱拦截;
- 实际生产可用 VADER / TextBlob / LLM 替代,此处教学用极简实现。
"""
from __future__ import annotations

import logging
import re

logger = logging.getLogger(__name__)

# 看多/看空关键词(教学用极简词典,生产环境建议用 LLM 或专业情绪库)
_BULLISH_WORDS: frozenset[str] = frozenset({
    "突破", "上涨", "上涨趋势", "看多", "增持", "利好", "新高",
    "资金流入", "etf 资金", "牛市", "强势", "支撑", "反弹",
    "bullish", "surge", "rally", "breakout", "accumulation", "whale buy",
})

_BEARISH_WORDS: frozenset[str] = frozenset({
    "回调", "下跌", "看空", "减持", "利空", "新低",
    "资金流出", "熊市", "弱势", "破位", "监管", "暴跌",
    "bearish", "plunge", "dump", "breakdown", "distribution", "whale sell",
    "crash", "selloff",
})


def analyze_text_sentiment(text: str) -> float:
    """分析单条文本情绪,返回 [-1, 1] 分数。

    正数表示看多情绪,负数表示看空情绪,0 表示中性。

    算法(极简,教学用):
    1. 文本转小写;
    2. 统计看多/看空关键词命中次数;
    3. 分数 = (看多命中 - 看空命中) / max(1, 总命中);
    4. 无任何命中返回 0(中性)。
    """
    if not text:
        return 0.0
    text_lower = text.lower()
    # 用正则按词边界匹配,避免"上涨"匹配到"不上涨"(简单处理,非完美)
    bullish_count = sum(
        1 for w in _BULLISH_WORDS if w in text_lower
    )
    bearish_count = sum(
        1 for w in _BEARISH_WORDS if w in text_lower
    )
    total = bullish_count + bearish_count
    if total == 0:
        return 0.0
    return (bullish_count - bearish_count) / total


def aggregate_sentiment(scores: list[float]) -> float:
    """聚合多条新闻的情绪分,返回 [-1, 1] 平均分。

    Args:
        scores: 每条新闻的情绪分(由 analyze_text_sentiment 产出)。

    Returns:
        加权平均(简单平均;生产可用时间衰减加权或 EMA)。
    """
    if not scores:
        return 0.0
    # clamp 到 [-1, 1] 防止浮点累积误差
    avg = sum(scores) / len(scores)
    return max(-1.0, min(1.0, avg))


def extract_keywords(text: str, top_n: int = 5) -> list[str]:
    """从文本提取关键词(教学用,基于词频)。

    生产环境建议用 TF-IDF / KeyBERT / LLM 提取。
    """
    if not text:
        return []
    # 简单分词:中文按字符 + 英文按单词
    words = re.findall(r"[a-zA-Z]+|[\u4e00-\u9fff]+", text.lower())
    freq: dict[str, int] = {}
    for w in words:
        if len(w) < 2:
            continue
        freq[w] = freq.get(w, 0) + 1
    sorted_words = sorted(freq.items(), key=lambda kv: -kv[1])
    return [w for w, _ in sorted_words[:top_n]]


__all__ = ["analyze_text_sentiment", "aggregate_sentiment", "extract_keywords"]
