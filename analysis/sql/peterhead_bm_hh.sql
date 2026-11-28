-- Half-hourly Peterhead balancing-mechanism view, averaged from the 5-minute
-- bmu_dispatch grid (MW). ts is naive UTC, the start of each 30-minute bucket.
--   pn_mw          final physical notification (the self-scheduled position), capped at MEL
--   boa_level_mw   dispatched level after BOAs (falls back to PN where no BOA is active)
--   turnup_mw      max(boa_level - pn, 0), from all acceptances
--   turndown_mw    max(pn - boa_level, 0), from all acceptances
--   so_turndown_mw turn-down from SO-flagged acceptances only
-- NaN in the derived columns is treated as missing. Read-only.
SET default_transaction_read_only = on;

\copy (SELECT time_bucket('30 minutes', ts) AS ts_utc, count(*) AS n5, avg(pn_mw) AS pn_mw, avg(boa_level_mw) AS boa_level_mw, avg(mel_mw) AS mel_mw, avg(NULLIF(so_turnup_mw, 'NaN')) AS turnup_mw, avg(NULLIF(boa_curtailment_mw, 'NaN')) AS turndown_mw, avg(NULLIF(so_curtailment_mw, 'NaN')) AS so_turndown_mw FROM bmu_dispatch WHERE bmu = 'PEHE-1' GROUP BY 1 ORDER BY 1) TO STDOUT WITH (FORMAT csv, HEADER)
