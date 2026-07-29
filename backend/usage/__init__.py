"""LLM 用量追踪模块(SC-12)。

非侵入式追踪 ``ai/agents/metrics.py`` 已记录的 prometheus 指标:
- ``recorder``:后台任务定期快照累计指标,计算增量持久化到 ``llm_call_logs`` 表;
- ``aggregator``:聚合 prometheus 实时快照 + DB 历史日志,供 tokens/billing 页查询;
- ``routes``:3 个查询端点(/usage /trend /models)。

不修改 ``ai/agents/model_router.py``(solo 任务保护区),仅读取其已写入的指标。
"""
