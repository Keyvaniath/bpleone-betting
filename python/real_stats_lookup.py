"""
EdgeStat -- unified real-stats lookup helper.

Wraps data/player_stats_<sport>.json (populated by espn_player_stats.py)
to give prop modules REAL per-game averages instead of hardcoded estimates.

Used by all new prop modules going forward. Pattern:

    from real_stats_lookup import get_player_stat
    ppg = get_player_stat("nba", "luka doncic", "pts_per_game",
                          fallback={"ppg": 28.5})

Returns dict with:
    {"value": float, "n_games": int, "source": "real" | "fallback"}

Caches the JSON load so multiple lookups in same process are fast.
"""
from __future__ import annotations

import os
import json
from typing import Any, Dict, Optional, Union


_DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "data")
_CACHE: Dict[str, Dict[str, Any]] = {}


def _key(name: str) -> str:
    """Name key tolerant of punctuation and suffixes: "de'aaron fox" ==
    "deaaron fox", "jaren jackson jr." == "jaren jackson jr", "j.t. miller"
    == "jt miller" (the hard-coded tables and ESPN disagree on all three)."""
    import re as _re
    n = _re.sub(r"[^a-z ]", "", str(name or "").lower())
    n = _re.sub(r"\s+(jr|sr|ii|iii|iv)$", "", n.strip())
    return _re.sub(r"\s+", " ", n).strip()


def _find(idx: Dict[str, Dict[str, Any]], name: str) -> Optional[Dict[str, Any]]:
    nm = (name or "").lower().strip()
    return idx.get(nm) or idx.get(_key(nm))


def _load_sport(sport: str) -> Dict[str, Dict[str, Any]]:
    """Return {player_name_lower: player_record}."""
    key = sport.lower()
    if key in _CACHE: return _CACHE[key]
    path = os.path.join(_DATA_DIR, f"player_stats_{key}.json")
    idx: Dict[str, Dict[str, Any]] = {}
    if os.path.exists(path):
        try:
            with open(path) as f: d = json.load(f)
            for p in (d.get("players") or []):
                nm = (p.get("name") or "").lower().strip()
                if nm:
                    idx[nm] = p
                    idx.setdefault(_key(nm), p)   # punctuation/suffix-free alias
        except Exception:
            pass
    _CACHE[key] = idx
    return idx


def get_player_stat(
    sport: str,
    player_name: str,
    stat_key: str,
    fallback: Optional[Union[float, int]] = None,
    min_games: int = 5,
) -> Dict[str, Any]:
    """Look up REAL per-game stat for player.

    Returns:
        {"value": float, "n_games": int, "source": "real" | "fallback" | "missing"}

    sport: "nba" | "wnba" | "nhl"
    stat_key: e.g. "pts_per_game", "reb_per_game", "ast_per_game",
              "threes_per_game", "shots_per_game", "goals_per_game"
    fallback: numeric default if real data missing or player has < min_games
    min_games: ignore real data if player has fewer logged games than this
    """
    idx = _load_sport(sport)
    rec = _find(idx, player_name)
    if rec:
        n_games = rec.get("n_games") or 0
        val = rec.get(stat_key)
        # BLENDED records (2026-10-23) are already shrunk toward last season by
        # games played (espn_player_stats.blend_record), so a small current
        # sample is safe -- the min_games floor only protected raw averages,
        # and it sent early-season players back to hard-coded 2024-25 tables.
        if val is not None and rec.get("blended"):
            return {"value": float(val), "n_games": n_games, "source": "blended"}
        if val is not None and n_games >= min_games:
            return {"value": float(val), "n_games": n_games, "source": "real"}
    if fallback is not None:
        return {"value": float(fallback), "n_games": 0, "source": "fallback"}
    return {"value": 0.0, "n_games": 0, "source": "missing"}


def get_player_record(sport: str, player_name: str) -> Optional[Dict[str, Any]]:
    """Return full ESPN player record or None."""
    idx = _load_sport(sport)
    return _find(idx, player_name)


def has_real_data(sport: str, player_name: str, min_games: int = 5) -> bool:
    rec = get_player_record(sport, player_name)
    return rec is not None and (rec.get("n_games") or 0) >= min_games


