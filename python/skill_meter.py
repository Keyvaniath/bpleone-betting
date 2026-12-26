"""
EdgeStat -- "Skill or luck?" meter for the NHL and NBA desks (2026-12-26).

For each desk, and each market family inside it, this asks one plain question:
is the record so far distinguishable from luck?

  * Record W-L (voids and pending counted separately), units at 1u flat, paid at
    the price the ledger grades at (all_picks_tracker._price_american: the real
    book line when known, else the model's own fair price).
  * Luck test: the null is that every pick's price was fair, i.e. the pick wins
    with the probability its own price implies (expected payout 0). Variance
    comes from the price: p0 * (1 - p0) * decimal^2 per pick, p0 = 1 / decimal.
    z = units / sqrt(sum of variances); two-sided p from the normal curve.
  * 90% interval for units: a day-block bootstrap (whole slate days resampled
    with replacement, seeded), because picks on the same night move together.
  * Verdicts survive a Holm multiple-testing correction across every market row
    tested (both desks together): "Looks like skill" / "Looks like a real leak"
    only when the Holm-adjusted p < 0.05. Otherwise "Can't tell yet", with the
    number of extra picks at which the current average edge would reach the bar.
  * Price check: picks with a real sportsbook price vs picks priced only at the
    model's own fair odds. A model-priced pick can show whether the model's
    percentages were right, not whether it beat a sportsbook.
  * Calibration: the model's average predicted chance vs the actual hit rate.

Which picks (2026-12-26, matches the site's own record line, ledger by_sport / Track
record "By sport"): every NHL / NBA pick in the working ledger plus the settled NHL / NBA
picks kept in data/ledger_archive.json (the all-time basis, headline_basis). Voids and
pending are counted but left out of the record; pushes likewise. Units are the ledger's
own payout_units (1u flat), so the totals are the site's, not a re-derivation.

Deterministic (fixed seed, no clock, no network). Input data/all_picks_ledger.json +
data/ledger_archive.json, output data/skill_meter.json, rendered by skill.html +
js/skill_meter.js.
Analysis only: EdgeStat never places bets.

    python python/skill_meter.py [--ledger PATH] [--archive PATH] [--out PATH]
"""
from __future__ import annotations

import argparse
import collections
import json
import math
import os
import random
import re
from typing import Any, Callable, Dict, List, Optional

try:  # one source of truth for the graded price
    from all_picks_tracker import _price_american
except Exception:  # pragma: no cover - fallback keeps the script standalone
    def _price_american(p):
        b = p.get("book_american")
        return b if b is not None else p.get("fair_american")

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, "..", "data")
LEDGER = os.path.join(DATA_DIR, "all_picks_ledger.json")
ARCHIVE = os.path.join(DATA_DIR, "ledger_archive.json")
OUT = os.path.join(DATA_DIR, "skill_meter.json")

SPORTS = ("NHL", "NBA")
SEED = 20261226
N_BOOT = 2000
ALPHA = 0.05
MIN_TEST_N = 20          # market rows with fewer graded picks are shown but not tested
Z_BAR = 2.0              # "can't tell yet" target
MAX_MULT = 20            # beyond 20x today's sample, say so instead of a number

NBA_STATS = {
    "PRA": "Points + rebounds + assists", "PR": "Points + rebounds", "PA": "Points + assists",
    "RA": "Rebounds + assists", "3PM": "3-pointers made", "AST": "Assists", "REB": "Rebounds",
    "PTS": "Points", "BLOCKS": "Blocks", "STEALS": "Steals", "TOV": "Turnovers",
    "FTA": "Free-throw attempts",
}


# ---------------------------------------------------------------- small helpers
def decimal_odds(american) -> Optional[float]:
    try:
        a = float(american)
    except (TypeError, ValueError):
        return None
    if a == 0 or math.isnan(a) or (-100 < a < 100):
        return None
    return 1 + (a / 100 if a > 0 else 100 / -a)


def p_two_sided(z: float) -> float:
    return math.erfc(abs(z) / math.sqrt(2))


