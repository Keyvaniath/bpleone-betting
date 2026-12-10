"""NFL matchup inputs for the desk page (2026-11-29). The football twin of nhl_inputs.py.

For each game of the current NFL week that has not started: points, total / passing / rushing yards per game,
third-down and red-zone touchdown rates, turnover differential, sacks taken and made, record, and each side's
injury list (name, position, status, injury type), quarterbacks first.

Source: ESPN's public NFL endpoints (scoreboard, team statistics, injuries). Output: data/nfl_inputs.json.

CONTEXT ONLY. The game-lines desk does not read this file: its NFL inputs are Elo and the starting quarterback
(game_lines_desk.py, nfl_qbs.py). Nothing here changes a pick, a grade or a price.
"""
import datetime as dt
import json
import os
import sys

from nhl_inputs import _get, _num, _et_today, archive

DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "data")
BASE = "https://site.api.espn.com/apis/site/v2/sports/football/nfl"
KEEP_STATUS = ("out", "injured reserve", "questionable", "doubtful", "suspension")
POS_ORDER = ["QB", "RB", "WR", "TE", "LT", "RT", "OT", "G", "C", "OL", "DE", "DT", "LB", "CB", "S", "K", "P"]


def team_stats(team_id: str) -> dict:
    d = _get(f"{BASE}/teams/{team_id}/statistics")
    cats = ((d.get("results") or {}).get("stats") or {}).get("categories") or []
    raw = {}
    for c in cats:
        for s in c.get("stats") or []:
            key = f"{c.get('name')}.{s.get('name')}"
            v = _num(s.get("value") if s.get("value") is not None else s.get("displayValue"))
            raw[key] = v
            raw.setdefault(s.get("name"), v)              # first category wins for a shared name
    raw = {k: (round(v, 2) if isinstance(v, float) else v) for k, v in raw.items()}
    gp = raw.get("teamGamesPlayed") or raw.get("gamesPlayed")
    pg = lambda k: round(raw[k] / gp, 2) if gp and raw.get(k) is not None else None
    return {
        "gp": int(gp) if gp else None,
        "pts_pg": raw.get("totalPointsPerGame"),
        "yds_pg": raw.get("yardsPerGame"),
        "pass_pg": raw.get("netPassingYardsPerGame"),
        "rush_pg": raw.get("rushingYardsPerGame"),
        "third_pct": raw.get("thirdDownConvPct"),
        "rz_td_pct": raw.get("redzoneTouchdownPct"),
        "to_diff": raw.get("turnOverDifferential"),
        "sacks_taken_pg": pg("passing.sacks"),
        "sacks_made_pg": pg("defensive.sacks"),
    }


def injuries_by_team() -> dict:
    out = {}
    for t in (_get(f"{BASE}/injuries").get("injuries") or []):
        rows = []
        for x in t.get("injuries") or []:
            st = str(x.get("status") or "")
            if st.lower() not in KEEP_STATUS:
                continue
            a = x.get("athlete") or {}
            det = x.get("details") or {}
            rows.append({"name": a.get("displayName"), "pos": (a.get("position") or {}).get("abbreviation"),
                         "status": st, "type": det.get("type") or None, "since": str(x.get("date") or "")[:10] or None})
        rank = lambda r: (POS_ORDER.index(r["pos"]) if r.get("pos") in POS_ORDER else len(POS_ORDER),
                          0 if str(r["status"]).lower() in ("out", "doubtful") else 1, str(r.get("name") or ""))
        rows.sort(key=rank)
        out[str(t.get("id") or "")] = rows
        if t.get("displayName"):
            out["name:" + t["displayName"]] = rows
    return out


def upcoming_events() -> list:
    """This week's games, or next week's when every game ESPN's default scoreboard lists is already played.
    (12/9 audit) ESPN keeps showing the finished week until Wednesday, so on Tuesdays this file had no games:
    the matchup panel was empty, no snapshot was archived (12/1 and 12/8 are missing) and nobody listed out
    was benched. Regular season runs 18 weeks (season type 2); after it, the postseason is type 3."""
    sb = _get(f"{BASE}/scoreboard")
    events = sb.get("events") or []
    is_pre = lambda ev: ((ev.get("status") or {}).get("type") or {}).get("state") == "pre"
    if any(is_pre(ev) for ev in events):
        return events
    try:
        week, stype = int((sb.get("week") or {}).get("number")), int((sb.get("season") or {}).get("type"))
    except (TypeError, ValueError):
        return events
    if stype == 2 and week >= 18:
        stype, week = 3, 0
    nxt = _get(f"{BASE}/scoreboard?seasontype={stype}&week={week + 1}")
    return (nxt.get("events") or []) or events


def run() -> dict:
    try:
        inj, inj_ok = injuries_by_team(), True
    except Exception as e:                                   # noqa: BLE001
        print(f"[nfl_inputs] injuries unavailable: {e}")
        inj, inj_ok = {}, False
    cache, games = {}, []
    try:
        events = upcoming_events()                           # this NFL week, or the next once this one is played
    except Exception as e:                                   # noqa: BLE001
        print(f"[nfl_inputs] scoreboard unavailable: {e}")
        events = []
    for ev in events:
        c = (ev.get("competitions") or [{}])[0]
        state = ((ev.get("status") or {}).get("type") or {}).get("state")
        if state != "pre":
            continue
        row = {"id": str(ev.get("id")), "start": ev.get("date"), "state": state}
        for comp in c.get("competitors") or []:
            tm = comp.get("team") or {}
            tid = str(tm.get("id") or "")
            if tid and tid not in cache:
                try:
                    cache[tid] = team_stats(tid)
                except Exception as e:                       # noqa: BLE001
                    print(f"[nfl_inputs] stats {tm.get('abbreviation')} unavailable: {e}")
                    cache[tid] = {}
            rec = next((r.get("summary") for r in comp.get("records") or [] if r.get("type") in ("total", "ytd")), None)
            row[comp.get("homeAway")] = dict(cache.get(tid) or {}, abbr=tm.get("abbreviation"), name=tm.get("displayName"), record=rec,
                                             injuries=(inj.get(tid) or inj.get("name:" + str(tm.get("displayName"))) or []) if inj_ok else None)
        if row.get("home") and row.get("away"):
            row["matchup"] = f"{row['away']['abbr']} @ {row['home']['abbr']}"
            games.append(row)
    games.sort(key=lambda g: str(g.get("start") or ""))
    _today = _et_today().isoformat()
    n_arch = archive("nfl", games, _today)
    if n_arch:
        print(f"[nfl_inputs] archived {n_arch} team snapshot(s) for {_today}")
    out = {"generated_at": dt.datetime.now(dt.timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds"),
           "source": "ESPN public NFL endpoints (scoreboard, team statistics, injuries)",
           "note": ("Context for the page only. The desk's NFL model inputs are Elo and the starting quarterback; "
                    "nothing in this file changes a pick, a grade or a price."),
           "injuries_available": inj_ok, "n_games": len(games), "games": games}
    with open(os.path.join(DATA_DIR, "nfl_inputs.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1)
    print(f"[nfl_inputs] {len(games)} games, {len(cache)} teams, injuries {'ok' if inj_ok else 'UNAVAILABLE'}")
    return out


if __name__ == "__main__":
    run()
    sys.exit(0)
