"""
EdgeStat -- how fast does the NBA moneyline price injury news? (study page, added 2026-12-22)

Each heartbeat this module saves DraftKings' NBA no-vig win chance for every upcoming game (free ESPN
odds, data/espn_odds.json) and watches ESPN's injury lists (data/nba_inputs.json). A "news moment" is
an hourly look where one or more players on a team are newly listed out or doubtful; several players in
one look count as one moment.

When a game starts, it is scored once:
  * event move   -- the team's win-chance change in the look where its first news moment appeared
                    (sign: positive = moved the way the news points, i.e. the team's chance fell)
  * control move -- the average change for the same team in the same game's quiet looks (no out/doubtful
                    change on that team within 3 h before to 1 h after)
plus the same-sign change 2-3 hours before and from 1 hour after to tip-off.

The page compares event and control game by game (one number per game), with a bootstrap range and a
sign test. It says what the data shows and its limits; it never suggests a bet and changes no pick or
desk (the NFL desk is untouched). Snapshots are about an hour apart, so it cannot tell whether the line
or the list moved first inside that hour.

Outputs: data/injury_pricing.json (page), data/injury_pricing_state.json (price paths + scored games)
"""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import random
import statistics as S
from typing import Dict, List, Optional

from line_move_news import _ts, injury_set, no_vig_home, KEY_STATUS

DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "data")
ODDS = os.path.join(DATA_DIR, "espn_odds.json")
INPUTS = os.path.join(DATA_DIR, "nba_inputs.json")
OUT = os.path.join(DATA_DIR, "injury_pricing.json")
STATE = os.path.join(DATA_DIR, "injury_pricing_state.json")

GAP_H = 3          # injury looks further apart than this can't date the news: re-baseline, log nothing
QUIET_BEFORE_H = 3 # control looks: no news for the team from 3 h before ...
QUIET_AFTER_H = 1  # ... to 1 h after
MIN_LEAD_H = 1     # a news moment must come at least 1 h before tip-off
FLAT = 0.0005      # moves smaller than 0.05 pts count as flat


def _iso(t: dt.datetime) -> str:
    return t.isoformat(timespec="seconds")


def _bad_news(prev: Dict[str, str], cur: Dict[str, str]) -> List[str]:
    return sorted(n for n, s in cur.items() if s in KEY_STATUS and prev.get(n) not in KEY_STATUS)


def _status_map(team: dict) -> Optional[Dict[str, str]]:
    s = injury_set(team)
    if s is None:
        return None
    return {n: st for n, st in s}


def _price_at(snaps: List[list], t: dt.datetime) -> Optional[float]:
    best = None
    for ts, p in snaps:
        if _ts(ts) <= t:
            best = p
        else:
            break
    return best


def _team_p(game: dict, team: str, p_home: Optional[float]) -> Optional[float]:
    if p_home is None:
        return None
    return p_home if team == game["home"] else 1 - p_home


def score_game(game: dict) -> Optional[dict]:
    """Score one finished game. Returns None when no team had a usable news moment."""
    snaps = game["snaps"]
    if len(snaps) < 3:
        return None
    looks = [_ts(t) for t, _ in snaps]
    start = _ts(game["start"])
    news = game.get("news", [])  # [{team, at, players}]
    best = None
    for ev in sorted(news, key=lambda e: e["at"]):
        t = _ts(ev["at"])
        if t >= start - dt.timedelta(hours=MIN_LEAD_H) or looks[0] > t - dt.timedelta(hours=3):
            continue
        team = ev["team"]
        f = lambda h: _team_p(game, team, _price_at(snaps, t + dt.timedelta(hours=h)))
        a, b, c, d = f(-3), f(-1), f(0), f(1)
        if None in (a, b, c, d):
            continue
        close = _team_p(game, team, snaps[-1][1])
        # control: same team, same game, quiet looks
        team_news = [_ts(e["at"]) for e in news if e["team"] == team]
        ctrl = []
        for i in range(1, len(snaps)):
            ti = looks[i]
            if ti > start - dt.timedelta(hours=MIN_LEAD_H):
                break
            if any(ti - dt.timedelta(hours=QUIET_BEFORE_H) <= tn <= ti + dt.timedelta(hours=QUIET_AFTER_H) for tn in team_news):
                continue
            p0 = _team_p(game, team, _price_at(snaps, ti - dt.timedelta(hours=1)))
            p1 = _team_p(game, team, snaps[i][1])
            if p0 is not None and p1 is not None:
                ctrl.append(p0 - p1)
        best = {"event_id": game["event_id"], "date": ev["at"][:10], "team": team, "players": ev["players"],
                "at": ev["at"], "matchup": game.get("matchup"),
                "before": round(a - b, 4), "same": round(b - c, 4), "next": round(c - d, 4), "after": round(d - close, 4),
                "control": round(S.mean(ctrl), 4) if ctrl else None, "n_control": len(ctrl)}
        break  # one news moment per game: the first usable one
    return best


