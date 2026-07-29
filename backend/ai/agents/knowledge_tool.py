"""知识库检索工具:供 TradingAgents Analyst 调用,根据查询关键词返回相关知识段落。

检索策略:
- 加载 ``backend/knowledge/index.json`` 索引与对应 Markdown 文档;
- 将文档按 ``##`` 二级标题切分为段落(section);
- 对查询做关键词匹配(英文 token + 中文整串 + 索引关键词加权),按命中频次排序;
- 返回 top_k 段落,每段含标题 / 路径 / 摘要 / 评分。

提供两个专项查询:
- ``get_indicator_reference``:按技术指标名(MA/EMA/MACD/RSI/BOLL/ATR/OBV ...)
  返回对应指标参考段落;
- ``get_strategy_reference``:按策略名(grid/dca/trend/mean_reversion/momentum/
  breakout/turtle/arbitrage)返回对应策略参考段落。
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_KNOWLEDGE_DIR = Path(__file__).parent.parent.parent / "knowledge"

# 指标名 -> 段落标题关键词(technical_indicators.md 中的二级标题片段)
_INDICATOR_SECTION_MAP: dict[str, str] = {
    "MA": "简单移动平均",
    "SMA": "简单移动平均",
    "移动平均": "简单移动平均",
    "均线": "简单移动平均",
    "EMA": "指数移动平均",
    "MACD": "移动平均收敛",
    "RSI": "相对强弱",
    "BOLL": "布林带",
    "BOLLINGER": "布林带",
    "布林": "布林带",
    "ATR": "平均真实波幅",
    "OBV": "能量潮",
    "KDJ": "随机指标",
    "STOCHASTIC": "随机指标",
    "WILLIAMS": "威廉指标",
    "WR": "威廉指标",
    "ICHIMOKU": "一目均衡",
    "CCI": "商品通道",
}

# 策略名 -> 段落标题关键词(strategies.md 中的二级标题片段)
_STRATEGY_SECTION_MAP: dict[str, str] = {
    "GRID": "网格",
    "网格": "网格",
    "DCA": "定投",
    "定投": "定投",
    "TREND": "趋势跟踪",
    "趋势": "趋势跟踪",
    "MEAN_REVERSION": "均值回归",
    "均值回归": "均值回归",
    "MOMENTUM": "动量",
    "动量": "动量",
    "BREAKOUT": "突破",
    "突破": "突破",
    "TURTLE": "海龟",
    "海龟": "海龟",
    "ARBITRAGE": "套利",
    "套利": "套利",
}

# 摘要最大字符数(避免返回过长)
_SNIPPET_LIMIT: int = 600


def _load_index() -> dict[str, Any]:
    """加载知识库索引;索引缺失时返回空结构。"""
    index_path = _KNOWLEDGE_DIR / "index.json"
    if not index_path.exists():
        logger.warning("[knowledge_tool] 索引文件不存在: %s", index_path)
        return {"documents": []}
    try:
        return json.loads(index_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("[knowledge_tool] 加载索引失败: %s", exc)
        return {"documents": []}


def _read_doc(path: str) -> str:
    """读取知识库文档全文;文件缺失返回空串。"""
    doc_path = _KNOWLEDGE_DIR / path
    if not doc_path.exists():
        return ""
    try:
        return doc_path.read_text(encoding="utf-8")
    except OSError as exc:
        logger.warning("[knowledge_tool] 读取文档失败 %s: %s", path, exc)
        return ""


def _split_sections(text: str) -> list[tuple[str, str]]:
    """按 ``##`` 二级标题切分文档为段落。

    Returns:
        [(heading, body), ...];文档开头的导言(首个 ``##`` 之前)归入首段。
    """
    if not text:
        return []
    lines = text.splitlines()
    sections: list[tuple[str, str]] = []
    cur_heading = "概述"
    cur_body: list[str] = []
    for line in lines:
        if line.lstrip().startswith("## "):
            if cur_body or cur_heading != "概述":
                sections.append((cur_heading, "\n".join(cur_body).strip()))
            cur_heading = line.lstrip()[3:].strip()
            cur_body = []
        else:
            cur_body.append(line)
    if cur_body:
        sections.append((cur_heading, "\n".join(cur_body).strip()))
    return sections


def _tokenize(query: str) -> list[str]:
    """将查询拆分为检索词(英文 token + 整串中文)。"""
    q = query.strip().lower()
    if not q:
        return []
    # 英文 / 数字 token
    alpha_tokens = re.findall(r"[a-z0-9]+", q)
    # 整串作为检索词(覆盖中文短语如"均线""风险管理")
    tokens = list(dict.fromkeys(alpha_tokens + [q]))
    return [t for t in tokens if t]


def search_knowledge(query: str, top_k: int = 3) -> list[dict[str, str]]:
    """根据关键词检索知识库,返回最相关的 top_k 段落。

    Args:
        query: 查询关键词(中文 / 英文)。
        top_k: 返回条数上限。

    Returns:
        ``[{"title": str, "path": str, "snippet": str, "score": str}, ...]``
        按 score 降序;无命中返回空列表。
    """
    index = _load_index()
    documents = index.get("documents") or []
    query_lower = query.strip().lower()
    terms = _tokenize(query)
    if not terms and not query_lower:
        return []

    scored: list[dict[str, str]] = []
    for doc in documents:
        doc_path = doc.get("path", "")
        doc_title = doc.get("title", doc_path)
        doc_keywords = [kw.lower() for kw in doc.get("keywords", [])]
        # 文档级关键词命中加权(强信号)
        kw_hits = sum(1 for kw in doc_keywords if kw and kw in query_lower)
        kw_boost = kw_hits * 5

        text = _read_doc(doc_path)
        for heading, body in _split_sections(text):
            section_text = (heading + "\n" + body).lower()
            score = kw_boost
            for term in terms:
                if term:
                    score += section_text.count(term)
            if score <= 0:
                continue
            snippet = _make_snippet(heading, body)
            scored.append(
                {
                    "title": f"{doc_title} - {heading}",
                    "path": doc_path,
                    "snippet": snippet,
                    "score": str(score),
                }
            )

    scored.sort(key=lambda x: float(x["score"]), reverse=True)
    return scored[: max(0, int(top_k))]


def _make_snippet(heading: str, body: str) -> str:
    """构造段落摘要:标题 + 正文(截断)。"""
    body = body.strip()
    if len(body) > _SNIPPET_LIMIT:
        body = body[:_SNIPPET_LIMIT].rstrip() + "..."
    return f"## {heading}\n{body}"


def get_indicator_reference(indicator: str) -> str | None:
    """获取指定技术指标的参考文档片段。

    Args:
        indicator: 指标名(如 ``MA`` / ``EMA`` / ``MACD`` / ``RSI`` / ``BOLL`` /
            ``ATR`` / ``OBV`` / ``KDJ`` / ``Williams`` / ``Ichimoku``),大小写不敏感。

    Returns:
        匹配段落文本;未找到返回 None。
    """
    key = indicator.strip().upper()
    section_kw = _INDICATOR_SECTION_MAP.get(key) or _INDICATOR_SECTION_MAP.get(
        indicator.strip()
    )
    if section_kw is None:
        return None
    return _find_section("technical_indicators.md", section_kw)


def get_strategy_reference(strategy: str) -> str | None:
    """获取指定策略的参考文档片段。

    Args:
        strategy: 策略名(如 ``grid`` / ``dca`` / ``trend`` / ``mean_reversion`` /
            ``momentum`` / ``breakout`` / ``turtle`` / ``arbitrage``),大小写不敏感。

    Returns:
        匹配段落文本;未找到返回 None。
    """
    key = strategy.strip().upper()
    section_kw = _STRATEGY_SECTION_MAP.get(key) or _STRATEGY_SECTION_MAP.get(
        strategy.strip()
    )
    if section_kw is None:
        return None
    return _find_section("strategies.md", section_kw)


def _find_section(doc_path: str, heading_keyword: str) -> str | None:
    """在文档中查找标题包含 ``heading_keyword`` 的段落,返回标题 + 正文。"""
    text = _read_doc(doc_path)
    for heading, body in _split_sections(text):
        if heading_keyword in heading:
            return _make_snippet(heading, body)
    return None


__all__ = ["search_knowledge", "get_indicator_reference", "get_strategy_reference"]
