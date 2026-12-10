"""Do the NFL desk's picks at long prices earn their keep? (2026-12-09)   read-only: python tools/longshot_study.py

Motivation: board desk picks at +200 or longer were 0-8 (-8.00u) live through 12/8, while the same picks' CLV
was about flat. Eight bets prove nothing, so ask the desk's own walk-forward backtest, which covers every
DraftKings-priced NFL game this season: apply the live pick rule (blend at the fitted weight, EV >= MIN_EDGE at
the DK close) and split the simulated bets by the price of the side taken.

Pre-registered read (written before running): if the +200-or-longer bucket loses money in the backtest AND its
realised win rate is below what its prices imply, cap desk picks at DESK_MAX_DOG. If the bucket is profitable or
the sample is under 15 bets, do not cap on this evidence alone.

Caveats printed with the result: the blend weight is fitted in-sample (flatters every bucket equally), the close
is the price used (a live pick is logged earlier), and one season of NFL longshots is a small sample.
"""
import math
import os
import random
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "python"))
os.chdir(os.path.join(ROOT, "python"))
import datetime as dt          # noqa: E402
import game_lines_desk as g    # noqa: E402

BUCKETS = [("+200 or longer", lambda a: a >= 200), ("+100 to +199", lambda a: 100 <= a < 200),
           ("-101 to -199", lambda a: -200 < a < 100), ("-200 or shorter", lambda a: a <= -200)]


def implied(a):
    return 100 / (a + 100) if a > 0 else -a / (-a + 100)


def main(sport="nfl"):
    finals = g.load_finals(sport)
    lines = g._load(os.path.join(g.DATA_DIR, f"dk_lines_{sport}.json")).get("events") or {}
    today = dt.date.today()
    season_start = f"{g._season_key(sport, today.isoformat())}-08-01"
    params = g.fit_params(sport, finals, season_start)
    qm = g.nfl_qb_model(finals, params, season_start)
    bt = g.backtest(sport, finals, lines, params, adj=qm["adj"], keep_rows=True)
    rows, w = bt.get("_rows") or [], bt.get("w_fitted")
    print(f"{sport.upper()}: {len(rows)} DK-priced games this season, blend weight w={w}, pick rule EV >= {g.MIN_EDGE:.0%} at the DK close")
    bets = []
    for r in rows:
        p = g._sig(g._logit(r["p_mkt"]) + w * (g._logit(r["p_elo"]) - g._logit(r["p_mkt"])))
        for side, pp, px in (("home", p, r["ml_home"]), ("away", 1 - p, r["ml_away"])):
            dd = g._dec(px)
            if dd and pp * dd - 1 >= g.MIN_EDGE:
                won = (r["y"] == 1.0) == (side == "home")
                bets.append({"px": float(px), "p_model": pp, "won": won, "units": (dd - 1) if won else -1.0})
    random.seed(7)
    print(f"{'price taken':16} {'bets':>4} {'W-L':>7} {'units':>8} {'ROI':>7}   wins: actual / price implies / model claimed    ROI 90% CI (bootstrap)")
    for name, f in BUCKETS + [("all picks", lambda a: True), ("all but +200+", lambda a: a < 200)]:
        b = [x for x in bets if f(x["px"])]
        if not b:
            print(f"{name:16} {0:4d}")
            continue
        n, w_ = len(b), sum(x["won"] for x in b)
        u = sum(x["units"] for x in b)
        boots = sorted(sum(random.choice(b)["units"] for _ in range(n)) / n * 100 for _ in range(3000))
        print(f"{name:16} {n:4d} {w_:3d}-{n - w_:<3d} {u:+8.2f} {u / n * 100:+6.1f}%   {w_:3d} / {sum(implied(x['px']) for x in b):5.1f} / {sum(x['p_model'] for x in b):5.1f}"
              f"                      [{boots[150]:+.0f}%, {boots[2849]:+.0f}%]")
    print("Caveats: w is fitted in-sample; the bet is at the DK close (a live pick is logged earlier); one season is a small sample.")


if __name__ == "__main__":
    main()
