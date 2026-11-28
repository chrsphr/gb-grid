-- Half-hourly Peterhead CCGT output in MW, summed over its generating units.
-- Elexon B1610 gives MWh per settlement period, so MW = MWh * 2.
-- PEHED-1 (station demand) is excluded on purpose. Read-only.
SET default_transaction_read_only = on;

\copy (SELECT settlement_date, settlement_period, SUM(quantity_mwh) * 2 AS mw FROM b1610 WHERE ngc_bm_unit IN ('PEHE-1', 'PEHE-2') GROUP BY settlement_date, settlement_period ORDER BY settlement_date, settlement_period) TO STDOUT WITH (FORMAT csv, HEADER)
