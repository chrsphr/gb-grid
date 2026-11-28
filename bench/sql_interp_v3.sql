-- v3: kill the BOALF OR-join blowup. Resolve unit<->BOALF via a UNION of three
-- equality joins (each index-usable), windowed to [p_from,p_to), then range-join
-- to the grid. PN/MEL keep their indexed range-join + DISTINCT ON.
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
    SELECT g AS ts FROM generate_series(
        date_trunc('minute', p_from) - ((extract(minute from p_from)::int % 5) || ' min')::interval,
        p_to, interval '5 min') g
    WHERE g < p_to
),
gu AS (SELECT grid.ts, u.unit FROM grid CROSS JOIN units u),
-- BOALF segments tagged with their station unit via indexable equality joins.
boa_seg AS (
    SELECT u.unit, b.acceptance_time, b.time_from, b.time_to, b.level_from, b.level_to, b.so_flag
    FROM boalf b JOIN units u ON b.ngc_bm_unit = u.unit
    WHERE b.time_to >= p_from AND b.time_from < p_to
  UNION
    SELECT u.unit, b.acceptance_time, b.time_from, b.time_to, b.level_from, b.level_to, b.so_flag
    FROM boalf b JOIN units u ON b.bm_unit = u.unit
    WHERE b.time_to >= p_from AND b.time_from < p_to
  UNION
    SELECT u.unit, b.acceptance_time, b.time_from, b.time_to, b.level_from, b.level_to, b.so_flag
    FROM boalf b JOIN units u ON b.bm_unit = 'T_'||u.unit
    WHERE b.time_to >= p_from AND b.time_from < p_to
),
pn_pick AS (
  SELECT DISTINCT ON (gu.ts, gu.unit) gu.ts, gu.unit,
    p.level_from + (p.level_to-p.level_from)
      * (extract(epoch from gu.ts - p.time_from)/NULLIF(extract(epoch from p.time_to-p.time_from),0)) AS val
  FROM gu JOIN pn p ON p.national_grid_bm_unit = gu.unit
    AND p.time_from <= gu.ts AND gu.ts < p.time_to
  ORDER BY gu.ts, gu.unit, p.time_from DESC
),
boa_pick AS (
  SELECT DISTINCT ON (gu.ts, gu.unit) gu.ts, gu.unit,
    s.level_from + (s.level_to-s.level_from)
      * (extract(epoch from gu.ts - s.time_from)/NULLIF(extract(epoch from s.time_to-s.time_from),0)) AS val
  FROM gu JOIN boa_seg s ON s.unit = gu.unit AND s.time_from <= gu.ts AND gu.ts < s.time_to
  ORDER BY gu.ts, gu.unit, s.acceptance_time DESC NULLS FIRST, s.time_from DESC
),
boaso_pick AS (
  SELECT DISTINCT ON (gu.ts, gu.unit) gu.ts, gu.unit,
    s.level_from + (s.level_to-s.level_from)
      * (extract(epoch from gu.ts - s.time_from)/NULLIF(extract(epoch from s.time_to-s.time_from),0)) AS val
  FROM gu JOIN boa_seg s ON s.unit = gu.unit AND s.so_flag
    AND s.time_from <= gu.ts AND gu.ts < s.time_to
  ORDER BY gu.ts, gu.unit, s.acceptance_time DESC NULLS FIRST, s.time_from DESC
),
mel_pick AS (
  SELECT DISTINCT ON (gu.ts, gu.unit) gu.ts, gu.unit,
    m.level_from + (m.level_to-m.level_from)
      * (extract(epoch from gu.ts - m.time_from)/NULLIF(extract(epoch from m.time_to-m.time_from),0)) AS val
  FROM gu JOIN mels m ON m.national_grid_bm_unit = gu.unit
    AND m.time_from <= gu.ts AND gu.ts < m.time_to
  ORDER BY gu.ts, gu.unit, m.notification_sequence DESC, m.time_from DESC
),
calc AS (
  SELECT gu.ts, gu.unit, pn.val AS pn_raw, boa.val AS boa_all, bso.val AS boa_so, mel.val AS mel_val
  FROM gu
  LEFT JOIN pn_pick    pn  ON pn.ts = gu.ts  AND pn.unit = gu.unit
  LEFT JOIN boa_pick   boa ON boa.ts = gu.ts AND boa.unit = gu.unit
  LEFT JOIN boaso_pick bso ON bso.ts = gu.ts AND bso.unit = gu.unit
  LEFT JOIN mel_pick   mel ON mel.ts = gu.ts AND mel.unit = gu.unit
),
capped AS (
  SELECT ts, unit, mel_val,
    CASE WHEN mel_val IS NULL OR pn_raw  IS NULL THEN pn_raw  ELSE LEAST(pn_raw,  mel_val) END AS pn_s,
    CASE WHEN mel_val IS NULL OR boa_all IS NULL THEN boa_all ELSE LEAST(boa_all, mel_val) END AS boa_c,
    CASE WHEN mel_val IS NULL OR boa_so  IS NULL THEN boa_so  ELSE LEAST(boa_so,  mel_val) END AS boa_so_c
  FROM calc
)
SELECT ts, unit AS bmu, pn_s AS pn_mw, COALESCE(boa_c, pn_s) AS boa_level_mw, mel_val AS mel_mw,
  CASE WHEN (COALESCE(boa_c, pn_s) - pn_s) < 0 THEN 0 ELSE COALESCE(boa_c, pn_s) - pn_s END AS so_turnup_mw,
  CASE WHEN (pn_s - COALESCE(boa_c, pn_s)) < 0 THEN 0 ELSE pn_s - COALESCE(boa_c, pn_s) END AS boa_curtailment_mw,
  COALESCE(CASE WHEN (pn_s - boa_so_c) < 0 THEN 0 ELSE pn_s - boa_so_c END, 0) AS so_curtailment_mw
FROM capped
WHERE pn_s IS NOT NULL OR boa_c IS NOT NULL;
$fn$;
