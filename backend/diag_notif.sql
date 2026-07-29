-- 通知
SELECT id, tenant_id, channel, level, title, status, created_at
FROM notifications
ORDER BY created_at DESC
LIMIT 10;
