-- Multi-resolution serving prototype.
-- Two continuous aggregates on the bmu_dispatch hypertable (hourly, daily avg MW),
-- plus a router that serves the dashboard at a fidelity matched to the zoom level.

CREATE MATERIALIZED VIEW IF NOT EXISTS bmu_dispatch_hourly
WITH (timescaledb.continuous) AS
SELECT bmu, time_bucket(interval '1 hour', ts) AS bucket,
  avg(pn_mw) AS pn_mw, avg(boa_level_mw) AS boa_level_mw, avg(mel_mw) AS mel_mw,
  avg(so_turnup_mw) AS so_turnup_mw, avg(boa_curtailment_mw) AS boa_curtailment_mw,
  avg(so_curtailment_mw) AS so_curtailment_mw
FROM bmu_dispatch GROUP BY bmu, time_bucket(interval '1 hour', ts)
WITH NO DATA;

CREATE MATERIALIZED VIEW IF NOT EXISTS bmu_dispatch_daily_mw
WITH (timescaledb.continuous) AS
SELECT bmu, time_bucket(interval '1 day', ts) AS bucket,
  avg(pn_mw) AS pn_mw, avg(boa_level_mw) AS boa_level_mw, avg(mel_mw) AS mel_mw,
  avg(so_turnup_mw) AS so_turnup_mw, avg(boa_curtailment_mw) AS boa_curtailment_mw,
  avg(so_curtailment_mw) AS so_curtailment_mw
FROM bmu_dispatch GROUP BY bmu, time_bucket(interval '1 day', ts)
WITH NO DATA;

CALL refresh_continuous_aggregate('bmu_dispatch_hourly', NULL, NULL);
CALL refresh_continuous_aggregate('bmu_dispatch_daily_mw', NULL, NULL);

-- Router: pick the coarsest tier whose native bucket is <= requested bucket, then
-- (re)bucket to p_bucket and sum across the station's BMUs. Two-level aggregation
-- (avg over time per BMU, then sum across BMUs) keeps re-bucketing correct.
CREATE OR REPLACE FUNCTION dispatch_series(
    p_station text, p_from timestamp, p_to timestamp, p_bucket interval
) RETURNS TABLE(
    bucket_ts timestamp, tier text, pn_mw double precision, boa_level_mw double precision,
    mel_mw double precision, so_turnup_mw double precision,
    boa_curtailment_mw double precision, so_curtailment_mw double precision
) LANGUAGE plpgsql STABLE AS $$
BEGIN
  IF p_bucket >= interval '1 day' THEN
    RETURN QUERY
      SELECT q.bt, 'daily'::text, sum(q.pn), sum(q.boa), sum(q.mel), sum(q.tu), sum(q.bc), sum(q.sc)
      FROM (SELECT time_bucket(p_bucket, d.bucket)::timestamp AS bt, d.bmu,
                   avg(d.pn_mw) pn, avg(d.boa_level_mw) boa, avg(d.mel_mw) mel,
                   avg(d.so_turnup_mw) tu, avg(d.boa_curtailment_mw) bc, avg(d.so_curtailment_mw) sc
            FROM bmu_dispatch_daily_mw d JOIN bmu b ON b.ngc_bm_unit = d.bmu
            WHERE b.station = p_station AND d.bucket >= p_from AND d.bucket < p_to
            GROUP BY 1, d.bmu) q
      GROUP BY q.bt ORDER BY q.bt;
  ELSIF p_bucket >= interval '1 hour' THEN
    RETURN QUERY
      SELECT q.bt, 'hourly'::text, sum(q.pn), sum(q.boa), sum(q.mel), sum(q.tu), sum(q.bc), sum(q.sc)
      FROM (SELECT time_bucket(p_bucket, d.bucket)::timestamp AS bt, d.bmu,
                   avg(d.pn_mw) pn, avg(d.boa_level_mw) boa, avg(d.mel_mw) mel,
                   avg(d.so_turnup_mw) tu, avg(d.boa_curtailment_mw) bc, avg(d.so_curtailment_mw) sc
            FROM bmu_dispatch_hourly d JOIN bmu b ON b.ngc_bm_unit = d.bmu
            WHERE b.station = p_station AND d.bucket >= p_from AND d.bucket < p_to
            GROUP BY 1, d.bmu) q
      GROUP BY q.bt ORDER BY q.bt;
  ELSE
    RETURN QUERY
      SELECT q.bt, 'raw'::text, sum(q.pn), sum(q.boa), sum(q.mel), sum(q.tu), sum(q.bc), sum(q.sc)
      FROM (SELECT time_bucket(GREATEST(p_bucket, interval '5 min'), d.ts)::timestamp AS bt, d.bmu,
                   avg(d.pn_mw) pn, avg(d.boa_level_mw) boa, avg(d.mel_mw) mel,
                   avg(d.so_turnup_mw) tu, avg(d.boa_curtailment_mw) bc, avg(d.so_curtailment_mw) sc
            FROM bmu_dispatch d JOIN bmu b ON b.ngc_bm_unit = d.bmu
            WHERE b.station = p_station AND d.ts >= p_from AND d.ts < p_to
            GROUP BY 1, d.bmu) q
      GROUP BY q.bt ORDER BY q.bt;
  END IF;
END $$;
