"""MLB season gate: which games count, and when the real season starts.

Why this exists (2026-12-15): the MLB Stats API schedule call the pipeline uses
(`/schedule?sportId=1&date=...`) returns EVERY MLB game on a date, spring
training ("S") and exhibitions ("E") included. Nothing filtered them, so from
Spring Training's first day (2027-02-19) the model would have priced split
squads, minor-league call-ups and two-inning starters off season-baseline
rates and logged picks -- the same flaw that retired 95 NFL preseason props
(August) and 71 NHL preseason picks (-24.4u, September). EdgeStat went live in
May 2026, so it has never run through a spring before.

Two layers, same as NFL / NHL:
  1. generator gate -- `is_counted_game` keeps only regular-season and
     postseason games (data_fetcher.fetch_today_schedule uses it);
  2. ledger safety net -- all_picks_tracker._void_preseason_mlb voids any MLB
     pick dated in the spring window (Feb 1 to the day before the opener),
     whatever produced it and whatever the result. The rule is the window,
     never the outcome.

Opening dates (MLB, Dec 2026 schedule release): Opening Night Wed 2027-03-24
(one game), Opening Day Thu 2027-03-25; Spring Training starts 2027-02-19.
Add next year's opener to MLB_OPENERS when MLB publishes it.
"""
from __future__ import annotations

import datetime as dt
from typing import Any, Dict, Optional

# MLB Stats API gameType codes that count: R regular season, F wild card,
# D division series, L league championship, W World Series.
# Not counted: S spring training, E exhibition, A All-Star game.
COUNTED_GAME_TYPES = frozenset({"R", "F", "D", "L", "W"})

# Season -> first regular-season game date (ISO). EdgeStat went live in May
# 2026, so 2027 is the first spring it meets.
MLB_OPENERS = {
    2027: "2027-03-24",
}

# Spring window starts Feb 1 (pitchers and catchers report mid-Feb; Spring
# Training games 2027 begin 2027-02-19). Nothing real is played Feb 1 - opener.
SPRING_WINDOW_START_MD = (2, 1)


def is_counted_game(game: Dict[str, Any]) -> bool:
    """True if an MLB Stats API schedule game is regular season or postseason.

    A game with NO gameType field is kept (older fixtures / cached payloads
    never carried it); the ledger window in all_picks_tracker still catches
    anything dated in spring.
    """
    gt = game.get("gameType")
    if gt is None:
        return True
    return str(gt).upper() in COUNTED_GAME_TYPES


def spring_window(season: int) -> Optional[tuple]:
    """(start_iso, opener_iso) for a season, or None if the opener is unknown."""
    opener = MLB_OPENERS.get(season)
    if not opener:
        return None
    m, d = SPRING_WINDOW_START_MD
    return (dt.date(season, m, d).isoformat(), opener)


def in_spring_window(date_iso: str) -> bool:
    """True if a YYYY-MM-DD date falls between Feb 1 and the day before that
    season's opener. Unknown seasons return False (fail open: no void without
    a published opener)."""
    d = str(date_iso or "")[:10]
    if len(d) != 10:
        return False
    try:
        season = int(d[:4])
    except ValueError:
        return False
    w = spring_window(season)
    return bool(w) and w[0] <= d < w[1]
