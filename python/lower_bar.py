"""
EdgeStat -- lower-bar paper test for the NBA and NHL desks (2026-12-22).

The NBA and NHL desks bet only when the blended model beats DraftKings by the desk bar (game_lines_desk.MIN_EDGE,
4%). Since the news hold went in (Dec 15) neither desk has cleared it, so nobody can tell whether a lower bar would
have found real value or just more noise. This file logs, on paper, every NBA and NHL game whose best side
clears LOWER_BAR (2%) but not the desk bar, at the DraftKings price seen after the 5 PM ET news, and grades it.

The test that matters is the closing price, not wins and losses: edge_check.py scores this record against
DraftKings' close. If its value at the close stays above zero over 30 to 50 real closes, a lower bar is worth
proposing; if not, the 4% bar is doing its job. Paper only: nothing here is a bet, nothing enters the ledger or
the Board, and no desk changes. NFL is never read.

Output: data/lower_bar_record.json
"""
from __future__ import annotations

import datetime as dt
import json
import os
from typing import Any, Dict, List, Optional

import near_miss as nm
import play_of_day as pod

DATA_DIR = nm.DATA_DIR
OUT = os.path.join(DATA_DIR, "lower_bar_record.json")
SPORTS = ("nba", "nhl")
LOWER_BAR = 0.02


def picks_for_day(sport: str, board: List[Dict[str, Any]], now: dt.datetime) -> List[Dict[str, Any]]:
    """Every game on today's ET date, not started, news hold lifted, not a desk pick, whose best side is worth
    LOWER_BAR or more at the DraftKings price (the desk's own picks, at the full bar, are left out)."""
    sp = sport.upper()
    e = pod._to_et(now)
    today = e.date().isoformat()
    if e.hour < nm.LOG_HOUR_ET:
        return []
    bar = nm._min_edge()
    out = []
    for r in board or []:
        if r.get("game_date") != today or r.get("pick") or not r.get("event_id"):
            continue
        start = nm._parse(r.get("commence") or (r.get("quote") or {}).get("scheduled_start"))
        if start is None or start <= now:
            continue
        if pod.news_pending(sp, r.get("game_date"), r.get("commence"), now):
            continue
        b = nm.best_side(r)
        if b is None or b["ev"] < LOWER_BAR or b["ev"] >= bar:
            continue
        matchup = r.get("matchup") or ""
        out.append({
            "id": f"{sport}:{today}:{r.get('event_id')}", "sport": sp, "game_date": today,
            "event_id": r.get("event_id"), "matchup": matchup, "team": pod._side_team(matchup, b["side"]),
            "side": b["side"], "book_american": b["book_american"], "model_prob": b["prob"],
            "ev_pct": round(b["ev"] * 100, 2), "lower_bar_pct": round(LOWER_BAR * 100, 2),
            "bar_pct": round(bar * 100, 2), "commence": r.get("commence"),
            "logged_at": now.astimezone(dt.timezone.utc).isoformat(timespec="seconds"),
            "result": None, "units": None,
        })
    return out


def summarize(picks: List[Dict[str, Any]]) -> Dict[str, Any]:
    def line(ps):
        done = [p for p in ps if p.get("result")]
        w = sum(1 for p in done if p["result"] == "W")
        u = round(sum(p["units"] for p in done), 2)
        return {"n": len(ps), "wins": w, "losses": len(done) - w, "pending": len(ps) - len(done), "units": u,
                "roi_pct": round(100 * u / len(done), 1) if done else None,
                "avg_ev_pct": round(sum(p["ev_pct"] for p in ps) / len(ps), 2) if ps else None}
    return {"all": line(picks), **{s.upper(): line([p for p in picks if p["sport"] == s.upper()]) for s in SPORTS}}


def run(now: Optional[dt.datetime] = None, desk: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    now = now or dt.datetime.now(dt.timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=dt.timezone.utc)
    desk = desk if desk is not None else nm._load(os.path.join(DATA_DIR, "game_lines_desk.json"))
    picks: List[Dict[str, Any]] = list(nm._load(OUT).get("picks") or [])
    have = {p["id"] for p in picks}
    for sport in SPORTS:
        d = (desk.get("sports") or {}).get(sport) or {}
        for pk in picks_for_day(sport, d.get("board") or [], now):
            if pk["id"] not in have:           # logged once, at the first price seen after the news
                picks.append(pk)
                have.add(pk["id"])
    finals = {s: nm._finals(s) for s in SPORTS}
    picks = [nm.grade(p, finals[p["sport"].lower()]) for p in picks]
    picks.sort(key=lambda p: (p["game_date"], p["sport"], str(p.get("event_id"))))
    out = {
        "generated_at": now.astimezone(dt.timezone.utc).isoformat(timespec="seconds"),
        "paper_only": True,
        "definition": (f"Paper record, not bets. Every NBA and NHL game whose best side was worth "
                       f"{round(LOWER_BAR * 100)}% or more at the DraftKings price after the 5 PM ET news, but "
                       f"short of the desk's {round(nm._min_edge() * 100)}% bar. It tests whether a lower bar "
                       f"would beat the closing price."),
        "lower_bar_pct": round(LOWER_BAR * 100, 2),
        "bar_pct": round(nm._min_edge() * 100, 2),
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
    print(f"[lower_bar] {o['summary']['all']}")
