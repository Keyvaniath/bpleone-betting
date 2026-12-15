"""NBA and NHL near-miss record (paper only, never a bet). Added 2026-12-15.

The NBA and NHL desks only pick a game when the blended model shows at least
game_lines_desk.MIN_EDGE expected value at the DraftKings price, and so far neither
desk has shown a single pick. This file answers the question "would they ever
produce?" without spending anything:

  * once a day per sport, at the first run after the 5 PM ET news hold lifts
    (play_of_day.news_pending), it takes the day's not-yet-started game whose best
    side comes CLOSEST to the desk's bar and logs that side at the DraftKings price
    seen then. A game the desk actually picked is a real pick, not a near miss.
  * it grades each paper pick from the finals files the desks already keep, and
    sums the record: wins, losses, units at the logged price, the average EV, and
    how far short of the bar the picks were.

It reads game_lines_desk.json and the finals files, writes data/near_miss_record.json,
and changes nothing else. The NFL desk is never read.
"""
from __future__ import annotations

import datetime as dt
import json
import os
from typing import Any, Dict, List, Optional

import play_of_day as pod

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data")
OUT = os.path.join(DATA_DIR, "near_miss_record.json")
SPORTS = ("nba", "nhl")
LOG_HOUR_ET = 17          # one look a day, after the injury report / goalie news


def _load(path: str) -> Dict[str, Any]:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _dec(a) -> Optional[float]:
    try:
        a = float(a)
    except (TypeError, ValueError):
        return None
    if a == 0:
        return None
    return 1 + a / 100 if a > 0 else 1 + 100 / abs(a)


def _min_edge() -> float:
    try:
        import game_lines_desk as gld
        return float(gld.MIN_EDGE)
    except Exception:
        return 0.04


def _norm(sport: str, t: Any) -> str:
    try:
        import game_lines_desk as gld
        return gld._norm_team(sport, t)
    except Exception:
        return str(t or "").upper().strip()


def _parse(iso: Any) -> Optional[dt.datetime]:
    try:
        d = dt.datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except Exception:
        return None
    return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)


