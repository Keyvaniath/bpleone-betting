"""
EdgeStat -- "Where it wins and loses" for the NHL and NBA desks (2026-12-27).

Splits each desk's graded record by bet type (market family), home vs away team,
favorite vs underdog price, price range and over vs under, plus a few crosses
(bet type x home/away, bet type x price range, bet type x over/under), and says in
one plain sentence where it leaks and where it does best.

Honesty rules this page follows:
  * Which picks: the same graded picks as the site's own per-sport record line
    (all_picks_tracker by_sport / Track record "By sport"): every NHL / NBA pick in the
    working ledger plus the settled ones kept in data/ledger_archive.json; voids, pending
    and pushes left out. Units are the ledger's own payout_units (1u flat).
  * Prices: a pick is graded at the real sportsbook price when the ledger has one
    (book_american), else at the model's own fair price (all_picks_tracker._price_american).
    Almost every NHL / NBA pick is model-priced, so units mostly show whether the model's
    chances were right, not betting profit. Each split also shows its hit rate next to the
    model's average predicted chance (the calibration gap), which is the honest measure.
  * Luck test, per split: the null is that every pick's graded price was fair (wins with
    the chance its price implies, expected payout 0). z = units / sd, with sd taken two
    ways -- from the prices (picks independent) and from whole slate days (picks on the
    same night allowed to move together) -- and the larger p of the two is kept.
  * Many splits are tested at once, so every tested split (both desks, crosses included)
    goes through one Holm correction (valid however the splits overlap). Only a split that
    survives gets "real leak" / "real edge" wording; otherwise "could be luck". Splits with
    fewer than MIN_TEST_N graded picks are shown as "too few picks" and not tested.
  * Home / away comes only from fields in the pick itself: the market name (ML_HOME,
    AWAY_PLUS_1.5, HOME_TOTAL_...) or the team named in a team-total pick
    ("IND (IND @ MIL)"). Player props carry no team, so they are "n/a" for home / away
    and left out of that split rather than guessed. Favorite / underdog is the graded
    price: negative American odds = favorite.

Deterministic (no clock, no network). Input data/all_picks_ledger.json +
data/ledger_archive.json, output data/wins_losses.json, rendered by wins-losses.html +
js/wins_losses.js. Analysis only: EdgeStat never places bets.

    python python/wins_losses.py [--ledger PATH] [--archive PATH] [--out PATH]
"""
from __future__ import annotations

import argparse
import collections
import json
import math
import os
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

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
OUT = os.path.join(DATA_DIR, "wins_losses.json")

SPORTS = ("NHL", "NBA")
ALPHA = 0.05
MIN_TEST_N = 30          # splits with fewer graded picks: "too few picks", not tested
HIGHLIGHT_MAX = 5        # leaks / best spots listed at the top
HIGHLIGHT_OVERLAP = 0.6  # a highlight that shares this much (Jaccard) with one above is the same story
WHOLE_DESK_SHARE = 0.95  # a split holding this share of the desk is just the desk total: no highlight
SUBSET_SHARE = 0.8       # a highlight 80%+ inside one above is part of that story
CROSS_MIN_N = 10         # cross cells smaller than this are left off the page (and never tested)
UNITS_SHARE = 0.6        # a highlight whose units come 60%+ from one above (that it contains) is that story