def coverage_report(sport: str) -> Dict[str, Any]:
    """Quick sanity check: how many players have N games of real data."""
    idx = _load_sport(sport)
    total = len(idx)
    with_5 = sum(1 for p in idx.values() if (p.get("n_games") or 0) >= 5)
    with_20 = sum(1 for p in idx.values() if (p.get("n_games") or 0) >= 20)
    return {
        "sport": sport,
        "total_players_indexed": total,
        "with_at_least_5_games": with_5,
        "with_at_least_20_games": with_20,
    }


if __name__ == "__main__":
    # Self-test: print coverage for each sport
    for sport in ("nba", "wnba", "nhl"):
        print(coverage_report(sport))
    # Spot-check a few stars
    for name, sport in [("luka doncic", "nba"), ("nikola jokic", "nba"),
                        ("aja wilson", "wnba"), ("connor mcdavid", "nhl")]:
        r = get_player_record(sport, name)
        if r:
            print(f"{name} ({sport}): {r.get('n_games')} games, {r.get('pts_per_game') or r.get('points_per_game')} ppg/pts")
        else:
            print(f"{name} ({sport}): NOT FOUND in ESPN data")


OUT_STATUSES = ("out", "injured reserve", "suspension")     # NOT day-to-day / questionable: they may play
OUT_MAX_AGE_H = 36                                          # an older injury file is not evidence about tonight


def players_out(sport: str, now=None) -> Dict[str, str]:
    """{name key: status} for players ESPN's injury list shows as Out / Injured Reserve / Suspension, from
    data/{sport}_inputs.json (python/{nhl,nfl,nba}_inputs.py, refreshed every heartbeat).

    (2026-11-29 audit) The prop generators pick players from hand-typed tables; one was still projecting saves
    for a goalie on injured reserve. A projection for a player who is listed out is wrong data, so those players
    are benched before any generator sees them. Fail-safe: a missing or stale (> OUT_MAX_AGE_H) file benches
    nobody, and day-to-day / questionable players are left alone."""
    import datetime as _dt
    import unicodedata as _ud
    try:
        with open(os.path.join(_DATA_DIR, f"{sport.lower()}_inputs.json"), encoding="utf-8") as f:
            doc = json.load(f)
        gen = _dt.datetime.fromisoformat(str(doc.get("generated_at")))
    except Exception:
        return {}
    now = now or _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None)
    if (now - gen).total_seconds() > OUT_MAX_AGE_H * 3600 or not doc.get("injuries_available", True):
        return {}
    out: Dict[str, str] = {}
    for g in doc.get("games") or []:
        for side in ("away", "home"):
            for x in ((g.get(side) or {}).get("injuries") or []):
                st = str(x.get("status") or "")
                if st.lower() in OUT_STATUSES and x.get("name"):
                    nm = _ud.normalize("NFKD", str(x["name"])).encode("ascii", "ignore").decode("ascii")
                    out[_key(nm)] = st
    return out


def _bench_out(sport: str, db: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    out = players_out(sport)
    if not out:
        return db
    for name, info in db.items():
        if isinstance(info, dict) and _key(name) in out:
            info["team"] = ""                              # an empty team matches no game: never projected
            info["benched_reason"] = f"listed {out[_key(name)]} on ESPN's injury list"
    return db


def apply_live_teams(sport: str, db: Dict[str, Dict[str, Any]],
                     to_code=None) -> Dict[str, Dict[str, Any]]:
    """Overwrite each hard-coded entry's `team` with the player's CURRENT team
    (live roster, generators' vocabulary) when the stats feed knows him. The
    static tables still carried 2024-25 teams -- Kevin Durant on PHX -- and
    every generator picks players by `info["team"] in (home, away)`, so a
    traded player was priced into the wrong game. Mutates and returns db."""
    idx = _load_sport(sport)
    if not idx:
        return _bench_out(sport, db)   # no live roster file: tables as they were, minus players listed out
    for name, info in db.items():
        if not isinstance(info, dict):
            continue
        rec = _find(idx, name)
        # to_code = the module's OWN team normalizer (the function its games go
        # through), so the player's team lands in exactly the module's vocab --
        # needed for WNBA, whose tables disagree on codes (CON/CONN, LV/LVA).
        code = to_code(rec["team"]) if (rec and to_code and rec.get("team")) else (rec or {}).get("team_model")
        if rec and code:
            info["team"] = code
        else:
            # On NO current roster (retired / unsigned -- Chris Paul, Fleury,
            # Suter were still being projected). An empty team matches no game.
            info["team"] = ""
            info["benched_reason"] = "not on a current roster (live feed)"
    return _bench_out(sport, db)
