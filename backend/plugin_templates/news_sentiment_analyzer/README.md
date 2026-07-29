# 新闻情绪分析数据源插件(示例)

> 教学用插件,演示多文件 zip 包插件开发 + httpx 异步访问外部 API + 降级策略。

## 功能

- 通过 httpx 异步拉取新闻列表(可配置外部 API);
- 对每条新闻标题做情绪分析(极简词典,生产建议用 LLM);
- 聚合情绪分 [-1, 1],正数看多,负数看空;
- 缓存机制(TTL 可配,默认 60 秒);
- 外部 API 不可达时降级返回空列表 + 中性情绪分(不抛异常)。

## 文件结构

```
news_sentiment_analyzer/
├── main.py        ← 入口模块(NewsSentimentAnalyzerPlugin + metadata)
├── sentiment.py   ← 情绪分析工具模块(被 main.py 通过 from sentiment import ... 引用)
└── README.md      ← 本文档
```

## 配置参数

| 参数 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| api_url | string | https://mockapi.example.com/v1/news | 新闻 API 地址(留空时用 mock 数据) |
| api_key | string | (空) | API Key(可选) |
| timeout_sec | number | 5.0 | 请求超时 |
| cache_ttl_sec | integer | 60 | 缓存有效期 |

## 调用方式

### 通过插件总线调用

```python
from plugins.manager import get_plugin_manager

mgr = get_plugin_manager()
plugin = mgr.get_plugin("news_sentiment_analyzer_example")
result = await plugin.fetch_data({
    "symbol": "BTC/USDT",
    "limit": 20,
})
# result = {
#     "symbol": "BTC/USDT",
#     "news": [{"title": "...", "url": "...", "published_at": ...}, ...],
#     "sentiment": 0.35,        # [-1, 1]
#     "sentiment_label": "看多",
#     "count": 5,
#     "source": "news_sentiment_analyzer_example",
#     "cached": False,
# }
```

### 通过 REST API 调用

```bash
# 1. 热加载插件(zip 上传)
# 2. 调用 fetch_data(需上层路由转发,或通过 /api/v1/plugins/{name}/invoke)
```

## 学习要点

1. **多文件 zip 包结构**:main.py 是入口(含 metadata),sentiment.py 是辅助模块;
2. **`from sentiment import ...`**:`hot_reload_directory()` 会把解压目录加入 `sys.path`,使相对 import 工作;
3. **`hot_unload()` 自动清理**:辅助模块从 `sys.modules` 移除,`sys.path` 项也移除;
4. **httpx 异步客户端**:`async with httpx.AsyncClient(timeout=...) as client:`,不阻塞事件循环;
5. **降级策略**:外部 API 失败返回空列表 + 默认情绪分,不抛异常(数据源失败不应阻断调用方);
6. **H13 沙箱合规**:无 subprocess/pickle/eval,无 os.system,通过 AST 预检。

## 扩展方向

- 用 Redis 缓存代替内存缓存:`from common.db import get_redis`;
- 接入真实新闻 API:CryptoPanic / CryptoCompare News / NewsAPI.org;
- 用 LLM 替代词典情绪分析:`from ai.agents.model_router import call_llm`;
- 多语言支持:中英文分别用不同情绪词典;
- 时间衰减加权:最近新闻权重更高(`weight = exp(-age_hours / 24)`)。