# ---------------------------------------------------------------- market families
# Same family keys and labels as python/skill_meter.py (branch feature/skill-meter), so the
# two pages agree; kept here too so this page merges on its own.
NBA_STATS = {
    "PRA": "Points + rebounds + assists", "PR": "Points + rebounds", "PA": "Points + assists",
    "RA": "Rebounds + assists", "3PM": "3-pointers made", "AST": "Assists", "REB": "Rebounds",
    "PTS": "Points", "BLOCKS": "Blocks", "STEALS": "Steals", "TOV": "Turnovers",
    "FTA": "Free-throw attempts",
}
NBA_STAT_PHRASE = {
    "PRA": "points + rebounds + assists props", "PR": "points + rebounds props",
    "PA": "points + assists props", "RA": "rebounds + assists props", "3PM": "3-pointers-made props",
    "AST": "assists props", "REB": "rebounds props", "PTS": "points props", "BLOCKS": "blocks props",
    "STEALS": "steals props", "TOV": "turnover props", "FTA": "free-throw-attempt props",
}
FAMILY_PHRASE = {
    "nhl_blocks": "blocked-shots-over props", "nhl_anytime_goal": "anytime-goal props",
    "nhl_p3_total": "3rd-period total picks", "nhl_puck_plus": "+1.5 puck-line picks",
    "nhl_puck_minus": "-1.5 puck-line picks", "nhl_moneyline": "moneyline picks",
    "nhl_other": "other picks",
    "nba_moneyline": "moneyline picks", "nba_team_total": "team-total picks",
    "nba_alt_home_total": "alt home-team total overs", "nba_double_triple": "double / triple-double props",
    "nba_other": "other picks",
}


def family_nhl(market: str) -> Tuple[str, str]:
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


def family_nba(market: str) -> Tuple[str, str]:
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


FAMILY_FN: Dict[str, Callable[[str], Tuple[str, str]]] = {"NHL": family_nhl, "NBA": family_nba}


def family_phrase(key: str) -> str:
    """Plural noun phrase for a family, for the one-line sentences."""
    if key in FAMILY_PHRASE:
        return FAMILY_PHRASE[key]
    if key.startswith("nhl_hits_over_"):
        return "hits-over-" + key.rsplit("_", 1)[-1] + " props"
    if key.startswith("nba_prop_"):
        return NBA_STAT_PHRASE.get(key[len("nba_prop_"):].upper(), "props")
    return "picks"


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
    """Holm step-down adjusted p-values (valid under any dependence between tests)."""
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


_TEAM_IN_MATCHUP = re.compile(r"^\s*([A-Za-z0-9 .'&-]+?)\s*\(\s*([A-Za-z0-9 .'&-]+?)\s*@\s*([A-Za-z0-9 .'&-]+?)\s*\)\s*$")


def venue_of(pick: Dict[str, Any]) -> Optional[str]:
    """'home' / 'away' when the pick itself says which team it is on, else None (n/a).

    Uses only the market name and, for team totals, the team named in player_or_matchup
    ("IND (IND @ MIL)"). Player props and game totals have no team side: None."""
    m = str(pick.get("market") or "").upper()
    if m in ("ML_HOME",) or m.startswith(("HOME_PLUS", "HOME_MINUS", "HOME_TOTAL", "HOME_TEAM")):
        return "home"
    if m in ("ML_AWAY",) or m.startswith(("AWAY_PLUS", "AWAY_MINUS", "AWAY_TOTAL", "AWAY_TEAM")):
        return "away"
    if m.startswith("TEAM_PTS"):
        mt = _TEAM_IN_MATCHUP.match(str(pick.get("player_or_matchup") or ""))
        if mt:
            team, away, home = (s.strip().upper() for s in mt.groups())
            if team == away and team != home:
                return "away"
            if team == home and team != away:
                return "home"
        return None
    return None


def fav_of(american) -> Optional[str]:
    """Favorite / underdog by the graded price: negative American odds = favorite."""
    try:
        a = float(american)
    except (TypeError, ValueError):
        return None
    if a <= -101:
        return "fav"
    if a >= 100 or a == -100:
        return "dog"
    return None


PRICE_BUCKETS = [  # (key, label, phrase) -- graded price, American odds
    ("le300", "-300 or shorter", "priced -300 or shorter"),
    ("p225", "-299 to -225", "priced -299 to -225"),
    ("p175", "-224 to -175", "priced -224 to -175"),
    ("p130", "-174 to -130", "priced -174 to -130"),
    ("p101", "-129 to -101", "priced -129 to -101"),
    ("plus", "+100 or longer", "at +100 or longer"),
]


