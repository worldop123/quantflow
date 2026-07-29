SELECT 'DECISIONS_NEW' AS k, count(*) FROM decision_logs
 WHERE trader_id IN ('ad6ff021-502a-4bd7-abd0-49b0928bad34','73e71cda-f333-4802-9d94-818f4d8d6d84');
SELECT 'POSITIONS_NEW' AS k, count(*) FROM positions
 WHERE trader_id IN ('ad6ff021-502a-4bd7-abd0-49b0928bad34','73e71cda-f333-4802-9d94-818f4d8d6d84');
SELECT 'ORDERS_NEW' AS k, count(*) FROM orders
 WHERE trader_id IN ('ad6ff021-502a-4bd7-abd0-49b0928bad34','73e71cda-f333-4802-9d94-818f4d8d6d84');
SELECT 'NOTIFS_24H' AS k, count(*) FROM notifications WHERE created_at > now() - interval '24 hours';
SELECT 'TRADERS_LIVE' AS k, name, status, exchange, trade_type FROM traders WHERE api_key_id IN ('04c2ae69-94ee-42f6-8118-a12f457c32c2','ce7438cb-586b-4a80-a0d9-95f9b0f26f70','8bcdcc22-75b5-46cd-aba5-274949c11e46');