def step(state: dict, odds: dict, inputs: dict, now: Optional[dt.datetime] = None) -> None:
    now = now or dt.datetime.utcnow()
    state.setdefault("games", {}); state.setdefault("inj", {}); state.setdefault("scored", [])
    # 1) injury changes -> news moments on upcoming games
    inj_at = _ts(inputs.get("generated_at")) if inputs.get("generated_at") else now
    last = state.get("inj_at")
    stale = bool(last) and (inj_at - _ts(last)) > dt.timedelta(hours=GAP_H)
    if inputs.get("injuries_available", True) and inputs.get("games") and (not last or inj_at > _ts(last)):
        state["inj_at"] = _iso(inj_at)
        for g in inputs.get("games") or []:
            for side in ("home", "away"):
                tm = g.get(side) or {}
                ab, cur = tm.get("abbr"), _status_map(tm)
                if not ab or cur is None:
                    continue
                prev = state["inj"].get(ab)
                if prev is not None and not stale:
                    bad = _bad_news(prev, cur)
                    if bad:
                        for gm in state["games"].values():
                            if ab in (gm["home"], gm["away"]) and inj_at < _ts(gm["start"]):
                                gm.setdefault("news", []).append({"team": ab, "at": _iso(inj_at), "players": bad})
                state["inj"][ab] = cur
    # 2) price paths
    t_odds = _ts(odds.get("generated_at")) if odds.get("generated_at") else now
    for g in odds.get("games") or []:
        if g.get("sport") != "NBA" or g.get("status") != "pre":
            continue
        m = g.get("market") or {}
        if m.get("placeholder_ml") or not m.get("ml_home") or not m.get("ml_away"):
            continue
        start = _ts(g.get("commence_time"))
        if t_odds >= start:
            continue
        eid = str(g.get("event_id"))
        gm = state["games"].setdefault(eid, {"event_id": eid, "home": g["home"], "away": g["away"],
                                              "matchup": g.get("matchup"), "start": _iso(start), "snaps": []})
        if not gm["snaps"] or _ts(gm["snaps"][-1][0]) < t_odds:
            gm["snaps"].append([_iso(t_odds), round(no_vig_home(m["ml_home"], m["ml_away"]), 4)])
    # 3) score and drop games that have started
    done_ids = {s["event_id"] for s in state["scored"]}
    for eid in [k for k, v in state["games"].items() if _ts(v["start"]) <= now]:
        gm = state["games"].pop(eid)
        if eid in done_ids:
            continue
        sc = score_game(gm)
        if sc:
            state["scored"].append(sc)


def _boot(v: List[float], n: int = 4000, seed: int = 7):
    rnd = random.Random(seed)
    m = sorted(S.mean(rnd.choices(v, k=len(v))) for _ in range(n))
    return round(100 * m[int(0.025 * n)], 2), round(100 * m[int(0.975 * n)], 2)


def _sign_p(k: int, n: int) -> Optional[float]:
    if n == 0:
        return None
    return round(sum(math.comb(n, i) for i in range(k, n + 1)) / 2 ** n, 4)


def _window(v: List[float]) -> dict:
    tw = sum(x > FLAT for x in v); ag = sum(x < -FLAT for x in v)
    return {"avg_pts": round(100 * S.mean(v), 2) if v else None, "toward": tw, "against": ag, "flat": len(v) - tw - ag}


def summary(scored: List[dict], now: dt.datetime) -> dict:
    rows = [r for r in scored if r.get("control") is not None]
    diff = [r["same"] - r["control"] for r in rows]
    out = {"generated_at": _iso(now), "sport": "NBA", "book": "DraftKings (ESPN free feed)",
           "n_games": len(rows), "first_date": min((r["date"] for r in rows), default=None),
           "last_date": max((r["date"] for r in rows), default=None)}
    if len(rows) < 5:
        out.update(verdict="too_few", headline="Not enough games scored yet.")
        return out
    k = sum(x > FLAT for x in diff); n = sum(abs(x) > FLAT for x in diff)
    lo, hi = _boot(diff)
    p = _sign_p(k, n)
    out["same_look"] = {"event_avg_pts": round(100 * S.mean(r["same"] for r in rows), 2),
                        "control_avg_pts": round(100 * S.mean(r["control"] for r in rows), 2),
                        "diff_avg_pts": round(100 * S.mean(diff), 2), "diff_range_95": [lo, hi],
                        "games_bigger": k, "games_smaller": n - k, "sign_test_p": p}
    out["windows"] = {"before": _window([r["before"] for r in rows]), "same": _window([r["same"] for r in rows]),
                      "next": _window([r["next"] for r in rows]), "after": _window([r["after"] for r in rows])}
    holds = lo > 0 and p is not None and p < 0.05
    out["verdict"] = "holds" if holds else "not_yet"
    out["headline"] = (
        "In the look where ESPN newly lists a player out or doubtful, the line moves against that team "
        "more than it does in the same game's quiet hours."
        if holds else
        "The line tends to move against a team in the look where its player is newly listed, but with this "
        "many games the gap over quiet hours isn't clear of chance yet.")
    out["recent"] = sorted(rows, key=lambda r: r["at"], reverse=True)[:12]
    return out


def _load(path: str, default):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return default


def run() -> dict:
    now = dt.datetime.utcnow()
    state = _load(STATE, {})
    step(state, _load(ODDS, {}), _load(INPUTS, {}), now)
    out = summary(state["scored"], now)
    with open(STATE, "w") as f:
        json.dump(state, f, separators=(",", ":"))
    with open(OUT, "w") as f:
        json.dump(out, f, indent=1)
    return out


if __name__ == "__main__":
    o = run()
    print(f"injury_pricing: {o['n_games']} games scored, verdict {o['verdict']}")