def bucket_of(american) -> Optional[str]:
    try:
        a = float(american)
    except (TypeError, ValueError):
        return None
    if a >= 100 or a == -100:
        return "plus"
    if a <= -300:
        return "le300"
    if a <= -225:
        return "p225"
    if a <= -175:
        return "p175"
    if a <= -130:
        return "p130"
    if a <= -101:
        return "p101"
    return None


# ---------------------------------------------------------------- rows
def collect(picks: List[dict], sport: str, archived: Optional[List[dict]] = None) -> Dict[str, Any]:
    """Graded rows for one sport plus the counts left out of the record."""
    fam_fn = FAMILY_FN[sport]
    rows: List[dict] = []
    left = collections.Counter()
    labels: Dict[str, str] = {}
    tagged = [p for p in picks] + [dict(r, settled=True) for r in (archived or [])]
    for p in tagged:
        if str(p.get("sport") or "").upper() != sport:
            continue
        if p.get("voided"):
            left["void"] += 1
            continue
        if not p.get("settled"):
            left["pending"] += 1
            continue
        res = p.get("result")
        if res == "push":
            left["push"] += 1
            continue
        if res not in ("won", "lost"):
            left["other"] += 1
            continue
        price = _price_american(p)
        dec = decimal_odds(price)
        if dec is None:
            left["unpriced"] += 1
            continue
        market = str(p.get("market") or "")
        key, label = fam_fn(market)
        labels[key] = label
        pp = p.get("p_predicted", p.get("prob"))
        try:
            pp = float(pp) if pp is not None else None
        except (TypeError, ValueError):
            pp = None
        if pp is not None and not (0 < pp < 1):
            pp = None
        won = res == "won"
        pay = p.get("payout_units")
        try:
            pay = float(pay) if pay is not None else None
        except (TypeError, ValueError):
            pay = None
        rows.append({
            "i": len(rows), "family": key, "date": str(p.get("date") or "")[:10], "dec": dec,
            "price": float(price), "won": won,
            "units": pay if pay is not None else ((dec - 1) if won else -1.0),
            "book": p.get("book_american") is not None, "p_pred": pp,
            "venue": venue_of(p), "fav": fav_of(price), "bucket": bucket_of(price),
            "side": side_of(market), "yes_no": market.upper().endswith(("_YES", "_NO")),
        })
    dates = [r["date"] for r in rows if r["date"]]
    return {"rows": rows, "left": left, "labels": labels,
            "first": min(dates) if dates else None, "latest": max(dates) if dates else None}


def stats(rows: List[dict]) -> Dict[str, Any]:
    n = len(rows)
    wins = sum(r["won"] for r in rows)
    out: Dict[str, Any] = {"n": n, "wins": wins, "losses": n - wins}
    if n == 0:
        out.update({"units": 0.0, "tested": False})
        return out
    units = sum(r["units"] for r in rows)
    var = sum((1 / r["dec"]) * (1 - 1 / r["dec"]) * r["dec"] ** 2 for r in rows)
    sd_ind = math.sqrt(var)
    by_day: Dict[str, float] = collections.defaultdict(float)
    for r in rows:
        by_day[r["date"]] += r["units"]
    sd_day = math.sqrt(sum(v * v for v in by_day.values()))
    z_ind = units / sd_ind if sd_ind > 0 else 0.0
    z_day = units / sd_day if sd_day > 0 else 0.0
    # keep the weaker of the two (the larger p): honest when same-night picks move together
    z = z_ind if abs(z_ind) <= abs(z_day) else z_day
    preds = [r for r in rows if r["p_pred"] is not None]
    n_book = sum(r["book"] for r in rows)
    out.update({
        "units": round(units, 2), "roi_pct": round(100 * units / n, 1),
        "hit_pct": round(100 * wins / n, 1),
        "breakeven_hit_pct": round(100 * sum(1 / r["dec"] for r in rows) / n, 1),
        "z": round(z, 2), "z_independent": round(z_ind, 2), "z_by_day": round(z_day, 2),
        "p": round(p_two_sided(z), 5), "n_days": len(by_day),
        "n_book_priced": n_book, "share_book_pct": round(100 * n_book / n, 1),
        "tested": n >= MIN_TEST_N,
    })
    if preds:
        avg = 100 * sum(r["p_pred"] for r in preds) / len(preds)
        hit = 100 * sum(r["won"] for r in preds) / len(preds)
        out.update({"n_pred": len(preds), "avg_pred_pct": round(avg, 1), "hit_pct_pred_rows": round(hit, 1),
                    "calibration_gap_pts": round(hit - avg, 1)})
    return out


