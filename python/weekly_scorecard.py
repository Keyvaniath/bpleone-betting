"""
EdgeStat -- weekly scorecard: units and closing-line value per sport desk.

One card a week for Brandon: the board's real bets (DraftKings prices, the same
rows the Board record on track-record.html counts) for the last full week
(Monday to Sunday, US Eastern), split by sport, next to each sport's all-time
line. Units say how it went; closing-line value (CLV) says whether the prices we
took beat the market's final pre-game number, which converges far faster than
W-L over a few dozen bets.

The numbers come straight from all_picks_tracker._board_block, so the card can
never disagree with the site.

Output (every pipeline run, rolling):
  data/weekly_scorecard.json   {week:{start,end,id}, week_lines, all_time, text, subject, ...}
Delivery: scorecard.html renders the JSON; the daily pipeline posts `text` ONCE
per week as a comment on the "EdgeStat weekly scorecard" issue, which GitHub
emails to the repo owner (the same password-free path as the daily Alpha email).
"""
from __future__ import annotations

import datetime as dt
import json
import os
from typing import Any, Dict, List, Optional, Tuple

import all_picks_tracker as apt

DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "data")
LEDGER = os.path.join(DATA_DIR, "all_picks_ledger.json")
OUT = os.path.join(DATA_DIR, "weekly_scorecard.json")
SITE = "https://betting.bpleone.com/scorecard.html"


def last_full_week(today_et: dt.date) -> Tuple[dt.date, dt.date]:
    """Monday..Sunday of the most recent week that has fully ended before today."""
    this_monday = today_et - dt.timedelta(days=today_et.weekday())
    start = this_monday - dt.timedelta(days=7)
    return start, start + dt.timedelta(days=6)


def _in_week(p: Dict[str, Any], start: dt.date, end: dt.date) -> bool:
    d = str(p.get("date") or "")[:10]
    return start.isoformat() <= d <= end.isoformat()


def _fmt_units(u: Optional[float]) -> str:
    if u is None:
        return "n/a"
    return f"{'+' if u >= 0 else ''}{u:.2f}u"


def _fmt_clv(line: Dict[str, Any]) -> str:
    early = line.get("n_clv_early_close") or 0
    if not line.get("n_clv"):
        return f"no CLV ({early} closes taken too early to count)" if early else "no CLV yet"
    pts = line.get("avg_clv_pts")
    if line.get("n_clv_better") is not None:
        # better / same / worse than the close: a close at our exact price is not a miss
        out = (f"CLV {'+' if (pts or 0) >= 0 else ''}{pts} pts, vs the close {line.get('n_clv_better')} better, "
               f"{line.get('n_clv_same')} same, {line.get('n_clv_worse')} worse")
    else:
        out = (f"CLV {'+' if (pts or 0) >= 0 else ''}{pts} pts, beat the close "
               f"{line.get('beat_close_pct')}% of {line.get('n_clv')}")
    return out + (f" ({early} early closes left out)" if early else "")


def _row(sport: str, line: Dict[str, Any]) -> str:
    wl = f"{line.get('wins', 0)}-{line.get('losses', 0)}"
    return f"{sport}: {wl}, {_fmt_units(line.get('net_units'))}, {_fmt_clv(line)}"


def build(history: List[Dict[str, Any]], today_et: dt.date) -> Dict[str, Any]:
    start, end = last_full_week(today_et)
    week_rows = [p for p in history if _in_week(p, start, end)]
    wk = apt._board_block(week_rows)
    at = apt._board_block(history)
    sports = sorted(set(wk.get("by_sport") or {}) | set(at.get("by_sport") or {}))
    week_by = {s: (wk.get("by_sport") or {}).get(s) for s in sports}
    all_by = {s: (at.get("by_sport") or {}).get(s) for s in sports}
    tot = wk.get("all_bets") or {}
    iso = start.isocalendar()
    week_id = f"{iso[0]}-W{iso[1]:02d}"

    label = f"{start.strftime('%b %-d')} to {end.strftime('%b %-d, %Y')}"
    subject = (f"EdgeStat week of {label}: {tot.get('wins', 0)}-{tot.get('losses', 0)}, "
               f"{_fmt_units(tot.get('net_units'))}")
    lines = [f"Week of {label}, board bets at DraftKings prices, 1 unit each."]
    settled_week = [s for s in sports if (week_by.get(s) or {}).get("n_settled")]
    if settled_week:
        lines.append("")
        lines += [f"- {_row(s, week_by[s])}" for s in settled_week]
        lines += ["", f"Week total: {_row('All', tot)}."]
    else:
        lines += ["", "No board bets settled this week."]
    lines += ["", "All time by sport:"]
    lines += [f"- {_row(s, all_by[s])}" for s in sports if (all_by.get(s) or {}).get("n_settled")]
    lines += ["", f"Full card: {SITE}",
              "CLV counts only closes taken within an hour of the start. Informational only, 21+."]

    return {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "week": {"start": start.isoformat(), "end": end.isoformat(), "id": week_id, "label": label},
        "week_total": tot,
        "week_by_sport": {s: v for s, v in week_by.items() if v},
        "week_by_grade": wk.get("by_grade"),
        "all_time_total": at.get("all_bets"),
        "all_time_by_sport": {s: v for s, v in all_by.items() if v},
        "n_week_settled": tot.get("n_settled", 0),
        "subject": subject,
        "text": "\n".join(lines),
        "note": "Board bets only (graded A/B/C on The Board, at the DraftKings price shown). "
                "Leans are grade C; desk picks are A/B.",
    }


def main() -> None:
    led = apt._load(LEDGER) if hasattr(apt, "_load") else json.load(open(LEDGER, encoding="utf-8"))
    history = list(led.get("picks") or [])
    today_et = dt.date.fromisoformat(apt._et_today_str())
    card = build(history, today_et)
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(card, f, indent=2)
    print(f"[scorecard] {card['week']['id']} -> {OUT}")
    print(card["text"])


if __name__ == "__main__":
    main()
