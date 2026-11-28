-- Half-hourly turn-down of the big northern Scottish wind farms, summed over each
-- farm's BMUs (MW, averaged from the 5-minute bmu_dispatch grid; ts is naive UTC).
--   turndown_mw    max(pn - boa_level, 0), from all acceptances
--   so_turndown_mw turn-down from SO-flagged (constraint/system) acceptances only
-- Farms: Moray East (MOWEO), Moray West (MOWWO), Beatrice (BEATO), Seagreen (SGRWO),
-- Viking/Shetland (VKNGW). Read-only.
SET default_transaction_read_only = on;

\copy (SELECT time_bucket('30 minutes', ts) AS ts_utc, regexp_replace(bmu, '-\d+$', '') AS farm, sum(pn_mw) / 6.0 AS pn_mw, sum(boa_level_mw) / 6.0 AS boa_level_mw, sum(COALESCE(NULLIF(boa_curtailment_mw, 'NaN'), 0)) / 6.0 AS turndown_mw, sum(COALESCE(NULLIF(so_curtailment_mw, 'NaN'), 0)) / 6.0 AS so_turndown_mw FROM bmu_dispatch WHERE bmu ~ '^(MOWEO|MOWWO|BEATO|SGRWO|VKNGW)-\d+$' GROUP BY 1, 2 ORDER BY 1, 2) TO STDOUT WITH (FORMAT csv, HEADER)