def z_for_p(p_two: float) -> float:
    """Inverse of p_two_sided by bisection (no scipy)."""
    lo, hi = 0.0, 40.0
    for _ in range(200):
        mid = (lo + hi) / 2
        if p_two_sided(mid) > p_two:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def holm(pvals: List[float]) -> List[float]:
    m = len(pvals)
    order = sorted(range(m), key=lambda i: (pvals[i], i))
    adj = [0.0] * m
    run = 0.0
    for rank, i in enumerate(order):
        run = max(run, min(1.0, (m - rank) * pvals[i]))
        adj[i] = run
    return adj


def side_of(market: str) -> Optional[str]:
    m = market.upper()
    if "_OVER" in m or m.endswith("_YES"):
        return "over"
    if "_UNDER" in m or m.endswith("_NO"):
        return "under"
    return None


# ---------------------------------------------------------------- market families
def family_nhl(market: str):
    m = market.upper()
    if m.startswith("HITS_OVER_"):
        line = m.rsplit("_", 1)[-1]
        return "nhl_hits_over_" + line, "Hits over " + line
    if m.startswith("BLOCKS"):
        return "nhl_blocks", "Blocked shots over"
    if m.startswith("ANYTIME_GOAL"):
        return "nhl_anytime_goal", "Anytime goal"
    if m.startswith("P3_"):
        return "nhl_p3_total", "3rd-period total"
    if "_PLUS_" in m:
        return "nhl_puck_plus", "Puck line +1.5"
    if "_MINUS_" in m:
        return "nhl_puck_minus", "Puck line -1.5"
    if m.startswith("ML_"):
        return "nhl_moneyline", "Moneyline"
    return "nhl_other", "Other NHL markets"


def family_nba(market: str):
    m = market.upper()
    if m.startswith("ML_"):
        return "nba_moneyline", "Moneyline"
    if m.startswith("TEAM_PTS"):
        return "nba_team_total", "Team totals"
    if m.startswith("HOME_TOTAL"):
        return "nba_alt_home_total", "Alt home totals"
    if m.startswith(("DOUBLE_DOUBLE", "TRIPLE_DOUBLE")):
        return "nba_double_triple", "Double / triple-double"
    stat = m.split("_")[0]
    if stat in NBA_STATS:
        return "nba_prop_" + stat.lower(), "Props: " + NBA_STATS[stat]
    return "nba_other", "Other NBA markets"


FAMILY_FN: Dict[str, Callable[[str], Any]] = {"NHL": family_nhl, "NBA": family_nba}


# ---------------------------------------------------------------- rows
def collect(picks: List[dict], sport: str, archived: Optional[List[dict]] = None) -> Dict[str, Any]:
    """Graded rows plus void / pending / push / unpriced counts, per family.

    `archived` are the settled picks the tracker moved to data/ledger_archive.json;
    like the ledger's by_sport they count as settled (all-time record)."""
    fam_fn = FAMILY_FN[sport]
    rows: List[dict] = []
    extra = collections.defaultdict(lambda: collections.Counter())
    labels: Dict[str, str] = {}
    latest = ""
    first = ""
    first_working = ""
    arch_dates: List[str] = []
    n_arch = 0
    tagged = [(p, False) for p in picks] + [(dict(r, settled=True), True) for r in (archived or [])]
    for p, from_archive in tagged:
        if str(p.get("sport") or "").upper() != sport:
            continue
        key, label = fam_fn(str(p.get("market") or ""))
        labels[key] = label
        if p.get("voided"):
            extra[key]["void"] += 1
            continue
        if not p.get("settled"):
            extra[key]["pending"] += 1
            continue
        res = p.get("result")
        if res == "push":
            extra[key]["push"] += 1
            continue
        if res not in ("won", "lost"):
            extra[key]["other"] += 1
            continue
        price = _price_american(p)
        dec = decimal_odds(price)
        if dec is None:
            extra[key]["unpriced"] += 1
            continue
        pp = p.get("p_predicted", p.get("prob"))
        try:
            pp = float(pp) if pp is not None else None
        except (TypeError, ValueError):
            pp = None
        if pp is not None and not (0 < pp < 1):
            pp = None
        date = str(p.get("date") or "")[:10]
        latest = max(latest, date)
        if date:
            first = min(first, date) if first else date
            if from_archive:
                arch_dates.append(date)
            else:
                first_working = min(first_working, date) if first_working else date
        n_arch += from_archive
        won = res == "won"
        # the ledger's own graded payout (what the site's record line sums); price only if missing
        pay = p.get("payout_units")
        try:
            pay = float(pay) if pay is not None else None
        except (TypeError, ValueError):
            pay = None
        rows.append({"family": key, "date": date, "dec": dec, "won": won,
                     "units": pay if pay is not None else ((dec - 1) if won else -1.0),
                     "book": p.get("book_american") is not None,
                     "side": side_of(str(p.get("market") or "")), "p_pred": pp})
    return {"rows": rows, "extra": extra, "labels": labels, "latest": latest, "first": first or None,
            "first_working": first_working or None, "n_archive": n_arch,
            "archive_from": min(arch_dates) if arch_dates else None,
            "archive_to": max(arch_dates) if arch_dates else None}


