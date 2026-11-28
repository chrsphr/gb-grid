-- Validate bmu_dispatch_od() against the materialized bmu_dispatch table for the
-- busiest station over the full data window. nz() maps NULL/NaN -> NULL and rounds
-- so NaN-vs-NULL representation differences don't count as mismatches.
CREATE OR REPLACE FUNCTION nz(x double precision) RETURNS numeric LANGUAGE sql IMMUTABLE AS
$$ SELECT CASE WHEN x IS NULL OR x = 'NaN'::float8 THEN NULL ELSE round(x::numeric, 2) END $$;

WITH busy AS (
  SELECT b.station FROM bmu_dispatch d JOIN bmu b ON b.ngc_bm_unit = d.bmu
  WHERE b.station IS NOT NULL GROUP BY b.station ORDER BY count(*) DESC LIMIT 1
),
win AS (SELECT min(ts) AS lo, max(ts) + interval '5 min' AS hi FROM bmu_dispatch),
f AS (
  SELECT * FROM bmu_dispatch_od((SELECT station FROM busy),
                                (SELECT lo FROM win), (SELECT hi FROM win))
),
t AS (
  SELECT d.bmu, d.ts, d.pn_mw, d.boa_level_mw, d.mel_mw,
         d.so_turnup_mw, d.boa_curtailment_mw, d.so_curtailment_mw
  FROM bmu_dispatch d JOIN bmu b ON b.ngc_bm_unit = d.bmu
  WHERE b.station = (SELECT station FROM busy)
),
j AS (
  SELECT f.bmu fb, t.bmu tb,
         f.pn_mw fpn, t.pn_mw tpn, f.boa_level_mw fboa, t.boa_level_mw tboa,
         f.mel_mw fmel, t.mel_mw tmel, f.so_turnup_mw fst, t.so_turnup_mw tst,
         f.boa_curtailment_mw fbc, t.boa_curtailment_mw tbc,
         f.so_curtailment_mw fsc, t.so_curtailment_mw tsc
  FROM f FULL JOIN t ON f.bmu = t.bmu AND f.ts = t.ts
)
SELECT (SELECT station FROM busy) AS station,
  count(*) FILTER (WHERE fb IS NOT NULL) AS n_func,
  count(*) FILTER (WHERE tb IS NOT NULL) AS n_table,
  count(*) FILTER (WHERE fb IS NULL)     AS only_table,
  count(*) FILTER (WHERE tb IS NULL)     AS only_func,
  count(*) FILTER (WHERE nz(fpn)  IS DISTINCT FROM nz(tpn))  AS pn_miss,
  count(*) FILTER (WHERE nz(fboa) IS DISTINCT FROM nz(tboa)) AS boa_miss,
  count(*) FILTER (WHERE nz(fmel) IS DISTINCT FROM nz(tmel)) AS mel_miss,
  count(*) FILTER (WHERE nz(fst)  IS DISTINCT FROM nz(tst))  AS st_miss,
  count(*) FILTER (WHERE nz(fbc)  IS DISTINCT FROM nz(tbc))  AS bc_miss,
  count(*) FILTER (WHERE nz(fsc)  IS DISTINCT FROM nz(tsc))  AS sc_miss,
  coalesce(max(abs(nz(fpn)-nz(tpn))),0)   AS max_pn_diff,
  coalesce(max(abs(nz(fboa)-nz(tboa))),0) AS max_boa_diff
FROM j;
