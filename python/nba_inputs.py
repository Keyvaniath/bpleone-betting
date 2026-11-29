"""NBA matchup inputs for the desk page (2026-11-29). The basketball twin of nhl_inputs.py / nfl_inputs.py.

For each NBA game today and tomorrow (Eastern) that has not started: points, field-goal %, three-point %,
threes made, free-throw attempts, rebounds, assists, turnovers, steals and blocks per game, record, and
each side's injury list (name, position, status, injury type).

Source: ESPN's public NBA endpoints (scoreboard, team statistics, injuries). Output: data/nba_inputs.json.

CONTEXT ONLY. The game-lines desk does not read this file: its NBA inputs are Elo and rotation-player
availability (game_lines_desk.py, nba_avail.py), and NBA leans wait for the 5 PM ET injury report.
Nothing here changes a pick, a grade or a price.
"""
import datetime as dt
import json
import os
import sys

from nhl_inputs import _get, _num, _et_today, archive

DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "data")
BASE = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
KEEP_STATUS = ("out", "day-to-day", "questionable", "doubtful", "suspension", "injured reserve")


def team_stats(team_id: str) -> dict:
    d = _get(f"{BASE}/teams/{team_id}/statistics")
    cats = ((d.get("results") or {}).get("stats") or {}).get("categories") or []
    raw = {s.get("name"): _num(s.get("value") if s.get("value") is not None else s.get("displayValue"))
           for c in cats for s in (c.get("stats") or [])}
    gp = raw.get("gamesPlayed")
    raw = {k: (round(v, 2) if isinstance(v, float) else v) for k, v in raw.items()}
    return {
        "gp": int(gp) if gp else None,
        "pts_pg": raw.get("avgPoints"), "fg_pct": raw.get("fieldGoalPct"), "tp_pct": raw.get("threePointPct"),
        "tpm_pg": raw.get("avgThreePointFieldGoalsMade"), "fta_pg": raw.get("avgFreeThrowsAttempted"),
        "reb_pg": raw.get("avgRebounds"), "ast_pg": raw.get("avgAssists"), "tov_pg": raw.get("avgTurnovers"),
        "stl_pg": raw.get("avgSteals"), "blk_pg": raw.get("avgBlocks"),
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
        rows.sort(key=lambda r: (0 if str(r["status"]).lower() == "out" else 1, str(r.get("name") or "")))
        out[str(t.get("id") or "")] = rows
        if t.get("displayName"):
            out["name:" + t["displayName"]] = rows
    return out


def run() -> dict:
    today = _et_today()
    try:
        inj, inj_ok = injuries_by_team(), True
    except Exception as e:                                   # noqa: BLE001
        print(f"[nba_inputs] injuries unavailable: {e}")
        inj, inj_ok = {}, False
    cache, games = {}, []
    for day in (today, today + dt.timedelta(days=1)):
        try:
            sb = _get(f"{BASE}/scoreboard?dates={day.strftime('%Y%m%d')}")
        except Exception as e:                               # noqa: BLE001
            print(f"[nba_inputs] scoreboard {day} unavailable: {e}")
            continue
        for ev in sb.get("events") or []:
            c = (ev.get("competitions") or [{}])[0]
            row = {"id": str(ev.get("id")), "date": day.isoformat(), "start": ev.get("date"),
                   "state": ((ev.get("status") or {}).get("type") or {}).get("state")}
            for comp in c.get("competitors") or []:
                tm = comp.get("team") or {}
                tid = str(tm.get("id") or "")
                if tid and tid not in cache:
                    try:
                        cache[tid] = team_stats(tid)
                    except Exception as e:                   # noqa: BLE001
                        print(f"[nba_inputs] stats {tm.get('abbreviation')} unavailable: {e}")
                        cache[tid] = {}
                rec = next((r.get("summary") for r in comp.get("records") or [] if r.get("type") in ("total", "ytd")), None)
                row[comp.get("homeAway")] = dict(cache.get(tid) or {}, abbr=tm.get("abbreviation"), name=tm.get("displayName"), record=rec,
                                                 injuries=(inj.get(tid) or inj.get("name:" + str(tm.get("displayName"))) or []) if inj_ok else None)
            if row.get("home") and row.get("away"):
                row["matchup"] = f"{row['away']['abbr']} @ {row['home']['abbr']}"
                games.append(row)
    _today = _et_today().isoformat()
    n_arch = archive("nba", games, _today)
    if n_arch:
        print(f"[nba_inputs] archived {n_arch} team snapshot(s) for {_today}")
    out = {"generated_at": dt.datetime.now(dt.timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds"),
           "source": "ESPN public NBA endpoints (scoreboard, team statistics, injuries)",
           "note": ("Context for the page only. The desk's NBA model inputs are Elo and rotation-player availability; "
                    "nothing in this file changes a pick, a grade or a price."),
           "injuries_available": inj_ok, "n_games": len(games), "games": games}
    with open(os.path.join(DATA_DIR, "nba_inputs.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1)
    print(f"[nba_inputs] {len(games)} games, {len(cache)} teams, injuries {'ok' if inj_ok else 'UNAVAILABLE'}")
    return out


if __name__ == "__main__":
    run()
    sys.exit(0)