def day_block_ci(rows: List[dict], rng: random.Random, n_boot: int = N_BOOT):
    by_day: Dict[str, float] = collections.defaultdict(float)
    for r in rows:
        by_day[r["date"]] += r["units"]
    vals = [by_day[d] for d in sorted(by_day)]
    k = len(vals)
    if k == 0:
        return None, 0
    tots = []
    for _ in range(n_boot):
        tots.append(sum(vals[rng.randrange(k)] for _ in range(k)))
    tots.sort()
    lo = tots[int(0.05 * (n_boot - 1))]
    hi = tots[int(math.ceil(0.95 * (n_boot - 1)))]
    return [round(lo, 1), round(hi, 1)], k


def stats(rows: List[dict], rng: random.Random, extra: Optional[collections.Counter] = None) -> Dict[str, Any]:
    extra = extra or collections.Counter()
    n = len(rows)
    out: Dict[str, Any] = {"n": n, "wins": sum(r["won"] for r in rows), "voids": extra.get("void", 0),
                           "pending": extra.get("pending", 0), "pushes": extra.get("push", 0),
                           "unpriced": extra.get("unpriced", 0)}
    out["losses"] = n - out["wins"]
    if n == 0:
        out.update({"units": 0.0, "tested": False})
        return out
    units = sum(r["units"] for r in rows)
    var = 0.0
    for r in rows:
        p0 = 1 / r["dec"]
        var += p0 * (1 - p0) * r["dec"] ** 2
    sd = math.sqrt(var)
    z = units / sd if sd > 0 else 0.0
    ci, n_days = day_block_ci(rows, rng)
    n_book = sum(r["book"] for r in rows)
    preds = [r["p_pred"] for r in rows if r["p_pred"] is not None]
    sides = collections.Counter(r["side"] for r in rows if r["side"])
    out.update({
        "units": round(units, 2), "roi_pct": round(100 * units / n, 1),
        "hit_pct": round(100 * out["wins"] / n, 1),
        "breakeven_hit_pct": round(100 * sum(1 / r["dec"] for r in rows) / n, 1),
        "sd_units": round(sd, 2), "z": round(z, 2), "p": round(p_two_sided(z), 4),
        "ci90_units": ci, "n_days": n_days,
        "n_book_priced": n_book, "share_book_pct": round(100 * n_book / n, 1),
        "avg_pred_pct": round(100 * sum(preds) / len(preds), 1) if preds else None,
        "n_pred": len(preds),
        "sides": {k: sides[k] for k in ("over", "under") if sides.get(k)},
        "tested": n >= MIN_TEST_N,
    })
    # calibration on the picks that carry a model probability
    if preds:
        hit_with_pred = sum(r["won"] for r in rows if r["p_pred"] is not None) / len(preds)
        out["hit_pct_pred_rows"] = round(100 * hit_with_pred, 1)
        out["calibration_gap_pts"] = round(out["avg_pred_pct"] - 100 * hit_with_pred, 1)
    return out


