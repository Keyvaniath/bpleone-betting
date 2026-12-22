"""
EdgeStat -- edge check: does each desk beat the closing price? (2026-12-22)

One read-only page answers the question the NFL review asked by hand on Dec 16: for every desk's logged
picks (ledger source <sport>_game_ml) and for the NBA/NHL near-miss paper record, how did the logged
DraftKings price compare with DraftKings' last pre-game price (the close)?

Closing-line value (CLV) settles far faster than wins and losses: a few dozen picks say more about it than a
season of results. The test is the same one used in the Dec 16 review:
  - only closes taken within CLOSE_STALE_MIN of the start count (game_lines_desk._close_early),
  - value at the close = the logged price's expected value at the close's no-vig probability,
  - a 90% range for the average value comes from a seeded bootstrap, so the page never flickers,
  - the verdict needs MIN_CLOSES real closes; then "beats the close" only if the whole range is above zero.

This module only READS the ledger, the near-miss record and the DraftKings line files. It changes nothing on
any desk (the NFL desk stays a paper test until the season ends Jan 3, 2027; a check is set for Jan 5).

Output: data/edge_check.json
"""
from __future__ import annotations

import datetime as dt
import json
import os
import random
import statistics
from typing import Any, Dict, List, Optional

import game_lines_desk as G

DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "data")
OUT = os.path.join(DATA_DIR, "edge_check.json")
DESKS = ("nfl", "nba", "nhl")
NEAR_MISS_SPORTS = ("nba", "nhl")
MIN_CLOSES = 50          # the bar the Dec 16 review set for judging a desk
EARLY_LOOK = 30          # below this, say "too few" without a range
BOOT_N = 4000
BOOT_SEED = 20261222


