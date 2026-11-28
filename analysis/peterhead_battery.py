#!/usr/bin/env python3
"""Could a grid-scale battery have replaced Peterhead CCGT's output?

Reads the CSVs written by export_peterhead.sh, simulates a battery that tries to
follow Peterhead's historical output half-hour by half-hour, and writes tables
and charts to analysis/out/.

    .venv/bin/python analysis/peterhead_battery.py             # full run
    .venv/bin/python analysis/peterhead_battery.py --selftest  # model checks only

Model:
  * Target = Peterhead MW per settlement period (0 when it is off).
  * "Running" = target > 5 MW. Running half-hours are served by discharging as
    much as the battery's power and state of charge allow.
  * Idle half-hours are charge-eligible. Scenario A charges at full power in every
    idle half-hour. Scenario B charges only when the system price is in the
    cheapest third (the --charge-quantile threshold). Scenario D (needs
    data/wind_constraint_hh.csv) charges only when the big northern wind farms
    (Moray East/West, Beatrice, Seagreen, Viking) are being constrained off by
    NESO, and never faster than the MW actually turned down in that half-hour.
  * Charging energy is free. Grid imports are reported, not costed.
  * Round-trip efficiency is split evenly between charge and discharge.
  * The battery starts full, which slightly flatters the first episode. The mean
    state of charge at episode start leaves out that first episode.
  * Greedy dispatch: discharge as much as possible when running, charge as much
    as possible when eligible. For energy coverage this is the best policy when
    charging is free.
"""

from __future__ import annotations

import argparse
import math
import re
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from matplotlib.colors import LinearSegmentedColormap  # noqa: E402
from matplotlib.ticker import PercentFormatter  # noqa: E402

DT_H = 0.5  # settlement period length, hours
RUN_MW = 5.0  # Peterhead counts as running above this output
TZ = "Europe/London"
HERE = Path(__file__).resolve().parent

# Presets: POWERxHOURS[@RTE], optionally NAME=... . Coire Glas (SSE pumped hydro,
# Great Glen, not yet at FID): SSE's current spec 1.4 GW / 45 GWh, and the 2020
# consent-era spec 1.3 GW / 30 GWh. Pumped hydro RTE assumed 78% (typical 70-80%);
# pumping rate assumed equal to generating rate.
# Real projects for comparison: Coalburn 1 (500 MW / 1,000 MWh) and Hams Hall
# (350 MW / 1,243 MWh) are GB's largest operating batteries (Nov 2026). Snowy 2.0
# (Australia, pumped hydro, 350 GWh, due late 2029): 2.2 GW and RTE 0.78 assumed.
DEFAULT_SIZES = ("400x2,400x4,800x2,800x4,1200x2,1200x4,1200x8,1200x24,"
                 "Coalburn 1=500x2,Hams Hall=350x3.551429,"
                 "Coire Glas=1400x32.142857@0.78,Coire Glas 2020 spec=1300x23.076923@0.78,"
                 "Snowy 2.0=2200x159.090909@0.78")
PROJECT_STATUS = {
    "Coalburn 1": "operating, GB",
    "Hams Hall": "operating, GB",
    "Coire Glas": "pumped hydro, pre-FID, GB",
    "Coire Glas 2020 spec": "pumped hydro, earlier spec",
    "Snowy 2.0": "pumped hydro, building, Australia",
}
DEFAULT_POWERS = "100,200,400,600,800,1000,1200"
DEFAULT_DURATIONS = "1,2,4,6,8,12,24,48,96,168,336"
DEFAULT_FRONTIER_POWERS = "400,800,1200"
DEFAULT_HIGHLIGHT = "400x2,1200x4,Coire Glas"
LEVELS = [0.25, 0.50, 0.75, 0.90, 0.99]
BUCKETS = [6.0, 24.0, 72.0]  # episode-length edges in hours: <6h, 6-24h, 1-3d, >3d
BUCKET_KEYS = ["lt6h", "6_24h", "1_3d", "gt3d"]
BUCKET_NAMES = ["<6 h", "6-24 h", "1-3 d", ">3 d"]
WIND_FARMS = {"MOWEO": "Moray East", "MOWWO": "Moray West", "BEATO": "Beatrice",
              "SGRWO": "Seagreen", "VKNGW": "Viking"}

# Colours: the reference palette from the dataviz skill, validated with
# scripts/validate_palette.js for the light surface. Categorical slots 1-3 and the
# blue sequential ramp (steps 100-700) are used unchanged.
SURFACE = "#fcfcfb"
INK = "#0b0b0b"
INK2 = "#52514e"
MUTED = "#898781"
GRID = "#e1e0d9"
BASE = "#c3c2b7"
CAT = ["#2a78d6", "#eb6834", "#1baf7a"]
SEQ_HEX = ["#cde2fb", "#9ec5f4", "#6da7ec", "#3987e5", "#256abf", "#184f95", "#0d366b"]
# Named reference stores (Coire Glas) get palette slot 4. Validated all-pairs with
# blue and aqua (CVD dE 9.1); below 3:1 contrast, so it always has a legend entry.
REF_COLOR = "#eda100"


# ---------------------------------------------------------------- data loading


