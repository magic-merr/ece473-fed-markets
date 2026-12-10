"""Hedge capacity from posted order books, live snapshot (decision 008, Niusha's feedback). Palmer.

Historical books are not published on Kalshi or Polymarket, so this reads the books standing at the moment it
runs and walks them. For a dealer selling Q futures today, the static hedge buys
    near leg: 100 x w x Q contracts      far leg: 100 x (1 - w) x Q contracts
at the meetings bracketing today + 90 days, at the current strikes. For each venue (Kalshi, Polymarket, both
books merged) and each Q it reports the cost of the hedge walked through the posted asks, the slippage over
the best ask, and whether posted depth can fill it.

Legs (cut strike U - 0.25, hike strike U, U = upper bound in force today):
  Kalshi      CUT leg = NO on "upper bound above U - 0.25 after m"; HIKE leg = YES on "above U after m".
              Buying YES takes the NO bids at 1 - bid, and buying NO takes the YES bids at 1 - bid.
  Polymarket  near leg = the next meeting's decision buckets (exact once today's range is the reference):
              HIKE = "25 bps increase" + "50+ bps increase", CUT = the two decrease buckets.
              far leg = the "Fed decisions <path>" event: HIKE = paths with a net hike by the far meeting,
              CUT = paths with a net cut. One unit of a multi-bucket leg = one YES of each bucket (they are
              mutually exclusive), so its ask ladder is the sum of the bucket ladders. "Other" is left out.

Run: cd src && python capacity_live.py  ->  raw/books/<stamp>/*.json, results/capacity_live.md, .csv
"""
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(ROOT / "src"))
from config import FOMC_DATES, KALSHI_API, NYFED_API, POLY_CLOB, POLY_GAMMA  # noqa: E402

OUT = ROOT / "results"
Q_GRID = [1, 2, 3, 5, 7, 10, 15, 20, 30, 50, 70, 100, 150, 200, 300, 500, 1000]
COST_LIMIT = 7.76 / 2      # capacity = largest Q whose one-way hedge cost over the Kalshi mid stays within
                           # half the backtest round-trip cost (numbers.md hedge_cost_cut90 = $7.76)
H = 90


def get(url, params=None):
    r = requests.get(url, params=params, timeout=30)
    r.raise_for_status()
    return r.json()


def upper_bound_today(today: dt.date) -> float:
    """Upper bound in force after the most recent decision: NY Fed target range, moved by any decision
    settled on the Kalshi ladder after the NY Fed's latest effective date."""
    j = get(f"{NYFED_API}/rates/unsecured/effr/last/1.json")["refRates"][0]
    ub, eff = float(j["targetRateTo"]), dt.date.fromisoformat(j["effectiveDate"])
    for m in [d for d in FOMC_DATES if eff <= d < today]:
        ev = f"KXFED-{m:%y}{m.strftime('%b').upper()}"
        mk = get(f"{KALSHI_API}/markets", {"event_ticker": ev, "limit": 100})["markets"]
        yes = [float(x["ticker"].split("-T")[1]) for x in mk if x.get("result") == "yes"]
        if yes:
            ub = max(yes) + 0.25
    return round(ub, 4)


def bracket(today: dt.date):
    tgt = today + dt.timedelta(days=H)
    m2 = min(d for d in FOMC_DATES if d > tgt)
    m1 = max(d for d in FOMC_DATES if d <= tgt)
    return m1, m2, (m2 - tgt).days / (m2 - m1).days


# ---------------------------------------------------------------- ask ladders: list of (price, size)
def kalshi_ladder(ticker: str, buy: str, snap: dict) -> list:
    ob = get(f"{KALSHI_API}/markets/{ticker}/orderbook")
    snap[f"kalshi_{ticker}"] = ob
    book = ob.get("orderbook_fp") or ob.get("orderbook") or {}
    other = "no_dollars" if buy == "yes" else "yes_dollars"   # buying YES takes NO bids, and vice versa
    lv = [(round(1 - float(p), 4), float(s)) for p, s in (book.get(other) or [])]
    return sorted(lv)


def poly_ladder(token: str, snap: dict, key: str) -> list:
    b = get(f"{POLY_CLOB}/book", {"token_id": token})
    snap[f"poly_{key}"] = b
    return sorted((float(x["price"]), float(x["size"])) for x in b.get("asks", []))


def sum_ladders(ladders: list) -> list:
    """Ask ladder of one unit of each ladder together (mutually exclusive buckets bought as one leg)."""
    if not ladders or any(not l for l in ladders):
        return []
    cums = [np.cumsum([s for _, s in l]) for l in ladders]
    cuts = sorted(set(np.concatenate(cums)))
    out, prev = [], 0.0
    for c in cuts:
        if c > min(x[-1] for x in cums) + 1e-9:
            break
        mid = (prev + c) / 2
        price = sum(l[int(np.searchsorted(cu, mid))][0] for l, cu in zip(ladders, cums))
        out.append((round(price, 4), c - prev))
        prev = c
    return out


