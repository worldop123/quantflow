SELECT id, label, exchange, is_testnet, LENGTH(encrypted_key) AS key_len, tenant_id, user_id, created_at FROM api_keys ORDER BY created_at DESC;
