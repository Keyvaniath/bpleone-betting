"""MLB Opening Day dry run: is every MLB feed ready to price the first real slate?

Run it a few days before the opener (2027: around Fri Mar 19 - Sat Mar 20,
Opening Night is Wed 2027-03-24). It is read-only: it fetches, checks and
prints a report, writes nothing the site serves, and spends no paid API
credits (The Odds API is not called; its key is never read).

Checks (each ok / warn / fail):
  1. opener_known      MLB_OPENERS has this season's opener and it is ahead
  2. gate_today        today's schedule: spring games exist but the pipeline sees none
  3. opener_schedule   the opener date has regular-season games the pipeline keeps
  4. opener_probables  probable pitchers posted for opener games (warn if not yet)
  5. pitcher_stats     last season's MLB Stats API line for an opener starter
  6. team_stats        last season's team hitting/pitching line
  7. statcast          Baseball Savant leaderboard for last season
  8. weather           Open-Meteo forecast for an opener park
  9. espn_board        ESPN MLB scoreboard for the opener date (odds may post late: warn)
 10. bovada            Bovada MLB coupon reachable (fallback odds source)
 11. window_edges      spring window ends the day before the opener

Usage:
  python mlb_opening_dry_run.py             # checks against MLB_OPENERS[this year]
  python mlb_opening_dry_run.py --opener 2027-03-24
Exit code 1 if any check FAILS (warns don't fail the run).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from typing import Any, Callable, Dict, List, Optional, Tuple

try:
    import requests
except Exception:  # pragma: no cover
    requests = None  # type: ignore

from mlb_season import (MLB_OPENERS, drop_uncounted, espn_event_counts,
                        in_spring_window, today_et_iso)

MLB = "https://statsapi.mlb.com/api/v1"
ESPN_MLB = "https://site.api.espn.com/apis/site/v2/sports/baseball/mlb/scoreboard"
UA = {"User-Agent": "Mozilla/5.0 (EdgeStat dry run)"}

Result = Tuple[str, str]   # (status, detail)


def _json(url: str, **params) -> Any:
    r = requests.get(url, params=params or None, headers=UA, timeout=20)
    r.raise_for_status()
    return r.json()


def _games(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [g for d in payload.get("dates") or [] for g in d.get("games") or []]


class DryRun:
    def __init__(self, opener: str, today: str):
        self.opener = opener
        self.today = today
        self.season = int(opener[:4])
        self.opener_games: List[Dict[str, Any]] = []

    # 1
    def opener_known(self) -> Result:
        listed = MLB_OPENERS.get(self.season)
        if not listed:
            return "fail", f"no {self.season} opener in mlb_season.MLB_OPENERS"
        if listed != self.opener:
            return "warn", f"checking {self.opener} but MLB_OPENERS says {listed}"
        if self.today > listed:
            return "warn", f"opener {listed} has passed"
        return "ok", f"opener {listed}, {(dt.date.fromisoformat(listed) - dt.date.fromisoformat(self.today)).days} days out"

    # 2
    def gate_today(self) -> Result:
        import data_fetcher as df
        raw = _games(_json(f"{MLB}/schedule", sportId=1, date=self.today))
        kept = df.fetch_today_schedule(self.today)
        types = sorted({str(g.get("gameType")) for g in raw})
        if in_spring_window(self.today):
            if kept:
                return "fail", f"{len(kept)} game(s) kept in the spring window (types {types})"
            return "ok", f"{len(raw)} spring/exhibition game(s) today, pipeline keeps 0 (types {types})"
        return "ok", f"outside the spring window; {len(kept)} of {len(raw)} game(s) kept"

    # 3
    def opener_schedule(self) -> Result:
        payload = _json(f"{MLB}/schedule", sportId=1, date=self.opener, hydrate="probablePitcher,venue")
        raw = _games(payload)
        self.opener_games = _games(drop_uncounted(payload))
        if not self.opener_games:
            return "fail", f"no regular-season games on {self.opener} ({len(raw)} raw)"
        mus = ", ".join(f"{g['teams']['away']['team']['name']} @ {g['teams']['home']['team']['name']}"
                        for g in self.opener_games[:3])
        return "ok", f"{len(self.opener_games)} game(s) on {self.opener}: {mus}"

    # 4
    def opener_probables(self) -> Result:
        if not self.opener_games:
            return "warn", "no opener games to check"
        n_slots = 2 * len(self.opener_games)
        n = sum(1 for g in self.opener_games for s in ("home", "away")
                if (g["teams"][s].get("probablePitcher") or {}).get("id"))
        if n == 0:
            return "warn", "no probable pitchers posted yet (teams name them late March)"
        return ("ok" if n == n_slots else "warn"), f"{n} of {n_slots} probable pitchers posted"

    def _a_starter(self) -> Optional[int]:
        for g in self.opener_games:
            for s in ("home", "away"):
                pid = (g["teams"][s].get("probablePitcher") or {}).get("id")
                if pid:
                    return int(pid)
        return None

    # 5
    def pitcher_stats(self) -> Result:
        pid = self._a_starter() or 543037   # fallback: a long-time MLB starter id
        data = _json(f"{MLB}/people/{pid}/stats", stats="season", group="pitching", season=self.season - 1)
        splits = ((data.get("stats") or [{}])[0].get("splits")) or []
        if not splits:
            return "warn", f"no {self.season - 1} pitching line for player {pid} (may be a rookie)"
        st = splits[0].get("stat") or {}
        return "ok", f"player {pid}: {st.get('inningsPitched')} IP, ERA {st.get('era')} in {self.season - 1}"

    # 6
    def team_stats(self) -> Result:
        tid = (self.opener_games[0]["teams"]["home"]["team"]["id"] if self.opener_games else 119)
        data = _json(f"{MLB}/teams/{tid}/stats", stats="season", group="hitting,pitching", season=self.season - 1)
        groups = {s.get("group", {}).get("displayName"): s for s in data.get("stats") or []}
        if not all(groups.get(k, {}).get("splits") for k in ("hitting", "pitching")):
            return "fail", f"team {tid}: missing {self.season - 1} hitting or pitching line"
        return "ok", f"team {tid}: {self.season - 1} hitting and pitching lines present"

    # 7
    def statcast(self) -> Result:
        import statcast as sc
        board = sc.pitcher_leaderboard(self.season - 1) or {}
        if len(board) < 100:
            return "fail", f"Savant {self.season - 1} pitcher leaderboard has {len(board)} rows"
        return "ok", f"Savant {self.season - 1} pitcher leaderboard: {len(board)} rows"

    # 8
    def weather(self) -> Result:
        import weather as w
        venue = None
        if self.opener_games:
            venue = (self.opener_games[0].get("venue") or {}).get("name")
        if venue not in w.PARKS:
            venue = next(iter(w.PARKS))
        r = requests.get("https://api.open-meteo.com/v1/forecast", params={
            "latitude": w.PARKS[venue]["lat"], "longitude": w.PARKS[venue]["lon"],
            "hourly": "temperature_2m,wind_speed_10m", "forecast_days": 1,
        }, timeout=20)
        r.raise_for_status()
        n = len((r.json().get("hourly") or {}).get("time") or [])
        return ("ok" if n else "fail"), f"Open-Meteo at {venue}: {n} hourly rows"

    # 9
    def espn_board(self) -> Result:
        data = _json(ESPN_MLB, dates=self.opener.replace("-", ""))
        events = data.get("events") or []
        kept = [e for e in events if espn_event_counts(e)]
        if not kept:
            return "warn", f"ESPN lists {len(events)} event(s) for {self.opener}, 0 regular-season yet"
        with_odds = sum(1 for e in kept if ((e.get("competitions") or [{}])[0].get("odds")))
        status = "ok" if with_odds else "warn"
        return status, f"ESPN: {len(kept)} opener game(s), {with_odds} with DraftKings odds (odds post close to game day)"

    # 10
    def bovada(self) -> Result:
        import bovada as bv
        raw = bv.fetch_raw()
        n = len(bv._extract_events(raw)) if raw else 0
        if not raw:
            return "warn", "Bovada MLB coupon unreachable or empty (fallback only)"
        return "ok", f"Bovada MLB coupon: {n} event(s)"

    # 11
    def window_edges(self) -> Result:
        day_before = (dt.date.fromisoformat(self.opener) - dt.timedelta(days=1)).isoformat()
        if in_spring_window(day_before) and not in_spring_window(self.opener):
            return "ok", f"picks blocked through {day_before}, open on {self.opener}"
        return "fail", "spring window does not end the day before the opener"

    def run(self) -> List[Dict[str, Any]]:
        checks: List[Tuple[str, Callable[[], Result]]] = [
            ("opener_known", self.opener_known), ("gate_today", self.gate_today),
            ("opener_schedule", self.opener_schedule), ("opener_probables", self.opener_probables),
            ("pitcher_stats", self.pitcher_stats), ("team_stats", self.team_stats),
            ("statcast", self.statcast), ("weather", self.weather),
            ("espn_board", self.espn_board), ("bovada", self.bovada),
            ("window_edges", self.window_edges),
        ]
        out = []
        for name, fn in checks:
            try:
                status, detail = fn()
            except Exception as e:
                status, detail = "fail", f"{type(e).__name__}: {e}"[:300]
            out.append({"check": name, "status": status, "detail": detail})
        return out


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--opener", help="opener date YYYY-MM-DD (default: MLB_OPENERS for this year)")
    ap.add_argument("--json", help="also write the report to this path")
    a = ap.parse_args(argv)
    today = today_et_iso()
    opener = a.opener or MLB_OPENERS.get(int(today[:4])) or MLB_OPENERS[max(MLB_OPENERS)]
    if requests is None:
        print("requests is not installed")
        return 1
    rows = DryRun(opener, today).run()
    icon = {"ok": "PASS", "warn": "WARN", "fail": "FAIL"}
    print(f"MLB Opening Day dry run -- today {today}, opener {opener}")
    for r in rows:
        print(f"  {icon[r['status']]:4}  {r['check']:17} {r['detail']}")
    n_fail = sum(r["status"] == "fail" for r in rows)
    n_warn = sum(r["status"] == "warn" for r in rows)
    print(f"{len(rows) - n_fail - n_warn} pass, {n_warn} warn, {n_fail} fail")
    if a.json:
        with open(a.json, "w") as f:
            json.dump({"run_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                       "today_et": today, "opener": opener, "checks": rows}, f, indent=2)
    return 1 if n_fail else 0


if __name__ == "__main__":
    sys.exit(main())
