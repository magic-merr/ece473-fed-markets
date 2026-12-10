"""Kalshi ladder vs SOFR options (Atlanta Fed MPT), probability of a cut or hike (decision 008). Palmer.

The MPT reports, for each CME 3-month SOFR reference window and observation date, the probability that the
average SOFR over the window ends below the FOMC target range in force on the observation date ("Prob: cut")
or above it ("Prob: hike"), estimated from SOFR options. We compute the same two numbers from the Kalshi
ladder on the same date and window:

  1. For each meeting m after the observation date t that takes effect before the window ends, the ladder on
     day t gives S_m(K) = P(upper bound after m > K) (decision 007 `final` prices, monotone, strikes must
     bracket the distribution: >= 0.97 at the bottom, <= 0.03 at the top; missing middle strikes
     interpolated). That gives the marginal distribution of the upper bound after each meeting.
  2. The ladder prices each meeting separately, not the path. We join the meetings comonotonically: one
     uniform u picks the u-quantile after every meeting. Rate paths are strongly persistent, so this is
     the natural coupling, and it is the one assumption here.
  3. Daily upper bound over the window = U_t before the first meeting, then the quantile after the latest
     meeting (effective the day after the decision). Average SOFR = mean upper bound - 0.25 + s, where s is
     SOFR minus the lower bound, averaged over the 20 business days before t.
  4. P(cut) = P(average SOFR < lower bound on t); P(hike) = P(average SOFR > upper bound on t).

Run: cd src && python mpt_dist.py  ->  results/mpt_dist.md, results/mpt_dist.csv
"""
from __future__ import annotations

import datetime as dt
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(ROOT / "index"))
import build  # noqa: E402
import legs  # noqa: E402

OUT = ROOT / "results"
RAW = ROOT / "raw" / "rates"
U = (np.arange(4000) + 0.5) / 4000


def load_mpt() -> pd.DataFrame:
    df = pd.read_excel(RAW / "mpt_histdata.xlsx", sheet_name="DATA")
    df["field"] = df["field"].astype(str).str.strip()
    df = df[df["field"].isin(["Prob: cut", "Prob: hike", "Rate: mean"])]
    df = df.pivot_table(index=["date", "reference_start", "target_range"], columns="field", values="value").reset_index()
    rng = df["target_range"].str.extract(r"(\d+)bps\s*-\s*(\d+)bps").astype(float) / 100
    df["lo"], df["hi"] = rng[0], rng[1]
    df["date"] = pd.to_datetime(df["date"]).dt.date
    df["reference_start"] = pd.to_datetime(df["reference_start"]).dt.date
    return df.rename(columns={"Prob: cut": "mpt_cut", "Prob: hike": "mpt_hike", "Rate: mean": "mpt_mean_bps"})


def ladders() -> dict:
    """(date, meeting) -> (strikes ascending, S(K)) on the 25bp grid, or missing if it fails coverage."""
    cd = legs.contract_days("final")
    cd = cd[cd["value"].notna()]
    out = {}
    for (d, m), g in cd.groupby(["date", "meeting"]):
        g = g.groupby("strike")["value"].mean().sort_index()
        if len(g) < 2:
            continue
        grid = np.round(np.arange(g.index.min(), g.index.max() + 1e-9, 0.25), 4)
        s = g.reindex(grid).interpolate().to_numpy()
        s = np.minimum.accumulate(np.clip(s, 0, 1))      # survival must not rise with the strike
        if s[0] < 0.97 or s[-1] > 0.03:
            continue
        out[(d, m)] = (grid, s)
    return out


def quantile(grid, s, u):
    """Upper bound after the meeting at quantile u: smallest grid K with P(upper <= K) = 1 - S(K) >= u."""
    F = 1 - s
    i = np.searchsorted(F, u, side="left")
    return grid[np.minimum(i, len(grid) - 1)]


def sofr_offset() -> pd.Series:
    sofr = pd.read_csv(RAW / "sofr.csv", parse_dates=["date"])
    sofr["date"] = sofr["date"].dt.date
    sofr["lo"] = [build.ub_at(d - dt.timedelta(days=1)) - 0.25 for d in sofr["date"]]
    return sofr.set_index("date")["rate"] - sofr.set_index("date")["lo"]