def merge(*ladders) -> list:
    return sorted(x for l in ladders for x in l)


def walk(ladder: list, qty: float):
    """(cost, filled) of buying qty up the ladder."""
    cost, left = 0.0, qty
    for p, s in ladder:
        take = min(s, left)
        cost += take * p
        left -= take
        if left <= 1e-9:
            break
    return cost, qty - max(left, 0.0)


def leg_table(legs: dict, w: float, mids: dict) -> pd.DataFrame:
    rows = []
    for (venue, index), (near, far) in legs.items():
        fair = 100 * (w * mids[index][0] + (1 - w) * mids[index][1])
        depth = {"near": sum(s for _, s in near), "far": sum(s for _, s in far)}
        best = {"near": near[0][0] if near else np.nan, "far": far[0][0] if far else np.nan}
        for q in Q_GRID:
            need = {"near": 100 * w * q, "far": 100 * (1 - w) * q}
            cost = filled = top = 0.0
            ok = True
            for role, lad in (("near", near), ("far", far)):
                c, f = walk(lad, need[role])
                ok &= f >= need[role] - 1e-6
                cost += c
                top += need[role] * best[role]
            rows.append({"venue": venue, "index": index, "Q_futures": q,
                         "near_contracts": need["near"], "far_contracts": need["far"],
                         "fillable": bool(ok), "best_ask_cost_per_future": top / q,
                         "walked_cost_per_future": cost / q if ok else np.nan,
                         "slippage_per_future": (cost - top) / q if ok else np.nan,
                         "fair_value_kalshi_mid": fair,
                         "cost_over_mid_per_future": cost / q - fair if ok else np.nan,
                         "near_depth": depth["near"], "far_depth": depth["far"],
                         "near_best_ask": best["near"], "far_best_ask": best["far"]})
    return pd.DataFrame(rows)


def capacity(tbl: pd.DataFrame) -> pd.DataFrame:
    """Largest Q (searched finely) with slippage under SLIP_LIMIT, per venue and index."""
    rows = []
    for (venue, index), g in tbl.groupby(["venue", "index"]):
        rows.append({"venue": venue, "index": index})
    return pd.DataFrame(rows)


