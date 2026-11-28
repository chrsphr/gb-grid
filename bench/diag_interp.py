from __future__ import annotations
import os
import numpy as np, pandas as pd, psycopg
from gb_grid.analytics import bmu_dispatch

conn = psycopg.connect(os.environ["GB_GRID_DATABASE_URL"], autocommit=True)
with conn.cursor() as cur:
    cur.execute("""SELECT b.station FROM bmu_dispatch d JOIN bmu b ON b.ngc_bm_unit=d.bmu
                   WHERE b.station IS NOT NULL GROUP BY b.station ORDER BY count(*) DESC LIMIT 1""")
    station = cur.fetchone()[0]
    cur.execute("SELECT min(ts), max(ts)+interval '5 min' FROM bmu_dispatch")
    lo, hi = cur.fetchone()
    cur.execute("SELECT ngc_bm_unit FROM bmu WHERE station=%s AND ngc_bm_unit IS NOT NULL", (station,))
    units = [r[0] for r in cur.fetchall()]

pdf = bmu_dispatch(conn, units, lo, hi, freq="5min").rename(columns={"ngc_bm_unit": "bmu"})
with conn.cursor() as cur:
    cur.execute("SELECT * FROM bmu_dispatch_od(%s,%s,%s)", (station, lo, hi))
    sdf = pd.DataFrame(cur.fetchall(), columns=[d.name for d in cur.description])
pdf["ts"] = pd.to_datetime(pdf["ts"]); sdf["ts"] = pd.to_datetime(sdf["ts"])
m = pdf.merge(sdf, on=["bmu", "ts"], suffixes=("_py", "_sql"))
m["d"] = (m["boa_level_mw_py"].astype(float) - m["boa_level_mw_sql"].astype(float)).abs()
bad = m[m["d"] > 1e-6].sort_values("d", ascending=False)
print(f"station={station} mismatches={len(bad)}")
for _, r in bad.head(3).iterrows():
    print(f"\n=== bmu={r.bmu} ts={r.ts}  pn={r.pn_mw_py}  boa_py={r.boa_level_mw_py}  boa_sql={r.boa_level_mw_sql} ===")
    with conn.cursor() as cur:
        cur.execute("""
            SELECT acceptance_id, acceptance_time, time_from, time_to, level_from, level_to, so_flag,
                   level_from + (level_to-level_from)*(extract(epoch from %s::timestamp - time_from)
                     / NULLIF(extract(epoch from time_to-time_from),0)) AS interp_at_ts
            FROM boalf
            WHERE (ngc_bm_unit=%s OR bm_unit=%s OR bm_unit='T_'||%s)
              AND time_from <= %s AND %s < time_to
            ORDER BY acceptance_time, time_from
        """, (r.ts, r.bmu, r.bmu, r.bmu, r.ts, r.ts))
        for row in cur.fetchall():
            print("   ", row)
conn.close()
