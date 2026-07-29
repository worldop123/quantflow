"""新闻情绪分析数据源插件示例(多文件,演示 zip 包场景)。

本示例演示:
- 继承 DataSourcePlugin 实现 data_source 类型插件;
- 多文件结构(main.py + sentiment.py),展示 zip 包内相对 import;
- 通过 httpx 异步访问外部新闻 API;
- H13 沙箱合规(httpx + logging,无危险导入);
- 降级策略:外部 API 不可达时返回缓存/默认情绪分。

可热加载(zip 上传):
    前端 /admin/plugins 页面上传 news_sentiment_analyzer.zip
    后端调用 hot_reload_directory() 加载,utils.py 等辅助模块一并加载。
"""
from __future__ import annotations

import logging
import time
from typing import Any

import httpx

from plugins.base import DataSourcePlugin, PluginMetadata, PluginState, PluginType
# 同包内相对 import:hot_reload_directory 会把 zip 解压目录加入 sys.path
from sentiment import analyze_text_sentiment, aggregate_sentiment

logger = logging.getLogger(__name__)


class NewsSentimentAnalyzerPlugin(DataSourcePlugin):
    """新闻情绪分析数据源。

    fetch_data 行为:
    - params["symbol"]:目标交易对(如 "BTC/USDT");
    - params["limit"]:拉取新闻条数(默认 20);
    - 返回 {"news": [...], "sentiment": float, "symbol": str}。

    降级策略:
    - 外部 API 不可达 → 返回空 news 列表 + sentiment=0.0(中性);
    - 不抛异常(数据源失败不应阻断调用方)。
    """

    metadata = PluginMetadata(
        name="news_sentiment_analyzer_example",
        version="0.1.0",
        type=PluginType.data_source,
        description="示例:新闻情绪分析数据源(演示 zip 多文件插件 + httpx 异步)",
        author="quantflow-docs",
        dependencies=[],
        display_name="新闻情绪分析(示例)",
        display_name_en="News Sentiment (Example)",
        category="数据源",
        config_schema={
            "type": "object",
            "properties": {
                "api_url": {
                    "type": "string",
                    "title": "新闻 API 地址",
                    "default": "https://mockapi.example.com/v1/news",
                    "description": "留空时仅做本地情绪分析演示",
                },
                "api_key": {
                    "type": "string",
                    "title": "API Key",
                    "default": "",
                    "description": "可选,部分新闻 API 需要",
                },
                "timeout_sec": {
                    "type": "number",
                    "title": "请求超时(秒)",
                    "minimum": 1.0,
                    "maximum": 30.0,
                    "default": 5.0,
                },
                "cache_ttl_sec": {
                    "type": "integer",
                    "title": "缓存有效期(秒)",
                    "minimum": 0,
                    "default": 60,
                    "description": "相同 symbol 在 TTL 内返回缓存结果",
                },
            },
        },
    )

    def __init__(self) -> None:
        super().__init__()
        self._api_url: str = ""
        self._api_key: str = ""
        self._timeout: float = 5.0
        self._cache_ttl: int = 60
        # 简易内存缓存:symbol -> (timestamp, result)
        # 生产环境建议用 Redis(common.db.get_redis),此处教学用内存缓存
        self._cache: dict[str, tuple[float, dict[str, Any]]] = {}

    async def initialize(self, config: dict[str, Any]) -> None:
        self._config = dict(config)
        self._api_url = config.get("api_url", "")
        self._api_key = config.get("api_key", "")
        self._timeout = float(config.get("timeout_sec", 5.0))
        self._cache_ttl = int(config.get("cache_ttl_sec", 60))
        logger.info(
            "NewsSentimentAnalyzer 初始化: api_url=%s timeout=%.1fs cache_ttl=%ds",
            self._api_url or "(空,仅演示)", self._timeout, self._cache_ttl,
        )

    async def start(self) -> None:
        self._set_state(PluginState.running)

    async def stop(self) -> None:
        self._set_state(PluginState.stopped)
        # 清空缓存释放内存
        self._cache.clear()

    async def health_check(self) -> bool:
        return self._state == PluginState.running

    async def fetch_data(self, params: dict[str, Any]) -> dict[str, Any]:
        """拉取新闻并计算情绪分。

        Args:
            params: {"symbol": "BTC/USDT", "limit": 20}

        Returns:
            {
                "symbol": "BTC/USDT",
                "news": [{"title": ..., "url": ..., "published_at": ...}, ...],
                "sentiment": 0.5,        # [-1, 1],正数看多,负数看空
                "sentiment_label": "中性",
                "count": 20,
                "source": "news_sentiment_analyzer_example",
                "cached": False,
            }
        """
        symbol = str(params.get("symbol", "BTC/USDT"))
        limit = int(params.get("limit", 20))

        # 1. 缓存命中检查
        now = time.time()
        cached = self._cache.get(symbol)
        if cached is not None:
            ts, result = cached
            if now - ts < self._cache_ttl:
                result = dict(result)
                result["cached"] = True
                logger.debug("news sentiment 缓存命中: %s", symbol)
                return result

        # 2. 拉取新闻(外部 API)
        news_items: list[dict[str, Any]] = []
        if self._api_url:
            news_items = await self._fetch_news(symbol, limit)
        else:
            # 教学演示:无 api_url 时用 mock 数据
            news_items = self._mock_news(symbol, limit)

        # 3. 情绪分析(纯 Python,无外部依赖)
        sentiment_score = aggregate_sentiment(
            [analyze_text_sentiment(n["title"]) for n in news_items]
        )
        sentiment_label = self._label_sentiment(sentiment_score)

        result: dict[str, Any] = {
            "symbol": symbol,
            "news": news_items,
            "sentiment": round(sentiment_score, 4),
            "sentiment_label": sentiment_label,
            "count": len(news_items),
            "source": self.metadata.name,
            "cached": False,
        }

        # 4. 写缓存
        self._cache[symbol] = (now, result)
        return result

    async def _fetch_news(self, symbol: str, limit: int) -> list[dict[str, Any]]:
        """通过 httpx 异步拉取新闻。

        失败降级:返回空列表,不抛异常(数据源失败不应阻断调用方)。
        """
        try:
            headers: dict[str, str] = {"Accept": "application/json"}
            if self._api_key:
                headers["Authorization"] = f"Bearer {self._api_key}"
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                resp = await client.get(
                    self._api_url,
                    params={"symbol": symbol, "limit": limit},
                    headers=headers,
                )
                resp.raise_for_status()
                data = resp.json()
                # 假设 API 返回 {"data": [{"title":..., "url":...}, ...]}
                items = data.get("data") or data.get("news") or []
                return [
                    {
                        "title": str(it.get("title", "")),
                        "url": str(it.get("url", "")),
                        "published_at": it.get("published_at") or it.get("timestamp"),
                    }
                    for it in items[:limit]
                ]
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "拉取新闻失败(symbol=%s, api_url=%s): %s — 降级返回空列表",
                symbol, self._api_url, exc,
            )
            return []

    @staticmethod
    def _mock_news(symbol: str, limit: int) -> list[dict[str, Any]]:
        """教学用 mock 数据(api_url 未配置时使用)。"""
        titles = [
            f"{symbol} 价格突破关键阻力位,机构看多情绪升温",
            f"分析师:{symbol} 短期或回调,中长期趋势未变",
            f"链上数据显示 {symbol} 巨鲸地址持续增持",
            f"监管消息:某国考虑加强对 {symbol} 相关交易监管",
            f"{symbol} 现货 ETF 资金净流入创近月新高",
        ]
        return [
            {"title": titles[i % len(titles)], "url": "", "published_at": None}
            for i in range(min(limit, len(titles)))
        ]

    @staticmethod
    def _label_sentiment(score: float) -> str:
        if score > 0.3:
            return "看多"
        if score < -0.3:
            return "看空"
        return "中性"


__all__ = ["NewsSentimentAnalyzerPlugin"]
