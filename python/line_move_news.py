"""
EdgeStat -- NBA line moves with the injury news just before them (2026-12-22).

Each heartbeat compares DraftKings' NBA moneyline (free ESPN odds, data/espn_odds.json) with the last
snapshot this module saw. When the home team's no-vig win chance moves MOVE_PTS or more between two
snapshots, the move is logged with any out/doubtful change on either team's injury list
(data/nba_inputs.json) from LOOKBACK_H before the previous snapshot up to now.

It says "news just before the move", never that the news caused it: snapshots are about an hour apart
and there is no betting-volume data. Information only. This module reads the odds and injury files and
writes its own two files; it changes no pick and no desk (the NFL desk is untouched).

The Dec 22 check on the stored history (Dec 15-22, NBA) is kept in the output as `check`: moves were far
more likely than quiet hours to have out/doubtful news just before them, and in most of those the line
moved the way the news pointed. NHL was left out: its injury list changes constantly and goalie starts
aren't in it, so matches there would mostly be coincidence.

Outputs: data/line_move_news.json (page), data/line_move_news_state.json (last snapshots + news log)
"""
from __future__ import annotations

import datetime as dt
import json
import os
from typing import Dict, List, Optional, Tuple

DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "data")
ODDS = os.path.join(DATA_DIR, "espn_odds.json")
INPUTS = os.path.join(DATA_DIR, "nba_inputs.json")
OUT = os.path.join(DATA_DIR, "line_move_news.json")
STATE = os.path.join(DATA_DIR, "line_move_news_state.json")

MOVE_PTS = 0.025        # 2.5 points of no-vig win chance between two snapshots
LOOKBACK_H = 2          # news counted from 2 h before the previous snapshot up to the move
KEEP_DAYS = 3           # moves and news kept for the page
REFRESH_H = 3           # re-anchor a game's snapshot at least this often even if unchanged
KEY_STATUS = ("out", "doubtful")

CHECK = {  # replay of this module over git history of espn_odds.json + nba_inputs.json, Dec 15-22 (run Dec 22, 2026)
    "period": "Dec 15-22, 2026", "sport": "NBA", "n_moves": 30, "n_moves_key_news": 15,
    "n_direction_agrees": 11, "n_quiet_windows": 249, "n_quiet_key_news": 45, "snapshot_gap_median_h": 1.0,
}