def load_half_hours(data_dir: Path, days: int | None) -> pd.DataFrame:
    hh_path = data_dir / "peterhead_hh.csv"
    px_path = data_dir / "system_prices.csv"
    for p in (hh_path, px_path):
        if not p.exists():
            sys.exit(f"missing {p}: run analysis/export_peterhead.sh first")

    hh = pd.read_csv(hh_path, parse_dates=["settlement_date"])
    px = pd.read_csv(px_path, parse_dates=["settlement_date"])
    if not {"settlement_date", "settlement_period", "mw"} <= set(hh.columns):
        sys.exit(f"{hh_path.name}: unexpected columns {list(hh.columns)}")
    if not {"settlement_date", "settlement_period", "system_sell_price"} <= set(px.columns):
        sys.exit(f"{px_path.name}: unexpected columns {list(px.columns)}")

    df = hh.merge(
        px, on=["settlement_date", "settlement_period"], how="left", validate="one_to_one"
    )
    n_no_price = int(df["system_sell_price"].isna().sum())
    if n_no_price:
        print(f"warning: {n_no_price} half-hours have no system price; not charge-eligible in B")
    df = df.sort_values(["settlement_date", "settlement_period"], ignore_index=True)

    if days:
        cutoff = df["settlement_date"].max() - pd.Timedelta(days=days - 1)
        df = df[df["settlement_date"] >= cutoff].reset_index(drop=True)

    # Absolute time: UK local midnight plus (period - 1) half-hours. Settlement
    # periods are uniform in absolute time, so 46- and 50-period clock-change days
    # come out right.
    midnight = df["settlement_date"].dt.tz_localize(TZ).dt.tz_convert("UTC")
    df["ts"] = midnight + pd.to_timedelta((df["settlement_period"] - 1) * 30, unit="min")
    bad = int((df["ts"].diff().dropna() != pd.Timedelta(minutes=30)).sum())
    if bad:
        sys.exit(f"{bad} gaps or duplicates in the half-hour series; refusing to run")
    return df


def load_wind_turndown(data_dir: Path, ts: pd.Series) -> pd.DataFrame | None:
    """SO turn-down (MW) per wind farm, aligned to the Peterhead half-hours. None if not exported."""
    path = data_dir / "wind_constraint_hh.csv"
    if not path.exists():
        print(f"note: {path.name} not found, skipping scenario D (run export_peterhead.sh)")
        return None
    w = pd.read_csv(path, parse_dates=["ts_utc"])
    if not {"ts_utc", "farm", "so_turndown_mw"} <= set(w.columns):
        sys.exit(f"{path.name}: unexpected columns {list(w.columns)}")
    w["ts"] = w["ts_utc"].dt.tz_localize("UTC")
    wide = w.pivot_table(index="ts", columns="farm", values="so_turndown_mw", aggfunc="sum")
    missing = int((~ts.isin(wide.index)).sum())
    if missing:
        print(f"warning: {missing} half-hours have no wind dispatch data; treated as no turn-down")
    wide = wide.reindex(ts).fillna(0.0).clip(lower=0)
    wide.columns = [WIND_FARMS.get(c, c) for c in wide.columns]
    return wide.reset_index(drop=True)


# ---------------------------------------------------------------- episodes