# ---------------------------------------------------------------- splits
VENUE_LABEL = {"home": ("Home team", "home-team picks"), "away": ("Away team", "away-team picks")}
FAV_LABEL = {"fav": ("Favorite price", "picks priced as favorites"),
             "dog": ("Underdog price (+100 or longer)", "picks priced as underdogs")}
SIDE_LABEL = {"over": ("Over / yes", "over / yes picks"), "under": ("Under / no", "under / no picks")}
BUCKET_LABEL = {k: (lab, ph) for k, lab, ph in PRICE_BUCKETS}
BUCKET_ORDER = [k for k, _, _ in PRICE_BUCKETS]
CROSS_VENUE_PHRASE = {"home": "on the home team", "away": "on the away team"}
CROSS_SIDE_PHRASE = {"over": "on the over", "under": "on the under"}
CROSS_YN_PHRASE = {"over": "on yes", "under": "on no"}
CROSS_YN_LABEL = {"over": ("Yes", ""), "under": ("No", "")}
CROSS_OU_LABEL = {"over": ("Over", ""), "under": ("Under", "")}

DIMENSIONS = [  # (key, title, note)
    ("market", "By bet type", None),
    ("venue", "Home vs away team", "Only picks that name a team side: moneylines, puck lines and team totals. "
                                   "Player props and game totals carry no team, so they are left out here."),
    ("fav", "Favorite vs underdog price", "By the price each pick is graded at: minus odds = favorite."),
    ("bucket", "By price range", "Graded price in American odds; -300 means risk 3 units to win 1."),
    ("side", "Over vs under", "Moneylines and puck lines have no over / under, so they are left out here."),
]
CROSSES = [  # (key, title, row field)
    ("market_x_venue", "Bet type x home / away", "venue"),
    ("market_x_bucket", "Bet type x price range", "bucket"),
    ("market_x_side", "Bet type x over / under", "side"),
]


def _mk(sport: str, dim: str, key: str, label: str, phrase: str, rows: List[dict]) -> Dict[str, Any]:
    s = stats(rows)
    s.update({"id": "%s:%s:%s" % (sport.lower(), dim, key), "sport": sport, "dim": dim, "key": key,
              "label": label, "phrase": "%s %s" % (sport, phrase)})
    s["_ids"] = frozenset(r["i"] for r in rows)
    return s


