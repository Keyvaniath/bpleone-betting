"""Seed the NHL expected-goals store (2026-12-15).

1. Fetch the play-by-play of every game in data/nhl_goalie_games.json (2024-25 onward)
   from api-web.nhle.com and parse the unblocked shot attempts (python/nhl_xg.parse_pbp).
2. Fit the shot-level xG model on the 2024-25 season ONLY (regular season + playoffs),
   so 2025-26 (the desk's fitting season) and 2026-27 (its test season) stay out of it.
3. Write data/nhl_xg_model.json (coefficients + fit/holdout checks) and
   data/nhl_xg_games.json (per-game team xG + goalie xG faced vs goals allowed).
4. Keep two raw play-by-play files as test fixtures (python/tests/fixtures/).

Runs in GitHub Actions (the NHL API is reachable there). Re-run to rebuild from scratch.
Usage: python tools/build_nhl_xg_seed.py [--refit]
"""
import datetime as dt
import json
import math
import os
import sys
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "python"))
import nhl_goalies as ng  # noqa: E402
import nhl_xg as nx  # noqa: E402

FIT_END = "2025-07-01"          # the xG model sees 2024-25 only
FIXTURES = os.path.join(HERE, "..", "python", "tests", "fixtures")


def _ll(p, y):
    p = min(max(p, 1e-9), 1 - 1e-9)
    return -(y * math.log(p) + (1 - y) * math.log(1 - p))


def _auc(scored):
    pos = sorted(p for p, y in scored if y)
    neg = sorted(p for p, y in scored if not y)
    if not pos or not neg:
        return None
    import bisect
    wins = sum(bisect.bisect_left(neg, p) + 0.5 * (bisect.bisect_right(neg, p) - bisect.bisect_left(neg, p))
               for p in pos)
    return wins / (len(pos) * len(neg))


def check(shots, coef):
    rows = [s for s in shots if not s["en"]]
    if not rows:
        return {}
    base = sum(s["goal"] for s in rows) / len(rows)
    sc = [(nx.xg(s, coef), s["goal"]) for s in rows]
    return {"n_attempts": len(rows), "goals": sum(y for _, y in sc), "xg_total": round(sum(p for p, _ in sc), 1),
            "logloss_model": round(sum(_ll(p, y) for p, y in sc) / len(sc), 5),
            "logloss_base_rate": round(sum(_ll(base, y) for _, y in sc) / len(sc), 5),
            "auc": round(_auc(sc) or 0, 4)}


def main():
    games = sorted((ng.load().get("games") or {}).values(), key=lambda g: (g["date"], g["nhl_id"]))
    ids = [str(g["nhl_id"]) for g in games]
    print(f"{len(ids)} games in the goalie store, {games[0]['date']} -> {games[-1]['date']}", flush=True)
    raw_keep = {}

    def one(gid):
        pbp = nx.fetch_pbp(gid) or {}
        if gid in (ids[0], ids[-1]):
            raw_keep[gid] = pbp
        return nx.parse_pbp(pbp)

    parsed = []
    with ThreadPoolExecutor(max_workers=8) as ex:
        for i, g in enumerate(ex.map(one, ids)):
            if g and g["shots"]:
                parsed.append(g)
            if i % 500 == 0:
                print(f"  {i}/{len(ids)} fetched, {len(parsed)} parsed", flush=True)
    os.makedirs(FIXTURES, exist_ok=True)
    for gid, pbp in raw_keep.items():
        with open(os.path.join(FIXTURES, f"nhl_pbp_{gid}.json"), "w", encoding="utf-8") as f:
            json.dump(pbp, f)
    fit_shots = [s for g in parsed if g["date"] < FIT_END for s in g["shots"]]
    hold = [s for g in parsed if FIT_END <= g["date"] < "2026-07-01" for s in g["shots"]]
    cur = [s for g in parsed if g["date"] >= "2026-07-01" for s in g["shots"]]
    print(f"{len(parsed)} games parsed; fit attempts {len(fit_shots)}, 2025-26 {len(hold)}, 2026-27 {len(cur)}", flush=True)
    coef = nx.fit(fit_shots)
    model = {"generated_at": dt.datetime.now().isoformat(timespec="seconds"),
             "fitted_on": f"2024-25 season (games before {FIT_END}), unblocked non-empty-net attempts",
             "feature_names": list(nx.FEATURE_NAMES), "coef": coef,
             "check_fit_2024_25": check(fit_shots, coef), "check_holdout_2025_26": check(hold, coef),
             "check_2026_27": check(cur, coef),
             "flags_seen": {"rebound": sum(s["rebound"] for g in parsed for s in g["shots"]),
                            "rush": sum(s["rush"] for g in parsed for s in g["shots"]),
                            "pp": sum(s["pp"] for g in parsed for s in g["shots"]),
                            "ev5": sum(s["ev5"] for g in parsed for s in g["shots"]),
                            "en": sum(s["en"] for g in parsed for s in g["shots"])}}
    with open(nx.MODEL_PATH, "w", encoding="utf-8") as f:
        json.dump(model, f, indent=1)
    doc = {"games": {str(g["nhl_id"]): nx.summarize(g, coef) for g in parsed}}
    nx.save_games(doc)
    print(json.dumps({k: v for k, v in model.items() if k != "coef"}, indent=1))
    print(dict(zip(nx.FEATURE_NAMES, [round(c, 3) for c in coef])))


if __name__ == "__main__":
    main()
