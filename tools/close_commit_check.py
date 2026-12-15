"""Should close-capture commit its line histories? (2026-12-15)

close-capture fetches DraftKings every 20 minutes, but it only committed when a PRICE changed. When a
line sat still for the last hour or two before the start, the fresh snapshot was thrown away, the
committed close kept the time of the last price change, and the Board flagged that close as taken too
early (all_picks_tracker.CLOSE_STALE_MIN) and left it out of the beat-the-close numbers. On Dec 14 every
NBA, NHL and NFL close but one was stamped 2 to 4 hours before its start.

Rule: commit when a price changed or a game was added (as before), OR when a game that has not started
yet starts within NEAR_START_MIN minutes and its committed close is more than RESTAMP_AFTER_MIN old.
That adds a few timestamp-only commits around each evening start time, inside runs that already happen.

Usage in the workflow: python tools/close_commit_check.py data/dk_lines_*.json  -> prints the number of
files that need a commit. Reads the committed copy with `git show HEAD:<file>`.
"""
from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys
from typing import Any, Dict, Optional

NEAR_START_MIN = 60      # matches all_picks_tracker.CLOSE_STALE_MIN
RESTAMP_AFTER_MIN = 15


def _t(s: Any) -> Optional[dt.datetime]:
    try:
        d = dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except Exception:
        return None
    return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)


def _prices(doc: Dict[str, Any]) -> Dict[str, str]:
    out = {}
    for eid, ev in (doc.get("events") or {}).items():
        c = {k: v for k, v in (ev.get("close") or {}).items() if k != "at"}
        out[eid] = json.dumps(c, sort_keys=True)
    return out


def needs_commit(old: Dict[str, Any], new: Dict[str, Any], now: dt.datetime) -> bool:
    if _prices(old) != _prices(new):
        return True
    old_ev = old.get("events") or {}
    for eid, ev in (new.get("events") or {}).items():
        start = _t(ev.get("commence"))
        new_at = _t((ev.get("close") or {}).get("at"))
        old_at = _t(((old_ev.get(eid) or {}).get("close") or {}).get("at"))
        if not start or not new_at or not old_at or start <= now:
            continue
        if (start - now).total_seconds() / 60 > NEAR_START_MIN:
            continue
        if new_at > old_at and (new_at - old_at).total_seconds() / 60 > RESTAMP_AFTER_MIN:
            return True
    return False


def main(paths) -> int:
    now = dt.datetime.now(dt.timezone.utc)
    n = 0
    for f in paths:
        try:
            old = json.loads(subprocess.run(["git", "show", "HEAD:" + f.replace("\\", "/")],
                                            capture_output=True, text=True).stdout or "{}")
        except Exception:
            old = {}
        try:
            new = json.load(open(f, encoding="utf-8"))
        except Exception:
            continue
        n += needs_commit(old, new, now)
    return n


if __name__ == "__main__":
    print(main(sys.argv[1:]))
