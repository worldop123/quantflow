SELECT dl.trader_id, t.name, dl.model, dl.latency_ms, dl.timestamp
FROM decision_logs dl JOIN traders t ON t.id = dl.trader_id
ORDER BY dl.timestamp DESC LIMIT 6;
