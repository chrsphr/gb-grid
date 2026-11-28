"""Compare bmu_dispatch_od() SQL against a FRESH pandas bmu_dispatch run (ground
truth = what we're replacing), isolating SQL correctness from table staleness."""
from __future__ import annotations
import os
import numpy as np
import pandas as pd
import psycopg
from gb_grid.analytics import bmu_dispatch

conn = psycopg.connect(os.environ["GB_GRID_DATABASE_URL"], autocommit=True)
with conn.cursor() as cur:
    cur.execute("""
        SELECT b.station FROM bmu_dispatch d JOIN bmu b ON b.ngc_bm_unit=d.bmu
        WHERE b.station IS NOT NULL GROUP BY b.station ORDER BY count(*) DESC LIMIT 1
    """)
    station = cur.fetchone()[0]
    cur.execute("SELECT min(ts), max(ts)+interval '5 min' FROM bmu_dispatch")
    lo, hi = cur.fetchone()
    cur.execute("SELECT ngc_bm_unit FROM bmu WHERE station=%s AND ngc_bm_unit IS NOT NULL", (station,))
    units = [r[0] for r in cur.fetchall()]

print(f"station={station} units={len(units)} window={lo}..{hi}")

# Ground truth: pandas, with the same dropna the materializer applies.
pdf = bmu_dispatch(conn, units, lo, hi, freq="5min")
pdf = pdf.dropna(subset=["pn_mw", "boa_level_mw"], how="all")
pdf = pdf.rename(columns={"ngc_bm_unit": "bmu"})[
    ["bmu", "ts", "pn_mw", "boa_level_mw", "mel_mw",
     "so_turnup_mw", "boa_curtailment_mw", "so_curtailment_mw"]]

# SQL function.
with conn.cursor() as cur:
    cur.execute("SELECT * FROM bmu_dispatch_od(%s,%s,%s)", (station, lo, hi))
    cols = [d.name for d in cur.description]
    sdf = pd.DataFrame(cur.fetchall(), columns=cols)

pdf["ts"] = pd.to_datetime(pdf["ts"])
sdf["ts"] = pd.to_datetime(sdf["ts"])
m = pdf.merge(sdf, on=["bmu", "ts"], how="outer", suffixes=("_py", "_sql"), indicator=True)
print("row coverage:", m["_merge"].value_counts().to_dict())

valcols = ["pn_mw", "boa_level_mw", "mel_mw", "so_turnup_mw", "boa_curtailment_mw", "so_curtailment_mw"]
print(f"{'column':<20}{'mismatches':>12}{'max_absdiff':>14}")
for c in valcols:
    a, b = m[f"{c}_py"].to_numpy(float), m[f"{c}_sql"].to_numpy(float)
    both_nan = np.isnan(a) & np.isnan(b)
    diff = np.where(both_nan, 0.0, np.abs(a - b))
    diff = np.where(np.isnan(diff), np.inf, diff)  # NaN-vs-number => mismatch
    mis = int((diff > 1e-6).sum())
    mx = float(np.nanmax(np.where(np.isinf(diff), np.nan, diff))) if mis else 0.0
    print(f"{c:<20}{mis:>12}{mx:>14.4f}")
conn.close()
