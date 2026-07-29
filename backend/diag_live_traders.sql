SELECT dl.id, dl.trader_id, t.name, dl.model, dl.latency_ms, dl.timestamp
FROM decision_logs dl JOIN traders t ON t.id = dl.trader_id
WHERE dl.trader_id IN ('ad6ff021-502a-4bd7-abd0-49b0928bad34','73e71cda-f333-4802-9d94-818f4d8d6d84')
ORDER BY dl.timestamp DESC LIMIT 10;
