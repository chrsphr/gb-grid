-- Prototype: on-demand SQL port of analytics._interp_segments / bmu_dispatch.
-- Returns the same per-(bmu, ts) series the pandas materializer writes, computed
-- directly from pn/boalf/mels segments. For each grid point the *winning* segment
-- is the one covering it with the greatest order key (PN: time_from; BOA:
-- acceptance_time,time_from; MEL: notification_sequence,time_from), then linear
-- interpolation within that segment. MEL caps PN/BOA. 5-min grid (materializer default).
CREATE OR REPLACE FUNCTION bmu_dispatch_od(
    p_station text, p_from timestamp, p_to timestamp
) RETURNS TABLE(
    ts timestamp, bmu text, pn_mw double precision, boa_level_mw double precision,
    mel_mw double precision, so_turnup_mw double precision,
    boa_curtailment_mw double precision, so_curtailment_mw double precision
) LANGUAGE sql STABLE AS $fn$
WITH units AS (
    SELECT ngc_bm_unit AS unit FROM bmu
    WHERE station = p_station AND ngc_bm_unit IS NOT NULL
),
grid AS (
    SELECT g AS ts
    FROM generate_series(
        date_trunc('minute', p_from) - ((extract(minute from p_from)::int % 5) || ' min')::interval,
        p_to, interval '5 min') g
    WHERE g < p_to
),
calc AS (
  SELECT grid.ts, u.unit,
    (SELECT pn.level_from + (pn.level_to-pn.level_from)
        * (extract(epoch from grid.ts - pn.time_from)
           / NULLIF(extract(epoch from pn.time_to - pn.time_from),0))
     FROM pn WHERE pn.national_grid_bm_unit = u.unit
       AND pn.time_from <= grid.ts AND grid.ts < pn.time_to
     ORDER BY pn.time_from DESC LIMIT 1) AS pn_raw,
    (SELECT b.level_from + (b.level_to-b.level_from)
        * (extract(epoch from grid.ts - b.time_from)
           / NULLIF(extract(epoch from b.time_to - b.time_from),0))
     FROM boalf b
     WHERE (b.ngc_bm_unit = u.unit OR b.bm_unit = u.unit OR b.bm_unit = 'T_'||u.unit)
       AND b.time_from <= grid.ts AND grid.ts < b.time_to
     ORDER BY b.acceptance_time DESC NULLS FIRST, b.time_from DESC LIMIT 1) AS boa_all,
    (SELECT b.level_from + (b.level_to-b.level_from)
        * (extract(epoch from grid.ts - b.time_from)
           / NULLIF(extract(epoch from b.time_to - b.time_from),0))
     FROM boalf b
     WHERE (b.ngc_bm_unit = u.unit OR b.bm_unit = u.unit OR b.bm_unit = 'T_'||u.unit)
       AND b.so_flag AND b.time_from <= grid.ts AND grid.ts < b.time_to
     ORDER BY b.acceptance_time DESC NULLS FIRST, b.time_from DESC LIMIT 1) AS boa_so,
    (SELECT m.level_from + (m.level_to-m.level_from)
        * (extract(epoch from grid.ts - m.time_from)
           / NULLIF(extract(epoch from m.time_to - m.time_from),0))
     FROM mels m WHERE m.national_grid_bm_unit = u.unit
       AND m.time_from <= grid.ts AND grid.ts < m.time_to
     ORDER BY m.notification_sequence DESC, m.time_from DESC LIMIT 1) AS mel_val
  FROM grid CROSS JOIN units u
),
capped AS (
  SELECT ts, unit, mel_val,
    -- LEAST() ignores NULLs, so guard: a NULL value must stay NULL (matches
    -- pandas .clip(upper=mel) which preserves NaN). Only cap when both present.
    CASE WHEN mel_val IS NULL OR pn_raw  IS NULL THEN pn_raw  ELSE LEAST(pn_raw,  mel_val) END AS pn_s,
    CASE WHEN mel_val IS NULL OR boa_all IS NULL THEN boa_all ELSE LEAST(boa_all, mel_val) END AS boa_c,
    CASE WHEN mel_val IS NULL OR boa_so  IS NULL THEN boa_so  ELSE LEAST(boa_so,  mel_val) END AS boa_so_c
  FROM calc
)
SELECT ts, unit AS bmu,
  pn_s AS pn_mw,
  COALESCE(boa_c, pn_s) AS boa_level_mw,
  mel_val AS mel_mw,
  -- clip(lower=0) but preserve NULL when delta is NULL (matches pandas NaN)
  CASE WHEN (COALESCE(boa_c, pn_s) - pn_s) < 0 THEN 0 ELSE COALESCE(boa_c, pn_s) - pn_s END AS so_turnup_mw,
  CASE WHEN (pn_s - COALESCE(boa_c, pn_s)) < 0 THEN 0 ELSE pn_s - COALESCE(boa_c, pn_s) END AS boa_curtailment_mw,
  -- so_curtailment uses fillna(0): NULL -> 0
  COALESCE(CASE WHEN (pn_s - boa_so_c) < 0 THEN 0 ELSE pn_s - boa_so_c END, 0) AS so_curtailment_mw
FROM capped
WHERE pn_s IS NOT NULL OR boa_c IS NOT NULL;
$fn$;
