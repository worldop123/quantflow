SELECT u.id, u.tenant_id, u.email, u.role, u.is_active, t.name AS tenant_name
FROM users u JOIN tenants t ON t.id = u.tenant_id
ORDER BY u.created_at;