def more_picks_needed(n: int, z: float, z_target: float) -> Dict[str, Any]:
    """Extra picks at which the current average edge per pick would reach z_target (z grows with sqrt(n))."""
    if n <= 0:
        return {"more": None, "capped": True}
    if abs(z) >= z_target:
        return {"more": 0, "capped": False}
    if abs(z) < 1e-9:
        return {"more": None, "capped": True}
    total = n * (z_target / abs(z)) ** 2
    more = int(math.ceil(total - n))
    if more > MAX_MULT * n:
        return {"more": None, "capped": True, "cap": MAX_MULT * n}
    # round to something that does not pretend to precision
    step = 10 if more < 1000 else 100
    return {"more": int(math.ceil(more / step) * step), "capped": False}


def verdict(row: Dict[str, Any], p_adj: Optional[float], m: int) -> Dict[str, Any]:
    if not row.get("tested"):
        return {"code": "too_few", "text": "Too few picks to test (under %d graded)." % MIN_TEST_N}
    z, n = row["z"], row["n"]
    if p_adj is not None and p_adj < ALPHA:
        if z > 0:
            return {"code": "skill", "text": "Looks like skill: survives the luck test after correcting for %d markets." % m}
        return {"code": "leak", "text": "Looks like a real leak: losing more than luck explains, even after correcting for %d markets." % m}
    # the bar this row has to clear: z = 2 on its own, or the Holm bar once it is already past 2
    z_holm = z_for_p(ALPHA / max(1, m))
    if abs(z) >= Z_BAR:
        need = more_picks_needed(n, z, z_holm)
        lean = "ahead of" if z > 0 else "behind"
        txt = ("Can't tell yet: %s luck on its own, but not after correcting for %d markets. "
               % (lean, m))
        if need.get("more"):
            txt += "Need about %s more picks at this pace." % format(need["more"], ",")
        return {"code": "lean_up" if z > 0 else "lean_down", "text": txt, "more_picks": need.get("more"),
                "target_z": round(z_holm, 2)}
    need = more_picks_needed(n, z, Z_BAR)
    if need.get("capped"):
        txt = ("Can't tell yet: the average result is so close to break-even that even %sx today's picks "
               "may not settle it." % MAX_MULT)
    else:
        txt = "Can't tell yet: %s so far; need about %s more picks at this pace." % (
            "ahead" if z > 0 else "behind", format(need["more"], ","))
    return {"code": "cant_tell", "text": txt, "more_picks": need.get("more"), "target_z": Z_BAR}


def desk_verdict(row: Dict[str, Any], p_adj: float, m: int) -> Dict[str, Any]:
    v = verdict(row, p_adj, m)
    v["text"] = v["text"].replace("%d markets" % m, "both desks" if m == 2 else "%d desks" % m)
    return v


