-- Option 2: analytical coarse rollup directly from PN/BOA/MEL segments (no fine
-- bmu_dispatch needed). Between consecutive knots (segment endpoints + bucket
-- edges) every series is linear, so we pick the winning segment at the interval
-- midpoint (validated v3 logic), evaluate it at both ends, and trapezoid-integrate.
-- avg = integral / covered-duration (handles partial edge buckets).

CREATE OR REPLACE FUNCTION _interp(lf double precision, lt double precision,
    tf timestamp, tt timestamp, at_t timestamp) RETURNS double precision
LANGUAGE sql IMMUTABLE AS
$$ SELECT lf + (lt-lf) * (extract(epoch from at_t-tf)/NULLIF(extract(epoch from tt-tf),0)) $$;

CREATE OR REPLACE FUNCTION _cap(v double precision, mel double precision) RETURNS double precision
LANGUAGE sql IMMUTABLE AS
$$ SELECT CASE WHEN v IS NULL OR mel IS NULL THEN v ELSE LEAST(v, mel) END $$;

CREATE OR REPLACE FUNCTION dispatch_coarse(
    p_station text, p_from timestamp, p_to timestamp, p_bucket interval
) RETURNS TABLE(
    bucket_ts timestamp, pn_mw double precision, boa_level_mw double precision,
    mel_mw double precision, so_turnup_mw double precision,
    boa_curtailment_mw double precision, so_curtailment_mw double precision
) LANGUAGE sql STABLE AS $fn$
WITH units AS (
    SELECT ngc_bm_unit AS unit FROM bmu WHERE station = p_station AND ngc_bm_unit IS NOT NULL
),
edges AS (  -- bucket boundaries strictly inside the window
    SELECT g FROM generate_series(time_bucket(p_bucket, p_from), p_to, p_bucket) g
    WHERE g > p_from AND g < p_to
),
knots AS (  -- distinct sorted times per unit: window ends, bucket edges, segment endpoints
    SELECT DISTINCT u.unit, k.t
    FROM units u CROSS JOIN LATERAL (
        SELECT p_from AS t UNION ALL SELECT p_to UNION ALL SELECT g FROM edges
        UNION ALL SELECT time_from FROM pn WHERE national_grid_bm_unit=u.unit AND time_from>p_from AND time_from<p_to
        UNION ALL SELECT time_to   FROM pn WHERE national_grid_bm_unit=u.unit AND time_to>p_from   AND time_to<p_to
        UNION ALL SELECT time_from FROM mels WHERE national_grid_bm_unit=u.unit AND time_from>p_from AND time_from<p_to
        UNION ALL SELECT time_to   FROM mels WHERE national_grid_bm_unit=u.unit AND time_to>p_from   AND time_to<p_to
        UNION ALL SELECT time_from FROM boalf WHERE (ngc_bm_unit=u.unit OR bm_unit=u.unit OR bm_unit='T_'||u.unit) AND time_from>p_from AND time_from<p_to
        UNION ALL SELECT time_to   FROM boalf WHERE (ngc_bm_unit=u.unit OR bm_unit=u.unit OR bm_unit='T_'||u.unit) AND time_to>p_from   AND time_to<p_to
    ) k WHERE k.t >= p_from AND k.t <= p_to
),
pairs AS (
    SELECT unit, t AS a, lead(t) OVER (PARTITION BY unit ORDER BY t) AS b
    FROM knots
),
ev AS (
    SELECT unit, a, b, a + (b-a)/2 AS m, time_bucket(p_bucket, a)::timestamp AS bk
    FROM pairs WHERE b IS NOT NULL AND b > a
),
seg AS (  -- winning segment per series at the midpoint m
    SELECT ev.*,
        (SELECT _interp(p.level_from,p.level_to,p.time_from,p.time_to,ev.a) FROM pn p
         WHERE p.national_grid_bm_unit=ev.unit AND p.time_from<=ev.m AND ev.m<p.time_to
         ORDER BY p.time_from DESC LIMIT 1) AS pn_a,
        (SELECT _interp(p.level_from,p.level_to,p.time_from,p.time_to,ev.b) FROM pn p
         WHERE p.national_grid_bm_unit=ev.unit AND p.time_from<=ev.m AND ev.m<p.time_to
         ORDER BY p.time_from DESC LIMIT 1) AS pn_b,
        (SELECT _interp(b.level_from,b.level_to,b.time_from,b.time_to,ev.a) FROM boalf b
         WHERE (b.ngc_bm_unit=ev.unit OR b.bm_unit=ev.unit OR b.bm_unit='T_'||ev.unit)
           AND b.time_from<=ev.m AND ev.m<b.time_to
         ORDER BY b.acceptance_time DESC NULLS FIRST, b.time_from DESC LIMIT 1) AS boa_a,
        (SELECT _interp(b.level_from,b.level_to,b.time_from,b.time_to,ev.b) FROM boalf b
         WHERE (b.ngc_bm_unit=ev.unit OR b.bm_unit=ev.unit OR b.bm_unit='T_'||ev.unit)
           AND b.time_from<=ev.m AND ev.m<b.time_to
         ORDER BY b.acceptance_time DESC NULLS FIRST, b.time_from DESC LIMIT 1) AS boa_b,
        (SELECT _interp(b.level_from,b.level_to,b.time_from,b.time_to,ev.a) FROM boalf b
         WHERE (b.ngc_bm_unit=ev.unit OR b.bm_unit=ev.unit OR b.bm_unit='T_'||ev.unit)
           AND b.so_flag AND b.time_from<=ev.m AND ev.m<b.time_to
         ORDER BY b.acceptance_time DESC NULLS FIRST, b.time_from DESC LIMIT 1) AS bso_a,
        (SELECT _interp(b.level_from,b.level_to,b.time_from,b.time_to,ev.b) FROM boalf b
         WHERE (b.ngc_bm_unit=ev.unit OR b.bm_unit=ev.unit OR b.bm_unit='T_'||ev.unit)
           AND b.so_flag AND b.time_from<=ev.m AND ev.m<b.time_to
         ORDER BY b.acceptance_time DESC NULLS FIRST, b.time_from DESC LIMIT 1) AS bso_b,
        (SELECT _interp(m2.level_from,m2.level_to,m2.time_from,m2.time_to,ev.a) FROM mels m2
         WHERE m2.national_grid_bm_unit=ev.unit AND m2.time_from<=ev.m AND ev.m<m2.time_to
         ORDER BY m2.notification_sequence DESC, m2.time_from DESC LIMIT 1) AS mel_a,
        (SELECT _interp(m2.level_from,m2.level_to,m2.time_from,m2.time_to,ev.b) FROM mels m2
         WHERE m2.national_grid_bm_unit=ev.unit AND m2.time_from<=ev.m AND ev.m<m2.time_to
         ORDER BY m2.notification_sequence DESC, m2.time_from DESC LIMIT 1) AS mel_b
    FROM ev
),
endpts AS (  -- capped + derived metrics at each interval end
    SELECT unit, bk, extract(epoch from b-a) AS dt,
        _cap(pn_a,mel_a) AS pn_sa, _cap(pn_b,mel_b) AS pn_sb,
        COALESCE(_cap(boa_a,mel_a), _cap(pn_a,mel_a)) AS bl_a,
        COALESCE(_cap(boa_b,mel_b), _cap(pn_b,mel_b)) AS bl_b,
        _cap(bso_a,mel_a) AS bso_ca, _cap(bso_b,mel_b) AS bso_cb,
        mel_a, mel_b
    FROM seg
),
trap AS (  -- trapezoid area per interval per metric (NULL->0 for energy, matching daily MWh)
    SELECT unit, bk, dt,
        COALESCE((pn_sa+pn_sb)/2,0)*dt AS pn_i,
        COALESCE((bl_a+bl_b)/2,0)*dt   AS boa_i,
        COALESCE((mel_a+mel_b)/2,0)*dt AS mel_i,
        COALESCE((GREATEST(bl_a-pn_sa,0)+GREATEST(bl_b-pn_sb,0))/2,0)*dt AS tu_i,
        COALESCE((GREATEST(pn_sa-bl_a,0)+GREATEST(pn_sb-bl_b,0))/2,0)*dt AS bc_i,
        COALESCE((GREATEST(pn_sa-bso_ca,0)+GREATEST(pn_sb-bso_cb,0))/2,0)*dt AS sc_i
    FROM endpts
),
per_unit AS (
    SELECT unit, bk, NULLIF(sum(dt),0) AS dur,
        sum(pn_i) pn_i, sum(boa_i) boa_i, sum(mel_i) mel_i,
        sum(tu_i) tu_i, sum(bc_i) bc_i, sum(sc_i) sc_i
    FROM trap GROUP BY unit, bk
)
SELECT bk AS bucket_ts,
    sum(pn_i/dur)  AS pn_mw,  sum(boa_i/dur) AS boa_level_mw, sum(mel_i/dur) AS mel_mw,
    sum(tu_i/dur)  AS so_turnup_mw, sum(bc_i/dur) AS boa_curtailment_mw, sum(sc_i/dur) AS so_curtailment_mw
FROM per_unit GROUP BY bk ORDER BY bk;
$fn$;