def best_side(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The side of one board game with the higher EV at the DraftKings price, using the desk's own
    blended probability (p_home). None when a price or the probability is missing."""
    p = row.get("p_home")
    if p is None:
        return None
    best = None
    for side, pp, px in (("home", p, row.get("ml_home")), ("away", 1 - p, row.get("ml_away"))):
        d = _dec(px)
        if not d:
            continue
        ev = pp * d - 1
        if best is None or ev > best["ev"]:
            best = {"side": side, "prob": round(pp, 4), "book_american": px, "ev": round(ev, 4)}
    return best


def pick_for_day(sport: str, board: List[Dict[str, Any]], now: dt.datetime) -> Optional[Dict[str, Any]]:
    """Today's near miss for one sport, or None: games on today's ET date that have not started, whose
    news hold has lifted and that the desk did not pick; the one whose best side is nearest the bar."""
    sp = sport.upper()
    e = pod._to_et(now)
    today = e.date().isoformat()
    if e.hour < LOG_HOUR_ET:
        return None
    bar = _min_edge()
    cands = []
    for r in board or []:
        if r.get("game_date") != today or r.get("pick"):
            continue
        start = _parse(r.get("commence") or (r.get("quote") or {}).get("scheduled_start"))
        if start is None or start <= now:
            continue
        if pod.news_pending(sp, r.get("game_date"), r.get("commence"), now):
            continue
        b = best_side(r)
        if b is None:
            continue
        cands.append((b["ev"], r, b))
    if not cands:
        return None
    ev, r, b = max(cands, key=lambda x: (x[0], str(x[1].get("event_id") or "")))
    matchup = r.get("matchup") or ""
    return {
        "id": f"{sport}:{today}", "sport": sp, "game_date": today, "event_id": r.get("event_id"),
        "matchup": matchup, "team": pod._side_team(matchup, b["side"]), "side": b["side"],
        "book_american": b["book_american"], "model_prob": b["prob"], "ev_pct": round(ev * 100, 2),
        "bar_pct": round(bar * 100, 2), "short_of_bar_pts": round((bar - ev) * 100, 2),
        "pick_blocked": r.get("pick_blocked"), "commence": r.get("commence"),
        "logged_at": now.astimezone(dt.timezone.utc).isoformat(timespec="seconds"),
        "result": None, "units": None,
    }


def _finals(sport: str) -> List[Dict[str, Any]]:
    """Finals from the files the desks already keep: (date, home, away, home_score, away_score)."""
    out = []
    for g in (_load(os.path.join(DATA_DIR, f"game_finals_{sport}.json")).get("games") or []):
        if g.get("home_score") is not None and g.get("away_score") is not None:
            out.append({"date": str(g.get("date") or "")[:10], "home": _norm(sport, g.get("home")),
                        "away": _norm(sport, g.get("away")), "id": g.get("id"),
                        "home_score": int(g["home_score"]), "away_score": int(g["away_score"])})
    for g in (_load(os.path.join(DATA_DIR, f"{sport}_historical.json")).get("games") or []):
        if g.get("home_score") is not None and g.get("away_score") is not None:
            out.append({"date": str(g.get("date") or "")[:10], "home": _norm(sport, g.get("home_abbrev")),
                        "away": _norm(sport, g.get("away_abbrev")), "id": g.get("id"),
                        "home_score": int(g["home_score"]), "away_score": int(g["away_score"])})
    return out


def _find_final(pk: Dict[str, Any], finals: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    sport = pk["sport"].lower()
    if pk.get("event_id"):
        for g in finals:
            if g.get("id") and str(g["id"]) == str(pk["event_id"]):
                return g
    parts = [x.strip() for x in str(pk.get("matchup") or "").split("@", 1)]
    if len(parts) != 2:
        return None
    away, home = _norm(sport, parts[0]), _norm(sport, parts[1])
    same = [g for g in finals if g["home"] == home and g["away"] == away]
    exact = [g for g in same if g["date"] == pk["game_date"]]
    if exact:
        return exact[0]
    try:
        d0 = dt.date.fromisoformat(pk["game_date"])
    except Exception:
        return None
    near = [g for g in same if g["date"] and abs((dt.date.fromisoformat(g["date"]) - d0).days) == 1]
    return near[0] if len(near) == 1 else None


def grade(pk: Dict[str, Any], finals: List[Dict[str, Any]]) -> Dict[str, Any]:
    if pk.get("result"):
        return pk
    g = _find_final(pk, finals)
    if not g or g["home_score"] == g["away_score"]:
        return pk
    home_won = g["home_score"] > g["away_score"]
    won = home_won if pk["side"] == "home" else not home_won
    d = _dec(pk["book_american"]) or 0
    return dict(pk, result="W" if won else "L", units=round(d - 1, 3) if won else -1.0,
                final=f"{g['away']} {g['away_score']} @ {g['home']} {g['home_score']}")


def summarize(picks: List[Dict[str, Any]]) -> Dict[str, Any]:
    def line(ps):
        done = [p for p in ps if p.get("result")]
        w = sum(1 for p in done if p["result"] == "W")
        u = round(sum(p["units"] for p in done), 2)
        n = len(ps)
        return {"n": n, "wins": w, "losses": len(done) - w, "pending": n - len(done), "units": u,
                "roi_pct": round(100 * u / len(done), 1) if done else None,
                "avg_ev_pct": round(sum(p["ev_pct"] for p in ps) / n, 2) if n else None,
                "avg_short_of_bar_pts": round(sum(p["short_of_bar_pts"] for p in ps) / n, 2) if n else None,
                "closest_pts": min((p["short_of_bar_pts"] for p in ps), default=None)}
    return {"all": line(picks), **{s.upper(): line([p for p in picks if p["sport"] == s.upper()]) for s in SPORTS}}


def run(now: Optional[dt.datetime] = None, desk: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    now = now or dt.datetime.now(dt.timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=dt.timezone.utc)
    desk = desk if desk is not None else _load(os.path.join(DATA_DIR, "game_lines_desk.json"))
    prev = _load(OUT)
    picks: List[Dict[str, Any]] = list(prev.get("picks") or [])
    have = {p["id"] for p in picks}
    for sport in SPORTS:
        d = (desk.get("sports") or {}).get(sport) or {}
        pk = pick_for_day(sport, d.get("board") or [], now)
        if pk and pk["id"] not in have:
            picks.append(pk)
            have.add(pk["id"])
    finals = {s: _finals(s) for s in SPORTS}
    picks = [grade(p, finals[p["sport"].lower()]) for p in picks]
    picks.sort(key=lambda p: (p["game_date"], p["sport"]))
    out = {
        "generated_at": now.astimezone(dt.timezone.utc).isoformat(timespec="seconds"),
        "paper_only": True,
        "definition": ("Paper record, not bets. Each day after the 5 PM ET news, the NBA and NHL game whose "
                       "best side came closest to the desk's bar, logged at the DraftKings price seen then. "
                       "It shows whether the desks would win if the bar were lower."),
        "bar_pct": round(_min_edge() * 100, 2),
        "summary": summarize(picks),
        "picks": picks,
    }
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1)
    os.replace(tmp, OUT)
    return out


if __name__ == "__main__":
    o = run()
    a = o["summary"]["all"]
    print(f"[near_miss] {a['n']} logged, {a['wins']}-{a['losses']}, {a['units']}u, "
          f"avg {a['avg_short_of_bar_pts']} pts short of the {o['bar_pct']}% bar")
