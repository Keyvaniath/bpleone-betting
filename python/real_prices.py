"""
EdgeStat -- real sportsbook prices on NHL / NBA picks (2026-12-26).

THE PROBLEM. On the corrected ledger only ~4% of graded NHL picks and ~0.7% of
NBA picks carried a real sportsbook price (book_american). Everything else was
graded at the model's own fair price (fair_american), so its units measure
calibration, not betting skill: you cannot have beaten a price nobody offered.

WHAT THE REPO ALREADY HAS FOR FREE. One sportsbook feed: DraftKings game lines
through ESPN's public scoreboard (data/espn_odds.json, refreshed by every
pipeline / heartbeat / close-capture run; history in data/dk_lines_<sport>.json).
For NHL and NBA it carries, per game: moneyline, the main spread / puck line
(+-1.5 in hockey) with both prices, and the main game total with both prices.
There is NO free feed for player props, team totals, alt totals or period
totals in this repo (props.json is Bovada MLB only; PrizePicks lines carry no
price; The Odds API key lapsed). No new source is added here.

WHAT THIS DOES.
  attach_intake_prices  at pick-WRITE time, for NHL/NBA picks on a market the
                        feed covers (moneyline, main puck line / spread, main
                        game total), stamp the DraftKings price from the current
                        snapshot -- only on an EXACT match (same game, same
                        side, same line), only from a fresh pre-game snapshot
                        (quotes.actionable). A mismatched line is left empty;
                        nothing is guessed. Matched picks are then graded at
                        that price (all_picks_tracker._price_american already
                        prefers book_american) and carry price_provenance A.
  attach_close_prices   after the start, stamp the last pre-start DraftKings
                        price for the same side and line from the close-capture
                        history (dk_lines_<sport>.json) -> closing line value.
  build_report          data/real_prices.json for the pick cards: the latest
                        NHL/NBA picks with "Book -115 (DK, 7:02 PM ET)" or
                        "Model price only", and the market-by-market table of
                        what can honestly be tracked.

NFL is never touched: every function here acts on SPORTS only.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
from typing import Any, Dict, List, Optional, Tuple

import quotes as Q

DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "data")
OUT = os.path.join(DATA_DIR, "real_prices.json")
SPORTS = ("NHL", "NBA")
BOOK_SOURCE = "DraftKings via ESPN scoreboard"

# reason codes stamped in book_status when no price is attached
S_PRICED = "priced"
S_UNSUPPORTED = "no_free_feed"      # the repo has no free sportsbook price for this market type
S_NO_GAME = "game_not_found"
S_NO_QUOTE = "no_quote"             # the game is listed but DK posted no price for it
S_LINE = "line_mismatch"            # DK's line differs from the pick's (e.g. pick +1.5, DK lists -1.5)
S_STALE = "stale_snapshot"
S_STARTED = "game_started"


# ------------------------------------------------------------- markets ----
def parse_market(market: str) -> Optional[Tuple[str, str, Optional[float]]]:
    """('ml', 'home'|'away', None) | ('spread', 'home'|'away', signed line) |
    ('total', 'over'|'under', line) for a market the free feed can price, else None.
    Player props ('HITS_OVER_1.5'), period totals ('P3_OVER_1.5') and team totals
    ('TEAM_PTS_UNDER_116.5', 'HOME_TOTAL_OVER_109.7') return None on purpose."""
    m = str(market or "").strip().upper()
    if m in ("ML_HOME", "HOME_ML", "HOME ML"):
        return ("ml", "home", None)
    if m in ("ML_AWAY", "AWAY_ML", "AWAY ML"):
        return ("ml", "away", None)
    s = re.fullmatch(r"(HOME|AWAY)_(PLUS|MINUS)_(\d+(?:\.\d+)?)", m)
    if s:
        ln = float(s.group(3)) * (1 if s.group(2) == "PLUS" else -1)
        return ("spread", s.group(1).lower(), ln)
    t = re.fullmatch(r"(?:TOTAL_|GAME_TOTAL_)?(OVER|UNDER)_(\d+(?:\.\d+)?)", m)
    if t:
        return ("total", t.group(1).lower(), float(t.group(2)))
    return None


def market_family(p: Dict[str, Any]) -> str:
    """Human label of the market type, for the coverage table."""
    m = str(p.get("market") or "").upper()
    pm = parse_market(m)
    if pm:
        return {"ml": "Moneyline", "spread": "Puck line" if p.get("sport") == "NHL" else "Spread",
                "total": "Game total"}[pm[0]]
    if re.match(r"^P\d_", m):
        return "Period total"
    if m.startswith(("TEAM_PTS", "HOME_TOTAL", "AWAY_TOTAL", "TEAM_TOTAL")):
        return "Team total" if m.startswith("TEAM_PTS") else "Alt team total"
    if m.startswith("ANYTIME_GOAL"):
        return "Prop: anytime goal"
    k = re.match(r"^([A-Z0-9]+?)_(OVER|UNDER|YES|NO)", m)
    stat = (k.group(1) if k else m.split("_")[0] or "other").lower()
    names = {"pra": "points+reb+ast", "pa": "points+ast", "pr": "points+reb", "ra": "reb+ast",
             "3pm": "threes", "tov": "turnovers", "fta": "free throws", "ast": "assists",
             "reb": "rebounds", "double": "double-double", "triple": "triple-double"}
    return "Prop: " + names.get(stat, stat)


def _utc(ts) -> Optional[str]:
    """espn_odds writes naive UTC; return ISO with a Z (None when unparseable)."""
    t = Q._parse_ts(ts)
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if t else None


def _et_day(iso) -> str:
    t = Q._parse_ts(iso)
    if t is None:
        return ""
    try:
        from zoneinfo import ZoneInfo
        return t.astimezone(ZoneInfo("America/New_York")).date().isoformat()
    except Exception:
        return (t - dt.timedelta(hours=5)).date().isoformat()


# --------------------------------------------------------------- games ----
def _load(name: str) -> Dict[str, Any]:
    try:
        with open(os.path.join(DATA_DIR, name), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _same_team(x: str, name: Optional[str], abbr: Optional[str]) -> bool:
    u = str(x or "").strip().upper()
    if not u:
        return False
    if abbr and u == str(abbr).strip().upper():
        return True
    return bool(name) and u == str(name).strip().upper()


def resolve_event_id(p: Dict[str, Any], snapshot: Dict[str, Any],
                     states: Dict[str, Dict[str, Any]]) -> Optional[str]:
    """The ESPN event id of the pick's game, or None. Order: the pick's own
    event_id; the snapshot's abbreviation matchup ('NYI @ BOS'); the sport
    state file's full names ('New York Islanders @ Boston Bruins', same ESPN
    ids). The match must be unique and, when the pick carries a date, on that
    ET date -- a guess is worse than no price."""
    sport = str(p.get("sport") or "").upper()
    if p.get("event_id"):
        return str(p["event_id"])
    mu = str(p.get("matchup") or p.get("player_or_matchup") or "")
    parts = re.split(r"\s+@\s+", mu.strip(), maxsplit=1)
    if len(parts) != 2:
        return None
    away, home = parts
    day = str(p.get("game_date") or p.get("date") or "")
    hits = set()
    for g in snapshot.get("games") or []:
        if str(g.get("sport") or "").upper() != sport:
            continue
        if day and _et_day(g.get("commence_time")) != day:
            continue
        if _same_team(away, None, g.get("away")) and _same_team(home, None, g.get("home")):
            hits.add(str(g.get("event_id")))
    for g in (states.get(sport) or {}).get("games") or []:
        if day and _et_day(g.get("date")) != day:
            continue
        if (_same_team(away, g.get("away_team"), g.get("away_abbrev"))
                and _same_team(home, g.get("home_team"), g.get("home_abbrev"))):
            hits.add(str(g.get("id")))
    hits.discard("None")
    return hits.pop() if len(hits) == 1 else None


def find_price(p: Dict[str, Any], snapshot: Dict[str, Any], states: Dict[str, Dict[str, Any]],
               now: Optional[dt.datetime] = None) -> Tuple[Optional[Dict[str, Any]], str]:
    """(quote, 'priced') when DraftKings posted this exact market, else (None, reason)."""
    pm = parse_market(p.get("market"))
    if pm is None:
        return None, S_UNSUPPORTED
    eid = resolve_event_id(p, snapshot, states)
    if not eid:
        return None, S_NO_GAME
    g = next((x for x in snapshot.get("games") or [] if str(x.get("event_id")) == eid
              and str(x.get("sport") or "").upper() == str(p.get("sport") or "").upper()), None)
    if g is None:
        return None, S_NO_GAME
    m = g.get("market") or {}
    kind, sel, ln = pm
    if kind == "ml":
        price, opp = (m.get("ml_home"), m.get("ml_away")) if sel == "home" else (m.get("ml_away"), m.get("ml_home"))
        line = None
        if m.get("placeholder_ml"):
            return None, S_NO_QUOTE
    elif kind == "spread":
        book_ln = m.get(f"spread_{sel}_line")
        if book_ln is None:
            return None, S_NO_QUOTE
        if float(book_ln) != ln:
            return None, S_LINE
        other = "away" if sel == "home" else "home"
        price, opp, line = m.get(f"spread_{sel}_price"), m.get(f"spread_{other}_price"), ln
    else:
        if m.get("total") is None:
            return None, S_NO_QUOTE
        if float(m["total"]) != ln:
            return None, S_LINE
        price, opp = (m.get("over_price"), m.get("under_price")) if sel == "over" else (m.get("under_price"), m.get("over_price"))
        line = ln
    if Q.american_to_decimal(price) is None:
        return None, S_NO_QUOTE
    q = {
        "provenance": Q.ACTIONABLE_PROVENANCE,
        "book": str(m.get("book") or g.get("provider") or "draftkings").lower(),
        "provider": "espn-scoreboard",
        "american": int(price), "decimal": round(Q.american_to_decimal(price), 4),
        "opposing_american": opp, "kind": kind, "selection": sel, "line": line,
        "event_id": eid, "sport": g.get("sport"), "matchup": g.get("matchup"),
        "scheduled_start": g.get("commence_time"), "event_status": g.get("status"),
        "observed_at": snapshot.get("generated_at"),
        "snapshot_id": f"espn_odds@{snapshot.get('generated_at')}#{eid}",
    }
    ok, why = Q.actionable(q, now)
    if not ok:
        return None, S_STARTED if why == Q.R_STARTED else S_STALE
    return q, S_PRICED


# -------------------------------------------------------------- intake ----
def attach_intake_prices(picks: List[Dict[str, Any]], snapshot: Optional[Dict[str, Any]] = None,
                         states: Optional[Dict[str, Dict[str, Any]]] = None,
                         now: Optional[dt.datetime] = None) -> Dict[str, int]:
    """Stamp the real DraftKings price on NHL/NBA picks that lack one, in place.
    Every NHL/NBA pick without a price gets book_status saying why. Other sports
    are skipped untouched. Returns counts by status."""
    snapshot = snapshot if snapshot is not None else _load("espn_odds.json")
    if states is None:
        states = {"NHL": _load("nhl_state.json"), "NBA": _load("nba_state.json")}
    counts: Dict[str, int] = {}
    for p in picks:
        if str(p.get("sport") or "").upper() not in SPORTS:
            continue
        if p.get("book_american") is not None:
            counts["already_priced"] = counts.get("already_priced", 0) + 1
            continue
        q, status = find_price(p, snapshot, states, now)
        counts[status] = counts.get(status, 0) + 1
        p["book_status"] = status
        if q is None:
            continue
        p["book_american"] = q["american"]
        p["book_source"] = BOOK_SOURCE
        p["book_captured_at"] = _utc(q["observed_at"])
        p["book_line"] = q["line"]
        p["book_kind"] = q["kind"]
        p["book_selection"] = q["selection"]
        p["book_event_id"] = q["event_id"]
        p["book_start"] = q["scheduled_start"]
        prob = p.get("p_predicted") if p.get("p_predicted") is not None else p.get("prob")
        try:
            ev = Q.ev_binary(float(prob), q["decimal"])
            p["book_ev_pct"] = round(100 * ev, 2) if ev is not None else None
        except (TypeError, ValueError):
            pass
        p["quote"] = q          # read by all_picks_tracker._price_provenance -> class A, then dropped
    return counts


# --------------------------------------------------------------- close ----
def attach_close_prices(history: List[Dict[str, Any]], lines: Optional[Dict[str, Dict[str, Any]]] = None,
                        now: Optional[dt.datetime] = None) -> int:
    """Once a priced NHL/NBA pick's game has started, stamp DraftKings' last
    pre-start price for the same side and line (book_close_*). Written once
    (book_close_status set); a line that moved records the closing line with
    no price -- a different line is a different bet."""
    now = now or dt.datetime.now(dt.timezone.utc)
    if lines is None:
        lines = {sp: (_load(f"dk_lines_{sp.lower()}.json").get("events") or {}) for sp in SPORTS}
    n = 0
    for p in history:
        sp = str(p.get("sport") or "").upper()
        if sp not in SPORTS or not p.get("book_event_id") or p.get("book_close_status") or p.get("voided"):
            continue
        ev = (lines.get(sp) or {}).get(str(p["book_event_id"]))
        if not ev:
            continue
        start = Q._parse_ts(ev.get("commence") or p.get("book_start"))
        if start is None or start > now:
            continue
        c = ev.get("close") or {}
        kind, sel, ln = p.get("book_kind"), p.get("book_selection"), p.get("book_line")
        if kind == "ml":
            px, cl = c.get("ml_home" if sel == "home" else "ml_away"), None
        elif kind == "spread":
            cl, px = c.get(f"spread_{sel}_line"), c.get(f"spread_{sel}_price")
        elif kind == "total":
            cl, px = c.get("total"), c.get("over_price" if sel == "over" else "under_price")
        else:
            continue
        p["book_close_at"] = _utc(c.get("at"))
        if kind != "ml" and (cl is None or ln is None or float(cl) != float(ln)):
            p["book_close_status"] = "line_moved" if cl is not None else "no_close"
            p["book_close_line"] = cl
        elif Q.american_to_decimal(px) is None:
            p["book_close_status"] = "no_close"
        else:
            p["book_close_status"] = "closed"
            p["book_close_american"] = int(px)
            ip_b, ip_c = Q.implied_prob(p["book_american"]), Q.implied_prob(px)
            # CLV in implied-probability points: positive = the price taken beat the close
            p["book_clv_pp"] = round(100 * (ip_c - ip_b), 2)
        n += 1
    return n


# -------------------------------------------------------------- report ----
def _label(p: Dict[str, Any]) -> str:
    m = str(p.get("market") or "").replace("_", " ").title()
    m = re.sub(r"\bMl\b", "ML", m)
    return m


def card_row(p: Dict[str, Any]) -> Dict[str, Any]:
    row = _card_fields(p)
    prov = p.get("price_provenance") or {}
    # picks priced before this module (board moneylines) carry the book and time in their provenance
    if row["book_american"] is not None and not row["book_source"] and str(prov.get("book") or "").lower() == "draftkings":
        row["book_source"] = BOOK_SOURCE
    if row["book_american"] is not None and not row["book_captured_at"] and prov.get("class") == "A":
        row["book_captured_at"] = _utc(prov.get("observed_at"))
    return row


def _card_fields(p: Dict[str, Any]) -> Dict[str, Any]:
    return {k: p.get(k) for k in (
        "pick_id", "sport", "date", "player_or_matchup", "matchup", "market", "prob", "p_calibrated",
        "fair_american", "book_american", "book_source", "book_captured_at", "book_line", "book_status",
        "book_ev_pct", "book_close_american", "book_close_at", "book_close_status", "book_close_line",
        "book_clv_pp", "result", "settled", "recorded_at", "source")} | {
        "market_label": _label(p), "family": market_family(p),
        "price_class": ((p.get("price_provenance") or {}).get("class") or "C")}


WHY = {
    "Moneyline": "DraftKings moneyline from the ESPN feed",
    "Puck line": "DraftKings main puck line (+1.5 / -1.5) with both prices; only the side DK posts",
    "Spread": "DraftKings main spread with both prices; exact line only",
    "Game total": "DraftKings main total with both prices; exact line only",
}


def build_report(ledger: Optional[Dict[str, Any]] = None, now: Optional[dt.datetime] = None,
                 days: int = 30) -> Dict[str, Any]:
    now = now or dt.datetime.now(dt.timezone.utc)
    ledger = ledger if ledger is not None else _load("all_picks_ledger.json")
    rows = [p for p in ledger.get("picks") or [] if str(p.get("sport") or "").upper() in SPORTS
            and not p.get("voided")]
    since = (now - dt.timedelta(days=days)).date().isoformat()
    cov: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for p in rows:
        if str(p.get("date") or "") < since:
            continue
        fam = market_family(p)
        c = cov.setdefault((p["sport"], fam), {"sport": p["sport"], "family": fam, "n": 0, "n_book": 0,
                                               "free_feed": fam in WHY, "why": WHY.get(fam, "no free sportsbook price in this repo")})
        c["n"] += 1
        if p.get("book_american") is not None:
            c["n_book"] += 1
    coverage = sorted(cov.values(), key=lambda c: (c["sport"], -c["n"]))
    totals = {}
    for sp in SPORTS:
        cs = [c for c in coverage if c["sport"] == sp]
        n = sum(c["n"] for c in cs)
        totals[sp] = {"n": n, "n_book": sum(c["n_book"] for c in cs),
                      "n_free_feed_markets": sum(c["n"] for c in cs if c["free_feed"])}
    dates = sorted({str(p.get("date")) for p in rows})
    latest = dates[-1] if dates else None
    today = _et_day(now.isoformat())
    show = [d for d in dates if d >= today][:2] or ([latest] if latest else [])
    cards = [card_row(p) for p in rows if str(p.get("date")) in show]
    cards.sort(key=lambda r: (r["date"], r["sport"], r["book_american"] is None, -(r["prob"] or 0)))
    closed = [p for p in rows if p.get("book_close_status") == "closed"]
    return {
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": BOOK_SOURCE + " (data/espn_odds.json; closes from data/dk_lines_<sport>.json)",
        "window_days": days, "since": since, "dates_shown": show,
        "coverage": coverage, "totals": totals, "cards": cards,
        "clv": {"n": len(closed), "avg_clv_pp": (round(sum(p["book_clv_pp"] for p in closed) / len(closed), 2)
                                                 if closed else None)},
        "note": ("A pick carries a Book price only when DraftKings posted that exact market (same game, side "
                 "and line) in a fresh pre-game snapshot when the pick was written; it is then graded at that "
                 "price. Every other pick shows 'Model price only': its units are the model's own fair odds "
                 "and say nothing about beating a sportsbook. No free feed in this repo prices player props, "
                 "team totals, alt totals or period totals."),
    }


def main() -> None:
    rep = build_report()
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(rep, f, indent=1)
    t = rep["totals"]
    print(f"[real-prices] {len(rep['cards'])} cards ({', '.join(rep['dates_shown'])}); "
          + "; ".join(f"{sp} {v['n_book']}/{v['n']} priced" for sp, v in t.items()))


if __name__ == "__main__":
    main()
