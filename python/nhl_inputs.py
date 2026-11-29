"""NHL matchup inputs for the desk page (2026-11-29).

For each NHL game today and tomorrow (Eastern), the numbers a hockey bettor checks before a price:
goals for / against per game, shots for / against per game, shooting %, team save %, faceoff %,
power-play goals per game, record, and each side's injury list (name, position, status, injury type).

Source: ESPN's public NHL endpoints (scoreboard, team statistics, injuries). Output: data/nhl_inputs.json.

IMPORTANT: this file is CONTEXT for the page. The game-lines desk does NOT read it: the model's inputs are
still Elo, shots, the projected / confirmed goalie and rest (see game_lines_desk.py). Nothing here changes a
pick, a grade or a price. An input only enters the model after a walk-forward backtest says it helps.
"""
import datetime as dt
import json
import os
import sys
import urllib.request

DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "data")
BASE = "https://site.api.espn.com/apis/site/v2/sports/hockey/nhl"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/142.0.0.0 Safari/537.36"
KEEP_STATUS = ("out", "injured reserve", "day-to-day", "questionable", "doubtful", "suspension")


def _get(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


def _et_today() -> dt.date:
    try:
        from zoneinfo import ZoneInfo
        return dt.datetime.now(ZoneInfo("America/New_York")).date()
    except Exception:
        return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=5)).date()


def archive(sport: str, games: list, today: str) -> int:
    """Keep the FIRST snapshot of each team's season-to-date rates per Eastern day in
    data/{sport}_inputs_history.json ({date: {TEAM: {stat: value}}}).

    Why (2026-11-29): an input may enter a desk model only after a walk-forward backtest, and that needs each
    team's numbers AS THEY STOOD BEFORE each game. ESPN serves season-to-date totals as of now, so the past
    cannot be rebuilt later: the history has to be collected day by day, from today. First write of the day
    wins (never overwritten), teams are added as their games appear, and injuries are stored as a count of
    players listed out (the names are on the page, not in the archive)."""
    path = os.path.join(DATA_DIR, f"{sport}_inputs_history.json")
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except Exception:
        doc = {"sport": sport.upper(), "started": today, "days": {},
               "note": ("First snapshot per Eastern day of each team's season-to-date rates, for a future walk-forward "
                        "backtest. Collected forward from the start date; never back-filled.")}
    day = doc.setdefault("days", {}).setdefault(today, {})
    n = 0
    for g in games:
        if g.get("state") not in (None, "pre"):
            continue            # started or final: these totals may already include today's game (look-ahead)
        for side in ("away", "home"):
            t = g.get(side) or {}
            ab = t.get("abbr")
            if not ab or ab in day:
                continue
            row = {k: v for k, v in t.items() if k not in ("abbr", "name", "injuries") and v is not None}
            if t.get("injuries") is not None:
                row["n_out"] = len(t["injuries"])
            day[ab] = row
            n += 1
    if n:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(doc, f, separators=(",", ":"))
    return n


def _num(v):
    try:
        return float(str(v).replace(",", ""))
    except (TypeError, ValueError):
        return None


def team_stats(team_id: str) -> dict:
    """Season totals -> per-game rates. Missing numbers stay None (never a guess)."""
    d = _get(f"{BASE}/teams/{team_id}/statistics")
    cats = ((d.get("results") or {}).get("stats") or {}).get("categories") or []
    raw = {s.get("name"): _num(s.get("value") if s.get("value") is not None else s.get("displayValue"))
           for c in cats for s in (c.get("stats") or [])}
    raw = {k: (round(v, 3) if isinstance(v, float) else v) for k, v in raw.items()}
    gp = raw.get("games")
    pg = lambda k: round(raw[k] / gp, 2) if gp and raw.get(k) is not None else None
    sv = raw.get("savePct")
    return {
        "gp": int(gp) if gp else None,
        "gf_pg": pg("goals"), "ga_pg": pg("goalsAgainst"),
        "sf_pg": pg("shotsTotal"), "sa_pg": pg("shotsAgainst"),
        "sh_pct": raw.get("shootingPct"),
        "sv_pct": round(sv * 100, 1) if sv is not None and sv <= 1 else sv,
        "fo_pct": raw.get("faceoffPercent"),
        "ppg_pg": pg("powerPlayGoals"),
        "pim_pg": pg("penaltyMinutes"),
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
        out[str(t.get("id") or "")] = rows
        if t.get("displayName"):
            out["name:" + t["displayName"]] = rows
    return out


def run() -> dict:
    today = _et_today()
    try:
        inj = injuries_by_team()
        inj_ok = True
    except Exception as e:                                   # noqa: BLE001
        print(f"[nhl_inputs] injuries unavailable: {e}")
        inj, inj_ok = {}, False
    cache, games = {}, []
    for day in (today, today + dt.timedelta(days=1)):
        try:
            sb = _get(f"{BASE}/scoreboard?dates={day.strftime('%Y%m%d')}")
        except Exception as e:                               # noqa: BLE001
            print(f"[nhl_inputs] scoreboard {day} unavailable: {e}")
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
                        print(f"[nhl_inputs] stats {tm.get('abbreviation')} unavailable: {e}")
                        cache[tid] = {}
                rec = next((r.get("summary") for r in comp.get("records") or [] if r.get("type") in ("total", "ytd")), None)
                row[comp.get("homeAway")] = dict(cache.get(tid) or {}, abbr=tm.get("abbreviation"), name=tm.get("displayName"),
                                                 record=rec, injuries=(inj.get(tid) or inj.get("name:" + str(tm.get("displayName"))) or []) if inj_ok else None)
            if row.get("home") and row.get("away"):
                row["matchup"] = f"{row['away']['abbr']} @ {row['home']['abbr']}"
                games.append(row)
    n_arch = archive("nhl", games, today.isoformat())
    if n_arch:
        print(f"[nhl_inputs] archived {n_arch} team snapshot(s) for {today}")
    out = {"generated_at": dt.datetime.now(dt.timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds"),
           "source": "ESPN public NHL endpoints (scoreboard, team statistics, injuries)",
           "note": ("Context for the page only. The desk's model inputs are Elo, shots, the goalie and rest; "
                    "nothing in this file changes a pick, a grade or a price."),
           "injuries_available": inj_ok, "n_games": len(games), "games": games}
    with open(os.path.join(DATA_DIR, "nhl_inputs.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1)
    print(f"[nhl_inputs] {len(games)} games, {len(cache)} teams, injuries {'ok' if inj_ok else 'UNAVAILABLE'}")
    return out


if __name__ == "__main__":
    run()
    sys.exit(0)
