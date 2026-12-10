"""Hedge capacity of CUT90 / HIKE90 (Niusha's presentation feedback, decision 008). Palmer.

Part 1, historical proxy (committed Kalshi candles, same leg days as leg_liquidity.py):
  For every index day from 2023-02-02 and each leg the 90-day index uses, read that day's traded volume and
  open interest. One futures contract is hedged with 100 x weight contracts of each leg, so
    futures_per_day  = PART_VOL x ADV20 / (100 x weight)   dealer takes at most 20% of the leg's trailing
                                                           20-day average daily volume
    futures_by_oi    = PART_OI  x open interest / (100 x weight)  hedge at most 10% of open interest
  The day's capacity is the minimum over the legs.

Part 2, posted order books (live snapshot): see capacity_live.py.

Run: cd src && python capacity.py  ->  results/capacity.md, results/capacity_daily.csv
"""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(ROOT / "index"))

import build  # noqa: E402
import legs  # noqa: E402

OUT = ROOT / "results"
PART_VOL, PART_OI = 0.20, 0.10


def leg_series() -> dict:
    """(meeting, strike) -> DataFrame indexed by date with volume and open_interest (OI carried forward)."""
    mk = legs.markets()
    out = {}
    for m in mk.itertuples(index=False):
        c = legs._candles(m.market_ticker)
        if c.empty:
            continue
        c = c.assign(date=pd.to_datetime(c["end_period_ts"], unit="s", utc=True)
                     .dt.tz_convert("America/New_York").dt.date)
        g = c.groupby("date").agg(volume=("volume", "sum"), open_interest=("open_interest", "last"))
        key = (m.meeting, round(float(m.strike_eff), 4))
        if key in out:   # FED and KXFED for the same meeting/strike: add volume and OI
            a = out[key].join(g, how="outer", rsuffix="_b").fillna(0)
            g = pd.DataFrame({"volume": a["volume"] + a["volume_b"],
                              "open_interest": a["open_interest"] + a["open_interest_b"]})
        g = g.sort_index()
        idx = pd.date_range(g.index.min(), g.index.max(), freq="D").date
        g = g.reindex(idx)
        g["volume"] = g["volume"].fillna(0.0)
        g["open_interest"] = g["open_interest"].ffill().fillna(0.0)
        g["adv20"] = g["volume"].rolling(20, min_periods=1).mean()   # trailing 20-day average daily volume
        out[key] = g
    return out


def capacity_days() -> pd.DataFrame:
    ls = leg_series()
    rows = []
    for d in pd.date_range(build.SAMPLE_START, legs.data_end(), freq="D").date:
        br = build.bracket(d, 90)
        if br is None:
            continue
        m1, m2, w = br
        u = build.ub_at(d)
        for side, k in (("CUT90", build.cut_strike(u)), ("HIKE90", build.hike_strike(u))):
            if side == "CUT90" and u <= 0.25:
                continue
            for role, m, wt in (("near", m1, w), ("far", m2, 1 - w)):
                if wt <= 0.02:     # a leg with almost no weight never binds
                    continue
                s = ls.get((m, round(k, 4)))
                past = None if s is None else s[s.index <= d]
                if past is None or past.empty:
                    vol, oi, adv = 0.0, 0.0, 0.0
                else:
                    last = past.iloc[-1]
                    vol = float(s["volume"].get(d, 0.0))
                    oi, adv = float(last["open_interest"]), float(last["adv20"])
                need = 100 * wt
                rows.append({"index": side, "date": d, "role": role, "meeting": m, "strike": k, "weight": wt,
                             "days_to_meeting": (m - d).days, "volume": vol, "adv20": adv, "open_interest": oi,
                             "fut_per_day_vol": PART_VOL * adv / need, "fut_by_oi": PART_OI * oi / need})
    return pd.DataFrame(rows)


def summarize(cd: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    by_leg = (cd.groupby(["index", "role"])
                .agg(leg_days=("date", "size"), median_days_to_meeting=("days_to_meeting", "median"),
                     median_weight=("weight", "median"), share_traded=("volume", lambda v: (v > 0).mean()),
                     median_volume=("volume", "median"),
                     median_volume_when_traded=("volume", lambda v: v[v > 0].median()),
                     median_adv20=("adv20", "median"),
                     median_oi=("open_interest", "median"),
                     median_fut_per_day=("fut_per_day_vol", "median"),
                     median_fut_by_oi=("fut_by_oi", "median")).reset_index())
    day = (cd.groupby(["index", "date"])
             .agg(fut_per_day=("fut_per_day_vol", "min"), fut_by_oi=("fut_by_oi", "min"),
                  binding_far=("fut_by_oi", lambda s: cd.loc[s.idxmin(), "role"] == "far"),
                  binding_far_vol=("fut_per_day_vol", lambda s: cd.loc[s.idxmin(), "role"] == "far")).reset_index())
    day["year"] = pd.to_datetime(day["date"]).dt.year
    by_index = (day.groupby("index")
                  .agg(days=("date", "size"), median_fut_per_day=("fut_per_day", "median"),
                       share_days_lt1_by_vol=("fut_per_day", lambda v: (v < 1).mean()),
                       median_fut_by_oi=("fut_by_oi", "median"),
                       p25_fut_by_oi=("fut_by_oi", lambda v: v.quantile(.25)),
                       p75_fut_by_oi=("fut_by_oi", lambda v: v.quantile(.75)),
                       share_binding_far=("binding_far", "mean"),
                       share_binding_far_vol=("binding_far_vol", "mean")).reset_index())
    by_year = (day.groupby(["index", "year"])
                 .agg(days=("date", "size"), median_fut_by_oi=("fut_by_oi", "median"),
                      median_fut_per_day=("fut_per_day", "median")).reset_index())
    return by_leg, by_index, by_year


def main():
    cd = capacity_days()
    by_leg, by_index, by_year = summarize(cd)
    cd.to_csv(OUT / "capacity_daily.csv", index=False)
    by_year.to_csv(OUT / "capacity_by_year.csv", index=False)
    fmt = lambda df: df.to_markdown(index=False, floatfmt=".2f")
    txt = [f"# Hedge capacity, historical proxy (decision 008)\n",
           f"Generated by `src/capacity.py` on {dt.date.today()}. Index days {build.SAMPLE_START} to "
           f"{legs.data_end()}, 90-day horizon, committed Kalshi candles (FED and KXFED summed). One future = "
           f"100 x weight contracts of each leg. Capacity in futures contracts: at {PART_VOL:.0%} of the leg's "
           f"trailing 20-day average daily volume (fut_per_day) and with the hedge at most {PART_OI:.0%} of the leg's open interest "
           f"(fut_by_oi). A day's capacity is the minimum over its legs.\n",
           "## By index\n", fmt(by_index), "\n## By leg\n", fmt(by_leg), "\n## By year\n", fmt(by_year), ""]
    (OUT / "capacity.md").write_text("\n".join(txt))
    print("\n".join(txt))


if __name__ == "__main__":
    main()
