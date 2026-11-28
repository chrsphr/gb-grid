-- Half-hourly system (imbalance) price, GBP/MWh. Read-only.
SET default_transaction_read_only = on;

\copy (SELECT settlement_date, settlement_period, system_sell_price FROM system_prices ORDER BY settlement_date, settlement_period) TO STDOUT WITH (FORMAT csv, HEADER)