def _load(name: str) -> Dict[str, Any]:
    try:
        with open(os.path.join(DATA_DIR, name), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _parse(ts: Any) -> Optional[dt.datetime]:
    try:
        t = dt.datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def close_value(side: str, price: Any, ev: Dict[str, Any], now: dt.datetime) -> Optional[Dict[str, Any]]:
    """The logged price against the event's close: None until the game has started with a priced close."""
    c = ev.get("close") or {}
    start = _parse(ev.get("commence"))
    if start is None or start > now:
        return None
    fair_home = G._no_vig(c.get("ml_home"), c.get("ml_away"))
    d_logged = G._dec(price)
    close_px = c.get("ml_home") if side == "home" else c.get("ml_away")
    d_close = G._dec(close_px)
    if fair_home is None or not d_logged or not d_close:
        return None
    p_fair = fair_home if side == "home" else 1 - fair_home
    return {"ev": p_fair * d_logged - 1,                     # value of our price at the no-vig close
            "pts": (1 / d_close - 1 / d_logged) * 100,       # implied-probability points better than the close
            "early": bool(G._close_early(ev)),
            "close_price": close_px}


def boot_range(xs: List[float], n: int = BOOT_N, seed: int = BOOT_SEED) -> Optional[List[float]]:
    """5th and 95th percentile of the bootstrapped mean (seeded: the same data always gives the same range)."""
    if len(xs) < 2:
        return None
    rng = random.Random(seed)
    k = len(xs)
    means = sorted(sum(rng.choices(xs, k=k)) / k for _ in range(n))
    return [means[int(0.05 * n)], means[int(0.95 * n) - 1]]


def verdict(n_real: int, ev_range: Optional[List[float]]) -> Dict[str, str]:
    if n_real < EARLY_LOOK:
        return {"code": "too_few", "text": f"Too few closes to judge yet ({n_real} of {MIN_CLOSES})."}
    if ev_range and ev_range[0] > 0:
        code, text = "beats", "Beats the close: the whole 90% range of value at the close is above zero."
    elif ev_range and ev_range[1] < 0:
        code, text = "behind", "Does not beat the close: the whole 90% range of value at the close is below zero."
    else:
        code, text = "unproven", "Unproven: the 90% range of value at the close still includes zero."
    if n_real < MIN_CLOSES:
        text += f" Early look, {n_real} of the {MIN_CLOSES} closes the test needs."
        code += "_early"
    return {"code": code, "text": text}


def summarize(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """rows: {result: 'W'|'L'|None, dec, cv (close_value or None)}"""
    settled = [r for r in rows if r.get("result") in ("W", "L")]
    wins = sum(1 for r in settled if r["result"] == "W")
    units = sum((r["dec"] - 1) if r["result"] == "W" else -1.0 for r in settled)
    played = [r for r in rows if r.get("cv")]
    real = [r["cv"] for r in played if not r["cv"]["early"]]
    early = [r["cv"] for r in played if r["cv"]["early"]]
    evs = [c["ev"] for c in real]
    pts = [c["pts"] for c in real]
    rng = boot_range(evs)
    exp_units = sum(r["cv"]["ev"] for r in settled if r.get("cv") and not r["cv"]["early"])
    act_units = sum((r["dec"] - 1) if r["result"] == "W" else -1.0 for r in settled if r.get("cv") and not r["cv"]["early"])
    v = verdict(len(real), rng)
    return {
        "n_logged": len(rows), "n_settled": len(settled), "wins": wins, "losses": len(settled) - wins,
        "units": round(units, 2),
        "n_real_close": len(real), "n_early_close": len(early), "min_closes": MIN_CLOSES,
        "avg_clv_pts": round(statistics.mean(pts), 2) if pts else None,
        "median_clv_pts": round(statistics.median(pts), 2) if pts else None,
        "beat_close_pct": round(100 * sum(1 for x in pts if x > 0) / len(pts), 1) if pts else None,
        "avg_value_pct": round(100 * statistics.mean(evs), 2) if evs else None,
        "value_range90_pct": [round(100 * rng[0], 2), round(100 * rng[1], 2)] if rng else None,
        "expected_units_at_close": round(exp_units, 2) if real else None,
        "actual_units_same_bets": round(act_units, 2) if real else None,
        "verdict": v["code"], "verdict_text": v["text"],
    }


def _lines(sport: str) -> Dict[str, Any]:
    ev = _load(f"dk_lines_{sport}.json").get("events") or {}
    if isinstance(ev, list):
        ev = {str(e.get("event_id") or e.get("id")): e for e in ev}
    return ev


def desk_rows(sport: str, ledger: List[Dict[str, Any]], lines: Dict[str, Any], now: dt.datetime) -> List[Dict[str, Any]]:
    out = []
    for p in ledger:
        if p.get("source") != f"{sport}_game_ml" or p.get("voided"):
            continue
        side = "home" if str(p.get("market", "")).upper().endswith("HOME") else "away"
        res = p.get("result")
        res = "W" if p.get("settled") and res in ("won", "win") else ("L" if p.get("settled") and res in ("lost", "loss") else None)
        out.append({"result": res, "dec": G._dec(p.get("book_american")) or 0.0,
                    "cv": close_value(side, p.get("book_american"), lines.get(str(p.get("event_id") or "")) or {}, now)})
    return out


def near_miss_rows(sport: str, picks: List[Dict[str, Any]], lines: Dict[str, Any], now: dt.datetime) -> List[Dict[str, Any]]:
    out = []
    for p in picks:
        if str(p.get("sport", "")).lower() != sport:
            continue
        out.append({"result": p.get("result") if p.get("result") in ("W", "L") else None,
                    "dec": G._dec(p.get("book_american")) or 0.0,
                    "cv": close_value(p.get("side") or "home", p.get("book_american"),
                                      lines.get(str(p.get("event_id") or "")) or {}, now)})
    return out


def run(now: Optional[dt.datetime] = None) -> Dict[str, Any]:
    now = now or dt.datetime.now(dt.timezone.utc)
    ledger = list(_load("all_picks_ledger.json").get("picks") or [])
    near = list(_load("near_miss_record.json").get("picks") or [])
    lower = list(_load("lower_bar_record.json").get("picks") or [])
    lines = {s: _lines(s) for s in set(DESKS) | set(NEAR_MISS_SPORTS)}
    desks = {s.upper(): summarize(desk_rows(s, ledger, lines[s], now)) for s in DESKS}
    nm = {s.upper(): summarize(near_miss_rows(s, near, lines[s], now)) for s in NEAR_MISS_SPORTS}
    lb = {s.upper(): summarize(near_miss_rows(s, lower, lines[s], now)) for s in NEAR_MISS_SPORTS}
    out = {
        "generated_at": now.astimezone(dt.timezone.utc).isoformat(timespec="seconds"),
        "definition": ("Does each desk's logged DraftKings price beat DraftKings' last price before the game? Only "
                       "closes taken within an hour of the start count. Value at the close is the logged price's "
                       "expected value at the close's no-vig odds. Analysis only: no bets are placed."),
        "min_closes": MIN_CLOSES,
        "desks": desks,
        "near_miss": nm,
        "lower_bar": lb,
        "paper_only": True,
    }
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1)
    os.replace(tmp, OUT)
    return out


if __name__ == "__main__":
    o = run()
    for group in ("desks", "near_miss", "lower_bar"):
        for s, v in o[group].items():
            print(f"[edge_check] {group} {s}: {v['n_real_close']} real closes, value {v['avg_value_pct']}% "
                  f"range {v['value_range90_pct']} -> {v['verdict']}")
