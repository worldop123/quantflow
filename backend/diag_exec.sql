-- 持仓
SELECT id, trader_id, symbol, side, status, amount, entry_price, realized_pnl, opened_at, closed_at
FROM positions
ORDER BY opened_at DESC NULLS LAST
LIMIT 8;

-- 订单
SELECT id, trader_id, symbol, side, type, status, amount, price, filled, created_at
FROM orders
ORDER BY created_at DESC
LIMIT 8;