def splits_for(sport: str, c: Dict[str, Any]) -> Dict[str, Any]:
    rows = c["rows"]
    out_dims = []
    fams = sorted(set(r["family"] for r in rows))
    fam_rows = {f: [r for r in rows if r["family"] == f] for f in fams}

    def ordered(keys, order):
        return [k for k in order if k in keys]

    for dim, title, note in DIMENSIONS:
        items = []
        if dim == "market":
            for f in fams:
                items.append(_mk(sport, dim, f, c["labels"].get(f, f), family_phrase(f), fam_rows[f]))
            items.sort(key=lambda s: (-s["n"], s["key"]))
            na = 0
        else:
            field = dim
            lab = {"venue": VENUE_LABEL, "fav": FAV_LABEL, "side": SIDE_LABEL, "bucket": BUCKET_LABEL}[dim]
            order = {"venue": ["home", "away"], "fav": ["fav", "dog"], "side": ["over", "under"],
                     "bucket": BUCKET_ORDER}[dim]
            present = set(r[field] for r in rows if r[field])
            for k in ordered(present, order):
                items.append(_mk(sport, dim, k, lab[k][0], lab[k][1], [r for r in rows if r[field] == k]))
            na = sum(1 for r in rows if not r[field])
        out_dims.append({"key": dim, "title": title, "note": note, "n_na": na, "rows": items})

    out_cross = []
    for ckey, title, field in CROSSES:
        lab = {"venue": VENUE_LABEL, "bucket": BUCKET_LABEL, "side": SIDE_LABEL}[field]
        order = {"venue": ["home", "away"], "bucket": BUCKET_ORDER, "side": ["over", "under"]}[field]
        phr = {"venue": CROSS_VENUE_PHRASE, "side": CROSS_SIDE_PHRASE,
               "bucket": {k: ph for k, _, ph in PRICE_BUCKETS}}[field]
        groups = []
        for f in fams:
            fr = fam_rows[f]
            present = set(r[field] for r in fr if r[field])
            cells = []
            n_small = 0
            fl, fp = lab, phr
            if field == "side":   # say over / under, or yes / no, as the bet type does
                yn = all(r["yes_no"] for r in fr)
                fl, fp = (CROSS_YN_LABEL, CROSS_YN_PHRASE) if yn else (CROSS_OU_LABEL, CROSS_SIDE_PHRASE)
            for k in ordered(present, order):
                cr = [r for r in fr if r[field] == k]
                if len(cr) >= WHOLE_DESK_SHARE * len(fr):   # ~the whole bet type: already in "By bet type"
                    continue
                if len(cr) < CROSS_MIN_N:   # tiny cells are noise: counted, not listed
                    n_small += 1
                    continue
                cells.append(_mk(sport, ckey, f + "|" + k, fl[k][0],
                                 "%s %s" % (family_phrase(f), fp[k]), cr))
            if cells:
                groups.append({"family": f, "label": c["labels"].get(f, f), "n_family": len(fr),
                               "n_small_cells": n_small, "rows": cells})
        if groups:
            out_cross.append({"key": ckey, "title": title, "groups": groups})
    return {"dimensions": out_dims, "crosses": out_cross}


def all_rows(desk: Dict[str, Any]) -> List[Dict[str, Any]]:
    rs = [r for d in desk["dimensions"] for r in d["rows"]]
    rs += [r for x in desk["crosses"] for g in x["groups"] for r in g["rows"]]
    return rs


# ---------------------------------------------------------------- words
def _u(v: float) -> str:
    a = abs(v)
    return ("%.1f" % a) if a < 100 else ("%d" % round(a))


def verdict_code(row: Dict[str, Any]) -> str:
    if not row.get("tested"):
        return "too_few"
    if row.get("p_holm") is not None and row["p_holm"] < ALPHA:
        return "real_edge" if row["units"] > 0 else "real_leak"
    return "luck"


VERDICT_TAG = {"real_leak": "Real leak", "real_edge": "Real edge", "luck": "Could be luck", "too_few": "Too few picks"}


