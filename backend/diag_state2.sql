-- 最近决策日志(看 AI 是否在决策)
SELECT id, trader_id, model, latency_ms, token_usage, timestamp
FROM decision_logs
ORDER BY timestamp DESC
LIMIT 8;