def main():
    now = pd.Timestamp.now("America/New_York")
    today = now.date()
    stamp = now.strftime("%Y%m%d_%H%M")
    ub = upper_bound_today(today)
    m1, m2, w = bracket(today)
    k_cut, k_hike = round(ub - 0.25, 2), round(ub, 2)
    tick = lambda m, k: f"KXFED-{m:%y}{m.strftime('%b').upper()}-T{k:.2f}"
    snap = {}
    def kmid(ticker, buy):
        ob = get(f"{KALSHI_API}/markets/{ticker}")["market"]
        b, a = float(ob["yes_bid_dollars"]), float(ob["yes_ask_dollars"])
        m = (b + a) / 2
        return m if buy == "yes" else 1 - m
    mids = {"CUT90": (kmid(tick(m1, k_cut), "no"), kmid(tick(m2, k_cut), "no")),
            "HIKE90": (kmid(tick(m1, k_hike), "yes"), kmid(tick(m2, k_hike), "yes"))}
    kal = {("Kalshi", "CUT90"): (kalshi_ladder(tick(m1, k_cut), "no", snap), kalshi_ladder(tick(m2, k_cut), "no", snap)),
           ("Kalshi", "HIKE90"): (kalshi_ladder(tick(m1, k_hike), "yes", snap), kalshi_ladder(tick(m2, k_hike), "yes", snap))}

    # Polymarket: next meeting's decision event (near leg) and the path event ending at the far meeting
    evs = get(f"{POLY_GAMMA}/events", {"limit": 200, "closed": "false", "tag_slug": "fed-rates"})
    def find(pred):
        c = [e for e in evs if pred(e)]
        return c[0] if c else None
    near_ev = find(lambda e: e["title"].strip() == f"Fed Decision in {m1:%B}?"
                   and e.get("endDate", "")[:7] in (f"{m1:%Y-%m}",))
    path_ev = find(lambda e: e["title"].startswith("Fed decisions") and e.get("endDate", "")[:10] == f"{m2:%Y-%m-%d}")
    poly = {}
    notes = []
    if near_ev:
        b = {m["groupItemTitle"]: json.loads(m["clobTokenIds"])[0] for m in near_ev["markets"] if not m.get("closed")}
        hike_n = sum_ladders([poly_ladder(b[k], snap, k) for k in b if "increase" in k])
        cut_n = sum_ladders([poly_ladder(b[k], snap, k) for k in b if "decrease" in k])
    else:
        hike_n = cut_n = []
        notes.append(f"No Polymarket '{m1:%B}' decision event found.")
    if path_ev:
        # path titles like Hike-Pause-Hike; first step = the meeting already decided, if resolved
        b = {m["groupItemTitle"]: json.loads(m["clobTokenIds"])[0] for m in path_ev["markets"]
             if not m.get("closed") and m["groupItemTitle"] != "Other"}
        def net(title):
            steps = title.split("-")
            live = steps[-2:]   # the steps for m1 and m2
            return sum({"Hike": 1, "Cut": -1}.get(s, 0) for s in live)
        hike_f = sum_ladders([poly_ladder(b[k], snap, "path_" + k) for k in b if net(k) > 0])
        cut_keys = [k for k in b if net(k) < 0]
        cut_f = sum_ladders([poly_ladder(b[k], snap, "path_" + k) for k in cut_keys])
        notes.append(f"Polymarket far leg from '{path_ev['title']}': HIKE = {[k for k in b if net(k) > 0]}, "
                     f"CUT = {cut_keys}; 'Other' excluded.")
    else:
        hike_f = cut_f = []
        notes.append("No Polymarket path event ending at the far meeting.")
    poly = {("Polymarket", "CUT90"): (cut_n, cut_f), ("Polymarket", "HIKE90"): (hike_n, hike_f)}
    both = {("Both", ix): (merge(kal[("Kalshi", ix)][0], poly[("Polymarket", ix)][0]),
                           merge(kal[("Kalshi", ix)][1], poly[("Polymarket", ix)][1])) for ix in ("CUT90", "HIKE90")}
    legs_all = {**kal, **poly, **both}

    d = ROOT / "raw" / "books" / stamp
    d.mkdir(parents=True, exist_ok=True)
    for k, v in snap.items():
        (d / f"{k}.json").write_text(json.dumps(v))

    tbl = leg_table(legs_all, w, mids)
    # capacity: finest Q (step 1 up to 2,000) with slippage under the limit
    caps = []
    for (venue, ix), (near, far) in legs_all.items():
        fair = 100 * (w * mids[ix][0] + (1 - w) * mids[ix][1])
        qmax_fill = 0
        qcap = 0
        for q in range(1, 2001):
            cn, fn = walk(near, 100 * w * q)
            cf, ff = walk(far, 100 * (1 - w) * q)
            if fn < 100 * w * q - 1e-6 or ff < 100 * (1 - w) * q - 1e-6:
                break
            qmax_fill = q
            if (cn + cf) / q - fair <= COST_LIMIT:
                qcap = q
        caps.append({"venue": venue, "index": ix, "max_Q_fillable": qmax_fill, "max_Q_cost_within_limit": qcap, "fair_value": fair,
                     "cost_over_mid_1_future": walk(near, 100 * w)[0] + walk(far, 100 * (1 - w))[0] - fair,
                     "near_depth_contracts": round(sum(s for _, s in near)),
                     "far_depth_contracts": round(sum(s for _, s in far))})
    caps = pd.DataFrame(caps)
    tbl.insert(0, "snapshot", now.isoformat(timespec="minutes"))
    tbl.to_csv(OUT / "capacity_live.csv", index=False)
    caps.to_csv(OUT / "capacity_live_summary.csv", index=False)
    head = (f"# Hedge capacity from posted order books (live snapshot, decision 008)\n\n"
            f"Snapshot {now:%Y-%m-%d %H:%M} ET. Upper bound in force {ub:.2f}%. Target date "
            f"{today + dt.timedelta(days=H)}; near meeting {m1}, far meeting {m2}, w = {w:.3f}. Kalshi tickers "
            f"{tick(m1, k_cut)}, {tick(m2, k_cut)} (CUT, buy NO), {tick(m1, k_hike)}, {tick(m2, k_hike)} (HIKE, buy YES). "
            f"Kalshi mids: CUT legs {mids['CUT90'][0]:.3f}, {mids['CUT90'][1]:.3f}; HIKE legs {mids['HIKE90'][0]:.3f}, {mids['HIKE90'][1]:.3f}. "
            f"cost_over_mid = walked hedge cost per futures contract minus 100 x (w x near mid + (1 - w) x far mid). "
            f"Capacity = largest Q (step 1, up to 2,000) the posted asks can fill with cost_over_mid at most "
            f"${COST_LIMIT:.2f}, half the backtest's mean round-trip hedge cost. "
            f"Fees excluded. Raw books: raw/books/{stamp}/.\n\n" + "\n".join(f"- {n}" for n in notes) + "\n")
    fmt = lambda x: x.to_markdown(index=False, floatfmt=".2f")
    txt = head + "\n## Capacity\n\n" + fmt(caps) + "\n\n## Cost by size\n\n" + fmt(tbl.drop(columns="snapshot")) + "\n"
    (OUT / "capacity_live.md").write_text(txt)
    print(txt)


if __name__ == "__main__":
    main()