def sentence(row: Dict[str, Any], clearest: bool = False) -> str:
    """One plain sentence a non-expert can read."""
    n = row["n"]
    verb = "have won" if row["units"] > 0 else ("have lost" if row["units"] < 0 else "have broken even at")
    head = "%s %s %s units over %s pick%s" % (row["phrase"], verb, _u(row["units"]), format(n, ","), "" if n == 1 else "s")
    if row["units"] == 0:
        head = "%s have broken even over %s pick%s" % (row["phrase"], format(n, ","), "" if n == 1 else "s")
    cal = ""
    if row.get("avg_pred_pct") is not None and row.get("hit_pct_pred_rows") is not None:
        cal = " (hit %s%% when the model said %s%%)" % (_pct(row["hit_pct_pred_rows"]), _pct(row["avg_pred_pct"]))
    code = row.get("verdict", verdict_code(row))
    if code == "real_leak":
        tail = "a real leak, and the clearest one on the site" if clearest else "a real leak, not just bad luck"
    elif code == "real_edge":
        tail = "the best spot on the site, and more than luck" if clearest else "more than luck"
    elif code == "too_few":
        tail = "too few picks to tell"
    else:
        tail = "could be luck"
    return "%s%s — %s." % (head, cal, tail)


def _pct(v: float) -> str:
    return ("%.0f" % v) if abs(v - round(v)) < 0.05 else ("%.1f" % v)


def _jaccard(a: frozenset, b: frozenset) -> float:
    u = len(a | b)
    return len(a & b) / u if u else 0.0


def _same_story(r: Dict[str, Any], q: Dict[str, Any]) -> bool:
    """True when candidate r mostly repeats highlight q, already listed:
    the two are largely the same picks (Jaccard), r sits almost wholly inside q, or
    r contains q and q's picks make up most of r's units (e.g. 'NBA home-team picks'
    when 'alt home-team total overs' explains the loss)."""
    a, b = r["_ids"], q["_ids"]
    if not a or not b:
        return False
    if _jaccard(a, b) >= HIGHLIGHT_OVERLAP:
        return True
    inter = len(a & b)
    if inter >= SUBSET_SHARE * len(a):
        return True
    if inter >= SUBSET_SHARE * len(b) and r["units"] and q["units"] / r["units"] >= UNITS_SHARE:
        return True
    return False


def highlights(desks: List[Dict[str, Any]], want_positive: bool) -> List[Dict[str, Any]]:
    cands = []
    for d in desks:
        n_desk = d["overall"]["n"]
        for r in all_rows(d):
            if not r.get("tested"):
                continue
            if (r["units"] > 0) != want_positive or r["units"] == 0:
                continue
            if n_desk and r["n"] >= WHOLE_DESK_SHARE * n_desk:
                continue   # that is just the desk total, shown at the top of the desk
            cands.append((d["sport"], r))
    # real leaks / edges first, then by strength of evidence, then by size
    cands.sort(key=lambda t: (t[1]["verdict"] == "luck", t[1]["p"], -abs(t[1]["units"]), t[1]["id"]))
    picked: List[Tuple[str, Dict[str, Any]]] = []
    for sport, r in cands:
        if any(s == sport and _same_story(r, q) for s, q in picked):
            continue
        picked.append((sport, r))
        if len(picked) >= HIGHLIGHT_MAX:
            break
    out = []
    first_real = True
    for _, r in picked:
        real = r["verdict"] != "luck"
        out.append({"id": r["id"], "sport": r["sport"], "n": r["n"], "units": r["units"], "verdict": r["verdict"],
                    "sentence": sentence(r, clearest=real and first_real)})
        if real:
            first_real = False
    return out


