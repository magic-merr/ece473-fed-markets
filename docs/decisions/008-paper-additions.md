# 008: Hedge capacity and SOFR options comparison for the final paper

Status: proposed
Date / who: 2026-12-10 / Palmer

Decision: Add three analyses that answer Niusha's presentation feedback (capacity from posted order books,
a more detailed SOFR options comparison). All three are additive: they read the frozen inputs (committed
Kalshi candles, decision 007 rule) or new live/public data, and change no existing result file.

1. `src/capacity.py` -> `results/capacity.md`, `results/capacity_daily.csv`, `results/capacity_by_year.csv`.
   Historical capacity proxy: for every 90-day index leg-day from 2023-02-02, futures a dealer can hedge
   with the hedge at most 10% of the leg's open interest, and at most 20% of its trailing 20-day average
   daily volume. One future = 100 x weight contracts per leg; a day's capacity is the minimum over legs.
2. `src/capacity_live.py` -> `results/capacity_live.md`, `.csv`, `_summary.csv`, raw books in
   `raw/books/<stamp>/`. Walks the Kalshi and Polymarket books posted at run time for the current CUT90 and
   HIKE90 hedge. Capacity = largest Q whose one-way cost over the Kalshi mid is at most $3.88 (half of
   `hedge_cost_cut90`). Polymarket near leg = next meeting's decision buckets; far leg = the "Fed decisions"
   path event ending at the far meeting ("Other" excluded). Fees excluded. A snapshot cannot be re-pulled:
   keep `raw/books/20261210_1345/`.
3. `src/mpt_dist.py` -> `results/mpt_dist.md`, `results/mpt_dist.csv`. Kalshi vs Atlanta Fed MPT
   "Prob: cut" / "Prob: hike" by SOFR window. Kalshi side: decision 007 ladder per meeting (monotone,
   bracketing >= 0.97 / <= 0.03, interpolated), meetings joined comonotonically, average SOFR = mean upper
   bound - 0.25 + 20-day SOFR-minus-lower-bound spread. Needs `raw/rates/mpt_histdata.xlsx` and
   `raw/rates/sofr.csv` (pull_rates.py).

Why: grader feedback after the presentation; both items fit in tables and figures, which do not count
toward the 4-page limit.

Alternatives considered: full multi-day order book snapshots (left as further work); SR3 option quotes from
Bloomberg (further work); Polymarket path markets instead of the comonotone assumption (further work).

Files affected: new files only (listed above). After acceptance, add their numbers to
`docs/reports/final/numbers.md` and tag `results-final-2`.

Numbers produced (run of 2026-12-10):
- CUT90 capacity, hedge <= 10% of leg OI, median day: 9.3 futures (IQR 4.6 to 22.9); HIKE90 6.3 (1.8 to 14.1)
- At 20% of 20-day average volume, median day: 0.18 (CUT90), 0.12 (HIKE90) futures per day
- Far leg binds on 65% (CUT90) / 64% (HIKE90) of days
- Posted books 2026-12-10 13:45 ET, capacity in futures: Kalshi 8 / 3, Polymarket 15 / 2, both 27 / 6 (CUT90 / HIKE90)
- MPT next window, 361 days: P(cut) MAE 6.7pp, corr 0.93, Kalshi - MPT +2.8pp; P(hike) MAE 7.3pp, corr 0.93,
  Kalshi - MPT -4.3pp; mean rate Kalshi - MPT -3.4bp