def _ts(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(str(s).replace("Z", "").split("+")[0])


def no_vig_home(ml_home: float, ml_away: float) -> float:
    p = lambda o: (-o / (-o + 100.0)) if o < 0 else 100.0 / (o + 100.0)
    h, a = p(float(ml_home)), p(float(ml_away))
    return h / (h + a)


def injury_set(team: dict) -> Optional[List[List[str]]]:
    inj = team.get("injuries")
    if inj is None:
        return None
    return sorted([[str(x.get("name") or ""), str(x.get("status") or "").lower()] for x in inj if x.get("name")])


def key_items(team: str, prev: List[List[str]], cur: List[List[str]]) -> List[dict]:
    """Out/doubtful changes only, each with the side it points to (-1 hurts this team, +1 helps it)."""
    p = {n: s for n, s in prev}
    c = {n: s for n, s in cur}
    out = []
    for n in sorted(set(p) | set(c)):
        was, now = p.get(n), c.get(n)
        if was == now:
            continue
        if now in KEY_STATUS and was not in KEY_STATUS:
            out.append({"team": team, "player": n, "text": f"{n} now {now}", "hurts": team})
        elif was in KEY_STATUS and now not in KEY_STATUS:
            txt = f"{n} upgraded to {now}" if now else f"{n} off the injury list"
            out.append({"team": team, "player": n, "text": txt, "helps": team})
    return out


def news_between(log: List[dict], teams: Tuple[str, str], lo: dt.datetime, hi: dt.datetime) -> List[dict]:
    return [dict(x, at=x["at"]) for x in log if x["team"] in teams and lo < _ts(x["at"]) <= hi]


def agrees(item: dict, home: str, home_up: bool) -> bool:
    favours_home = (item.get("helps") == home) or (item.get("hurts") not in (None, home))
    return favours_home == home_up


def step(state: dict, odds: dict, inputs: dict, now: Optional[dt.datetime] = None, keep_days: int = KEEP_DAYS) -> List[dict]:
    """Advance one heartbeat. Mutates state; returns the new moves."""
    now = now or dt.datetime.utcnow()
    state.setdefault("odds", {}); state.setdefault("inj", {}); state.setdefault("log", [])
    state.setdefault("moves", []); state.setdefault("counts", {"moves": 0, "moves_key_news": 0, "agree": 0, "quiet": 0, "quiet_key_news": 0})
    # 1) injury changes, stamped with the injury file's own time
    inj_at = _ts(inputs.get("generated_at")) if inputs.get("generated_at") else now
    last_inj = state.get("inj_at")
    stale = bool(last_inj) and (inj_at - _ts(last_inj)) > dt.timedelta(hours=REFRESH_H)  # long gap: re-baseline, log nothing
    if inputs.get("injuries_available", True) and inputs.get("games"):
        state["inj_at"] = inj_at.isoformat(timespec="seconds")
        for g in inputs.get("games") or []:
            for side in ("home", "away"):
                tm = g.get(side) or {}
                ab, cur = tm.get("abbr"), injury_set(tm)
                if not ab or cur is None:
                    continue
                prev = state["inj"].get(ab)
                if prev is not None and prev != cur and not stale:
                    for it in key_items(ab, prev, cur):
                        state["log"].append(dict(it, at=inj_at.isoformat(timespec="seconds")))
                state["inj"][ab] = cur
    # 2) line moves since each game's last snapshot
    t_odds = _ts(odds.get("generated_at")) if odds.get("generated_at") else now
    new = []
    for g in odds.get("games") or []:
        if g.get("sport") != "NBA" or g.get("status") != "pre":
            continue
        m = g.get("market") or {}
        if m.get("placeholder_ml") or not m.get("ml_home") or not m.get("ml_away"):
            continue
        start = _ts(g.get("commence_time"))
        if t_odds >= start:
            continue
        eid, p = str(g.get("event_id")), round(no_vig_home(m["ml_home"], m["ml_away"]), 4)
        last = state["odds"].get(eid)
        if last:
            t0, p0 = _ts(last["t"]), last["p"]
            lo = t0 - dt.timedelta(hours=LOOKBACK_H)
            shown = {(x["player"], x["text"], x["at"]) for mv0 in state["moves"] if mv0["event_id"] == eid for x in mv0["news"]}
            news = [x for x in news_between(state["log"], (g["home"], g["away"]), lo, max(t_odds, inj_at))
                    if (x["player"], x["text"], x["at"]) not in shown]
            c = state["counts"]
            if abs(p - p0) >= MOVE_PTS:
                up = p > p0
                ag = [x for x in news if agrees(x, g["home"], up)]
                c["moves"] += 1; c["moves_key_news"] += bool(news); c["agree"] += bool(ag)
                mv = {"event_id": eid, "matchup": g.get("matchup"), "home": g["home"], "away": g["away"],
                      "start": start.isoformat(timespec="minutes"), "from_at": last["t"], "at": t_odds.isoformat(timespec="seconds"),
                      "home_from": p0, "home_to": p, "news": news, "news_agrees": bool(ag)}
                state["moves"].append(mv); new.append(mv)
            elif p != p0:
                c["quiet"] += 1; c["quiet_key_news"] += bool(news)
        if not last or last["p"] != p or (t_odds - _ts(last["t"])) >= dt.timedelta(hours=REFRESH_H):
            state["odds"][eid] = {"t": t_odds.isoformat(timespec="seconds"), "p": p, "start": start.isoformat(timespec="minutes")}
    # 3) trim
    cut = now - dt.timedelta(days=keep_days)
    state["log"] = [x for x in state["log"] if _ts(x["at"]) >= cut - dt.timedelta(hours=LOOKBACK_H + REFRESH_H)]
    state["moves"] = [x for x in state["moves"] if _ts(x["at"]) >= cut]
    state["odds"] = {k: v for k, v in state["odds"].items() if _ts(v["start"]) >= cut}
    return new


def page(state: dict, now: dt.datetime) -> dict:
    moves = sorted(state.get("moves", []), key=lambda x: x["at"], reverse=True)
    return {"generated_at": now.isoformat(timespec="seconds"), "sport": "NBA", "move_pts": MOVE_PTS * 100,
            "lookback_h": LOOKBACK_H, "moves": moves[:60], "counts": state.get("counts", {}), "check": CHECK}


def _load(path: str, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def run() -> dict:
    now = dt.datetime.utcnow()
    state = _load(STATE, {})
    odds, inputs = _load(ODDS, {}), _load(INPUTS, {})
    new = step(state, odds, inputs, now)
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=1)
    out = page(state, now)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1)
    print(f"[line_move_news] {len(new)} new NBA moves, {len(out['moves'])} on the page")
    return out


if __name__ == "__main__":
    run()