# ---------------------------------------------------------------- build
def build(ledger: Dict[str, Any], archive: Optional[Any] = None) -> Dict[str, Any]:
    picks = ledger.get("picks") or []
    if isinstance(archive, dict):
        archive = archive.get("picks") or []
    archived = [r for r in (archive or []) if isinstance(r, dict)]
    desks = []
    for sport in SPORTS:
        c = collect(picks, sport, archived)
        rows = c["rows"]
        overall = stats(rows)
        overall["phrase"] = "%s picks" % sport
        sp = splits_for(sport, c)
        desks.append({
            "sport": sport,
            "scope": {"first_date": c["first"], "data_through": c["latest"],
                      "n_graded": len(rows), "void": c["left"].get("void", 0),
                      "pending": c["left"].get("pending", 0), "push": c["left"].get("push", 0),
                      "unpriced": c["left"].get("unpriced", 0),
                      "share_book_pct": overall.get("share_book_pct", 0.0)},
            "overall": overall, **sp})

    tested = [r for d in desks for r in all_rows(d) if r.get("tested")]
    for r, adj in zip(tested, holm([r["p"] for r in tested])):
        r["p_holm"] = round(adj, 5)
    for d in desks:
        d["overall"]["verdict"] = "luck" if d["overall"].get("tested") else "too_few"
        for r in all_rows(d):
            r["verdict"] = verdict_code(r)
            r["sentence"] = sentence(r)
    m = len(tested)
    n_surv = sum(1 for r in tested if r["verdict"] in ("real_leak", "real_edge"))
    hl = {"leaks": highlights(desks, False), "best": highlights(desks, True)}

    # drop internal sets before writing
    for d in desks:
        for r in all_rows(d):
            r.pop("_ids", None)
    n_shown = sum(len(all_rows(d)) for d in desks)
    return {
        "generated_at": ledger.get("generated_at"),
        "ledger_generated_at": ledger.get("generated_at"),
        "data_through": max((d["scope"]["data_through"] or "") for d in desks) or None,
        "n_splits_shown": n_shown,
        "n_splits_tested": m,
        "n_splits_survive": n_surv,
        "n_real_leaks": sum(1 for r in tested if r["verdict"] == "real_leak"),
        "n_real_edges": sum(1 for r in tested if r["verdict"] == "real_edge"),
        "holm_bar_z": round(z_for_p(ALPHA / max(1, m)), 2),
        "alpha": ALPHA,
        "min_test_n": MIN_TEST_N,
        "highlights": hl,
        "desks": desks,
        "scope": ("Same picks as the site's own per-sport record line (Track record, By sport): every graded "
                  "NHL and NBA pick in the working ledger plus the settled picks kept in the archive; voids, "
                  "pushes and pending left out."),
        "method": {
            "units": "1u flat per pick: the ledger's own graded payout, at the real sportsbook price when the "
                     "ledger has one, else at the model's own fair price.",
            "calibration": "Hit rate vs the model's average predicted chance on the same picks. With model "
                           "prices this is the honest measure: a split that hits less often than the model said "
                           "is where the model is too confident.",
            "luck_test": "Null: each pick's graded price was fair (expected payout 0). z = units / sd; sd from the "
                         "prices (picks independent) and from whole slate days (same-night picks move together); "
                         "the weaker of the two is kept. Two-sided p from the normal curve.",
            "multiple_testing": "Holm correction across all %d splits tested (both desks, crosses included; "
                                "splits with at least %d graded picks). Only a split that survives is called a "
                                "real leak or a real edge." % (m, MIN_TEST_N),
            "home_away": "From the pick itself: the market name or the team named in a team-total pick. Player "
                         "props carry no team and are left out of home / away instead of guessed.",
            "highlights": "Top of the page: tested splits, real ones first, then by strength of evidence; a split "
                          "that mostly repeats one already listed (60%+ the same picks, 80%+ inside it, or most of "
                          "its units coming from it), or that is basically the whole desk, is skipped.",
        },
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
        print("%s: %d-%d, %+.2fu over %d picks, through %s" % (d["sport"], o["wins"], o["losses"], o["units"],
                                                                 o["n"], d["scope"]["data_through"]))
    print("splits: %d shown, %d tested, %d survive Holm (bar z %.2f)" % (
        out["n_splits_shown"], out["n_splits_tested"], out["n_splits_survive"], out["holm_bar_z"]))
    for k in ("leaks", "best"):
        for h in out["highlights"][k]:
            print(" ", k, "|", h["sentence"])
    print("wrote", a.out)


if __name__ == "__main__":
    main()