# ---------------------------------------------------------------- build
def build(ledger: Dict[str, Any], archive: Optional[Any] = None) -> Dict[str, Any]:
    picks = ledger.get("picks") or []
    if isinstance(archive, dict):
        archive = archive.get("picks") or []
    archived = [r for r in (archive or []) if isinstance(r, dict)]
    rng = random.Random(SEED)
    desks = []
    market_rows = []   # (desk index, row) for the Holm pass
    latest = ""
    for sport in SPORTS:
        c = collect(picks, sport, archived)
        latest = max(latest, c["latest"])
        rows = c["rows"]
        total_extra = collections.Counter()
        for k in c["extra"].values():
            total_extra.update(k)
        overall = stats(rows, rng, total_extra)
        book = [r for r in rows if r["book"]]
        model = [r for r in rows if not r["book"]]
        price_check = {"n_book": len(book), "n_model": len(model),
                       "share_book_pct": round(100 * len(book) / len(rows), 1) if rows else 0.0,
                       "book": stats(book, rng), "model": stats(model, rng)}
        fams = sorted(set(r["family"] for r in rows) | set(c["extra"].keys()))
        markets = []
        for f in fams:
            fr = [r for r in rows if r["family"] == f]
            s = stats(fr, rng, c["extra"].get(f))
            s.update({"key": f, "label": c["labels"].get(f, f)})
            markets.append(s)
        markets.sort(key=lambda s: (-s["n"], s["key"]))
        scope = {"first_date": c["first"], "first_working_date": c["first_working"], "data_through": c["latest"] or None,
                 "n_archive": c["n_archive"], "archive_from": c["archive_from"], "archive_to": c["archive_to"]}
        desks.append({"sport": sport, "overall": overall, "price_check": price_check, "markets": markets,
                      "scope": scope})
        for s in markets:
            if s.get("tested"):
                market_rows.append(s)

    m = len(market_rows)
    for s, adj in zip(market_rows, holm([s["p"] for s in market_rows])):
        s["p_holm"] = round(adj, 4)
    for d in desks:
        for s in d["markets"]:
            s["verdict"] = verdict(s, s.get("p_holm"), m)
    dm = [d["overall"] for d in desks if d["overall"].get("tested")]
    for o, adj in zip(dm, holm([o["p"] for o in dm])):
        o["p_holm"] = round(adj, 4)
    for d in desks:
        d["overall"]["verdict"] = desk_verdict(d["overall"], d["overall"].get("p_holm"), len(dm))

    return {
        "generated_at": ledger.get("generated_at"),
        "data_through": latest or None,
        "ledger_generated_at": ledger.get("generated_at"),
        "n_market_rows_tested": m,
        "holm_bar_z": round(z_for_p(ALPHA / max(1, m)), 2),
        "desk_bar_z": round(z_for_p(ALPHA / max(1, len(dm))), 2),
        "alpha": ALPHA,
        "min_test_n": MIN_TEST_N,
        "scope": ("Same picks as the site's own per-sport record line (Track record, By sport): every graded "
                  "pick in the working ledger plus the settled picks kept in the archive; voids, pushes and "
                  "pending left out of the record."),
        "method": {
            "units": "1u flat per pick: the ledger's own graded payout, paid at the real sportsbook price when "
                     "the ledger has one, else at the model's own fair price (all_picks_tracker._price_american).",
            "luck_test": "Null: each pick's price was fair, so it wins with the chance its own price implies "
                         "(expected payout 0). Variance per pick p0(1-p0)d^2 from the price. z = units / sd; "
                         "two-sided p from the normal curve.",
            "interval": "90%% interval for units: day-block bootstrap (whole slate days resampled, %d draws, "
                        "seed %d), so same-night picks that move together are kept together." % (N_BOOT, SEED),
            "multiple_testing": "Holm correction across all %d market rows tested (both desks; rows with at "
                                "least %d graded picks). Desk totals are corrected across the two desks." % (m, MIN_TEST_N),
            "more_picks": "Extra picks at which today's average edge per pick would reach z = 2 (or the Holm bar "
                          "once a row is already past 2); z grows with the square root of the number of picks. "
                          "Above %dx today's sample it says so instead of a number." % MAX_MULT,
            "price_check": "A pick priced only at the model's own fair odds can show whether the model's "
                           "percentages were right, not whether it beat a sportsbook.",
        },
        "desks": desks,
        "note": "Analysis only: EdgeStat never places bets. Informational only, 21+.",
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--ledger", default=LEDGER)
    ap.add_argument("--archive", default=ARCHIVE, help="settled picks moved out of the working ledger ('' = none)")
    ap.add_argument("--out", default=OUT)
    a = ap.parse_args(argv)
    with open(a.ledger, encoding="utf-8") as f:
        ledger = json.load(f)
    archive = None
    if a.archive and os.path.exists(a.archive):
        with open(a.archive, encoding="utf-8") as f:
            archive = json.load(f)
    out = build(ledger, archive)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1, sort_keys=False)
        f.write("\n")
    for d in out["desks"]:
        o = d["overall"]
        print("%s: %d-%d, %+.2fu, z=%.2f, p=%.3f, book-priced %.1f%% -> %s" % (
            d["sport"], o["wins"], o["losses"], o["units"], o.get("z", 0), o.get("p", 1),
            d["price_check"]["share_book_pct"], o["verdict"]["code"]))
    print("wrote", a.out)


if __name__ == "__main__":
    main()