def find_episodes(run: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Inclusive (start, end) indices of each run of True values."""
    r = np.concatenate(([0], run.astype(np.int8), [0]))
    d = np.diff(r)
    starts = np.flatnonzero(d == 1)
    ends = np.flatnonzero(d == -1) - 1
    return starts, ends


# ---------------------------------------------------------------- simulation


def simulate(target, run, eligible, P, E, rte, starts, ends, record=(), charge_cap=None):
    """Half-hourly battery simulation, vectorised over configurations.

    target     : Peterhead output in MW, length T, >= 0
    run        : bool, Peterhead running
    eligible   : bool, the battery may charge from the grid in this half-hour
    P, E       : arrays (n,), power in MW (charge = discharge), usable energy in MWh
    record     : config indices whose full time series to keep
    charge_cap : optional MW, length T: the most the battery may import in each
                 half-hour (e.g. wind actually turned down); None means only P limits it
    """
    T = len(target)
    P = np.asarray(P, float)
    E = np.asarray(E, float)
    n = len(P)
    eta = np.sqrt(np.broadcast_to(np.asarray(rte, float), (n,)))  # rte: scalar or per config
    soc = E.copy()  # starts full

    delivered = np.zeros(n)
    short_power = np.zeros(n)
    short_energy = np.zeros(n)
    imported = np.zeros(n)
    full_hh = np.zeros(n)

    ep_start_at = np.full(T, -1)
    ep_start_at[starts] = np.arange(len(starts))
    ep_end_at = np.full(T, -1)
    ep_end_at[ends] = np.arange(len(ends))
    ep_delivered = np.zeros((n, len(starts)))
    ep_soc0 = np.zeros((n, len(starts)))
    cur = np.zeros(n)

    rec = np.asarray(record, int)
    rec_net = np.zeros((len(rec), T))  # MW, + discharge, - charge
    rec_soc = np.zeros((len(rec), T))  # MWh

    for t in range(T):
        k = ep_start_at[t]
        if k >= 0:
            cur[:] = 0.0
            ep_soc0[:, k] = soc
        x = target[t]
        if run[t]:
            d = np.minimum(np.minimum(x, P), soc * eta / DT_H)
            soc -= d * DT_H / eta
            cur += d * DT_H
            delivered += d * DT_H
            short_power += np.maximum(x - P, 0.0) * DT_H
            short_energy += (np.minimum(x, P) - d) * DT_H
            full_hh += (x - d) <= 1e-9
            net = d
        elif eligible[t]:
            cap = P if charge_cap is None else np.minimum(P, charge_cap[t])
            g = np.minimum(cap, (E - soc) / (eta * DT_H))
            soc += g * eta * DT_H
            imported += g * DT_H
            net = -g
        else:
            net = 0.0
        np.clip(soc, 0.0, E, out=soc)
        if rec.size:
            rec_net[:, t] = np.broadcast_to(net, (n,))[rec]
            rec_soc[:, t] = soc[rec]
        k = ep_end_at[t]
        if k >= 0:
            ep_delivered[:, k] = cur

    return {
        "delivered": delivered,
        "short_power": short_power,
        "short_energy": short_energy,
        "imported": imported,
        "full_hh": full_hh,
        "ep_delivered": ep_delivered,
        "ep_soc0": ep_soc0,
        "soc_end": soc,
        "rec_net": rec_net,
        "rec_soc": rec_soc,
    }


def summarise(sim, cfg, scenario, target, run, ep_target, ep_hours, years):
    eta = np.sqrt(cfg["rte"].to_numpy(float))
    E = cfg["E_MWh"].to_numpy(float)
    total = target.sum() * DT_H
    n_run = int(run.sum())
    ep_del = sim["ep_delivered"]
    ep_full = ep_del >= ep_target[None, :] * (1 - 1e-9)
    bidx = np.digitize(ep_hours, BUCKETS)

    out = cfg.copy()
    out.insert(0, "scenario", scenario)
    out["coverage_pct"] = 100 * sim["delivered"] / total
    out["power_limited_pct"] = 100 * sim["short_power"] / total
    out["energy_limited_pct"] = 100 * sim["short_energy"] / total
    out["running_hh_met_pct"] = 100 * sim["full_hh"] / n_run
    out["episodes_fully_met_pct"] = 100 * ep_full.mean(axis=1)
    if ep_del.shape[1] > 1:
        soc0 = (sim["ep_soc0"][:, 1:] / E[:, None]).mean(axis=1)
    else:
        soc0 = np.full(len(E), np.nan)
    out["mean_soc_at_episode_start_pct"] = 100 * soc0
    for b, name in enumerate(BUCKET_KEYS):
        m = bidx == b
        if m.any():
            out[f"cov_{name}_pct"] = 100 * ep_del[:, m].sum(axis=1) / ep_target[m].sum()
        else:
            out[f"cov_{name}_pct"] = np.nan
    out["import_TWh"] = sim["imported"] / 1e6
    out["cycles_per_yr"] = sim["delivered"] / eta / E / years
    return out


def build_configs(sizes, powers, durations, fpowers, fmax, rte):
    rows = [("preset", P, D, r if r is not None else rte, lab) for P, D, r, lab in sizes]
    rows += [("grid", P, D, rte, "") for P in powers for D in durations]
    rows += [("frontier", P, D, rte, "") for P in fpowers for D in np.geomspace(0.5, fmax, 60)]
    cfg = pd.DataFrame(rows, columns=["kind", "P_MW", "duration_h", "rte", "label"])
    cfg["E_MWh"] = cfg["P_MW"] * cfg["duration_h"]
    return cfg


def is_named(label: str) -> bool:
    """True for named reference stores (e.g. Coire Glas), False for POWERxHOURS presets."""
    return re.fullmatch(r"[\d.]+x[\d.]+", label) is None


def display(label: str) -> str:
    return label if is_named(label) else f"{label} battery"


def frontier_table(res: pd.DataFrame, fmax: float) -> pd.DataFrame:
    """Battery energy needed to reach each coverage level, per power, by log interpolation."""
    rows = []
    sub = res[res["kind"] == "frontier"]
    for scen in sub["scenario"].unique():
        for P, g in sub[sub["scenario"] == scen].groupby("P_MW"):
            g = g.sort_values("E_MWh")
            E = g["E_MWh"].to_numpy()
            cov = g["coverage_pct"].to_numpy() / 100
            for lvl in LEVELS:
                hit = np.flatnonzero(cov >= lvl)
                note = ""
                if hit.size == 0:
                    need = np.nan
                    note = f"not reached: max {cov.max() * 100:.0f}% at {fmax:g} h"
                elif hit[0] == 0:
                    need = E[0]
                    note = f"at or below {g['duration_h'].iloc[0]:.1f} h"
                else:
                    i = hit[0]
                    f = (lvl - cov[i - 1]) / (cov[i] - cov[i - 1])
                    need = math.exp(math.log(E[i - 1]) + f * (math.log(E[i]) - math.log(E[i - 1])))
                rows.append(
                    {
                        "scenario": scen,
                        "P_MW": P,
                        "coverage_level_pct": lvl * 100,
                        "energy_GWh": need / 1000,
                        "duration_h": need / P,
                        "note": note,
                    }
                )
    return pd.DataFrame(rows)


def find_episodes_table(target, starts, ends, local):
    cs = np.concatenate(([0.0], np.cumsum(target)))
    mwh = (cs[ends + 1] - cs[starts]) * DT_H
    hours = (ends - starts + 1) * DT_H
    peak = np.array([target[s : e + 1].max() for s, e in zip(starts, ends)])
    return pd.DataFrame(
        {
            "start_local": local.iloc[starts].dt.tz_localize(None).to_numpy(),
            "end_local": local.iloc[ends].dt.tz_localize(None).to_numpy(),
            "duration_h": hours,
            "MWh": mwh,
            "mean_MW": mwh / hours,
            "peak_MW": peak,
        }
    )


# ---------------------------------------------------------------- self-test


def selftest() -> int:
    checks = 0

    def ok(cond: bool, msg: str) -> None:
        nonlocal checks
        if not cond:
            raise AssertionError(f"self-test failed: {msg}")
        checks += 1

    # 1. Hand-worked lossless case. Target 10 MW for two half-hours, then off.
    #    Battery 10 MW / 5 MWh, starts full. Expect 5 MWh delivered (50%),
    #    5 MWh energy-limited shortfall, 0 power-limited, 5 MWh imported to refill.
    target = np.array([10.0, 10.0, 0.0, 0.0])
    run = target > RUN_MW
    st, en = find_episodes(run)
    sim = simulate(target, run, ~run, [10.0], [5.0], 1.0, st, en, record=[0])
    ok(np.isclose(sim["delivered"][0], 5.0), "toy: delivered 5 MWh")
    ok(np.isclose(sim["short_energy"][0], 5.0), "toy: energy-limited shortfall 5 MWh")
    ok(np.isclose(sim["short_power"][0], 0.0), "toy: no power-limited shortfall")
    ok(np.isclose(sim["imported"][0], 5.0), "toy: refill imports 5 MWh")
    ok(np.isclose(sim["soc_end"][0], 5.0), "toy: ends full")
    ok(np.isclose(sim["ep_delivered"][0, 0], 5.0), "toy: episode delivered 5 MWh")

    # 1b. Same toy with a 2 MW charge cap (scenario D style). Each idle half-hour
    #     imports 2 MW x 0.5 h = 1 MWh, so the battery ends at 2 MWh, not full.
    sim = simulate(target, run, ~run, [10.0], [5.0], 1.0, st, en, charge_cap=np.full(4, 2.0))
    ok(np.isclose(sim["imported"][0], 2.0), "capped toy: imports limited to 2 MWh")
    ok(np.isclose(sim["soc_end"][0], 2.0), "capped toy: ends at 2 MWh")

    # 2. Random series: energy balance, state-of-charge bounds, B <= A, monotonicity.
    rng = np.random.default_rng(7)
    T = 3000
    tgt = np.where(rng.random(T) < 0.4, rng.uniform(0, 1200, T), 0.0)
    run = tgt > RUN_MW
    elig_a = ~run
    elig_b = ~run & (rng.random(T) < 0.5)
    st, en = find_episodes(run)
    P = np.array([50.0, 200.0, 600.0, 1200.0, 300.0, 300.0, 300.0, 300.0])
    E = np.array([1000.0, 1000.0, 1000.0, 1000.0, 100.0, 500.0, 1000.0, 5000.0])
    rec = np.arange(len(P))
    rte = 0.85
    sa = simulate(tgt, run, elig_a, P, E, rte, st, en, record=rec)
    sb = simulate(tgt, run, elig_b, P, E, rte, st, en, record=rec)
    eta = math.sqrt(rte)

    balance = sa["delivered"] / eta + (sa["soc_end"] - E)
    ok(np.allclose(balance, sa["imported"] * eta, rtol=1e-9, atol=1e-6), "energy balance (A)")
    balance_b = sb["delivered"] / eta + (sb["soc_end"] - E)
    ok(np.allclose(balance_b, sb["imported"] * eta, rtol=1e-9, atol=1e-6), "energy balance (B)")

    ok(np.all(sa["rec_soc"] >= -1e-9) and np.all(sa["rec_soc"] <= E[:, None] + 1e-9), "SoC within [0, E]")
    ok(np.all(sb["delivered"] <= sa["delivered"] + 1e-9), "B never covers more than A")
    sd = simulate(tgt, run, elig_b, P, E, rte, st, en, charge_cap=rng.uniform(0, 300, T))
    balance_d = sd["delivered"] / eta + (sd["soc_end"] - E)
    ok(np.allclose(balance_d, sd["imported"] * eta, rtol=1e-9, atol=1e-6), "energy balance (capped)")
    ok(np.all(sd["delivered"] <= sb["delivered"] + 1e-9), "a charge cap never covers more than no cap")
    cov_p300 = sa["delivered"][4:8]
    ok(np.all(np.diff(cov_p300) >= -1e-9), "coverage non-decreasing in energy at fixed power")
    cov_e1000 = sa["delivered"][[0, 1, 2, 3]]
    ok(np.all(np.diff(cov_e1000) >= -1e-9), "coverage non-decreasing in power at fixed energy")

    # 3. Limits. A lossless battery with power P >= E / DT_H refills in one step and
    #    holds more than any episode, so it covers everything. A tiny one covers almost nothing.
    big = simulate(tgt, run, ~run, [1e7], [1e5], 1.0, st, en)
    ok(np.isclose(big["delivered"][0], tgt[run].sum() * DT_H, rtol=1e-12), "huge lossless battery covers all running output")
    tiny = simulate(tgt, run, ~run, [1.0], [0.01], rte, st, en)
    ok(tiny["delivered"][0] < 1e-3 * tgt[run].sum() * DT_H, "tiny battery covers ~0%")

    print(f"self-test: {checks} checks passed")
    return checks


# ---------------------------------------------------------------- plotting


def style(ax) -> None:
    ax.set_facecolor(SURFACE)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(BASE)
    ax.tick_params(colors=MUTED, labelsize=9, length=0)
    ax.grid(True, axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)


def fmt_dur(h: float) -> str:
    if h < 48 or h % 24:
        return f"{h:g} h"
    return f"{h / 24:g} d"


def plot_heatmap(grid, powers, durations, titles, suptitle, path):
    cmap = LinearSegmentedColormap.from_list("blue_seq", SEQ_HEX)
    scens = list(grid)
    fig, axes = plt.subplots(1, len(scens), figsize=(6.4 * len(scens) + 0.6, 5.6), sharey=True,
                             facecolor=SURFACE, squeeze=False)
    axes = axes[0]
    im = None
    for ax, scen in zip(axes, scens):
        g = grid[scen]
        mat = g.pivot(index="P_MW", columns="duration_h", values="coverage_pct")
        mat = mat.reindex(index=powers, columns=durations).to_numpy() / 100
        ax.set_facecolor(SURFACE)
        im = ax.imshow(mat, cmap=cmap, vmin=0, vmax=1, aspect="auto")
        ax.set_xticks(range(len(durations)), [fmt_dur(d) for d in durations], color=INK2, fontsize=9)
        ax.set_yticks(range(len(powers)), [f"{p:g} MW" for p in powers], color=INK2, fontsize=9)
        ax.set_xticks(np.arange(-0.5, len(durations)), minor=True)
        ax.set_yticks(np.arange(-0.5, len(powers)), minor=True)
        ax.grid(which="minor", color=SURFACE, linewidth=2)
        ax.tick_params(which="both", length=0)
        for s in ax.spines.values():
            s.set_visible(False)
        for i in range(mat.shape[0]):
            for j in range(mat.shape[1]):
                v = mat[i, j]
                r, gg, b, _ = cmap(v)
                ink = "#ffffff" if 0.299 * r + 0.587 * gg + 0.114 * b < 0.5 else INK
                ax.text(j, i, f"{v * 100:.0f}%", ha="center", va="center", fontsize=8.5, color=ink)
        ax.set_title(titles[scen], loc="left", fontsize=11, color=INK)
        ax.set_xlabel("Battery duration (energy / power)", color=INK2, fontsize=9)
    axes[0].set_ylabel("Battery power", color=INK2, fontsize=9)
    cbar = fig.colorbar(im, ax=list(axes), fraction=0.03, pad=0.02)
    cbar.set_label("Share of Peterhead MWh covered", color=INK2, fontsize=9)
    cbar.outline.set_visible(False)
    cbar.ax.set_yticks([0, 0.25, 0.5, 0.75, 1], ["0%", "25%", "50%", "75%", "100%"])
    cbar.ax.tick_params(colors=MUTED, labelsize=8, length=0)
    fig.suptitle(suptitle, x=0.01, ha="left", fontsize=12, color=INK)
    fig.savefig(path, dpi=150, facecolor=SURFACE)
    plt.close(fig)


def plot_frontier(res, powers, marks, titles, path):
    scens = list(marks)
    fig, axes = plt.subplots(1, len(scens), figsize=(6.2 * len(scens) + 0.5, 5.4), sharey=True,
                             facecolor=SURFACE, squeeze=False)
    axes = axes[0]
    sub = res[res["kind"] == "frontier"]
    for ax, scen in zip(axes, scens):
        style(ax)
        for color, P in zip(CAT, powers):
            g = sub[(sub["scenario"] == scen) & (sub["P_MW"] == P)].sort_values("E_MWh")
            x = g["E_MWh"].to_numpy() / 1000
            y = g["coverage_pct"].to_numpy()
            ax.plot(x, y, color=color, lw=2, solid_capstyle="round", label=f"{P:g} MW", zorder=3)
            ax.annotate(
                f"{P:g} MW", (x[-1], y[-1]), xytext=(6, 0), textcoords="offset points",
                va="center", fontsize=9, color=INK,
            )
        for lab, E_mwh, cov in marks[scen]:
            ax.scatter([E_mwh / 1000], [cov], s=40, color=INK, edgecolor=SURFACE, linewidths=2, zorder=5)
            ax.annotate(
                lab, (E_mwh / 1000, cov), xytext=(8, -12), textcoords="offset points",
                fontsize=8.5, color=INK2,
            )
        for lvl in (50, 90):
            ax.axhline(lvl, color=BASE, lw=0.8, zorder=1)
        ax.set_xscale("log")
        ax.set_xlim(0.1, 1000)
        ax.set_ylim(0, 100)
        ax.yaxis.set_major_formatter(PercentFormatter(100))
        ax.set_xlabel("Battery energy, GWh (log scale)", color=INK2, fontsize=9)
        ax.set_title(titles[scen], loc="left", fontsize=10.5, color=INK)
        ax.legend(frameon=False, loc="lower right", fontsize=9)
    axes[0].set_ylabel("Share of Peterhead MWh covered", color=INK2, fontsize=9)
    fig.suptitle("Battery energy needed to cover Peterhead, by power", x=0.01, ha="left", fontsize=12, color=INK)
    fig.tight_layout()
    fig.savefig(path, dpi=150, facecolor=SURFACE)
    plt.close(fig)


def plot_episodes(ep_mwh, highlight, path):
    e = np.sort(ep_mwh) / 1000
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(12, 4.8), facecolor=SURFACE)
    style(a1)
    style(a2)
    edges = np.geomspace(e.min() * 0.9, e.max() * 1.1, 26)
    counts, edges = np.histogram(e, bins=edges)
    a1.bar(edges[:-1], counts, width=np.diff(edges) * 0.8, align="edge", color=CAT[0], zorder=3)
    a2.plot(e, np.cumsum(e) / e.sum() * 100, color=CAT[0], lw=2, drawstyle="steps-post", zorder=3)
    for ax in (a1, a2):
        ax.set_xscale("log")
        ax.set_xlabel("Episode energy, GWh (log scale)", color=INK2, fontsize=9)
    a1.set_ylim(0, counts.max() * 1.15)
    for lab, e_mwh in highlight:
        for ax in (a1, a2):
            ax.axvline(e_mwh / 1000, color=INK2, lw=0.8, zorder=4)
        a1.annotate(lab, (e_mwh / 1000, counts.max() * 1.05), xytext=(3, 0), textcoords="offset points",
                    fontsize=8.5, color=INK2)
    a1.set_title(f"Run episodes by energy (n = {len(e)})", loc="left", fontsize=10.5, color=INK)
    a1.set_ylabel("Episodes", color=INK2, fontsize=9)
    a2.set_title("Share of Peterhead energy in episodes up to each size", loc="left", fontsize=10.5, color=INK)
    a2.set_ylabel("Cumulative share of MWh (%)", color=INK2, fontsize=9)
    a2.set_ylim(0, 100)
    a2.yaxis.set_major_formatter(PercentFormatter(100))
    fig.suptitle("Peterhead runs are long: a battery's energy is a small slice of a typical run",
                 x=0.01, ha="left", fontsize=12, color=INK)
    fig.tight_layout()
    fig.savefig(path, dpi=150, facecolor=SURFACE)
    plt.close(fig)


def plot_example(local, target, sl, names, colors, rec_net, rec_soc, E_list, path):
    x = local[sl]
    fig, (a1, a2) = plt.subplots(2, 1, figsize=(12, 7), sharex=True, facecolor=SURFACE)
    style(a1)
    style(a2)
    a1.plot(x, target[sl], color=MUTED, lw=1.6, label="Peterhead output", zorder=2)
    for j, (color, lab) in enumerate(zip(colors, names)):
        a1.plot(x, np.maximum(rec_net[j, sl], 0), color=color, lw=2, label=display(lab), zorder=3)
        a2.plot(x, rec_soc[j, sl] / E_list[j] * 100, color=color, lw=2, label=display(lab), zorder=3)
    a1.set_ylabel("MW", color=INK2, fontsize=9)
    a1.legend(frameon=False, fontsize=9, loc="upper right")
    a1.set_title("Battery discharge against Peterhead output (scenario A)", loc="left", fontsize=10.5, color=INK)
    a2.set_ylabel("State of charge (%)", color=INK2, fontsize=9)
    a2.set_ylim(0, 100)
    a2.yaxis.set_major_formatter(PercentFormatter(100))
    a2.set_title("State of charge", loc="left", fontsize=10.5, color=INK)
    fig.tight_layout()
    fig.savefig(path, dpi=150, facecolor=SURFACE)
    plt.close(fig)


def plot_wind_overlap(wm: pd.DataFrame, path):
    """Monthly constrained northern wind, split by whether Peterhead was idle or running."""
    fig, ax = plt.subplots(figsize=(12, 4.8), facecolor=SURFACE)
    style(ax)
    x = np.arange(len(wm))
    idle = wm["wind_down_PH_idle_GWh"].to_numpy()
    runn = wm["wind_down_PH_running_GWh"].to_numpy()
    # Stacked columns with a 2px surface gap between the segments.
    ax.bar(x, idle, width=0.7, color=CAT[0], label="Wind turned down, Peterhead idle (scenario D can charge)",
           edgecolor=SURFACE, linewidth=1, zorder=2)
    ax.bar(x, runn, bottom=idle, width=0.7, color=CAT[1], label="Wind turned down, Peterhead running",
           edgecolor=SURFACE, linewidth=1, zorder=2)
    ax.plot(x, wm["peterhead_GWh"], color=INK2, lw=2, label="Peterhead output", zorder=3)
    ax.set_xticks(x, wm.index, rotation=90, fontsize=8, color=MUTED)
    ax.set_ylabel("GWh per month", color=INK2, fontsize=9)
    ax.set_ylim(0, max((idle + runn).max(), wm["peterhead_GWh"].max()) * 1.25)
    ax.legend(frameon=False, fontsize=9, loc="upper left", ncol=2)
    ax.set_title("Constrained wind at Moray East/West, Beatrice, Seagreen and Viking vs Peterhead output",
                 loc="left", fontsize=11, color=INK)
    fig.tight_layout()
    fig.savefig(path, dpi=150, facecolor=SURFACE)
    plt.close(fig)


def plot_projects(presets: pd.DataFrame, titles, path):
    """Coverage by real storage projects (named presets), one panel per charging scenario."""
    named = presets[presets["label"].map(is_named)]
    if named.empty:
        return
    scens = list(titles)
    order = (named[named["scenario"] == scens[0]].sort_values("E_MWh", ascending=False)["label"].tolist())
    first = named[named["scenario"] == scens[0]].set_index("label")
    ylabels = [f"{lab}\n{first.loc[lab, 'P_MW'] / 1000:g} GW / {first.loc[lab, 'E_MWh'] / 1000:.1f} GWh"
               f" · {PROJECT_STATUS.get(lab, '')}" for lab in order]
    fig, axes = plt.subplots(1, len(scens), figsize=(5.2 * len(scens) + 2.2, 0.75 * len(order) + 1.6),
                             sharey=True, facecolor=SURFACE, squeeze=False)
    axes = axes[0]
    y = np.arange(len(order))
    for ax, scen in zip(axes, scens):
        style(ax)
        ax.grid(False)
        ax.grid(True, axis="x", color=GRID, linewidth=0.8)
        vals = named[named["scenario"] == scen].set_index("label").loc[order, "coverage_pct"].to_numpy()
        ax.barh(y, vals, height=0.55, color=SEQ_HEX[5], zorder=2)
        for yi, v in zip(y, vals):
            ax.text(v + 1.5, yi, f"{v:.0f}%", va="center", fontsize=9, color=INK)
        ax.set_xlim(0, 110)
        ax.set_xticks([0, 25, 50, 75, 100])
        ax.xaxis.set_major_formatter(PercentFormatter(100))
        ax.set_title(titles[scen], loc="left", fontsize=10, color=INK)
        ax.set_xlabel("Share of Peterhead MWh covered", color=INK2, fontsize=9)
        ax.spines["bottom"].set_visible(False)
    axes[0].set_yticks(y, ylabels, fontsize=9, color=INK2)
    axes[0].invert_yaxis()
    fig.suptitle("How much of Peterhead's output real storage projects could have covered",
                 x=0.01, ha="left", fontsize=12, color=INK)
    fig.tight_layout()
    fig.savefig(path, dpi=150, facecolor=SURFACE)
    plt.close(fig)


def plot_monthly(monthly, labels, colors, path):
    fig, ax = plt.subplots(figsize=(12, 4.8), facecolor=SURFACE)
    style(ax)
    x = np.arange(len(monthly))
    ax.bar(x, monthly["peterhead_GWh"], width=0.7, color=BASE, label="Peterhead output", zorder=2)
    for color, lab in zip(colors, labels):
        ax.plot(x, monthly[f"{lab}_GWh"], color=color, lw=2, label=f"{display(lab)}, scenario A", zorder=3)
    ax.set_xticks(x, monthly.index, rotation=90, fontsize=8, color=MUTED)
    ax.set_ylabel("GWh per month", color=INK2, fontsize=9)
    ax.set_ylim(0, monthly["peterhead_GWh"].max() * 1.25)  # headroom for the one-row legend
    ax.legend(frameon=False, fontsize=9, loc="upper left", ncol=3)
    ax.set_title("Monthly Peterhead output and what the highlighted batteries covered",
                 loc="left", fontsize=11, color=INK)
    fig.tight_layout()
    fig.savefig(path, dpi=150, facecolor=SURFACE)
    plt.close(fig)


# ---------------------------------------------------------------- main


def parse_sizes(text: str) -> list[tuple[float, float, float | None, str]]:
    """'400x2, Coire Glas=1400x32.14@0.78' -> [(P, hours, rte or None, label), ...]"""
    out = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        name = None
        if "=" in part:
            name, part = (s.strip() for s in part.split("=", 1))
        rte = None
        try:
            if "@" in part:
                part, r = part.split("@", 1)
                rte = float(r)
            p, d = (float(v) for v in part.lower().split("x"))
        except ValueError:
            sys.exit(f"bad size {part!r}: use POWERxHOURS[@RTE], optionally NAME=..., e.g. 400x2")
        out.append((p, d, rte, name or f"{p:g}x{d:g}"))
    return out


def parse_floats(text: str) -> list[float]:
    return [float(x) for x in text.split(",") if x.strip()]


def parse_args(argv):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--data-dir", default=str(HERE / "data"))
    p.add_argument("--out", default=str(HERE / "out"))
    p.add_argument("--sizes", default=DEFAULT_SIZES, help="presets as POWERxHOURS, comma separated")
    p.add_argument("--powers", default=DEFAULT_POWERS, help="MW values for the grid tables")
    p.add_argument("--durations", default=DEFAULT_DURATIONS, help="hours for the grid tables")
    p.add_argument("--frontier-powers", default=DEFAULT_FRONTIER_POWERS, help="MW values for the energy frontier")
    p.add_argument("--frontier-max-h", type=float, default=720.0)
    p.add_argument("--highlight", default=DEFAULT_HIGHLIGHT, help="two presets for the example and monthly charts")
    p.add_argument("--rte", type=float, default=0.85, help="round-trip efficiency")
    p.add_argument("--charge-quantile", type=float, default=0.33, help="scenario B: charge when SSP is in this cheapest share")
    p.add_argument("--wind-threshold", type=float, default=10.0,
                   help="scenario D: MW of northern wind SO turn-down needed to count as constrained")
    p.add_argument("--days", type=int, default=730, help="use the last N days of data")
    p.add_argument("--no-plots", action="store_true")
    p.add_argument("--selftest", action="store_true", help="run model checks and exit")
    args = p.parse_args(argv)
    if not 0 < args.rte <= 1:
        p.error("--rte must be in (0, 1]")
    if not 0 < args.charge_quantile < 1:
        p.error("--charge-quantile must be in (0, 1)")
    return args


def main(argv=None) -> int:
    args = parse_args(argv)
    selftest()
    if args.selftest:
        return 0

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    df = load_half_hours(Path(args.data_dir), args.days)
    local = df["ts"].dt.tz_convert(TZ)
    target = df["mw"].clip(lower=0).to_numpy(float)
    price = df["system_sell_price"].to_numpy(float)
    run = target > RUN_MW
    starts, ends = find_episodes(run)
    years = len(df) * DT_H / (24 * 365.25)
    total_mwh = target.sum() * DT_H

    # Scenario definitions.
    thr = float(np.nanquantile(price, args.charge_quantile))
    elig = {"A": ~run, "B": ~run & (price <= thr)}
    caps: dict[str, np.ndarray | None] = {"A": None, "B": None}
    titles = {
        "A": "A: charge in any idle half-hour (upper bound)",
        "B": f"B: idle and SSP ≤ £{thr:.0f}/MWh (cheapest {args.charge_quantile * 100:.0f}%)",
    }
    wind = load_wind_turndown(Path(args.data_dir), df["ts"])
    if wind is not None:
        wind_td = wind.sum(axis=1).to_numpy(float)
        elig["D"] = ~run & (wind_td > args.wind_threshold)
        caps["D"] = wind_td  # can only absorb what was actually turned down
        titles["D"] = "D: idle, charging only from constrained northern wind"
    scenarios = list(elig)

    # Episode description, from the real output.
    ep_table = find_episodes_table(target, starts, ends, local)
    ep_target = ep_table["MWh"].to_numpy()
    ep_hours = ep_table["duration_h"].to_numpy()
    gaps_h = (starts[1:] - ends[:-1] - 1) * DT_H

    print("\n=== Peterhead CCGT (PEHE-1/2) ===")
    print(f"window: {local.iloc[0]:%Y-%m-%d} to {local.iloc[-1]:%Y-%m-%d}  "
          f"({years * 365.25:.0f} days, {len(df)} half-hours)")
    print(f"output: {total_mwh / 1e6:.2f} TWh, average {total_mwh / (len(df) * DT_H):.0f} MW, "
          f"peak {target.max():.0f} MW")
    low = (target > 0) & ~run
    print(f"output at or below {RUN_MW:g} MW (not attempted, not in episodes): "
          f"{target[low].sum() * DT_H:,.0f} MWh ({target[low].sum() / target.sum() * 100:.4f}%)")
    print(f"running (>{RUN_MW:g} MW): {run.mean() * 100:.1f}% of half-hours, in {len(starts)} episodes")
    print(f"episode length: median {np.median(ep_hours):.1f} h, mean {ep_hours.mean():.1f} h, "
          f"p90 {np.percentile(ep_hours, 90):.0f} h, max {ep_hours.max():.0f} h")
    print(f"episode energy: mean {ep_target.mean() / 1000:.1f} GWh, max {ep_target.max() / 1000:.0f} GWh")
    print(f"gaps between episodes: median {np.median(gaps_h):.0f} h, p90 {np.percentile(gaps_h, 90):.0f} h")
    print(f"scenario B: SSP threshold £{thr:.1f}/MWh; eligible idle half-hours "
          f"{elig['B'].sum() / (~run).sum() * 100:.0f}% (of {(~run).sum()} idle)")
    if wind is not None:
        print(f"scenario D: northern wind SO turn-down {wind_td.sum() * DT_H / 1e6:.2f} TWh in total; "
              f"{wind_td[~run].sum() * DT_H / 1e6:.2f} TWh while Peterhead idle, "
              f"{wind_td[run].sum() * DT_H / 1e6:.2f} TWh while running")
        print(f"            idle half-hours with > {args.wind_threshold:g} MW turned down: "
              f"{elig['D'].sum() / (~run).sum() * 100:.0f}% of idle half-hours")
        for farm in wind.columns:
            print(f"            {farm:<11} {wind[farm].sum() * DT_H / 1e3:7,.0f} GWh turned down")

    # Configurations.
    sizes = parse_sizes(args.sizes)
    highlight = [h.strip().lower() for h in args.highlight.split(",") if h.strip()]
    for h in highlight:
        if h not in {lab.lower() for *_, lab in sizes}:
            sizes += parse_sizes(h)
    cfg = build_configs(sizes, parse_floats(args.powers), parse_floats(args.durations),
                        parse_floats(args.frontier_powers), args.frontier_max_h, args.rte)
    rec = np.flatnonzero(cfg["kind"].to_numpy() == "preset")
    P = cfg["P_MW"].to_numpy(float)
    E = cfg["E_MWh"].to_numpy(float)

    rte_cfg = cfg["rte"].to_numpy(float)
    sims = {s: simulate(target, run, elig[s], P, E, rte_cfg, starts, ends, record=rec, charge_cap=caps[s])
            for s in scenarios}
    res = pd.concat(
        [summarise(sims[s], cfg, s, target, run, ep_target, ep_hours, years) for s in scenarios],
        ignore_index=True,
    )
    presets = res[res["kind"] == "preset"].copy()
    grid = {s: res[(res["kind"] == "grid") & (res["scenario"] == s)] for s in scenarios}

    # Tables.
    pd.set_option("display.width", 220)
    pd.set_option("display.max_columns", 30)
    show = ["scenario", "label", "coverage_pct", "power_limited_pct", "energy_limited_pct",
            "episodes_fully_met_pct", "mean_soc_at_episode_start_pct", "import_TWh", "cycles_per_yr"]
    print("\n=== Presets (coverage = share of Peterhead MWh delivered) ===")
    print(presets[show].to_string(index=False, float_format=lambda v: f"{v:.1f}"))

    for s in scenarios:
        g = grid[s].pivot(index="P_MW", columns="duration_h", values="coverage_pct")
        g.columns = [fmt_dur(c) for c in g.columns]
        print(f"\n=== Grid, scenario {s}: coverage % by power (rows) and duration (columns) ===")
        print(g.to_string(float_format=lambda v: f"{v:.0f}"))

    fpowers = parse_floats(args.frontier_powers)
    ft = frontier_table(res, args.frontier_max_h)
    print("\n=== Energy needed for each coverage level (frontier) ===")
    print(ft.to_string(index=False, float_format=lambda v: f"{v:.1f}"))

    # Monthly view, highlighted presets only.
    lab_lower = cfg["label"].str.lower().to_numpy()
    hl_rows = [int(np.flatnonzero(lab_lower == h)[0]) for h in highlight]
    hl_labels = [cfg["label"].iloc[i] for i in hl_rows]
    # Colour follows the power rating, as in the frontier chart, so a 1200 MW battery is the
    # same colour in every chart. Named reference stores (Coire Glas) get their own colour.
    hl_colors = []
    for j, i in enumerate(hl_rows):
        P_hl = float(cfg["P_MW"].iloc[i])
        if is_named(hl_labels[j]):
            hl_colors.append(REF_COLOR)
        else:
            hl_colors.append(CAT[fpowers.index(P_hl)] if P_hl in fpowers else CAT[j % len(CAT)])
    rec_index = {int(r): j for j, r in enumerate(rec)}
    months = local.dt.tz_localize(None).dt.to_period("M").astype(str)
    mdf = pd.DataFrame({"month": months.to_numpy(), "peterhead_MWh": target * DT_H})
    for i, lab in zip(hl_rows, hl_labels):
        mdf[f"{lab}_MWh"] = np.maximum(sims["A"]["rec_net"][rec_index[i]], 0) * DT_H
    monthly = mdf.groupby("month").sum() / 1000
    monthly.columns = [c.replace("_MWh", "_GWh") for c in monthly.columns]
    print("\n=== Monthly Peterhead output and highlighted battery delivery, scenario A (GWh) ===")
    print(monthly.to_string(float_format=lambda v: f"{v:.0f}"))

    # CSVs.
    presets.to_csv(out / "presets.csv", index=False)
    for s in scenarios:
        grid[s].to_csv(out / f"grid_{s}.csv", index=False)
    wm = None
    if wind is not None:
        wdf = pd.DataFrame({"month": months.to_numpy(), "peterhead_MWh": target * DT_H,
                            "wind_down_PH_idle_MWh": np.where(run, 0.0, wind_td) * DT_H,
                            "wind_down_PH_running_MWh": np.where(run, wind_td, 0.0) * DT_H})
        wm = wdf.groupby("month").sum() / 1000
        wm.columns = [c.replace("_MWh", "_GWh") for c in wm.columns]
        wm.to_csv(out / "wind_overlap_monthly.csv")
    res[res["kind"] == "frontier"].to_csv(out / "frontier.csv", index=False)
    ft.to_csv(out / "frontier_table.csv", index=False)
    ep_table.to_csv(out / "episodes.csv", index=False)
    monthly.to_csv(out / "monthly.csv")

    if not args.no_plots:
        plot_heatmap(grid, parse_floats(args.powers), parse_floats(args.durations), titles,
                     "Battery size needed to cover Peterhead's historical output",
                     out / "coverage_heatmap.png")
        marks = {
            s: [(r["label"], r["E_MWh"], r["coverage_pct"]) for _, r in presets.iterrows()
                if r["scenario"] == s and r["label"].lower() in highlight]
            for s in scenarios
        }
        plot_frontier(res, fpowers, marks, titles, out / "coverage_vs_energy.png")
        plot_episodes(ep_target, [(r["label"], r["E_MWh"]) for _, r in presets.iterrows()
                                  if r["scenario"] == "A" and r["label"].lower() in highlight],
                      out / "episodes.png")
        k = int(np.argmax(ep_hours))
        pad = int(2 * 24 / DT_H)
        sl = slice(max(starts[k] - pad, 0), min(ends[k] + pad, len(df) - 1) + 1)
        E_hl = [float(cfg["E_MWh"].iloc[i]) for i in hl_rows]
        plot_example(local.dt.tz_localize(None).to_numpy(), target, sl, hl_labels, hl_colors,
                     sims["A"]["rec_net"][[rec_index[i] for i in hl_rows]],
                     sims["A"]["rec_soc"][[rec_index[i] for i in hl_rows]], E_hl,
                     out / "example_runs.png")
        plot_monthly(monthly, hl_labels, hl_colors, out / "monthly.png")
        if wm is not None:
            plot_wind_overlap(wm, out / "wind_overlap.png")
        plot_projects(presets, titles, out / "projects.png")

    print(f"\nwrote tables and charts to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
