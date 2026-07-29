SELECT id, name, exchange, is_testnet, status, LENGTH(api_key) AS key_len, tenant_id, created_at FROM exchange_api_keys ORDER BY created_at DESC;