def main():
    mpt = load_mpt()
    lad = ladders()
    off = sofr_offset()
    end = legs.data_end()
    meets = legs.fomc_dates()
    rows = []
    for r in mpt.itertuples(index=False):
        t, ws = r.date, r.reference_start
        if t > end or ws <= t:
            continue
        if abs(build.ub_at(t) - r.hi) > 1e-6:      # decision day or a range mismatch: skip
            continue
        we = (pd.Timestamp(ws) + pd.DateOffset(months=3)).date()
        ms = [m for m in meets if t < m and m + dt.timedelta(days=1) < we]
        if any((t, m) not in lad for m in ms):
            continue
        prev = off[off.index < t].tail(20)
        if prev.empty:
            continue
        s = float(prev.mean())
        days = pd.date_range(ws, we - dt.timedelta(days=1), freq="D").date
        q = {m: quantile(*lad[(t, m)], U) for m in ms}
        tot = np.zeros_like(U)
        for d in days:
            eff = [m for m in ms if m + dt.timedelta(days=1) <= d]
            tot += q[eff[-1]] if eff else r.hi
        avg_sofr = tot / len(days) - 0.25 + s
        rows.append({"date": t, "reference_start": ws, "lo": r.lo, "hi": r.hi, "meetings_in_path": len(ms),
                     "sofr_minus_lo_bps": 100 * s,
                     "mpt_cut": r.mpt_cut / 100, "kalshi_cut": float((avg_sofr < r.lo - 1e-9).mean()),
                     "mpt_hike": r.mpt_hike / 100, "kalshi_hike": float((avg_sofr > r.hi + 1e-9).mean()),
                     "mpt_mean_bps": r.mpt_mean_bps, "kalshi_mean_bps": 100 * float(avg_sofr.mean())})
    df = pd.DataFrame(rows)
    df["window_rank"] = df.groupby("date")["reference_start"].rank(method="dense").astype(int)
    df["days_ahead_mid"] = [((pd.Timestamp(w) + pd.Timedelta(days=45)).date() - d).days
                            for d, w in zip(df["date"], df["reference_start"])]
    df.to_csv(OUT / "mpt_dist.csv", index=False)

    def stats(g):
        out = {"days": len(g), "dates": g["date"].nunique()}
        for side in ("cut", "hike"):
            dif = g[f"kalshi_{side}"] - g[f"mpt_{side}"]
            out[f"mean_diff_{side}_pp"] = 100 * dif.mean()
            out[f"mae_{side}_pp"] = 100 * dif.abs().mean()
            out[f"corr_{side}"] = g[f"kalshi_{side}"].corr(g[f"mpt_{side}"])
            out[f"share_gt10pp_{side}"] = (dif.abs() > 0.10).mean()
        out["mean_diff_rate_bps"] = (g["kalshi_mean_bps"] - g["mpt_mean_bps"]).mean()
        return pd.Series(out)
    by_rank = df.groupby("window_rank").apply(stats).reset_index()
    allr = stats(df).to_frame().T.assign(window_rank="all")
    tab = pd.concat([by_rank[by_rank["window_rank"] <= 3], allr], ignore_index=True)
    fmt = lambda x: x.to_markdown(index=False, floatfmt=".3f")
    txt = (f"# Kalshi ladder vs SOFR options (Atlanta Fed MPT): P(cut), P(hike) by window (decision 008)\n\n"
           f"Generated by `src/mpt_dist.py` on {dt.date.today()}. Observation dates {df['date'].min()} to "
           f"{df['date'].max()}; Kalshi ladder from the committed candles, rule `final`, comonotone across "
           f"meetings. Window rank 1 = the next 3-month SOFR window that starts after the observation date "
           f"(mid-window about {df.loc[df.window_rank == 1, 'days_ahead_mid'].median():.0f} days ahead, median). "
           f"Differences are Kalshi minus MPT.\n\n" + fmt(tab) + "\n")
    (OUT / "mpt_dist.md").write_text(txt)
    print(txt)


if __name__ == "__main__":
    main()
