"""加密新闻全量持久化采集器(2026-07-25 集成,2026-07-26 多源 RSS 重构)。

**核心思路**:周期性从免费新闻 API/RSS 拉取最新文章,去重 upsert 到
``news_articles`` 表,供前端新闻流页面 + AI 决策上下文(``build_context``)消费。

**免费数据源**(无需 API Key,均为公开 RSS/JSON):
1. CryptoCompare News API v2(https://min-api.cryptocompare.com/data/v2/news/?lang=EN)
   - 公开免费,有 Key 可提升限额(留空时匿名访问,触发 401 自动冷却 30 分钟)
   - 返回 JSON,含 title/body/url/source/published_on/categories
2. 多源 RSS 聚合(2026-07-26 替换失效的 CryptoPanic RSS):
   - Cointelegraph: https://cointelegraph.com/rss(顶级媒体,XML 格式)
   - Bitcoin.com: https://news.bitcoin.com/feed/(WordPress RSS,稳定)
   - CryptoSlate: https://cryptoslate.com/feed/(深度分析+链上数据)
   - 用 feedparser 解析;未安装 feedparser 时仅走 CryptoCompare
3. CryptoPanic API(可选,需 CRYPTOPANIC_TOKEN 配置后启用)
   - 端点 https://cryptopanic.com/api/v1/posts/?auth_token=...&public=true
   - 老 RSS 端点 /news/rss/ 2026 起返回 HTML(非 XML),已弃用
   - 留空 token 时跳过(不影响其他源)

**职责**:
1. 周期性(默认 5min)并发拉取多个源,聚合后入库;
2. 归一化为 ``NewsArticle`` 结构,按 ``source + url`` 去重 upsert;
3. 从标题/正文提取关联币种(BTC/ETH/... 标签匹配);
4. 单源失败不影响其他;网络异常自愈重连。

**不依赖租户 API Key**:新闻是公共信息,系统级共享(无 tenant_id)。
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any

import httpx
from sqlalchemy.dialects.postgresql import insert as pg_insert

from common.config import settings
from common.db import AsyncSessionLocal
from common.models import NewsArticle

logger = logging.getLogger(__name__)

# CryptoCompare News API v2(2026 起部分端点要求 api_key;留空匿名访问触发 401 时进入冷却)
_CRYPTOCOMPARE_NEWS_URL = "https://min-api.cryptocompare.com/data/v2/news/"
_CRYPTOCOMPARE_PARAMS = {"lang": "EN"}

# 多源 RSS 聚合(2026-07-26 修正):
# CryptoPanic 的 /news/rss/ 端点 2026-07 实测仍返回 HTML(非 XML),feedparser 解析不出 entries,
# 持续刷屏。已从 _RSS_FEEDS 移除,改用 CryptoPanic API v1(需 CRYPTOPANIC_API_TOKEN 配置)。
# 改用以下稳定 RSS 源(均已验证返回标准 RSS 2.0 XML,follow_redirects=True 已启用):
#   - Cointelegraph:全球顶级加密媒体,实时更新,文章质量高;
#   - Bitcoin.com:WordPress RSS,稳定可靠,聚焦 BTC 生态;
#   - CryptoSlate:深度分析 + 链上数据,适合 AI 决策上下文;
#   - CoinDesk:老牌加密媒体,被 CoinDesk.com 收购后稳定(308 重定向已被 follow_redirects 跟随);
#   - Decrypt:深度 + 长文,聚焦 Web3/DeFi/NFT。
# 单源失败不影响其他;feedparser 未安装时仅走 CryptoCompare + CoinGecko /news。
_RSS_FEEDS: list[tuple[str, str]] = [
    ("cointelegraph", "https://cointelegraph.com/rss"),
    ("bitcoin_com", "https://news.bitcoin.com/feed/"),
    ("cryptoslate", "https://cryptoslate.com/feed/"),
    ("coindesk", "https://www.coindesk.com/arc/outboundfeeds/rss/?outputType=xml"),
    ("decrypt", "https://decrypt.co/feed"),
]

# CoinGecko /news 端点(2026-07-26 修正):
# 注意:CoinGecko 2026-07 起 /news 端点已成为 Pro 专属(需 Pro API key,以 "CG-" 开头的是 demo key 不支持)。
# 配置了 demo key(CG- 前缀)时直接跳过 /news 端点(避免 401 刷屏),
# 仅当配置了 Pro key(非 CG- 前缀)时才调用 /news。
# 新闻流的主要来源是上面 5 个 RSS 源,CoinGecko /news 仅作补充。
_COINGECKO_NEWS_URL = "https://api.coingecko.com/api/v3/news"

# CryptoPanic API v1(可选,需 CRYPTOPANIC_TOKEN 配置后启用):
# 老 RSS 端点 /news/rss/ 已废弃(返回 HTML);改用官方 API 接口。
# 申请地址:https://cryptopanic.com/developers/api/(免费注册即获 token)
# 留空 token 时跳过(不影响其他源)。
_CRYPTOPANIC_API_URL = "https://cryptopanic.com/api/v1/posts/"

# 默认拉取间隔(秒):5 分钟(新闻更新频率不需要太高)
_DEFAULT_POLL_INTERVAL_SEC = 300.0
# 单次拉取超时
_HTTP_TIMEOUT = httpx.Timeout(15.0, connect=8.0)
# 单次最多入库文章数(防 API 返回量大时拖慢 DB)
_MAX_ARTICLES_PER_BATCH = 50

# 2026-07-25 STAB:CryptoCompare 401 冷却期(避免无 api_key 时每 5min 刷屏)。
# 命中 401 后 _CC_COOLDOWN_SEC 秒内跳过 CryptoCompare,仅走 CryptoPanic RSS。
# 冷却期内每 5 分钟输出一次 debug 日志便于排查,不再 warning 刷屏。
_CC_COOLDOWN_SEC: float = 1800.0  # 30 分钟
_cc_cooldown_until: float = 0.0  # monotonic 时间戳,0 表示不在冷却期
_cc_last_cooldown_log: float = 0.0  # 上次输出 cooldown 提示的时间(限频 5min/次)

# 主流币种正则(从标题/body 提取关联币种标签)
_SYMBOL_PATTERNS: dict[str, re.Pattern[str]] = {
    sym: re.compile(rf"\b{re.escape(sym)}\b", re.IGNORECASE)
    for sym in (
        "BTC", "ETH", "USDT", "BNB", "SOL", "XRP", "ADA", "DOGE", "TRX",
        "AVAX", "DOT", "MATIC", "LINK", "TON", "SHIB", "LTC", "BCH",
        "UNI", "ATOM", "XLM", "NEAR", "APT", "ARB", "OP", "INJ",
    )
}


def _extract_symbols(text: str) -> list[str]:
    """从文本提取关联币种(返回去重的 symbol 列表,如 ["BTC","ETH"])。"""
    found: list[str] = []
    for sym, pat in _SYMBOL_PATTERNS.items():
        if pat.search(text):
            found.append(sym)
    return found


def _parse_iso(ts: str | None) -> datetime:
    """ISO 8601 字符串 -> datetime(失败返回当前 UTC 时间)。"""
    if not ts:
        return datetime.now(tz=timezone.utc)
    try:
        # 处理 Z 后缀
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return datetime.now(tz=timezone.utc)


async def _fetch_cryptocompare(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    """从 CryptoCompare News API v2 拉取新闻。

    返回归一化后的文章列表,每条含 source/url/title/body/symbol/author/tags/published_on。

    2026-07-25 STAB:
    - 若 settings.cryptocompare_api_key 非空,附带 api_key 参数(提升限额 + 避免 401)。
    - 若匿名访问触发 401,进入 _CC_COOLDOWN_SEC 冷却期,期间静默跳过(仅走 CryptoPanic),
      不再每 5min 刷 warning 屏。冷却到期自动放行重试一次。
    """
    global _cc_cooldown_until, _cc_last_cooldown_log
    now = time.monotonic()
    # 冷却期内静默跳过(每 5 分钟输出一次 debug 便于排查)
    if now < _cc_cooldown_until:
        if now - _cc_last_cooldown_log > 300.0:
            _cc_last_cooldown_log = now
            logger.debug(
                "[news] CryptoCompare 冷却期内跳过(剩余 %.0fs);仅走 CryptoPanic RSS。",
                _cc_cooldown_until - now,
            )
        return []

    # 构造请求参数:有 API key 时附带(提升限额并避免 401)
    params: dict[str, Any] = dict(_CRYPTOCOMPARE_PARAMS)
    api_key = (settings.cryptocompare_api_key or "").strip()
    if api_key:
        params["api_key"] = api_key

    try:
        resp = await client.get(
            _CRYPTOCOMPARE_NEWS_URL, params=params, timeout=_HTTP_TIMEOUT
        )
        # 401 表示该端点要求 api_key 但当前未配置或 key 无效 —— 进入冷却期避免每 5min 刷屏
        if resp.status_code == 401:
            _cc_cooldown_until = now + _CC_COOLDOWN_SEC
            _cc_last_cooldown_log = now
            logger.warning(
                "[news] CryptoCompare 返回 401(未授权),进入 %.0fs 冷却期(期间仅走 "
                "CryptoPanic RSS);请配置 CRYPTOCOMPARE_API_KEY 环境变量解除限制。",
                _CC_COOLDOWN_SEC,
            )
            return []
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:  # noqa: BLE001
        logger.warning("[news] CryptoCompare 拉取失败: %s", exc)
        return []

    articles: list[dict[str, Any]] = []
    for item in (data.get("Data") or [])[:_MAX_ARTICLES_PER_BATCH]:
        title = (item.get("title") or "").strip()
        url = (item.get("url") or "").strip()
        if not title or not url:
            continue
        body = (item.get("body") or "").strip()
        author = item.get("source_info", {}).get("name") or item.get("source") or ""
        # published_on: unix timestamp (int)
        pub_ts = item.get("published_on")
        if isinstance(pub_ts, (int, float)):
            published_on = datetime.fromtimestamp(pub_ts, tz=timezone.utc)
        else:
            published_on = datetime.now(tz=timezone.utc)
        categories = item.get("categories") or ""
        tags = [t.strip() for t in categories.split("|") if t.strip()][:8]
        # 提取币种(从标题 + 正文)
        symbols = _extract_symbols(f"{title} {body}")
        articles.append({
            "source": "cryptocompare",
            "url": url,
            "title": title[:500],
            "body": body,
            "symbol": symbols[0] if symbols else None,
            "author": (author or "")[:128] or None,
            "tags": tags,
            "published_on": published_on,
        })
    return articles


async def _fetch_one_rss(
    client: httpx.AsyncClient,
    source_name: str,
    rss_url: str,
) -> list[dict[str, Any]]:
    """从单个 RSS feed 拉取并解析新闻(需 feedparser;未安装则跳过)。

    单源失败不影响其他源:网络/解析错误返回空列表并记录 debug 日志。
    """
    try:
        import feedparser  # type: ignore[import-untyped]
    except ImportError:
        logger.debug("[news] feedparser 未安装,跳过 RSS 源 %s", source_name)
        return []

    try:
        resp = await client.get(rss_url, timeout=_HTTP_TIMEOUT)
        resp.raise_for_status()
    except Exception as exc:  # noqa: BLE001
        logger.warning("[news] RSS 拉取失败 [%s]: %s", source_name, exc)
        return []

    # feedparser 同步解析(数据量小,阻塞可接受)
    parsed = feedparser.parse(resp.content)
    if not parsed.entries:
        # RSS 端点可能返回 HTML(如旧的 CryptoPanic /news/rss/),feedparser 解析不出条目
        content_type = resp.headers.get("content-type", "")
        if "html" in content_type.lower():
            logger.debug(
                "[news] RSS 源 %s 返回 HTML 而非 XML(可能端点已弃用),跳过",
                source_name,
            )
        else:
            logger.debug("[news] RSS 源 %s 解析为空条目", source_name)
        return []

    articles: list[dict[str, Any]] = []
    for entry in parsed.entries[:_MAX_ARTICLES_PER_BATCH]:
        title = (entry.get("title") or "").strip()
        url = (entry.get("link") or "").strip()
        if not title or not url:
            continue
        body = (entry.get("summary") or entry.get("description") or "").strip()
        author = (entry.get("author") or "")[:128] or None
        published = entry.get("published") or entry.get("updated")
        published_on = _parse_iso(published)
        # 从 RSS <category> 标签提取 tags
        tags_raw = entry.get("tags") or []
        tags = [t.get("term", "").strip() for t in tags_raw if t.get("term")]
        tags = [t for t in tags if t][:8]
        symbols = _extract_symbols(f"{title} {body}")
        articles.append({
            "source": source_name,
            "url": url,
            "title": title[:500],
            "body": body,
            "symbol": symbols[0] if symbols else None,
            "author": author,
            "tags": tags,
            "published_on": published_on,
        })
    return articles


async def _fetch_all_rss(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    """并发拉取所有 RSS 源并聚合结果(单源失败不影响其他)。"""
    tasks = [
        _fetch_one_rss(client, name, url) for name, url in _RSS_FEEDS
    ]
    results = await asyncio.gather(*tasks, return_exceptions=True)
    all_articles: list[dict[str, Any]] = []
    for result in results:
        if isinstance(result, Exception):
            # 不应该发生(_fetch_one_rss 内部已捕获),但保险起见
            logger.warning("[news] RSS 聚合异常: %s", result)
            continue
        all_articles.extend(result)
    return all_articles


# CoinGecko /news 限流冷却(2026-07-26):
# 公开端点匿名 10-15 RPM,429 触发后冷却 600s 避免每 5min 刷屏。
_CG_NEWS_COOLDOWN_SEC: float = 600.0
_cg_news_cooldown_until: float = 0.0
_cg_news_last_cooldown_log: float = 0.0


async def _fetch_coingecko_news(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    """从 CoinGecko /news 端点拉取新闻(免费 CryptoCompare 替代)。

    - 2026-07 起 /news 端点为 Pro 专属,demo key(CG- 前缀)调用会返回 401;
    - 仅当配置了非 CG- 前缀的 Pro key 时才调用,否则跳过(不报错);
    - 429 触发后进入 _CG_NEWS_COOLDOWN_SEC 冷却期(避免每 5min 刷屏);
    - 返回 JSON 含 title/url/author/updated_at,归一化为标准文章结构。
    """
    global _cg_news_cooldown_until, _cg_news_last_cooldown_log
    now = time.monotonic()
    if now < _cg_news_cooldown_until:
        if now - _cg_news_last_cooldown_log > 300.0:
            _cg_news_last_cooldown_log = now
            logger.debug(
                "[news] CoinGecko /news 冷却期内跳过(剩余 %.0fs)",
                _cg_news_cooldown_until - now,
            )
        return []

    api_key = (settings.coingecko_api_key or "").strip()
    # 2026-07-26 修复:demo key(CG- 前缀)不支持 /news 端点(Pro 专属),
    # 调用会持续 401,直接跳过避免刷屏。仅 Pro key(非 CG- 前缀)才调用。
    if not api_key or api_key.startswith("CG-"):
        return []

    # Pro API key:用 x-cg-pro-api-key header
    headers: dict[str, str] = {
        "accept": "application/json",
        "x-cg-pro-api-key": api_key,
    }
    params = {"per_page": 50, "page": 1}
    try:
        resp = await client.get(
            _COINGECKO_NEWS_URL, params=params, headers=headers, timeout=_HTTP_TIMEOUT
        )
        if resp.status_code == 429:
            _cg_news_cooldown_until = now + _CG_NEWS_COOLDOWN_SEC
            _cg_news_last_cooldown_log = now
            logger.warning(
                "[news] CoinGecko /news 返回 429(限流),进入 %.0fs 冷却期",
                _CG_NEWS_COOLDOWN_SEC,
            )
            return []
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:  # noqa: BLE001
        logger.warning("[news] CoinGecko /news 拉取失败: %s", exc)
        return []

    # CoinGecko /news 返回 {"data": [{"title":"","url":"","author":"","updated_at":"",...}]}
    items = data.get("data") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return []

    articles: list[dict[str, Any]] = []
    for item in items[:_MAX_ARTICLES_PER_BATCH]:
        title = (item.get("title") or "").strip()
        url = (item.get("url") or "").strip()
        if not title or not url:
            continue
        author = (item.get("author") or "")[:128] or None
        # updated_at 是 ISO 8601 字符串
        published_on = _parse_iso(item.get("updated_at"))
        body = (item.get("description") or "").strip()
        # 提取币种标签(CoinGecko /news 嵌套 author / type,无显式币种;从标题+正文提取)
        symbols = _extract_symbols(f"{title} {body}")
        # tags:CoinGecko /news 部分返回 categories 数组
        categories = item.get("categories") or []
        if isinstance(categories, list):
            tags = [str(c).strip() for c in categories if c][:8]
        else:
            tags = []
        articles.append({
            "source": "coingecko",
            "url": url,
            "title": title[:500],
            "body": body,
            "symbol": symbols[0] if symbols else None,
            "author": author,
            "tags": tags,
            "published_on": published_on,
        })
    return articles


async def _fetch_cryptopanic(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    """从 CryptoPanic API v1 拉取新闻(可选,需 CRYPTOPANIC_TOKEN)。

    2026-07-26 重构:
    - 老 RSS 端点 /news/rss/ 已弃用(返回 HTML),feedparser 无法解析;
    - 改用官方 API v1 端点,需 auth_token(免费注册:https://cryptopanic.com/developers/api/);
    - 留空 token 时返回空列表(不影响其他源)。
    """
    token = (settings.cryptopanic_api_token or "").strip()
    if not token:
        logger.debug("[news] CRYPTOPANIC_API_TOKEN 未配置,跳过 CryptoPanic 源")
        return []

    params = {
        "auth_token": token,
        "public": "true",
        "filter": "hot",  # 热门新闻(减少冗余)
    }
    try:
        resp = await client.get(
            _CRYPTOPANIC_API_URL, params=params, timeout=_HTTP_TIMEOUT
        )
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:  # noqa: BLE001
        logger.warning("[news] CryptoPanic API 拉取失败: %s", exc)
        return []

    articles: list[dict[str, Any]] = []
    for item in (data.get("results") or [])[:_MAX_ARTICLES_PER_BATCH]:
        title = (item.get("title") or "").strip()
        url = (item.get("url") or "").strip()
        if not title or not url:
            continue
        # CryptoPanic source 字段是嵌套对象 {title: ..., domain: ...}
        source_obj = item.get("source") or {}
        author = (source_obj.get("title") or source_obj.get("domain") or "")[:128] or None
        published = item.get("published_at")
        published_on = _parse_iso(published)
        # 提取币种标签
        currencies = item.get("currencies") or []
        symbols = [c.get("code", "") for c in currencies if c.get("code")]
        # 也从标题提取
        title_symbols = _extract_symbols(title)
        for sym in title_symbols:
            if sym not in symbols:
                symbols.append(sym)
        body = (item.get("slug") or "").replace("-", " ")
        articles.append({
            "source": "cryptopanic",
            "url": url,
            "title": title[:500],
            "body": body,
            "symbol": symbols[0] if symbols else None,
            "author": author,
            "tags": symbols[:8],
            "published_on": published_on,
        })
    return articles


async def _persist_articles(articles: list[dict[str, Any]]) -> int:
    """批量 upsert 文章到 ``news_articles`` 表,返回新增/更新条数。"""
    if not articles:
        return 0
    async with AsyncSessionLocal() as session:
        try:
            stmt = pg_insert(NewsArticle).values(articles)
            stmt = stmt.on_conflict_do_update(
                constraint="uq_news_source_url",
                set_={
                    "title": stmt.excluded.title,
                    "body": stmt.excluded.body,
                    "symbol": stmt.excluded.symbol,
                    "author": stmt.excluded.author,
                    "tags": stmt.excluded.tags,
                    "published_on": stmt.excluded.published_on,
                    "fetched_at": datetime.now(tz=timezone.utc),
                },
            )
            await session.execute(stmt)
            await session.commit()
            return len(articles)
        except Exception as exc:  # noqa: BLE001
            await session.rollback()
            logger.warning("[news] 批量入库失败: %s", exc)
            return 0


class NewsPoller:
    """新闻全量持久化采集器。

    周期性拉取 CryptoCompare + CryptoPanic 最新新闻,去重 upsert 到 DB。
    单源失败不影响其他;网络异常下轮重试。
    """

    def __init__(
        self,
        poll_interval_sec: float | None = None,
    ) -> None:
        self._poll_interval = poll_interval_sec or _DEFAULT_POLL_INTERVAL_SEC
        self._task: asyncio.Task[None] | None = None
        self._running = False
        self._last_count = 0
        self._last_error: str | None = None
        self._last_run_at: datetime | None = None

    async def start(self) -> None:
        """启动后台采集 task。"""
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._poll_loop(), name="news-poller")
        logger.info(
            "[news] NewsPoller 已启动,poll_interval=%.0fs", self._poll_interval
        )

    async def stop(self) -> None:
        """停止采集 task。"""
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None
        logger.info("[news] NewsPoller 已停止")

    async def _poll_loop(self) -> None:
        """主循环:周期拉取新闻 + 入库。"""
        while self._running:
            try:
                async with httpx.AsyncClient(follow_redirects=True) as client:
                    # 2026-07-26 修复:启用 follow_redirects=True,跟随 CoinDesk RSS 的 308 重定向。
                    # 并发拉取:CryptoCompare + 多源 RSS + CoinGecko /news + CryptoPanic(可选)
                    cc_articles, rss_articles, cg_articles, cp_articles = await asyncio.gather(
                        _fetch_cryptocompare(client),
                        _fetch_all_rss(client),
                        _fetch_coingecko_news(client),
                        _fetch_cryptopanic(client),
                    )
                    all_articles = cc_articles + rss_articles + cg_articles + cp_articles

                inserted = await _persist_articles(all_articles)
                self._last_count = inserted
                self._last_error = None
                self._last_run_at = datetime.now(tz=timezone.utc)
                logger.info(
                    "[news] 采集完成:获取 %d 篇"
                    "(CryptoCompare=%d / RSS=%d / CoinGecko=%d / CryptoPanic=%d),入库 %d 篇",
                    len(all_articles), len(cc_articles), len(rss_articles),
                    len(cg_articles), len(cp_articles), inserted,
                )
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001
                self._last_error = str(exc)
                logger.warning("[news] 采集异常(下轮重试): %s", exc)

            # 等待下一轮(可被 cancel 中断)
            try:
                await asyncio.sleep(self._poll_interval)
            except asyncio.CancelledError:
                break

    def status(self) -> dict[str, Any]:
        """返回采集器运行状态(供管理端健康检查)。"""
        return {
            "running": self._running,
            "poll_interval_sec": self._poll_interval,
            "last_count": self._last_count,
            "last_error": self._last_error,
            "last_run_at": self._last_run_at.isoformat() if self._last_run_at else None,
        }


# 单例(供 main.py 启动 / 管理端读取状态)
_news_poller: NewsPoller | None = None


def get_news_poller() -> NewsPoller:
    """获取 NewsPoller 单例(惰性创建)。"""
    global _news_poller
    if _news_poller is None:
        _news_poller = NewsPoller()
    return _news_poller


__all__ = ["NewsPoller", "get_news_poller"]
